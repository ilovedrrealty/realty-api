"""Strict finite projection only; no private captured test trace is exported."""
import ast
import json
from pathlib import Path
import re
import sys

TOOLS = Path(__file__).resolve().parent
PLAN = json.loads((TOOLS / "PLAN.json").read_bytes())
PHASES = {"source", "claim", "inventory", "suite", "migration", "cleanup"}
ERRORS = {"Failure", "AssertionError", "RuntimeError", "ValueError", "TypeError", "KeyError",
          "TimeoutExpired", "OperationalError", "ProgrammingError", "IntegrityError", "other"}
REASONS = {n.value for n in ast.walk(ast.parse((TOOLS / "verify.py").read_bytes()))
    if isinstance(n, ast.Constant) and isinstance(n.value, str) and re.fullmatch("[a-z][a-z0-9_]{1,110}_required", n.value)} | {"unexpected_exception"}
ACTION_FIXED = {"status": "PASS", "mode": "actions33", "tests": 33, "action_tests": 24, "control_tests": 9,
    "normal_route_cases": 3, "registered_models": 108, "main_imported": False,
    "ordinary_listing_requests": 8, "actual_test_worker_leases_returned_and_joined": True,
    "all_owned_schema_cleanup": True, "public_catalog_rows_sequences_security_unchanged": True,
    "server_start_unchanged": True, "external_provider_attempts": 0, "mock_provider_calls": 0,
    "external_socket_attempts": 0, "genuine_historical_migration_claim": False, "real_http_server_claim": False,
    "main_startup_claim": False, "real_model_claim": False, "browser_claim": False, "production_mutation_claim": False}
ACTION_RANGES = {"actual_existing_auth_calls": (33, 1024), "inprocess_asgi_requests": (32, 128),
    "empty_fixture_lifespan_contexts": (1, 16), "owned_pg_connections": (1, 1024), "loopback_socket_calls": (0, 1024)}
MIGRATION_FIXED = {"prior_tables": 108, "current_tables": 109, "orm_models": 108,
    "prior_baseline_model_created": True, "actual_alembic_stamp_upgrade_downgrade_reupgrade": True,
    "private_rls": True, "public_policies": 0, "public_role_table_function_grants": 0,
    "owner_preserved": True, "actual_permission_trigger_refusals": 7,
    "old108_rows_catalog_security_preserved": True, "empty_downgrade_restores_prior108": True,
    "reupgrade_definition_equal": True, "synthetic_transaction_rolled_back": True,
    "postmaster_preserved": True, "main_imported": False, "genuine_historical_chain_replayed": False}
MIGRATION_RESULT = {"status": "PASS", "mode": "migration109", "external_provider_attempts": 0,
    "mock_provider_calls": 0, "external_socket_attempts": 0, "old108_preserved": True,
    "journal_fixture_absent": True, "database_left_for_marker_guarded_host_removal": True,
    "production_migration_claim": False}
MIGRATION_RANGES = {"owned_pg_connections": (1, 1024), "loopback_socket_calls": (0, 1024)}


def require(value):
    if not value: raise ValueError("invalid_or_failed_native_proof")


def pairs(items):
    result = {}
    for key, value in items:
        require(key not in result); result[key] = value
    return result


def exact(value, fixed, ranges=None):
    ranges = ranges or {}
    require(type(value) is dict and set(value) == set(fixed) | set(ranges))
    require(all(type(value[k]) is type(v) and value[k] == v for k,v in fixed.items()))
    for key, (low, high) in ranges.items():
        require(type(value[key]) is int and low <= value[key] <= high)


