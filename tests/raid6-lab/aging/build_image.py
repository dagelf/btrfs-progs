"""Overlay the previous guest with upstream fsx, SQLite and independently generated oracles."""
import gzip
import hashlib
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile

here=Path(__file__).resolve().parent
if len(sys.argv) not in (4, 5):
    sys.exit('usage: build_image.py BASE_INITRD FSX NEW_INITRD [GUEST_SCRIPT]')
base, fsx, output=map(lambda v: Path(v).resolve(),sys.argv[1:4])
guest_script = Path(sys.argv[4]) if len(sys.argv) == 5 else here/'guest.sh'
with tempfile.TemporaryDirectory(dir=output.parent) as temp:
    root=Path(temp)
    (root/'bin').mkdir()
    data=root/'workload'
    data.mkdir()
    for src in (fsx, fsx.with_name('fsstress'), Path(shutil.which('sqlite3')),Path(shutil.which('sha256sum'))):
        dest=root/'bin'/src.name
        shutil.copy2(src,dest)
        info=subprocess.check_output(['ldd',src],text=True)
        if 'not found' in info:
            raise RuntimeError(info)
        for lib in re.findall(r'(/[^ ]+)\s+\(',info):
            target=root/lib.lstrip('/')
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(lib,target)
    subprocess.run(['cc','-Wall','-Wextra','-Werror','-O2','-static',here.parent/'extents.c',
                    '-o',root/'bin/extents'],check=True)
    shutil.copy2(guest_script,root/'bin/test-guest')
    # Generate both the input trace and expected logical file bytes outside the VM.
    pattern=random.Random(0x6536).randbytes(768*1024)
    image=bytearray(pattern*32)
    expected={}
    def digest(b): return hashlib.sha256(b).hexdigest()
    expected['snap0/guest.raw']=digest(image)
    vm_hashes = dict(expected)
    for generation in (1,2,3):
        rng=random.Random(12000+generation)
        ops=[]
        for i in range(512):
            block=rng.randrange(len(image)//4096)
            value=rng.randrange(1,256)
            ops.append(f'pwrite -q -S {value} {block*4096} 4096')
            image[block*4096:(block+1)*4096]=bytes([value])*4096
            if (i+1)%32==0: ops.append('fsync')
        (data/f'vm{generation}').write_text('\n'.join(ops)+'\n')
        vm_hashes[f'snap{generation}/guest.raw'] = digest(image)
        if generation!=2:
            expected[f'snap{generation}/guest.raw']=vm_hashes[f'snap{generation}/guest.raw']
    expected['live/guest.raw']=digest(image)
    if len(sys.argv) == 5:
        vm_hashes['live/guest.raw'] = expected['live/guest.raw']
        (data/'headroom-sha').write_text(''.join(f'{h}  {p}\n' for p,h in vm_hashes.items()))
    for generation in (0,1,3):
        expected[f'snap{generation}/backup.blob']=digest(pattern[:(generation+1)*131072])
    expected['live/backup.blob']=digest(pattern[:4*131072])
    (data/'sha256').write_text(''.join(f'{h}  {p}\n' for p,h in expected.items()))
    vals=[0]*256
    sql=['.bail on','.once /tmp/wal-mode','PRAGMA journal_mode=WAL;','PRAGMA synchronous=FULL;',
         'PRAGMA wal_autocheckpoint=0;','CREATE TABLE ledger(k INTEGER PRIMARY KEY, v INTEGER NOT NULL);',
         'BEGIN;']+[f'INSERT INTO ledger VALUES({k},0);' for k in range(256)]+['COMMIT;','PRAGMA wal_checkpoint(TRUNCATE);']
    rng=random.Random(2609)
    for tx in range(48):
        sql.append('BEGIN;')
        for _ in range(12):
            k=rng.randrange(256)
            delta=rng.randrange(-100,151)
            vals[k]+=delta
            sql.append(f'UPDATE ledger SET v=v+({delta}) WHERE k={k};')
        sql.append('COMMIT;')
    sql.extend(['.once /tmp/wal-ready',"SELECT 'WAL_READY';"])
    (data/'db.sql').write_text('\n'.join(sql)+'\n')
    (data/'db-rows').write_text(''.join(f'{k}|{v}\n' for k,v in enumerate(vals)))
    names=b'\0'.join(os.fsencode(p.relative_to(root)) for p in sorted(root.rglob('*')))+b'\0'
    archive=subprocess.check_output(['cpio','--null','-o','--quiet','-H','newc','--owner','0:0'],cwd=root,input=names)
    with output.open('xb') as out:
        raw=base.read_bytes()
        out.write(raw)
        out.write(b'\0'*(-len(raw)%4))
        out.write(gzip.compress(archive,compresslevel=1,mtime=0))
