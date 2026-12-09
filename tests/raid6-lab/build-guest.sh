#!/bin/sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
kernel=$(realpath "$1")
build=$(realpath -m "$2")
mkdir -p "$build"
cp "$here/guest.config" "$build/.config"
make -s -C "$kernel" O="$build" ARCH=x86_64 olddefconfig
make -C "$kernel" O="$build" ARCH=x86_64 -j8 bzImage
