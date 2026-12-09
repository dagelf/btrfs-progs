"""Paired small-write headroom test using fresh, equal-sized regular files."""
import argparse
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vm import boot

parser = argparse.ArgumentParser(description=__doc__)
for arg in ('kernel', 'mkfs', 'guest', 'output'):
    parser.add_argument(arg, type=Path)
parser.add_argument('devices', type=int, choices=(4, 5))
parser.add_argument('--candidate', action='store_true')
parser.add_argument('--seed-mirror', action='store_true', help='replay the earlier pressure-test setup')
args = parser.parse_args()
group = Path('/sys/fs/cgroup') / Path('/proc/self/cgroup').read_text().strip().split('::')[-1].lstrip('/')
quota, period = (group / 'cpu.max').read_text().split()
if quota == 'max' or int(quota) / int(period) > .25 or not os.access('/dev/kvm', os.R_OK | os.W_OK):
    sys.exit('Requires KVM and a CPUQuota of 25% of one core or less')
run = args.output.resolve()
run.mkdir(exist_ok=False)
def cpu():
    return int(dict(s.split() for s in (group / 'cpu.stat').read_text().splitlines())['usage_usec'])
def sha(path):
    with path.open('rb') as src:
        return hashlib.file_digest(src, 'sha256').hexdigest()
started, cpu_start = time.monotonic(), cpu()
result = dict(kernel=sha(args.kernel), mkfs=sha(args.mkfs), guest=sha(args.guest),
              devices=args.devices, bytes_per_device=512*1024**2, quota=[quota, period],
              guest_vcpus=1, nice=os.getpriority(os.PRIO_PROCESS, 0), cases=[])
if args.seed_mirror:
    result['seed_mirror'] = True
def save():
    result.update(elapsed_seconds=round(time.monotonic()-started, 3),
                  cpu_seconds=round((cpu()-cpu_start)/1e6, 3))
    (run/'summary.json').write_text(json.dumps(result, indent=2) + '\n')
def case(name, mode, members, **kwargs):
    print('START', name, flush=True)
    entry = dict(name=name, status='running')
    result['cases'].append(entry)
    save()
    try:
        boot(args.kernel.resolve(), args.guest.resolve(), members, mode, run/(name+'.log'),
             count=args.devices, timeout=1500, vcpus=1, **kwargs)
        kernel_log = (run/(name+'.log')).read_text(errors='replace')
        if re.search(r'WARNING: CPU:|Oops:|Kernel panic|BTRFS (?:critical|error).*?(?:corrupt|csum failed|transaction abort)', kernel_log, re.I):
            raise RuntimeError('Unexpected kernel diagnostic in '+name)
        entry['status'] = 'pass'
        return (run/(name+'.guest')).read_text()
    except Exception as error:
        entry.update(status='fail', error=str(error))
        raise
    finally:
        save()
disks = []
for i in range(args.devices):
    path = run/f'disk-{i}'
    with path.open('xb') as file:
        file.truncate(result['bytes_per_device'])
    disks.append(path)
with (run/'mkfs.log').open('wb') as log:
    subprocess.run([args.mkfs.resolve(), '--experimental-raid6-whole-stripe', '-K',
                    '-d', 'raid6', '-m', 'raid1c3', *disks], stdout=log, stderr=subprocess.STDOUT, check=True)
suffix = '-seed' if args.seed_mirror else ''
load = case('fill', 'fill' + suffix, disks, cut='HEADROOM CUT')
first = int(re.search(r'^FIRST_ENOSPC (\d+)$', load, re.M)[1])
ack = int(re.search(r'^ACK_GENERATIONS ([0-3])$', load, re.M)[1])
result.update(acknowledged_bulk_files=first-1, acknowledged_vm_generations=ack,
              raw_used_at_bulk_enospc=int(re.search(r'^\s*Used:\s+(\d+)$', load, re.M)[1]))
save()
losses = [()]
if args.candidate:
    losses.extend(itertools.combinations(range(args.devices), 2))
for lost in losses:
    name = 'verify-' + (''.join(map(str, lost)) or 'all')
    verified = case(name, f'verify-{ack}-{first-1}{suffix}', [p for i,p in enumerate(disks) if i not in lost])
    if f'VERIFIED {first-1} 192 {ack}' not in verified:
        raise RuntimeError('Missing content verification in '+name)
    sizes = list(map(int,re.search(r'^BULK_BYTES (\d+) (\d+)$', verified, re.M).groups()))
    if sum(sizes) != (first-1)*12*1024**2 or result.setdefault('bulk_bytes_raid6_raid1c3', sizes) != sizes:
        raise RuntimeError('Wrong extent accounting in '+name)
if args.candidate:
    msg = case('fragment', 'fragment', disks)
    result['fragmented_refill_extents'] = int(re.search(r'^REFILL_EXTENTS (\d+)$', msg, re.M)[1])
result['complete'] = True
save()
print(json.dumps(result), flush=True)
