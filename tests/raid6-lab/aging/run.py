"""Run sequential KVM boots with an enforced cgroup CPU budget and regular-file members."""
import hashlib
import argparse
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from vm import boot

p=argparse.ArgumentParser(description=__doc__)
for arg in ('lab','image','run'):
    p.add_argument(arg,type=Path)
p.add_argument('widths',nargs='*',type=int,choices=(4,5))
p.add_argument('--pressure',action='store_true',help='fill toward 80 percent and verify an earlier ENOSPC')
p.add_argument('--verify-failed',type=Path,help='read-only verification of a previous ballast fsync ENOSPC run')
p.add_argument('--verify-overwrite',type=Path,help='verify acknowledged snapshots after a previous overwrite ENOSPC')
p.add_argument('--compare-plain',action='store_true',help='measure the same fill on unflagged four-device RAID6')
args=p.parse_args()
lab,image,run=(x.resolve() for x in (args.lab,args.image,args.run))
widths=args.widths or [4,5]
if not os.access('/dev/kvm',os.R_OK|os.W_OK):
    sys.exit('This CPU-bounded campaign requires KVM')
group=Path('/sys/fs/cgroup')/Path('/proc/self/cgroup').read_text().strip().split('::')[-1].lstrip('/')
quota,period=(group/'cpu.max').read_text().split()
if quota=='max' or int(quota)/int(period)>.25:
    sys.exit('Launch in a cgroup with CPUQuota=25% or lower')
def used():
    return int(dict(line.split() for line in (group/'cpu.stat').read_text().splitlines())['usage_usec'])
def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()
run.mkdir(exist_ok=False)
kernel=lab/'build/arch/x86/boot/bzImage'
fmt=lab/'progs/mkfs.btrfs'
start=time.monotonic()
cpu_start=used()
report=dict(kernel_sha256=digest(kernel),initrd_sha256=digest(image),mkfs_sha256=digest(fmt),qemu=subprocess.check_output(
    ['qemu-system-x86_64','--version'],text=True).splitlines()[0],accel='kvm',guest_cpus=1,
    quota=f'{quota} {period}',nice=os.getpriority(os.PRIO_PROCESS,0),cases=[],widths=widths,pressure=args.pressure)
def save():
    report.update(elapsed_seconds=round(time.monotonic()-start,3),cpu_seconds=round((used()-cpu_start)/1e6,3))
    (run/'run.json').write_text(json.dumps(report,indent=2)+'\n')
def case(name,mode,disks,**kwargs):
    print(f'START {name}',flush=True)
    entry={'name':name,'status':'running'}
    report['cases'].append(entry)
    save()
    try:
        boot(kernel,image,disks,mode,run/(name+'.log'),vcpus=1,timeout=1800,**kwargs)
        console=(run/(name+'.log')).read_text(errors='replace')
        if re.search(r'BUG:|WARNING: CPU:|Oops:|Kernel panic|BTRFS (?:critical|error) .*?(?:corrupt|csum failed|transaction abort)',console,re.I):
            raise RuntimeError(f'unexpected kernel diagnostic in {name}')
        entry['status']='pass'
        return (run/(name+'.guest')).read_text()
    except Exception as error:
        entry.update(status='fail',error=str(error))
        raise
    finally:
        save()
def oracles(log):
    return {name:digest for digest,name in re.findall(
        r'^FUZZHASH ([0-9a-f]{64})  (fuzz/data-\d+)$',log,re.M)}
if args.verify_failed:
    previous=args.verify_failed.resolve()
    msg=(previous/'load-4.guest').read_text()
    failed=int(re.search(r'fsync: ballast/file-(\d+): No space left on device',msg)[1])
    checked=case('verify-original-enospc',f'agedfullcheck-{failed}',[previous/f'dev-4-{i}' for i in range(4)])
    assert f'FILL_VERIFIED {failed-1} 192' in checked
if args.verify_overwrite:
    old=args.verify_overwrite.resolve()
    case('verify-after-overwrite-enospc','agedwrittencheck',[old/f'dev-4-{i}' for i in range(4)])
if args.compare_plain:
    disks=[]
    for i in range(4):
        path=run/f'control-dev-{i}'
        with path.open('xb') as f: f.truncate(512*1024**2)
        disks.append(path)
    with (run/'mkfs-control.log').open('wb') as log:
        subprocess.run([fmt,'-K','-d','raid6','-m','raid1c3',*disks],stdout=log,stderr=subprocess.STDOUT,check=True)
    case('plain-fill-control','agedpressure',disks,count=4,cut='OCCUPANCY filled')
for n in widths:
    images=[]
    for i in range(n):
        path=run/f'dev-{n}-{i}'
        with path.open('xb') as f: f.truncate((512 if args.pressure else 1024)*1024**2)
        images.append(path)
    with (run/f'mkfs-{n}.log').open('wb') as log:
        subprocess.run([fmt,'--experimental-raid6-whole-stripe','-K','-d','raid6','-m','raid1c3',*images],
                       stdout=log,stderr=subprocess.STDOUT,check=True)
    mode='agedpressure' if args.pressure else 'agedload'
    logged=case(f'load-{n}',mode,images,count=n,cut='LAB AGED DURABLE')
    original=oracles(logged)
    assert len(original)==4 and logged.count('All 1024 operations completed A-OK!')==4
    expected_namespace=re.findall(r'^NAMESPACE .+$',logged,re.M)
    if args.pressure and len(expected_namespace)!=1:
        raise RuntimeError('Missing namespace checkpoint')
    for missing in [()]+list(itertools.combinations(range(n),2)):
        members=[p for i,p in enumerate(images) if i not in missing]
        name=f'recover-{n}-'+(''.join(map(str,missing)) or 'all')
        recovered=case(name,'agedrecover',members,count=n)
        if (oracles(recovered)!=original or 'RECOVERY WAL rows=256 integrity=ok' not in recovered
                or re.findall(r'^NAMESPACE .+$',recovered,re.M)!=expected_namespace):
            report['cases'][-1]['status']='oracle mismatch'
            save()
            raise RuntimeError(name)
report['complete']=True
save()
print('COMPLETE',report['cpu_seconds'],report['elapsed_seconds'],flush=True)
