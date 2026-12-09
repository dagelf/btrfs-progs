#!/bin/sh
# $1 and $2 are the saved baseline kernel and formatter, $3 and $4 the candidate.
set -eu
[ "$#" = 6 ] || { echo 'usage: compare.sh OLD_KERNEL OLD_MKFS NEW_KERNEL NEW_MKFS GUEST NEW_OUTPUT_DIR' >&2; exit 2; }
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
mkdir "$6"
status=0
for count in 4 5; do
    python3 "$here/run.py" "$1" "$2" "$5" "$6/baseline$count" "$count" || status=1
    python3 "$here/run.py" "$3" "$4" "$5" "$6/candidate$count" "$count" --candidate || status=1
done
exit "$status"
