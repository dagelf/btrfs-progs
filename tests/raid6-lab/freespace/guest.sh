#!/bin/sh
# Writes to disposable guest disks only. /workload contains independent host oracles.
set -eu
export LC_ALL=C
for disk in /dev/vd?; do btrfs device scan "$disk"; done
case "$mode" in verify-*) opts=ro,degraded,rescue=nologreplay;; *) opts=rw;; esac
mount -t btrfs -o "$opts,max_inline=0" /dev/vda /mnt
cd /mnt
bulk() {
    for _ in $(seq 1 16); do cat /test-pattern || return 1; done > "$1" && fsync "$1"
}
case "$mode" in
fill|fill-seed)
    btrfs filesystem usage -b . | sed -n '/^Data,/p'
    mkdir churn ballast
    btrfs subvolume create live
    for _ in $(seq 1 32); do cat /test-pattern; done > live/guest.raw
    fsync live/guest.raw
    extents live/guest.raw raid6
    if [ "$mode" = fill-seed ]; then
        dd if=/test-pattern of=live/backup.blob bs=128K count=1 conv=fsync status=none
    fi
    btrfs subvolume snapshot -r live snap0
    for i in $(seq 1 192); do
        dd if=/test-pattern of="churn/f$i" bs=384K count=1 status=none
    done
    if [ "$mode" = fill-seed ]; then
        dd if=/test-pattern of=mirror-reserve bs=64K count=12 oflag=direct conv=fsync status=none
    fi
    btrfs filesystem sync .
    for i in $(seq 1 256); do
        if ! bulk "ballast/file-$i" 2>/tmp/error; then
            cat /tmp/error
            grep -qi 'No space left on device' /tmp/error
            break
        fi
        [ "$(stat -c %s "ballast/file-$i")" = 12582912 ]
        btrfs filesystem sync .
    done
    [ -s /tmp/error ]
    echo "FIRST_ENOSPC $i"
    btrfs filesystem usage -b .
    # Keep the failed file and every acknowledged extent. Do no intervening reclaim.
    ack=0
    for gen in 1 2 3; do
        status=0
        xfs_io live/guest.raw < "/workload/vm$gen" > /tmp/io 2>&1 || status=$?
        fsync live/guest.raw >> /tmp/io 2>&1 || status=$?
        sed '/^Cannot read termcap database;$/d; /^using dumb terminal settings\.$/d' /tmp/io > /tmp/write-errors
        if [ "$status" != 0 ] || [ -s /tmp/write-errors ]; then
            cat /tmp/write-errors
            grep -qi 'No space left on device' /tmp/write-errors || exit 1
            if grep -iv 'No space left on device' /tmp/write-errors; then exit 1; fi
            break
        fi
        btrfs subvolume snapshot -r live "snap$gen"
        btrfs filesystem sync .
        ack=$gen
    done
    echo "ACK_GENERATIONS $ack"
    echo 'HEADROOM CUT'
    read -r wait_for_cut;;
verify-*)
    rest=${mode#verify-}
    rest=${rest%-seed}
    ack=${rest%%-*}
    files=${rest#*-}
    bulk /tmp/block
    bulkhash=$(sha256sum /tmp/block | cut -d' ' -f1)
    dd if=/test-pattern of=/tmp/churn bs=384K count=1 status=none
    churnhash=$(sha256sum /tmp/churn | cut -d' ' -f1)
    for i in $(seq 1 "$files"); do echo "$bulkhash  ballast/file-$i"; done > /tmp/sums
    for i in $(seq 1 192); do echo "$churnhash  churn/f$i"; done >> /tmp/sums
    for gen in $(seq 0 "$ack"); do
        grep "  snap$gen/guest.raw$" /workload/headroom-sha >> /tmp/sums
    done
    if [ "${mode%-seed}" != "$mode" ]; then
        cmp mirror-reserve /test-pattern
        grep '  snap0/backup.blob$' /workload/sha256 | sed 's/snap0/live/' >> /tmp/sums
        for gen in $(seq 0 "$ack"); do
            grep '  snap0/backup.blob$' /workload/sha256 | sed "s/snap0/snap$gen/" >> /tmp/sums
        done
    fi
    if [ "$ack" = 3 ]; then grep '  live/guest.raw$' /workload/headroom-sha >> /tmp/sums; fi
    sha256sum -c /tmp/sums > /tmp/checks || { grep -v ': OK$' /tmp/checks; exit 1; }
    # Report actual on-disk placement. Every observed RAID6 owner is checked for alignment.
    for i in $(seq 1 "$files"); do extents "ballast/file-$i" any >> /tmp/layout; done
    awk '{bytes[$1]+=$3} END {printf "BULK_BYTES %.0f %.0f\n",bytes["raid6"],bytes["raid1c3"]}' /tmp/layout
    echo "VERIFIED $files 192 $ack";;
fragment)
    # Make nonadjacent holes after the bulk limit. Require the replacement to use parity.
    for i in $(seq 1 2 191); do rm "churn/f$i"; done
    btrfs filesystem sync .
    bulk refill
    bulk /tmp/block
    cmp refill /tmp/block
    extents refill raid6 > /tmp/rows
    awk 'END {print "REFILL_EXTENTS",NR; if (NR < 2) exit 1}' /tmp/rows
    btrfs scrub start -B . > /tmp/scrub
    cat /tmp/scrub
    grep -q 'no errors found' /tmp/scrub;;
*) exit 2;;
esac
cd /
umount /mnt
