"""Boot a disposable VM and require an explicit successful guest assertion marker."""
import argparse
import json
import os
from pathlib import Path
import selectors
import subprocess
import time

def boot(kernel, initrd, disks, mode, log, *, count=None, timeout=150, cut=None, delay=0,
         records=None, primary_error=False, vcpus=2):
    events = log.with_suffix('.guest')
    events.touch(exist_ok=False)
    args = ['qemu-system-x86_64', '-nodefaults', '-no-reboot', '-display', 'none',
            '-machine', 'pc,accel=kvm' if os.access('/dev/kvm',os.R_OK|os.W_OK) else 'pc,accel=tcg',
            '-cpu', 'host' if os.access('/dev/kvm',os.R_OK|os.W_OK) else 'max',
            '-m', '900M', '-smp', str(vcpus), '-net', 'none', '-serial', 'stdio', '-serial', f'file:{events}',
            '-kernel', str(kernel), '-initrd', str(initrd),
            '-append', f'console=ttyS0 rdinit=/init panic=-1 oops=panic lab_events=1 mode={mode} count={count or len(disks)}']
    for i, disk in enumerate(disks):
        if not disk.is_file():
            raise ValueError(f'expected regular test image {disk}')
        file = dict(driver='file', filename=str(disk.resolve()), **{'node-name':f'f{i}'})
        raw = dict(driver='raw',file=f'f{i}',**{'node-name':f'd{i}'})
        args += ['-blockdev',json.dumps(file)]
        if primary_error and i==0:
            debug={'driver':'blkdebug','node-name':'sb-fault','image':f'f{i}',
                   'inject-error':[{'event':'pwritev','sector':128,'errno':5}]}
            args += ['-blockdev',json.dumps(debug)]
            raw['file']='sb-fault'
        args += ['-blockdev',json.dumps(raw)]
        node=f'd{i}'
        if records:
            record = records / f'log{i}'
            record.touch(exist_ok=False)
            args += ['-blockdev',json.dumps(dict(driver='file',filename=str(record.resolve()),**{'node-name':f'l{i}'})),
                     '-blockdev',json.dumps(dict(driver='blklogwrites',file=f'd{i}',log=f'l{i}',**{'node-name':f't{i}','log-sector-size':512,'log-super-update-interval':1}))]
            node=f't{i}'
        args += ['-device',f'virtio-blk-pci,drive={node},serial=lab{i},addr={5+i:x}']
    started = time.monotonic()
    with log.open('wb') as out, subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                  stderr=subprocess.STDOUT) as proc:
        sel = selectors.DefaultSelector()
        sel.register(proc.stdout, selectors.EVENT_READ)
        collected = b''
        cutoff = None
        try:
            while time.monotonic() < started + timeout:
                messages = events.read_bytes()
                if b'LAB FAIL ' in messages:
                    break
                if cut and cutoff is None and cut.encode() in messages:
                    cutoff=time.monotonic()+delay
                if cutoff is not None and time.monotonic() >= cutoff:
                    proc.kill()
                    proc.wait()
                    return
                if not sel.select(.01 if cut else .1):
                    continue
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                out.write(chunk)
                out.flush()
                collected += chunk
                if any(msg in collected for msg in (b'Kernel panic', b'WARNING: CPU:', b'Oops:', b'LAB FAIL ')):
                    break
            if b'Kernel panic' in collected or b'WARNING: CPU:' in collected or b'Oops:' in collected:
                raise RuntimeError(f'guest kernel diagnostic in {log}')
            if f'LAB PASS {mode}'.encode() not in events.read_bytes().splitlines() or cut:
                raise RuntimeError(f'guest failed or timed out: {log}: {events.read_bytes()[-600:]!r}')
        finally:
            sel.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait()
if __name__ == '__main__':
    p=argparse.ArgumentParser()
    for name in ['kernel','initrd','mode','log']:
        p.add_argument(name)
    p.add_argument('disks',nargs='+',type=Path)
    a=p.parse_args()
    boot(Path(a.kernel),Path(a.initrd),a.disks,a.mode,Path(a.log))
