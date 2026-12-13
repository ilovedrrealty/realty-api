"""Only24 named newly generated synthetic PNG views, never logs or source."""
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import zlib

assert len(sys.argv) in (2,3)
failure=len(sys.argv)==3
assert not failure or sys.argv[2]=='failure'
root=Path(sys.argv[1]);assert root.is_absolute() and root.resolve(strict=True)==root and not root.is_symlink()
expected={f'{locale}-{width}-{state}.png' for locale in ('en','es') for width in (390,1280)
          for state in ('own-social','member-social','professional-directory','professional-complete','professional-sparse','professional-owner')}
actual={p.name for p in root.iterdir()}
if failure:assert 'failure-profile.png' in actual and actual<=expected|{'failure-profile.png'}
else:assert actual==expected
files=[]
for path in root.iterdir():
    info=path.lstat();assert stat.S_ISREG(info.st_mode) and not path.is_symlink() and info.st_nlink==1 and info.st_uid==os.getuid()
    assert 0<info.st_size<=5*1024*1024
    raw=path.read_bytes();assert raw[:8]==b'\x89PNG\r\n\x1a\n' and raw[12:16]==b'IHDR'
    width=int.from_bytes(raw[16:20],'big')
    assert width in (390,1280) if path.name=='failure-profile.png' else width==int(path.name.split('-')[1])
    height=int.from_bytes(raw[20:24],'big')
    assert 900<=height<=16000 if path.name.endswith(('-own-social.png','-member-social.png')) else height==900
    if path.name=='failure-profile.png':
        offset=8;ended=False
        while offset<len(raw):
            size=int.from_bytes(raw[offset:offset+4],'big');kind=raw[offset+4:offset+8];end=offset+12+size
            assert end<=len(raw) and size<=5*1024*1024 and zlib.crc32(raw[offset+4:offset+8+size])&0xffffffff==int.from_bytes(raw[offset+8+size:end],'big')
            offset=end
            if kind==b'IEND':assert size==0 and offset==len(raw);ended=True;break
        assert ended
    files.append((path.name,len(raw),hashlib.sha256(raw).hexdigest()))
assert (1<=len(files)<=25 if failure else len(files)==24) and sum(v[1] for v in files)<=20*1024*1024
print('PROFILE_VISUAL_ARTIFACTS '+json.dumps({'files':len(files),'failure_only':failure,'bytes':sum(v[1] for v in files),
    'manifest_sha256':hashlib.sha256(json.dumps(sorted(files),separators=(',',':')).encode()).hexdigest(),
    'synthetic_only':True,'retention_days':1,'visual_review_pending':True},separators=(',',':')))
