"""Source identity/definition inventory only; never import the app or run tests."""
import ast
from hashlib import sha1, sha256
import json
from pathlib import Path
import re
import subprocess
import sys
HERE = Path(__file__).resolve().parent
PLAN = json.loads((HERE / 'PLAN.json').read_bytes())
assert PLAN['ready_for_root_review'] is True, 'Final reviewed source pins must be frozen before execution'


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], timeout=25)


def tree(root, ref):
    return {path.decode(): value.decode() for row in git(root, 'ls-tree', '-rz', ref).split(b'\0')
        if row for value, path in [row.split(b'\t', 1)]}


def bytes_match(root, entries):
    assert root.is_absolute() and root.resolve(strict=True) == root and not root.is_symlink()
    for name, entry in entries.items():
        mode, kind, oid = entry.split()
        assert mode in ('100644', '100755') and kind == 'blob'
        path = root / name
        assert path.is_file() and not path.is_symlink()
        raw = path.read_bytes()
        assert sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest() == oid
    for pattern in ('.env', '.env.local', 'apps/landing/.env', 'apps/landing/.env.local', 'apps/dashboard/.env', 'apps/dashboard/.env.local'):
        assert not (root / pattern).exists()


def verify_ops(root):
    assert not git(root, 'status', '--porcelain=v1', '--untracked-files=all').strip()
    assert git(root, 'show', '-s', '--format=%P', 'HEAD').decode().strip() == PLAN['parent']
    assert git(root, 'rev-parse', PLAN['parent'] + '^{tree}').decode().strip() == PLAN['parent_tree']
    old, current = tree(root, PLAN['parent']), tree(root, 'HEAD')
    assert len(old) == 515 and not old.keys() - current.keys() and all(current[name] == value for name, value in old.items())
    assert current.keys() - old.keys() == set(PLAN['new_paths']) and len(current) == 515 + len(PLAN['new_paths'])
    bytes_match(root, current)


def verify_app(root, kind):
    expected = PLAN[kind]
    assert not git(root, 'status', '--porcelain=v1', '--untracked-files=all').strip()
    assert git(root, 'rev-parse', 'HEAD').decode().strip() == expected['commit']
    assert git(root, 'rev-parse', 'HEAD^{tree}').decode().strip() == expected['tree']
    assert git(root, 'show', '-s', '--format=%P', 'HEAD').decode().strip().split() == expected['parents']
    raw = (HERE / 'source-manifest.json').read_bytes()
    assert sha256(raw).hexdigest() == PLAN['source_manifest_sha256']
    entries = json.loads(raw)[kind]
    assert tree(root, 'HEAD') == entries and len(entries) == expected['paths']
    bytes_match(root, entries)
    if kind == 'backend':
        definitions = [node.name + '.' + member.name for node in ast.parse((root / 'tests/test_signup_interests_viewing_requests.py').read_bytes()).body
            if isinstance(node, ast.ClassDef) for member in node.body if isinstance(member, ast.FunctionDef) and member.name.startswith('test_')]
        assert definitions == PLAN['backend_tests'] and len(definitions) == 14
    if kind == 'frontend':
        for path, names in PLAN['frontend_tests'].items():
            assert re.findall(r"^test\('([^']+)'", (root / path).read_text(encoding='utf-8'), re.M) == names and len(names) == 10
    return entries


if __name__ == '__main__':
    assert len(sys.argv) in (5, 6) and sys.argv[1] in ('native', 'frontend', 'copy')
    mode, ops, app = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    verify_ops(ops)
    kind = 'backend' if mode == 'native' else 'frontend'
    entries = verify_app(app, kind)
    if mode == 'native':
        assert len(sys.argv) == 5
        verify_app(Path(sys.argv[4]), 'prior_backend')
    elif mode == 'copy':
        assert len(sys.argv) == 5
        bytes_match(Path(sys.argv[4]), entries)
    else:
        assert len(sys.argv) == 5 and sys.argv[4] == 'host'
    print('CUSTOMER_SOURCE ' + json.dumps({'mode': mode, 'source': PLAN[kind]['commit'], 'paths': len(entries),
        'preserved_ops': 515, 'exact': True, 'runtime_performed': False}, separators=(',', ':')))
