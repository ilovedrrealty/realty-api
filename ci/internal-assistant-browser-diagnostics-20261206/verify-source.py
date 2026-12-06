"""Source identity only. Never imports an application or executes a test."""
from hashlib import sha1, sha256
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PLAN = json.loads((HERE / 'PLAN.json').read_bytes())

def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args])

def tree(root, ref):
    return {name.decode(): meta.decode() for item in git(root, 'ls-tree', '-rz', ref).split(b'\0')
            if item for meta, name in [item.split(b'\t', 1)]}

def clean(root):
    assert root.is_absolute() and root.resolve(strict=True) == root and root.is_dir() and not root.is_symlink()
    assert git(root, 'status', '--porcelain=v1', '--untracked-files=all') == b''
    for path in (root / '.env', root / 'apps/dashboard/.env', root / 'apps/dashboard/.env.local'):
        assert not path.exists() and not path.is_symlink()

def bytes_match(root, entries):
    for name, metadata in entries.items():
        mode, kind, oid = metadata.split()
        assert mode in ('100644', '100755') and kind == 'blob'
        path = root / name
        assert path.is_file() and not path.is_symlink()
        raw = path.read_bytes()
        assert sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest() == oid

def operations(root):
    clean(root)
    assert git(root, 'show', '-s', '--format=%P', 'HEAD').decode().strip() == PLAN['parent']
    assert git(root, 'rev-parse', PLAN['parent'] + '^{tree}').decode().strip() == PLAN['parent_tree']
    old, new = tree(root, PLAN['parent']), tree(root, 'HEAD')
    assert len(old) == 505 and new.keys() - old.keys() == set(PLAN['new_paths'])
    assert not old.keys() - new.keys() and all(new[name] == value for name, value in old.items())
    assert len(new) == 505 + len(PLAN['new_paths'])
    bytes_match(root, new)

def frontend(root):
    clean(root)
    spec = PLAN['frontend']
    assert git(root, 'rev-parse', 'HEAD').decode().strip() == spec['commit']
    assert git(root, 'rev-parse', 'HEAD^{tree}').decode().strip() == spec['tree']
    assert git(root, 'show', '-s', '--format=%P', 'HEAD').decode().strip() == spec['parent']
    raw = (HERE / 'source-manifest.json').read_bytes()
    assert sha256(raw).hexdigest() == PLAN['source_manifest_sha256']
    entries = json.loads(raw)
    assert tree(root, 'HEAD') == entries and len(entries) == spec['paths']
    bytes_match(root, entries)
    test = (root / 'tests/internal-assistant.test.cjs').read_text()
    assert len(re.findall(r'^test\(', test, re.M)) == 16
    assert "VITE_INTERNAL_ASSISTANT_ENABLED === 'true'" in (root / 'apps/dashboard/src/layouts/DashLayout.tsx').read_text()
    index = (root / 'apps/dashboard/index.html').read_text()
    assert PLAN['external_get_classes'][1]['url'] in index
    return entries

if __name__ == '__main__':
    assert len(sys.argv) in (4, 5) and sys.argv[1] in ('host', 'copy')
    ops, source = map(Path, sys.argv[2:4])
    operations(ops)
    entries = frontend(source)
    if sys.argv[1] == 'copy':
        assert len(sys.argv) == 5
        target = Path(sys.argv[4])
        assert target.is_absolute() and target.resolve(strict=True) == target and not target.is_symlink()
        bytes_match(target, entries)
    else:
        assert len(sys.argv) == 4
    print('INTERNAL_ASSISTANT_SOURCE ' + json.dumps({'preserved': 505, 'frontend': len(entries), 'executed_tests': 0, 'credited_tests': 16, 'exact': True}, separators=(',', ':')), flush=True)
