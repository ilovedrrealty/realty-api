"""Source-only admission and exact copied-tree verification, no app imports."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import sys


def git(root,*args):
    return subprocess.check_output(['git','-C',str(root),*args],timeout=20)


def tree(root,ref):
    return {p.decode():m.decode() for row in git(root,'ls-tree','-rz',ref).split(b'\0') if row for m,p in [row.split(b'\t',1)]}


mode,ops,source,target=sys.argv[1:]
assert len(sys.argv)==5 and mode in ('frontend','copy')
ops,source=Path(ops),Path(source)
plan=json.loads((ops/'ci/social-professional-visuals-20261212/PLAN.json').read_bytes())
assert plan['ready_for_root_review'] is True and plan['frontend']['commit'] != 'WAIT_FINAL_FE_PIN'
manifest_raw=(ops/'ci/social-professional-visuals-20261212/source-manifest.json').read_bytes()
assert sha256(manifest_raw).hexdigest()==plan['source_manifest_sha256']
manifest=json.loads(manifest_raw);pin=plan['frontend']
assert git(source,'rev-parse','HEAD','HEAD^{tree}').decode().splitlines()==[pin['commit'],pin['tree']]
assert git(source,'show','-s','--format=%P','HEAD').decode().strip().split()==pin['parents']
assert tree(source,'HEAD')==manifest['paths'] and len(manifest['paths'])==pin['paths']
assert not git(source,'status','--porcelain=v1','--untracked-files=all').strip() and not (source/'.env').exists() and not (source/'.env').is_symlink()
if mode=='frontend':
    assert target=='host' and git(ops,'rev-parse','HEAD').decode().strip()==os.environ['GITHUB_SHA']
    assert not git(ops,'status','--porcelain=v1','--untracked-files=all').strip()
    assert git(ops,'show','-s','--format=%P','HEAD').decode().strip()==plan['parent']=='1767fc862ad013b677a4e6190e5f816d60cb44a7'
    assert git(ops,'rev-parse','HEAD^^{tree}').decode().strip()==plan['parent_tree']=='5883d9a532ca70b66ea236c9dbfc828c3ea6ba52'
    old,current=tree(ops,'HEAD^'),tree(ops,'HEAD')
    assert len(old)==515 and len(current)==515+len(plan['new_paths'])
    assert current.keys()-old.keys()==set(plan['new_paths']) and not old.keys()-current.keys() and all(current[p]==v for p,v in old.items())
    assert set(git(ops,'diff','--name-only','HEAD^','HEAD').decode().splitlines())==set(plan['new_paths'])
else:
    root=Path(target);assert root.is_absolute() and root.resolve(strict=True)==root and not root.is_symlink()
    for name,value in manifest['paths'].items():
        mode_,kind,oid=value.split();path=root/name;info=path.lstat();assert kind=='blob' and stat.S_ISREG(info.st_mode) and not path.is_symlink()
        raw=path.read_bytes();actual=__import__('hashlib').sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest();assert actual==oid
        assert bool(info.st_mode&0o111)==(mode_=='100755')
    assert not (root/'.env').exists() and not (root/'.env').is_symlink()
for spec in plan['affected_tests']:
    raw=(source/spec['path']).read_bytes();assert sha256(raw).hexdigest()==spec['sha256']
print('PROFILE_VISUAL_SOURCE exact=true mode='+mode+' paths='+str(pin['paths'])+' prior_suites_replayed=0 affected_existing_suites=2')
