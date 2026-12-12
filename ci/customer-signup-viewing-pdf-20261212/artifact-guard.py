"""Allow ONLY deterministic newly generated synthetic PDF/PNG review evidence."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

root = Path(sys.argv[1])
assert len(sys.argv) == 2 and root.is_absolute() and root.resolve(strict=True) == root and not root.is_symlink()
allowed = re.compile(r'^(en|es)-(listing|partial|complete)-(basic|detailed)(?:-page-(?:0[1-9]|[1-5][0-9]|60))?\.(pdf|png)$')
files = []
for path in root.iterdir():
    value = path.lstat()
    assert stat.S_ISREG(value.st_mode) and not path.is_symlink() and value.st_nlink == 1 and value.st_uid == os.getuid()
    match = allowed.fullmatch(path.name)
    assert match and (('-page-' in path.name) == path.name.endswith('.png')) and 0 < value.st_size <= 5 * 1024 * 1024
    raw = path.read_bytes()
    assert raw.startswith(b'%PDF-1.') if path.suffix == '.pdf' else raw.startswith(b'\x89PNG\r\n\x1a\n')
    files.append((path.name, len(raw), hashlib.sha256(raw).hexdigest()))
assert 24 <= len(files) <= 732 and sum(row[1] for row in files) <= 20 * 1024 * 1024
pdfs = [name for name, _, _ in files if name.endswith('.pdf')]
assert len(pdfs) == 12
for locale in ('en', 'es'):
    for scope in ('listing', 'partial', 'complete'):
        for kind in ('basic', 'detailed'):
            prefix = f'{locale}-{scope}-{kind}'
            assert prefix + '.pdf' in pdfs
            pages = sorted(int(name.rsplit('-page-', 1)[1][:-4]) for name, _, _ in files if name.startswith(prefix + '-page-'))
            assert pages and pages == list(range(1, len(pages) + 1)) and len(pages) <= 60
            if kind == 'detailed':
                assert len(pages) >= 2
print('CUSTOMER_SYNTHETIC_ARTIFACTS ' + json.dumps({'files': len(files), 'pdfs': len(pdfs),
    'pages': len(files) - len(pdfs), 'bytes': sum(row[1] for row in files),
    'manifest_sha256': hashlib.sha256(json.dumps(sorted(files), separators=(',', ':')).encode()).hexdigest(),
    'synthetic_fixture_only': True, 'retention_days': 1, 'visual_review_pending': True}, separators=(',', ':')))
