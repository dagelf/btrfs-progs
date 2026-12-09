#!/bin/sh
set -eu
export LC_ALL=C
: "${mode:?guest mode required}" "${count:?device count required}"
die() { echo "CHECK FAILED $*"; exit 1; }
transcript() {
 echo "TRACE-BEGIN $1"
 gzip -c "$2" > /tmp/trace.gz
 base64 /tmp/trace.gz
 echo "TRACE-END $1"
}
groups() {
 btrfs filesystem sync /mnt
 extents /mnt free-runs > "/tmp/groups-$1"
 sed "s/^/FREE $1 /" "/tmp/groups-$1"
}
usage() {
 btrfs filesystem usage -b /mnt > /tmp/usage
 awk '$1=="Device" && $2=="size:" {total=$3} $1=="Used:" {used=$2}
      END {if(!total || !used)exit 1; printf "%.0f %.0f %d\n",used,total,100*used/total}' /tmp/usage
}
vmmap() {
 extents live/guest.raw "$2" > /tmp/mappings
 awk -v stage="$1" '{count[$1]++} END {print "MAPPING",stage,count["raid6"]+0,count["raid1c3"]+0}' /tmp/mappings
}
namespace_hash() {
 find namespace -type d > /tmp/ns-dirs
 find namespace -type f > /tmp/ns-files
 sort /tmp/ns-files > /tmp/ns-sorted
 sort /tmp/ns-dirs > /tmp/ns-manifest
 while read -r file; do
   stat -c '%i %h %s %n' "$file" >> /tmp/ns-manifest
   sha256sum "$file" >> /tmp/ns-manifest
 done < /tmp/ns-sorted
 echo "NAMESPACE $(sha256sum /tmp/ns-manifest | cut -d' ' -f1) $(wc -l < /tmp/ns-files) $(wc -l < /tmp/ns-dirs)"
}
verify_fill() {
 grep '  snap0/' /workload/sha256 > /tmp/fill-hashes
 sed 's!  snap0/!  live/!' /tmp/fill-hashes > /tmp/live-hashes
 cat /tmp/live-hashes >> /tmp/fill-hashes
 for _ in $(seq 1 16); do cat /test-pattern; done > /tmp/one-ballast
 digest=$(sha256sum /tmp/one-ballast | cut -d' ' -f1)
 for j in $(seq 1 "$1"); do echo "$digest  ballast/file-$j"; done >> /tmp/fill-hashes
 dd if=/test-pattern of=/tmp/one-churn bs=384K count=1 status=none
 digest=$(sha256sum /tmp/one-churn | cut -d' ' -f1)
 for j in $(seq 1 192); do echo "$digest  churn/f$j"; done >> /tmp/fill-hashes
 sha256sum -c /tmp/fill-hashes > /tmp/fill-checks || { grep -v ': OK$' /tmp/fill-checks; exit 1; }
 echo "FILL_VERIFIED $1 192"
}
for disk in /dev/vd?; do btrfs device scan "$disk"; done
case "$mode" in
agedwrittencheck)
 mount -t btrfs -o ro,rescue=nologreplay /dev/vda /mnt
 cd /mnt
 grep -E '  snap[01]/' /workload/sha256 > /tmp/acked-snapshots
 sha256sum -c /tmp/acked-snapshots
 cd /; umount /mnt; exit 0;;
