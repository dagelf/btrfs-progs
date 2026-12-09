"""Build sector-level crash images from writes observed at the QEMU block devices.

Column subsets keep only recorded data/P/Q writes in the first new row. Superblock
subsets keep the complete recorded prefix per disk through/before publication.
These synthetic cuts complement live hard power-offs. They model reordered
persistence and do not claim a global scheduling order across independent disks.
"""
import itertools
import json
from pathlib import Path
import re
import struct

def trace(path):
    with path.open('rb') as f:
        magic,version,count,unit=struct.unpack('<QQQI',f.read(28))
        assert (magic,version,unit)==(0x6a736677736872,1,512),(magic,version,unit)
        f.seek(unit)
        rows=[]
        for _ in range(count):
            head=f.read(unit)
            sector,n,flags,private=struct.unpack_from('<QQQQ',head)
            assert not private and flags in (0,1,2,3,4),(sector,n,flags,private)
            data=b'' if flags & 4 else f.read(n*unit)
            assert len(data)==(0 if flags & 4 else n*unit)
            rows.append((sector*unit,n*unit,flags,data))
        return rows

def check_cuts(run,base,logs,copyset,vm):
    rows=[trace(logs/f'log{i}') for i in range(4)]
    guest=run/'power-cut-after-fsync.guest'
    columns=re.findall(r'^COLUMN (\d+) (\d+) (\d+) (\d+)',
                       (guest if guest.exists() else run/'power-cut-after-fsync.log').read_text(),re.M)
    assert len(columns)==4,columns
    effects=[]
    publish=[]
    for col,devid,start,size in map(lambda row: map(int,row),columns):
        idx=devid-1
        written=[]
        coverage=bytearray(size)
        last=-1
        for j,(addr,n,flags,data) in enumerate(rows[idx]):
            a,b=max(addr,start),min(addr+n,start+size)
            if a<b and data:
                written.append((a,data[a-addr:b-addr]))
                coverage[a-start:b-start]=bytes([1])*(b-a)
                last=j
        assert all(coverage) and last>=0,(col,coverage.count(1))
        effects.append((col,idx,written))
        sb=next(j for j in range(last+1,len(rows[idx])) if
                rows[idx][j][0]==65536 and rows[idx][j][1]>=4096)
        publish.append((idx,sb))
    record={'entries_per_disk':[len(r) for r in rows],'column_geometry':columns,
            'first_primary_super_after_row':dict(publish),'column_masks':[],'super_masks':[]}
    # All 16 column subsets. Withhold all newly published roots in these images.
    # Reuse one private copy and restore exactly the affected bytes between masks.
    frozen=copyset(base,run/'columns')
    def put(p,offset,data):
        with p.open('r+b') as f:
            f.seek(offset)
            f.write(data)
    for mask in range(16):
        for col,idx,writes in effects:
            with base[idx].open('rb') as orig:
                for off,data in writes:
                    orig.seek(off)
                    put(frozen[idx],off,data if mask & (1<<col) else orig.read(len(data)))
        for missing in itertools.combinations(range(4),2):
            vm(f'rowcut-{mask:02x}-loss-{missing[0]}{missing[1]}',
               [p for i,p in enumerate(frozen) if i not in missing],'recover')
        record['column_masks'].append(mask)
    # Every disk has the new data and metadata. Vary whether its primary
    # superblock persisted. A readable selected root must reference valid data.
    selected=copyset(base,run/'supers')
    for idx,sb in publish:
        for off,n,flags,data in rows[idx][:sb]:
            if flags & 4:
                raise ValueError('unexpected discard before publication')
            if data:
                put(selected[idx],off,data)
    for mask in range(16):
        for idx,sb in publish:
            off,n,flags,data=rows[idx][sb]
            # Read the pre-publication super from the last logged write to it,
            # or from the known clean baseline if this was its first write.
            prior=[d for a,_,_,d in rows[idx][:sb] if a==off and len(d)==n]
            with base[idx].open('rb') as orig:
                orig.seek(off)
                old=prior[-1] if prior else orig.read(n)
            put(selected[idx],off,data if mask & (1<<idx) else old)
        vm(f'supercut-{mask:02x}',selected,'ackrecover' if mask==15 else 'recover')
        record['super_masks'].append(mask)
    (run/'trace-coverage.json').write_text(json.dumps(record,indent=2)+'\n')
