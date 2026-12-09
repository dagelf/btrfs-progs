# Experimental Btrfs whole-row RAID6 tests

The baseline pairs Linux commit `64a147e2e6ed6ff009dfd8c0bf352852da7e43e9` with formatter commit `b441721ceefcd4a5e0e6a00e2e69982e14134b74`. Only the explicit `--experimental-raid6-whole-stripe -d raid6 -m raid1c3` format selects the private feature. These are filesystem reliability experiments on fresh, regular-file QEMU members.

The [kernel matrix](results/summary.json) records 165 cases, their binary hashes and the stock compatibility boot. The [persistence cuts](results/trace-coverage.json) are derived from block writes observed by QEMU. The [aging measurements](aging/evidence/measurements.json) cover fragmented VM images, snapshots, SQLite WAL, seeded fsx/fsstress, recovery with missing members, and the allocation failures. Host working-directory prefixes in the aging error messages have been shortened.

## Reproduce the baseline

Use a new lab directory on an x86-64 Linux host. The guest builder uses a static BusyBox, the host's btrfs, xfs_io, chattr, GNU dd and cp, fallocate, dmsetup, and cpio. Install the usual kernel and btrfs-progs build dependencies, a static C runtime, Python 3 and QEMU with KVM. Keep ample space for sparse images and their copies.

```sh
mkdir raid6-lab-build
cd raid6-lab-build
lab=$PWD
git clone -b raid6-fix https://github.com/dagelf/linux-stable.git kernel
git clone -b raid6-fix https://github.com/dagelf/btrfs-progs.git progs
git -C progs archive HEAD tests/raid6-lab | tar -x
git -C progs checkout --detach b441721ceefcd4a5e0e6a00e2e69982e14134b74
git -C kernel checkout --detach 64a147e2e6ed6ff009dfd8c0bf352852da7e43e9
testdir="$lab/tests/raid6-lab"
"$testdir/build-guest.sh" "$lab/kernel" "$lab/build"
(cd progs && ./autogen.sh && ./configure --disable-documentation --disable-python --disable-convert --disable-zoned --disable-libudev --disable-backtrace && make -j2 mkfs.btrfs)
for helper in extents encoded; do
    cc -Wall -Wextra -Werror -O2 -static "$testdir/$helper.c" -o "$lab/$helper"
done
python3 "$testdir/initramfs.py" "$lab"
python3 "$testdir/matrix.py" "$lab" "$lab/matrix" functional faults primary extended maintenance overwrite crash
```

The aging workload also requires sqlite3, GNU sha256sum, fstests build dependencies, and a user systemd manager. The launcher verifies its CPU quota and uses one guest vCPU. It builds fsx and fsstress from the pinned fstests commit.

```sh
git clone https://git.kernel.org/pub/scm/fs/xfs/xfstests-dev.git fstests
systemd-run --user --pipe --wait --collect -p CPUQuota=25% -p Nice=15 \
    "$testdir/aging/reproduce.sh" "$lab" "$lab/fstests" "$lab/aging"
```

The [upstream review question](https://github.com/kdave/btrfs-progs/issues/1236) tracks the design discussion. Physical power-loss behavior and general production suitability remain open.
