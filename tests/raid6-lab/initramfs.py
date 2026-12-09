"""Build the disposable guest userspace from local executables and their ELF dependencies."""
import gzip
import os
from pathlib import Path
import re
import random
import shutil
import subprocess
import sys
import tempfile
import zlib

here = Path(__file__).resolve().parent
lab = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory(dir=lab) as temp:
    root = Path(temp)
    for d in ['bin', 'dev', 'proc', 'sys', 'tmp', 'mnt', 'etc', 'run', 'lib64', 'usr/lib']:
        (root / d).mkdir(parents=True, exist_ok=True)
    for name in ['busybox', 'btrfs', 'xfs_io', 'chattr', 'dd', 'fallocate', 'dmsetup', 'cp']:
        src = Path(shutil.which(name))
        shutil.copy2(src, root/'bin'/name)
        if name == 'busybox':
            continue
        dependencies = subprocess.check_output(['ldd', str(src)], text=True)
        assert 'not found' not in dependencies
        for line in dependencies.splitlines():
            found = re.search(r'(/[^ ]+)\s+\(', line)
            if found:
                dest = root / found[1][1:]
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.exists():
                    shutil.copy2(found[1], dest)
    interp = Path('/lib64/ld-linux-x86-64.so.2')
    shutil.copy2(interp, root / str(interp)[1:])
    os.symlink('busybox', root/'bin/sh')
    shutil.copy2(here/'init', root/'init')
    shutil.copy2(here/'test-guest', root/'bin/test-guest')
    shutil.copy2(lab/'extents', root/'bin/extents')
    shutil.copy2(lab/'encoded', root/'bin/encoded')
    pattern = random.Random(0x6536).randbytes(768 * 1024)
    (root/'test-pattern').write_bytes(pattern)
    (root/'encoded-plain').write_bytes(pattern[:16384] * 8)
    (root/'encoded-frame').write_bytes(zlib.compress((root/'encoded-plain').read_bytes()))
    names = b'\0'.join(os.fsencode(p.relative_to(root)) for p in sorted(root.rglob('*'))) + b'\0'
    archive = subprocess.check_output(['cpio','--null','-o','--quiet','-H','newc','--owner','0:0'],
                                      input=names, cwd=root)
    packed = root/'guest.gz'
    packed.write_bytes(gzip.compress(archive, compresslevel=1, mtime=0))
    packed.replace(lab/'initrd.gz')
