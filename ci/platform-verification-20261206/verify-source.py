"""Read-only exact-source guards. Never imports an application or executes tests."""
import ast
from hashlib import sha1, sha256
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PLAN = json.loads((HERE / "PLAN.json").read_bytes())


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def tree(root, ref):
    return {name.decode(): value.decode() for entry in git(root, "ls-tree", "-rz", ref).split(b"\0")
            if entry for value, name in [entry.split(b"\t", 1)]}


def clean(root):
    assert root.is_absolute() and root.resolve(strict=True) == root and root.is_dir() and not root.is_symlink()
    assert not git(root, "status", "--porcelain=v1", "--untracked-files=all").strip()
    assert not (root / ".env").exists() and not (root / ".env").is_symlink()


def bytes_match(root, entries):
    for name, metadata in entries.items():
        mode, kind, object_id = metadata.split()
        assert mode in ("100644", "100755") and kind == "blob"
        path = root / name
        assert path.is_file() and not path.is_symlink()
        body = path.read_bytes()
        assert sha1(b"blob " + str(len(body)).encode() + b"\0" + body).hexdigest() == object_id


def operations(root):
    clean(root)
    assert git(root, "show", "-s", "--format=%P", "HEAD").decode().strip() == PLAN["parent"]
    assert git(root, "rev-parse", PLAN["parent"] + "^{tree}").decode().strip() == PLAN["parent_tree"]
    old, new = tree(root, PLAN["parent"]), tree(root, "HEAD")
    assert len(old) == PLAN["inherited_paths"] == 476
    assert new.keys() - old.keys() == set(PLAN["new_paths"]) and not old.keys() - new.keys()
    assert all(new[name] == value for name, value in old.items())
    assert len(new) == 487 and len(PLAN["new_paths"]) == 11
    bytes_match(root, new)


def manifest():
    body = (HERE / "source-manifest.json").read_bytes()
    assert sha256(body).hexdigest() == PLAN["source_manifest_sha256"]
    return json.loads(body)


def checkout(name, root, entries=None):
    clean(root)
    spec = PLAN["sources"][name]
    assert git(root, "rev-parse", "HEAD").decode().strip() == spec["commit"]
    assert git(root, "rev-parse", "HEAD^{tree}").decode().strip() == spec["tree"]
    actual = tree(root, "HEAD")
    assert len(actual) == spec["paths"]
    if entries is not None:
        assert actual == entries
    bytes_match(root, actual)


def host(arguments):
    assert len(arguments) == 9
    ops, frontend, baseline, backend, migration, relay, previous, reference, helpers = map(Path, arguments)
    operations(ops)
    maps = manifest()
    for name, path in (("frontend", frontend), ("backend", backend), ("baseline", baseline),
                       ("migration", migration), ("relay", relay), ("previous", previous),
                       ("reference", reference), ("contact_helpers", helpers)):
        checkout(name, path, maps.get(name))
    assert len(maps["frontend"]) == 649 and len(maps["backend"]) == 398
    assert len(list((frontend / "tests").glob("*.test.cjs"))) == PLAN["current_frontend_test_files"] == 72
    current = ast.parse((backend / "tests/test_contact_sharing.py").read_bytes())
    suite = next(node for node in current.body if isinstance(node, ast.ClassDef) and node.name == "ContactSharingTests")
    assert [node.name for node in suite.body if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")] == PLAN["contact_suite"]["suites"]["contacts"]["methods"]
    assert len(PLAN["contact_suite"]["suites"]["contacts"]["methods"]) == 12
    for name, digest in PLAN["contact_suite"]["helper_pins"].items():
        assert sha256((helpers / name).read_bytes()).hexdigest() == digest
    print("PLATFORM_VERIFY_SOURCE operations=487 preserved=476 frontend=649 backend=398 test_files=72 expected_tests=633", flush=True)


def copied(arguments):
    assert len(arguments) == 3
    ops, original, target = map(Path, arguments)
    operations(ops)
    maps = manifest()
    checkout("frontend", original, maps["frontend"])
    assert target.is_absolute() and target.resolve(strict=True) == target and not target.is_symlink()
    bytes_match(target, maps["frontend"])
    print("PLATFORM_VERIFY_COPY frontend=649 exact=true", flush=True)


if __name__ == "__main__":
    assert len(sys.argv) >= 2
    if sys.argv[1] == "host":
        host(sys.argv[2:])
    elif sys.argv[1] == "copy":
        copied(sys.argv[2:])
    else:
        raise SystemExit(1)
