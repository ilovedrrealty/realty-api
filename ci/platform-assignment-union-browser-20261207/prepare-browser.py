"""Owned synthetic browser assets; same accepted pinned Playwright-core bytes."""
import base64
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import sys
import tarfile
import urllib.request

assert len(sys.argv) == 5
source, target = map(Path, sys.argv[1:3])
nonce, commit = sys.argv[3:]
assert target.is_dir() and not target.is_symlink() and len(nonce) == 32
for locale in ('en', 'es'):
    copy = {name: json.loads((source / f'apps/dashboard/src/locale/{locale}/{name}.json').read_bytes())
            for name in ('admin', 'communications', 'nav')}
    (target / f'{locale}.json').write_text(json.dumps(copy, ensure_ascii=False), encoding='utf-8')
facts = {'scope': 'owned-platform-assignment-union-frontend', 'nonce': nonce, 'frontend': commit}
(target / 'owned.json').write_text(json.dumps(facts), encoding='utf-8')
url = 'https://registry.npmjs.org/playwright-core/-/playwright-core-1.64.1.tgz'
with urllib.request.urlopen(url, timeout=30) as response:
    assert response.geturl() == url
    raw = response.read(20 * 1024 * 1024 + 1)
assert 0 < len(raw) <= 20 * 1024 * 1024
assert base64.b64encode(hashlib.sha512(raw).digest()).decode() == 'BC4s8y6SEVA6Q1rSxZTto8hI1KUI3xXlHGZgvGqP4IqPdI/a6FX9H29IDNz7vKo9l21b6LfYosScPL6M3xxyDQ=='
directory = target / 'node_modules/playwright-core'
directory.mkdir(parents=True)
with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as archive:
    members = archive.getmembers()
    assert len(members) <= 6000 and sum(member.size for member in members) <= 90 * 1024 * 1024
    for member in members:
        parts = PurePosixPath(member.name).parts
        assert parts and parts[0] == 'package' and '..' not in parts and (member.isdir() or member.isfile())
        path = directory.joinpath(*parts[1:])
        if member.isdir():
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as stream:
                stream.write(archive.extractfile(member).read())
assert json.loads((directory / 'package.json').read_bytes())['version'] == '1.64.1'