def parse(raw, mode):
    require(type(raw) is bytes and len(raw) <= 4*1024*1024 and b"\x00" not in raw and mode in PLAN["modes"] == ["actions33", "migration109"])
    require(PLAN["total_cases"] == 33 and list(PLAN["suites"]) == ["actions", "controls"])
    records = []
    for line in raw.decode("utf-8", errors="strict").splitlines():
        if not line: continue
        require(len(line.encode()) <= 4096)
        match = re.fullmatch(r"INTERNAL_ASSISTANT_ACTIONS_NATIVE_(INVENTORY|COUNTS|FAILED_METHOD|MIGRATION|FAILURE|RESULT) (.+)", line)
        require(match is not None)
        kind, value = match[1], json.loads(match[2], object_pairs_hook=pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        require(type(value) is dict)
        if kind == "INVENTORY":
            require(set(value) == {"registered_models", "main_present"} and type(value["registered_models"]) is int
                and 0 <= value["registered_models"] <= 2048 and type(value["main_present"]) is bool)
        elif kind in {"COUNTS", "FAILED_METHOD"}:
            require(mode == "actions33" and type(value.get("suite")) is str and value["suite"] in PLAN["suites"])
            spec = PLAN["suites"][value["suite"]]; count = spec["count"]
            require(type(count) is int and count == {"actions":24, "controls":9}[value["suite"]]
                and len(spec["methods"]) == len(set(spec["methods"])) == count)
            if kind == "COUNTS":
                require(set(value) == {"suite","expected","run","failures","errors","skipped"}
                    and type(value["expected"]) is int and value["expected"] == count)
                for key in ("run","failures","errors","skipped"):
                    require(type(value[key]) is int and 0 <= value[key] <= count+1)
                require(value["run"] <= count)
            else:
                require(set(value) == {"suite","method"} and type(value["method"]) is str
                    and value["method"] in set(spec["methods"]) | {"fixture_setup_or_cleanup"})
        elif kind == "MIGRATION":
            require(mode == "migration109"); exact(value, MIGRATION_FIXED)
        elif kind == "FAILURE":
            require(set(value) == {"stage","error_type","reason","sqlstate"}
                and type(value["stage"]) is str and value["stage"] in PHASES
                and type(value["error_type"]) is str and value["error_type"] in ERRORS
                and type(value["reason"]) is str and value["reason"] in REASONS)
            require(value["sqlstate"] is None or type(value["sqlstate"]) is str and re.fullmatch("[A-Z0-9]{5}", value["sqlstate"]))
        else:
            exact(value, ACTION_FIXED if mode == "actions33" else MIGRATION_RESULT,
                ACTION_RANGES if mode == "actions33" else MIGRATION_RANGES)
        records.append((kind,value)); require(len(records) <= 40)
    for kind in ("INVENTORY","MIGRATION","RESULT","FAILURE"):
        require(sum(k == kind for k,v in records) <= 1)
    counts = [v["suite"] for k,v in records if k == "COUNTS"]
    require(len(counts) == len(set(counts)) <= 2)
    failed = [(v["suite"],v["method"]) for k,v in records if k == "FAILED_METHOD"]
    require(len(failed) == len(set(failed)))
    return records


def accepted(records, mode, client, native, running, oom):
    require(type(client) is int and type(native) is int and 0 <= client <= 255 and 0 <= native <= 255
        and type(running) is bool and type(oom) is bool and mode in PLAN["modes"])
    expected = ["INVENTORY","COUNTS","COUNTS","RESULT"] if mode == "actions33" else ["INVENTORY","MIGRATION","RESULT"]
    if client or native or running or oom or [k for k,v in records] != expected: return False
    if records[0][1] != {"registered_models":108,"main_present":False}: return False
    if mode == "actions33":
        return [v for k,v in records if k == "COUNTS"] == [
            {"suite": label,"expected":count,"run":count,"failures":0,"errors":0,"skipped":0}
            for label,count in (("actions",24),("controls",9))]
    return True


def main():
    require(len(sys.argv) == 7 and sys.argv[1] in PLAN["modes"])
    mode, filename, client, native, running, oom = sys.argv[1:]
    require(all(re.fullmatch(r"(?:0|[1-9][0-9]{0,2})", item) for item in (client,native)))
    require(running in {"true","false"} and oom in {"true","false"})
    path = Path(filename)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 4*1024*1024)
    records = parse(path.read_bytes(),mode)
    good = accepted(records,mode,int(client),int(native),running == "true",oom == "true")
    for kind,value in records:
        if kind != "RESULT" or good:
            print("INTERNAL_ASSISTANT_ACTIONS_NATIVE_VALIDATED_"+kind+" "+json.dumps(value,sort_keys=True,separators=(",",":")))
    require(good)
    print("INTERNAL_ASSISTANT_ACTIONS_NATIVE_CHECK mode="+mode+" accepted=true")


if __name__ == "__main__":
    try: main()
    except Exception:
        print("INTERNAL_ASSISTANT_ACTIONS_NATIVE_CHECK_FAILED reason=INVALID_OR_FAILED_NATIVE")
        raise SystemExit(1) from None
