"""Only24 named newly generated synthetic PNG views, never logs or source."""
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

assert len(sys.argv)==2
root=Path(sys.argv[1]);assert root.is_absolute() and root.resolve(strict=True)==root and not root.is_symlink()
expected={f'{locale}-{width}-{state}.png' for locale in ('en','es') for width in (390,1280)
          for state in ('own-social','member-social','professional-directory','professional-complete','professional-sparse','professional-owner')}
assert {p.name for p in root.iterdir()}==expected
files=[]
for path in root.iterdir():
    info=path.lstat();assert stat.S_ISREG(info.st_mode) and not path.is_symlink() and info.st_nlink==1 and info.st_uid==os.getuid()
    assert 0<info.st_size<=5*1024*1024
    raw=path.read_bytes();assert raw[:8]==b'\x89PNG\r\n\x1a\n' and raw[12:16]==b'IHDR'
    assert int.from_bytes(raw[16:20],'big')==int(path.name.split('-')[1])
    height=int.from_bytes(raw[20:24],'big')
    assert 900<=height<=16000 if path.name.endswith(('-own-social.png','-member-social.png')) else height==900
    files.append((path.name,len(raw),hashlib.sha256(raw).hexdigest()))
assert len(files)==24 and sum(v[1] for v in files)<=20*1024*1024
print('PROFILE_VISUAL_ARTIFACTS '+json.dumps({'files':24,'bytes':sum(v[1] for v in files),
    'manifest_sha256':hashlib.sha256(json.dumps(sorted(files),separators=(',',':')).encode()).hexdigest(),
    'synthetic_only':True,'retention_days':1,'visual_review_pending':True},separators=(',',':')))
