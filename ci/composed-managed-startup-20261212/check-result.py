"""Finite public proof; never export captured fixture rows or exception text."""
import ast
import json
from pathlib import Path
import re
import sys

TOOLS = Path(__file__).resolve().parent
PLAN = json.loads((TOOLS / "PLAN.json").read_bytes())
REASONS = {node.value for path in [TOOLS / "worker.py", *(TOOLS.parent / p.removeprefix("ci/") for p in PLAN["helper_pins"] if p.endswith(".py"))]
           for node in ast.walk(ast.parse(path.read_bytes())) if isinstance(node, ast.Constant)
           and isinstance(node.value, str) and re.fullmatch("[a-z0-9_]{1,120}_required", node.value)} | {"unexpected_exception"}
PHASES = {"source", "claim", "construct", "managed_bootstrap", "upgrade", "preservation", "privacy", "repeat_startup"}
ERRORS = {"Failure", "AssertionError", "RuntimeError", "ValueError", "TypeError", "KeyError", "TimeoutExpired", "OperationalError", "ProgrammingError", "IntegrityError", "other"}


def require(value):
    if not value:
        raise ValueError("invalid_or_failed_composed_native_proof")


def pairs(values):
    result = {}
    for key, value in values:
        require(key not in result)
        result[key] = value
    return result


def exact(value, expected):
    require(type(value) is type(expected))
    if type(value) is dict:
        require(set(value) == set(expected))
        for key in expected:
            exact(value[key], expected[key])
    else:
        require(value == expected)


def main():
    require(len(sys.argv) == 6)
    filename, client, native, running, oom = sys.argv[1:]
    require(all(re.fullmatch("(?:0|[1-9][0-9]{0,2})", v) and int(v) <= 255 for v in (client, native)))
    require(running in {"true", "false"} and oom in {"true", "false"})
    path = Path(filename)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 2 * 1024 * 1024)
    raw = path.read_bytes()
    require(b"\x00" not in raw)
    records = []
    for line in raw.decode("utf-8", errors="strict").splitlines():
        require(len(line.encode()) <= 8192)
        match = re.fullmatch("COMPOSED_MANAGED_STARTUP_(CHILD|FAILURE|RESULT) (.+)", line)
        require(match is not None)
        kind, value = match[1], json.loads(match[2], object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        require(type(value) is dict)
        if kind == "FAILURE":
            require(set(value) == {"stage", "reason", "error_type"} and value["stage"] in PHASES and value["reason"] in REASONS and value["error_type"] in ERRORS)
        else:
            for key in ("owned_pg_connections", "loopback_socket_calls"):
                require(type(value.get(key)) is int and 0 <= value[key] <= 4096)
            expected = {"external_provider_attempts": 0, "mock_provider_calls": 0, "external_socket_attempts": 0, "main_imported": False}
            require(all(type(value.get(k)) is type(v) and value[k] == v for k, v in expected.items()))
            if kind == "CHILD":
                mode = value.get("mode")
                require(mode in {"construct", "bootstrap", "upgrade", "bootstrap_upgrade"})
                exact({k: v for k, v in value.items() if k not in expected and k not in {"owned_pg_connections", "loopback_socket_calls"}},
                    {"status": "PASS", "mode": mode, "source": PLAN["sources"]["production" if mode == "construct" else "application"]["commit"],
                     "registered_models": 98 if mode == "construct" else 106, "seed": PLAN["expected_seed"] if mode == "construct" else None})
            else:
                exact({k: v for k, v in value.items() if k not in expected and k not in {"owned_pg_connections", "loopback_socket_calls"}},
                    {"status": "PASS", "case": PLAN["case"], "tests": 1, "old_tables": 99, "current_tables": 109,
                     "old_head": "c4e2a7319b60", "current_head": "fb12c7d8e111", "actual_pending_revisions": 5, "new_private_tables": 10,
                     "new_old_columns": 7, "new_old_constraints": 8, "new_functions": 5, "cold_processes": 4,
                     "genuine_production_constructor": True, "managed_c4_bootstrap_full_noop": True,
                     "original99_rows_sequences_catalog_security_preserved": True, "explicit_additive_object_inventory": True,
                     "no_backfill_new_jobs_or_history": True, "all_private_rls_no_client_grants": True,
                     "managed_head_startup_full_noop": True, "database_left_for_marker_guarded_host_removal": True,
                     "old_suites_replayed": 0, "production_mutation_claim": False, "restore_claim": False})
        records.append((kind, value))
        require(len(records) <= 6)
    good = client == native == "0" and running == oom == "false" and [k for k, _ in records] == ["CHILD"] * 4 + ["RESULT"]
    if good:
        good = [v["mode"] for k, v in records if k == "CHILD"] == ["construct", "bootstrap", "upgrade", "bootstrap_upgrade"]
    for kind, value in records:
        if kind != "RESULT" or good:
            print("COMPOSED_MANAGED_STARTUP_VALIDATED_" + kind + " " + json.dumps(value, sort_keys=True, separators=(",", ":")))
    require(good)
    print("COMPOSED_MANAGED_STARTUP_CHECK accepted=true cases=1 old_suites=0")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("COMPOSED_MANAGED_STARTUP_CHECK_FAILED reason=INVALID_OR_FAILED_NATIVE")
        raise SystemExit(1) from None