agedfullcheck-*)
 mount -t btrfs -o ro,rescue=nologreplay /dev/vda /mnt
 cd /mnt
 failed=${mode#agedfullcheck-}
 verify_fill "$((failed-1))"
 cd /; umount /mnt; exit 0;;
agedrecover)
 mount -t btrfs -o ro,degraded,max_inline=0 /dev/vda /mnt
 cd /mnt
 sha256sum -c /workload/sha256
 if [ -d namespace ]; then namespace_hash; fi
 for file in fuzz/data-*; do echo "FUZZHASH $(sha256sum "$file")"; done
 # Let SQLite read the surviving DB and WAL in tmpfs so recovery cannot change a member.
 cp ledger.db ledger.db-wal /tmp/
 test -s /tmp/ledger.db-wal
 sqlite3 -batch /tmp/ledger.db 'PRAGMA integrity_check;' > /tmp/dbcheck
 [ "$(cat /tmp/dbcheck)" = ok ]
 sqlite3 -batch /tmp/ledger.db 'SELECT k,v FROM ledger ORDER BY k;' > /tmp/rows
 cmp /workload/db-rows /tmp/rows
 echo 'RECOVERY WAL rows=256 integrity=ok'
 cd /; umount /mnt; exit 0;;
agedload|agedpressure) ;;
*) die "unknown mode $mode";;
esac
mount -t btrfs -o max_inline=0 /dev/vda /mnt
cd /mnt
mkdir churn fuzz
btrfs subvolume create live
for i in $(seq 1 32); do cat /test-pattern; done > live/guest.raw
dd if=/test-pattern of=live/backup.blob bs=128K count=1 conv=fsync status=none
btrfs filesystem sync .
vmmap initial raid6
btrfs subvolume snapshot -r live snap0
# Retained files separate the freed ranges. Age outside snapshot roots.
for i in $(seq 1 192); do
 dd if=/test-pattern of="churn/f$i" bs=384K count=1 status=none
done
if [ "$mode" = agedpressure ]; then
 # Allocate mirrors early so full parity chunks cannot consume their headroom.
 dd if=/test-pattern of=mirror-reserve bs=64K count=12 oflag=direct conv=fsync status=none
 mkdir ballast
 btrfs filesystem sync .
 for i in $(seq 1 64); do
   usage > /tmp/measured
   read -r used capacity percent < /tmp/measured
   if [ "$percent" -ge 80 ]; then break; fi
   # Ordinary buffered writes, on new extents. Each chunk is 12 MiB of known bytes.
   if ! (for _ in $(seq 1 16); do cat /test-pattern || exit 1; done > "ballast/file-$i" &&
         fsync "ballast/file-$i") 2>/tmp/ballast-error; then
     cat /tmp/ballast-error
     grep -qi 'No space left on device' /tmp/ballast-error || die 'unexpected ballast error'
     btrfs filesystem usage -b /mnt
     usage > /tmp/measured
     read -r used capacity percent < /tmp/measured
     echo "FILL_ENOSPC $i $used $capacity"
     rm "ballast/file-$i"
     btrfs filesystem sync .
     cd /; umount /mnt
     mount -t btrfs -o max_inline=0 /dev/vda /mnt
     cd /mnt; verify_fill "$((i-1))"
     break
   fi
   [ "$(stat -c %s "ballast/file-$i")" = 12582912 ] || die 'short ballast file'
   btrfs filesystem sync .
 done
 [ "$percent" -ge 80 ] || [ -s /tmp/ballast-error ] || die 'fill ended without reaching target or ENOSPC'
 echo "OCCUPANCY filled $used $capacity"
fi
groups before
for i in $(seq 1 2 191); do rm "churn/f$i"; done
groups holes
awk 'FNR==NR && $2=="raid6" {old[$3]=$5; next}
     $2=="raid6" && ($3 in old) {diff=$5-old[$3]; if(diff>best)best=diff}
     END {print "FREE_GAIN",best+0; if(best<16)exit 1}' /tmp/groups-before /tmp/groups-holes
if [ "$mode" = agedpressure ]; then
 # Identify triple-mirrored ballast from actual extent items before releasing it.
 freed=0
 for j in $(seq 64 -1 1); do
   path="ballast/file-$j"
   [ -f "$path" ] || continue
   extents "$path" any > /tmp/candidate-layout
   mirrored=$(awk '$1=="raid1c3"{n+=$3} END{printf "%.0f",n}' /tmp/candidate-layout)
   [ "$mirrored" -gt 0 ] || continue
   rm "$path"
   freed=$((freed+mirrored))
   echo "RECLAIM_MIRROR $j $mirrored $freed"
   [ "$freed" -lt 33554432 ] || break
 done
 [ "$freed" -ge 33554432 ] || die 'could not reclaim requested mirror headroom'
 groups reclaimed
