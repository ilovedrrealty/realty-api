"""Source-only admission; no application imports or database access."""
import ast
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys


def git(root,*args):
    return subprocess.check_output(["git","-C",str(root),*args],timeout=20)


def tree(root,ref):
    return {p.decode():m.decode() for item in git(root,"ls-tree","-rz",ref).split(b"\0") if item for m,p in [item.split(b"\t",1)]}


def main():
    assert len(sys.argv)==6
    ops,application,fallback,dependencies,recipe=map(Path,sys.argv[1:])
    plan=json.loads((ops/"ci/retained-schema-rollback-native-20261212/PLAN.json").read_bytes())
    for root in (ops,application,fallback,dependencies,recipe):
        assert root.is_absolute() and root.resolve(strict=True)==root and not (root/".env").exists() and not (root/".env").is_symlink()
        assert not git(root,"status","--porcelain=v1","--untracked-files=all").strip()
    assert git(ops,"rev-parse","HEAD").decode().strip()==os.environ["GITHUB_SHA"]
    assert git(ops,"show","-s","--format=%P","HEAD").decode().strip()==plan["operations_parent"]=="1767fc862ad013b677a4e6190e5f816d60cb44a7"
    assert git(ops,"rev-parse","HEAD^^{tree}").decode().strip()==plan["operations_parent_tree"]=="5883d9a532ca70b66ea236c9dbfc828c3ea6ba52"
    old,current=tree(ops,"HEAD^"),tree(ops,"HEAD")
    assert len(old)==plan["inherited_paths"]==515 and len(current)==plan["total_paths"]==522
    assert current.keys()-old.keys()==set(plan["new_paths"]) and not old.keys()-current.keys() and all(current[p]==v for p,v in old.items())
    assert set(git(ops,"diff","--diff-filter=A","--name-only","HEAD^","HEAD").decode().splitlines())==set(plan["new_paths"])
    assert set(git(ops,"diff","--name-only","HEAD^","HEAD").decode().splitlines())==set(plan["new_paths"])
    raw=(ops/"ci/retained-schema-rollback-native-20261212/source-manifest.json").read_bytes();assert sha256(raw).hexdigest()==plan["manifest_sha256"];manifest=json.loads(raw)
    for label,root in (("application",application),("fallback",fallback)):
        pin=plan["sources"][label]
        assert git(root,"rev-parse","HEAD","HEAD^{tree}").decode().splitlines()==[pin["commit"],pin["tree"]]
        assert git(root,"show","-s","--format=%P","HEAD").decode().strip().split()==pin["parents"]
        assert tree(root,"HEAD")==manifest[label]["paths"] and len(manifest[label]["paths"])==pin["path_count"]
    production=plan["sources"]["production"]
    assert git(fallback,"rev-parse","HEAD^","HEAD^^{tree}").decode().splitlines()==[production["commit"],production["tree"]]
    assert tree(fallback,"HEAD^")==manifest["production"]["paths"] and len(manifest["production"]["paths"])==360
    a,b=manifest["production"]["paths"],manifest["fallback"]["paths"]
    added={v["file"] for v in plan["migrations"]}
    assert len(b)==365 and b.keys()-a.keys()==added and not a.keys()-b.keys() and all(b[p]==v for p,v in a.items())
    schema=manifest["production_schema_inputs_unchanged_from_accepted8957"]
    assert len(schema)==plan["production_schema_input_count"]==131
    assert schema=={p:t for p,t in a.items() if p.startswith(("models/","alembic/")) or p in {"bootstrap_db.py","database.py","config.py"}}
    prior="c4e2a7319b60"
    for spec in plan["migrations"]:
        raw=(application/spec["file"]).read_bytes();assert (fallback/spec["file"]).read_bytes()==raw
        assert len(raw)==spec["bytes"] and sha256(raw).hexdigest()==spec["sha256"] and b[spec["file"]]==manifest["application"]["paths"][spec["file"]]
        values={target.id:node.value.value for node in ast.parse(raw).body if isinstance(node,ast.Assign) and isinstance(node.value,ast.Constant) for target in node.targets if isinstance(target,ast.Name)}
        assert values["revision"]==spec["revision"] and values["down_revision"]==spec["down_revision"]==prior;prior=values["revision"]
    assert prior=="fb12c7d8e111" and len(plan["migrations"])==5 and plan["total_cases"]==1
    for relative,digest in plan["helper_pins"].items():assert sha256((ops/relative).read_bytes()).hexdigest()==digest
    runtime=plan["runtime"]
    for root,label in ((dependencies,"dependency"),(recipe,"recipe")):
        assert git(root,"rev-parse","HEAD","HEAD^{tree}").decode().splitlines()==[runtime[label+"_commit"],runtime[label+"_tree"]]
    assert (application/"requirements.txt").read_bytes()==(fallback/"requirements.txt").read_bytes()==(dependencies/"requirements.txt").read_bytes()+b"openpyxl==3.1.5\ndefusedxml==0.7.1\net-xmlfile==2.0.0\n"
    assert sha256((recipe/"ci/migration/services163.Dockerfile").read_bytes()).hexdigest()==runtime["dockerfile_sha256"]
    assert runtime["phase_seconds"]==900 and runtime["client_memory_MiB"]==1536 and runtime["postgres_memory_MiB"]==768
    print("RETAINED_SCHEMA_ROLLBACK_SOURCE exact=true inherited=515 new=7 fallback_original=360 retained_revisions=5 cases=1 old_suites=0")


if __name__=="__main__":
    main()
