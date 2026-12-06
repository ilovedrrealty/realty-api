"""Read-only frozen Git/copy checks; no application imports or secret reads."""
from hashlib import sha1, sha256
import json
from pathlib import Path
import re
import subprocess
import sys

PARENT = "9eae444ae8f346251c859ba3d4a443f4fe4147ab"
NAMESPACE = "ci/directory-share-frontend-20261205"
WORKFLOW = ".github/workflows/directory-share-frontend-20261205.yml"
ADDED = {WORKFLOW, *(f"{NAMESPACE}/{name}" for name in ("PLAN.json", "verify-source.py", "check-result.py", "run-hosted.sh"))}


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], timeout=20)


def tree(root, ref):
    return {line.split(b"\t", 1)[1].decode(): line.split(b"\t", 1)[0].decode()
            for line in git(root, "ls-tree", "-rz", ref).split(b"\0") if line}


def require(condition):
    if not condition:
        raise ValueError("exact_frozen_source_required")


def plan(root):
    value = json.loads((root / NAMESPACE / "PLAN.json").read_bytes())
    require(value["status"] == "FROZEN_EXACT_SOURCE_UNRUN")
    front = value["frontend"]
    require(all(isinstance(front[key], str) and re.fullmatch(r"[0-9a-f]{40}", front[key]) for key in ("commit", "tree", "base")))
    require(front["base"] == "3b9434c008179a3f64893c4139c3d4a10bed6fc4")
    require(isinstance(front["parents"], list) and front["parents"] and all(re.fullmatch(r"[0-9a-f]{40}", item) for item in front["parents"]))
    require(front["base_paths"] == 592 and front["current_paths"] >= 599)
    suites = value["tests"]["files"]
    require(set(suites) == {"tests/contact-export.test.cjs", "tests/contact-sharing-roles.test.cjs", "tests/contact-share.test.cjs"})
    names = [name for item in suites.values() for name in item["cases"]]
    require(len(names) == len(set(names)) == value["tests"]["expected"] >= 24)
    return value


def operations(root, expected):
    value = plan(root)
    require(git(root, "rev-parse", "HEAD").decode().strip() == expected)
    require(git(root, "show", "-s", "--format=%P", "HEAD").decode().strip() == PARENT)
    old, now = tree(root, PARENT), tree(root, "HEAD")
    require(len(old) == 461 and len(now) == 466 and set(now) - set(old) == ADDED and not set(old) - set(now))
    require(all(now[name] == entry for name, entry in old.items()))
    require(set(value["operations"]["source_hashes_without_plan"]) == ADDED - {f"{NAMESPACE}/PLAN.json"})
    for name, digest in value["operations"]["source_hashes_without_plan"].items():
        source = root / name
        require(source.is_file() and not source.is_symlink() and sha256(source.read_bytes()).hexdigest() == digest)
    return {"status": "PASS", "old_paths": 461, "new_paths": 466, "old_tuples_exact": True}


def frontend(ops, repo, copy):
    value = plan(ops)
    front = value["frontend"]
    require(git(repo, "rev-parse", "HEAD").decode().strip() == front["commit"])
    require(git(repo, "rev-parse", "HEAD^{tree}").decode().strip() == front["tree"])
    require(git(repo, "show", "-s", "--format=%P", "HEAD").decode().strip().split() == front["parents"])
    old, now = tree(repo, front["base"]), tree(repo, "HEAD")
    changed = {name for name in old.keys() | now.keys() if old.get(name) != now.get(name)}
    require(len(old) == front["base_paths"] and len(now) == front["current_paths"] and not old.keys() - now.keys())
    require(changed == set(front["overlay"]))
    for folder in (copy, copy / "apps/dashboard", copy / "apps/landing"):
        require(folder.is_dir() and not folder.is_symlink())
        require(all(path.name == ".env.example" for path in folder.glob(".env*")))
    for name, pin in front["overlay"].items():
        require(now[name] == pin["tuple"])
        blob = git(repo, "show", front["commit"] + ":" + name)
        require(len(blob) == pin["bytes"] and sha256(blob).hexdigest() == pin["sha256"])
    for name, entry in now.items():
        mode, kind, oid = entry.split()
        require(mode in ("100644", "100755") and kind == "blob")
        parts = Path(name).parts
        require(not name.startswith("/") and ".." not in parts and not any(part == ".env" or part.startswith(".env.") and part != ".env.example" for part in parts))
        source = copy / name
        require(source.is_file() and not source.is_symlink())
        require(bool(source.stat().st_mode & 0o111) == (mode == "100755"))
        for ancestor in source.parents:
            require(not ancestor.is_symlink())
            if ancestor == copy:
                break
        data = source.read_bytes()
        require(sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest() == oid)
    for name, pin in value["package_pins"].items():
        require(sha256((copy / name).read_bytes()).hexdigest() == pin)
    for name, suite in value["tests"]["files"].items():
        data = (copy / name).read_bytes()
        require(sha256(data).hexdigest() == suite["sha256"])
        actual = re.findall(rb"(?m)^test\('([^'\r\n]+)'", data)
        require([item.decode() for item in actual] == suite["cases"])
    return {"status": "PASS", "paths": len(now), "changed_paths": len(changed), "outside_paths": len(set(old) - changed), "tests": value["tests"]["expected"], "tracked_source_exact": True}


def main():
    require(len(sys.argv) >= 4)
    mode, ops = sys.argv[1], Path(sys.argv[2]).resolve(strict=True)
    if mode == "operations":
        require(len(sys.argv) == 4)
        result = operations(ops, sys.argv[3])
    else:
        require(mode == "frontend" and len(sys.argv) == 5)
        result = frontend(ops, Path(sys.argv[3]).resolve(strict=True), Path(sys.argv[4]).resolve(strict=True))
    print("DIRECTORY_SHARE_FE_SOURCE " + json.dumps(result, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("DIRECTORY_SHARE_FE_SOURCE_REFUSED", file=sys.stderr)
        raise SystemExit(1)
