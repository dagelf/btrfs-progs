#!/bin/sh
# Call inside a low-priority cgroup with CPUQuota=25%. See results.html.
set -eu
if [ "$#" != 3 ]; then
    echo 'usage: reproduce.sh PREVIOUS_RAID6_LAB FSTESTS_GIT NEW_OUTPUT_DIRECTORY' >&2
    exit 2
fi
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
lab=$(realpath "$1")
repo=$(realpath "$2")
out=$(realpath -m "$3")
mkdir "$out"
git -C "$repo" worktree add --detach "$out/fstests" d07dca72d2455f4ba8c660ad4c008541ccccb707
make -s -j1 -C "$out/fstests" include/builddefs
make -s -j1 -C "$out/fstests" lib
make -s -j1 -C "$out/fstests/ltp" fsx fsstress
python3 "$here/build_image.py" "$lab/initrd.gz" "$out/fstests/ltp/fsx" "$out/guest.gz"
python3 "$here/run.py" "$lab" "$out/guest.gz" "$out/ordinary" 4 5
python3 "$here/run.py" "$lab" "$out/guest.gz" "$out/pressure" 4 --pressure --compare-plain
