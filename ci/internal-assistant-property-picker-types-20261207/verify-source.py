"""Canonical source identity only; no application or test import."""
from hashlib import sha1, sha256
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PLAN = json.loads((HERE / 'PLAN.json').read_bytes())


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], timeout=25)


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
    assert len(old) == 506 and set(new) - set(old) == set(PLAN['new_paths'])
    assert not set(old) - set(new) and all(new[p] == v for p, v in old.items()) and len(new) == 515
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
    assert tree(root, 'HEAD') == entries and len(entries) == spec['paths'] == 670
    prior = tree(root, spec['parent'])
    changed = 'apps/dashboard/src/components/internal/InternalActionPropertyPicker.tsx'
    assert len(prior) == 670 and set(prior) == set(entries) and [p for p in prior if prior[p] != entries[p]] == [changed]
    old_component = git(root, 'show', spec['parent'] + ':' + changed).decode()
    current_component = git(root, 'show', 'HEAD:' + changed).decode()
    assert old_component.replace('import { bindPropertyPickerLifecycle, InternalActionPropertyPicker }',
        'import { bindPropertyPickerLifecycle, InternalActionPropertyPicker as PropertyPickerController }').replace(
        'new InternalActionPropertyPicker(internalActionListingsAPI', 'new PropertyPickerController(internalActionListingsAPI') == current_component
    credit = PLAN['prior17_credit']
    assert credit['run'] == 47737702000 and credit['job'] == 146361515615 and credit['frontend'] == spec['parent']
    for p, value in credit['source_tuples'].items():
        assert prior[p] == entries[p] == value
    bytes_match(root, entries)
    test = (root / 'tests/internal-action-property-picker.test.cjs').read_text()
    assert re.findall(r"^test\('([^']+)'", test, re.M) == PLAN['test_definitions'] and len(PLAN['test_definitions']) == 17
    assert "VITE_INTERNAL_ASSISTANT_ENABLED === 'true'" in (root / 'apps/dashboard/src/layouts/DashLayout.tsx').read_text()
    assert "VITE_INTERNAL_ASSISTANT_ACTIONS_ENABLED === 'true'" in (root / 'apps/dashboard/src/components/internal/InternalAssistantPanel.tsx').read_text()
    return entries


if __name__ == '__main__':
    assert len(sys.argv) in (4, 5) and sys.argv[1] in ('host', 'copy')
    ops, source = map(Path, sys.argv[2:4])
    operations(ops); entries = frontend(source)
    if sys.argv[1] == 'copy':
        assert len(sys.argv) == 5
        target = Path(sys.argv[4])
        assert target.is_absolute() and target.resolve(strict=True) == target and not target.is_symlink()
        bytes_match(target, entries)
    else:
        assert len(sys.argv) == 4
    print('PROPERTY_PICKER_UI_SOURCE ' + json.dumps({'preserved': 506, 'frontend': len(entries), 'cases': 0, 'credited17': 47737702000, 'exact': True}, separators=(',', ':')), flush=True)
