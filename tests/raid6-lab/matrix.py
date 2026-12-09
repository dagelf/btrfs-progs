"""Run the KVM guest against fresh regular-file images. Never accepts a block device."""
from pathlib import Path
import argparse
import itertools
import hashlib
import json
import os
import platform
import shutil
import subprocess
import time
from vm import boot

def copyset(source, dest):
    dest.mkdir()
    result=[]
    for i, original in enumerate(source):
        p=dest/f'disk{i}'
        subprocess.run(['cp','--reflink=auto','--sparse=always',original,p],check=True)
        result.append(p)
    return result

def run(lab, run, phases):
    kernel=lab/'build/arch/x86/boot/bzImage'
    guest=lab/'initrd.gz'
    formatter=lab/'progs/mkfs.btrfs'
    tests=[]
    run.mkdir(parents=True,exist_ok=False)
    def sha(path):
        with path.open('rb') as src:
            return hashlib.file_digest(src,'sha256').hexdigest()
    (run/'manifest.json').write_text(json.dumps({
        'kernel_sha256':sha(kernel), 'initrd_sha256':sha(guest), 'mkfs_sha256':sha(formatter),
        'kernel_commit':subprocess.check_output(['git','-C',lab/'kernel','rev-parse','HEAD'],text=True).strip(),
        'qemu':subprocess.check_output(['qemu-system-x86_64','--version'],text=True).splitlines()[0],
        'accel':'kvm' if os.access('/dev/kvm',os.R_OK|os.W_OK) else 'tcg',
        'host':platform.release(),'phases':phases},indent=2)+'\n')
    def record(name, task):
        start=time.monotonic()
        entry={'name':name}
        try:
            task()
            entry['status']='pass'
        except Exception as error:
            entry.update(status='fail',error=str(error))
            raise
        finally:
            entry['seconds']=round(time.monotonic()-start,2)
            tests.append(entry)
            (run/'results.json').write_text(json.dumps(tests,indent=2)+'\n')
            print(name,entry['status'],flush=True)
    def format_disks(n, base, *, protected=True):
        base.mkdir()
        disks=[]
        for i in range(n):
            p=base/f'disk{i}'
            with p.open('xb') as f:
                f.truncate(1024**3)
            disks.append(p)
        with (base/'mkfs.log').open('wb') as out:
            switch=['--experimental-raid6-whole-stripe'] if protected else []
            subprocess.run([formatter,*switch,'-K','-d','raid6','-m','raid1c3',*disks],
                           stdout=out,stderr=subprocess.STDOUT,check=True)
        return disks
    def vm(name,disks,mode,**kwargs):
        record(name,lambda:boot(kernel,guest,disks,mode,run/(name+'.log'),**kwargs))
    if 'faults' in phases:
        for mode in ('hotremove','supererror','plain'):
            disks=format_disks(4,run/mode,protected=(mode!='plain'))
            vm(mode,disks,mode)
            if mode=='hotremove':
                vm('reopen-after-removal',disks[:3],'recover')
    if 'primary' in phases:
        disks=format_disks(4,run/'primary')
        vm('primary-error-baseline',disks,'seed')
        vm('primary-super-write-error',disks,'primaryerror',primary_error=True)
        vm('read-after-primary-error',disks,'recover')
    if 'functional' in phases:
        for n in (4,5,8):
            disks=format_disks(n,run/f'fresh{n}')
            vm(f'functional-{n}',disks,'functional')
    if 'extended' in phases:
        vm('encoded-mmap-sparse-quota',format_disks(4,run/'extra'),'extended')
    if 'overwrite' in phases:
        disks=format_disks(4,run/'editbase')
        vm('edit-base-snapshot',disks,'editbase')
        for mode,marker,recover in [('editdirty','LAB EDIT DIRTY','editrecover'),
                                     ('editack','LAB EDIT ACK','editacked')]:
            edited=copyset(disks,run/mode)
            vm('cut-'+mode,edited,mode,cut=marker)
            for a,b in itertools.combinations(range(4),2):
                vm(f'{mode}-loss-{a}{b}',[d for i,d in enumerate(edited) if i not in (a,b)],recover)
    if 'maintenance' in phases:
        for mode in ('maintenance','repair','replace','enospc','ioerror','concurrent'):
            disks=format_disks(4,run/mode)
            if mode == 'replace':
                spare=run/mode/'spare'
                with spare.open('xb') as f:
                    f.truncate(1024**3)
                disks.append(spare)
            vm(mode,disks,mode,timeout=300)
    if 'crash' in phases:
        disks=format_disks(4,run/'base')
        vm('seed',disks,'seed')
        working=copyset(disks,run/'ack')
        logs=run/'blocklog'
        logs.mkdir()
        vm('power-cut-after-fsync',working,'ack',cut='LAB ACK',records=logs)
        combinations=[()] + list(itertools.combinations(range(4),1)) + list(itertools.combinations(range(4),2))
        for missing in combinations:
            available=[d for i,d in enumerate(working) if i not in missing]
            vm('acked-loss-'+(''.join(map(str,missing)) or 'none'), available,'ackrecover')
        # Reboot writable from the exact state killed immediately after user fsync.
        replay=copyset(working,run/'reopen')
        vm('ack-writable-remount',replay,'ackreplay')
        # Independently check previous acknowledged files while a later write is in flight.
        moving=copyset(working,run/'inflight')
        vm('power-cut-during-write',moving,'midwrite',cut='LAB INFLIGHT',delay=.004)
        for missing in itertools.combinations(range(4),2):
            available=[d for i,d in enumerate(moving) if i not in missing]
            vm('inflight-loss-'+''.join(map(str,missing)),available,'ackrecover')
        from cuts import check_cuts
        check_cuts(run,disks,logs,copyset,vm)
    return tests
if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('lab',type=Path)
    p.add_argument('run',type=Path)
    p.add_argument('phases',nargs='+',choices=['functional','maintenance','crash','extended','overwrite','faults','primary'])
    args=p.parse_args()
    run(args.lab.resolve(),args.run.resolve(),args.phases)
