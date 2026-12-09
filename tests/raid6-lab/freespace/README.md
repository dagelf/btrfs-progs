# Small-write headroom after a RAID6 allocation failure

This experiment changes two placement decisions in the private whole-row RAID6 mode. A parity allocation can retry with fewer complete rows of an actual block group. Exhausting these rows returns ENOSPC for that request. At format time, one RAID1C3 data chunk is created while three devices still have room. Small writes, tails and other mirror-only operations can consume it. Once those writes fill the available mirrors, they can also receive ENOSPC.

The [kernel change](https://github.com/dagelf/linux-stable/commit/170b901cc473187ec2cee77dd02499476ea2e5de), [formatter change](https://github.com/dagelf/btrfs-progs/commit/2bf8a96ab5271f17b4cf1be7fe867c41628bf8b2) and [upstream discussion](https://github.com/kdave/btrfs-progs/issues/1236#issuecomment-7540418681) identify the implementation under test.

## Results

Each bulk file was 12 MiB. The two center columns count bulk data successfully synced before ENOSPC. The last column counts complete 512-write VM generations subsequently synced with all files still in place.

| Fresh layout and workload | Baseline bulk | Candidate bulk | VM generations, baseline → candidate |
| --- | ---: | ---: | ---: |
| Four members, original mirror-seeded setup | 600 MiB | 636 MiB | 1 → 3 |
| Four members, bulk first | 732 MiB | 636 MiB | 0 → 3 |
| Five members, bulk first | 612 MiB | 372 MiB | 0 → 3 |

All 30 QEMU boots in the matched comparisons passed their checks. The [measurements](measurements.json) record each boot, binary hashes, space reports, CPU usage and 18 separate formatting probes. The [guest console transcripts](guest-consoles.tar.gz) include the observed ENOSPC and recovery checks. An earlier harness trial mistook an xfs_io terminal warning for a write failure and is identified separately.

The original failure reproduced at the 51st file with 144 MiB of acknowledged bulk data in RAID1C3. The candidate kept the bulk data on parity, accepted three more files, and completed all 1,536 small writes. The mirror-seeded control used the 768 KiB direct write from the earlier pressure setup.

On the four-member bulk-first candidate, all six two-member-loss combinations verified the committed contents after a power cut. After deleting 96 alternate churn files, a 12 MiB sequential replacement occupied 42 aligned RAID6 extents and scrub completed with zero errors.

In this bulk-first control, all acknowledged bulk data in both builds was stored on RAID6. The baseline never created a RAID1C3 data chunk. The candidate had 68.25 MiB of logical mirror capacity at bulk ENOSPC. The earlier seeded workload exposed a different failure in the baseline when bulk writes spilled into an already existing mirror group.

On five members the candidate still had an unused 85.31 MiB logical data mirror when the bulk request failed. Both formats had allocated a 256 MiB logical metadata mirror. At bulk ENOSPC the candidate had 352 MiB unallocated on each of two members and less than 3 MiB on each of the other three. Free raw bytes on two devices cannot form a new five-member parity group or a new three-copy mirror.

The five-member candidate reported 91 MiB available through `statfs` immediately after the 12 MiB bulk allocation failed, at 30.57% raw usage. The subsequent small writes used part of that available space. This is a measured example of why one free-space number cannot promise admission for both write classes.

All ten five-member two-disk-loss recoveries verified the expected bytes. Its post-deletion 12 MiB refill used four RAID6 extents, and scrub completed with zero errors. The four- and five-member parity groups used 128 KiB and 192 KiB rows respectively. The four bulk-first comparisons took 29 minutes 34 seconds wall time and 6 minutes 59 seconds of host CPU in total.

There is a formatting cost. Four 128 MiB members accepted the baseline format and rejected the candidate when it tried to allocate the initial mirror. Four 192 MiB members accepted both. On four 2 GiB members the initial mirror was 273.06 MiB logical. On four 16 GiB and four 1 TiB sparse members it was 1 GiB logical (3 GiB raw) in both cases. The larger images were format-only probes.

## Method

Each comparison starts with fresh 512 MiB regular-file members, a 24 MiB VM image, a read-only snapshot, and 192 churn files. The guest appends 12 MiB files and syncs each until the first bulk ENOSPC. It keeps all files, including the failed one, then attempts three generations of 512 independently generated 4 KiB overwrites with an fsync every 32 operations. A generation counts only after its writes, final file fsync, snapshot and filesystem sync succeed.

The host cuts QEMU power, then checks acknowledged VM generations, bulk files and churn against independent SHA-256 expectations. The candidate is recovered with every pair of members missing as well as with all members present. A final writable boot frees every other churn file and tests whether a 12 MiB write can reuse nonadjacent whole rows. The seeded variant also creates the small backup and 768 KiB direct-write mirror allocation from the original pressure test before filling.

The run fixes one virtual CPU, uses KVM without networking and limits the host service to 25% of one core. Each matched workload ran once per build and geometry. Counts describe these layouts and write sequences. The initial reservation happens only on newly formatted volumes. The kernel and formatter reuse the private whole-row disk-format bit. The existing mixed-profile `statfs` estimate is still approximate.

## Reproduction

Start with the baseline lab and host dependencies in the parent test suite instructions. Retain copies of its `build/arch/x86/boot/bzImage` and `progs/mkfs.btrfs` as `old-kernel` and `old-mkfs`. Build the `raid6-freespace-fix` versions of both forks with the same guest configuration. Set `lab` to the absolute lab directory, and `testdir` to the candidate tools checkout's `tests/raid6-lab`. The pinned fstests tree must have both `ltp/fsx` and `ltp/fsstress` built.

```sh
python3 "$testdir/aging/build_image.py" "$lab/initrd.gz" "$lab/fstests/ltp/fsx" \
    "$lab/headroom.gz" "$testdir/freespace/guest.sh"
systemd-run --user --pipe --wait --collect -p CPUQuota=25% -p Nice=15 \
    /bin/sh "$testdir/freespace/compare.sh" "$lab/old-kernel" "$lab/old-mkfs" \
    "$lab/build/arch/x86/boot/bzImage" "$lab/progs/mkfs.btrfs" "$lab/headroom.gz" "$lab/paired"
```

For an all-members run with the original mirrored seed, use `freespace/run.py KERNEL MKFS GUEST NEW_OUTPUT_DIR 4 --seed-mirror` in the same capped service. Each run directory contains the image hashes, case outcomes, console output and member images.