fi
for gen in 1 2 3; do
 xfs_io live/guest.raw < "/workload/vm$gen" > /tmp/write-log
 dd if=/test-pattern of=live/backup.blob bs=128K count=$((gen+1)) conv=fsync status=none
 btrfs subvolume snapshot -r live "snap$gen"
 vmmap "gen$gen" mixed
done
btrfs subvolume delete snap2
btrfs subvolume sync .
sha256sum -c /workload/sha256
groups aged
if [ "$mode" = agedpressure ]; then
 usage > /tmp/measured
 read -r used capacity percent < /tmp/measured
 echo "OCCUPANCY aged $used $capacity"
fi
# Run fsx with its in-memory byte oracle and record the kernel-supported operations.
for i in 1 2 3 4; do
 seed=$((count*10000+i))
 if [ "$mode" = agedpressure ]; then seed=$((seed+100000)); fi
 name="data-$seed"
 if [ $((i%2)) -eq 0 ]; then bound=256K; else bound=32K; fi
 echo "FUZZ START $seed"
 if ! fsx -X -N 1024 -S "$seed" -c 23 -l 512K -o "$bound" -P /tmp/ \
         --record-ops="/tmp/$name.ops" "fuzz/$name" > /tmp/fsx-log 2>&1; then
     tail -80 /tmp/fsx-log; exit 1
 fi
 grep 'operations completed A-OK' /tmp/fsx-log
 awk '{if($1=="skip") k="skip"; else k=$1; n[k]++} END {for(k in n)print "OP",k,n[k]}' "/tmp/$name.ops"
 if [ "$mode" = agedpressure ]; then transcript "$name" "/tmp/$name.ops"; fi
 fsync "fuzz/$name"
 echo "FUZZHASH $(sha256sum "fuzz/$name")"
done
if [ "$mode" = agedpressure ]; then
 fsstress -z -p 2 -n 384 -s 74129 -d /mnt/namespace -v \
   -f creat=8 -f mkdir=3 -f write=3 -f read=2 -f rename=3 -f link=2 \
   -f unlink=3 -f rmdir=1 -f getdents=1 -f fdatasync=1 > /tmp/fsstress-log 2>&1 ||
   { tail -80 /tmp/fsstress-log; exit 1; }
 transcript fsstress /tmp/fsstress-log
 awk '/^[0-9]+\/[0-9]+:/ {seen[$1]=1}
      END {for(op in seen)n++; print "NAMESPACE_OPERATIONS",n; if(!seen["0/383:"] || !seen["1/383:"])exit 1}' /tmp/fsstress-log
 btrfs filesystem sync .
 namespace_hash
fi
groups fuzzed
btrfs scrub start -B . > /tmp/scrub
cat /tmp/scrub
grep -q 'no errors found' /tmp/scrub
btrfs filesystem sync .
mkfifo /tmp/sqlin
sqlite3 -batch ledger.db < /tmp/sqlin > /tmp/sqlout 2>&1 &
dbpid=$!
exec 3>/tmp/sqlin
cat /workload/db.sql >&3
for i in $(seq 1 180); do
 [ -s /tmp/wal-ready ] && break
 kill -0 "$dbpid" || { cat /tmp/sqlout; exit 1; }
 sleep 1
done
grep -qx WAL_READY /tmp/wal-ready || die 'WAL acknowledgment timed out'
grep -qx wal /tmp/wal-mode
test -s ledger.db-wal
# Publish the directory entry as well. The SQLite connection stays open at power loss.
fsync .
echo "WAL_BYTES $(stat -c %s ledger.db-wal)"
echo 'LAB AGED DURABLE'
read -r _
