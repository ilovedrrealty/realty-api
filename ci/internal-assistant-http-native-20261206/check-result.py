"""Only finite validated native receipts may leave the private hosted log."""
import ast
import json
from pathlib import Path
import re
import sys

TOOLS = Path(__file__).resolve().parent
PLAN = json.loads((TOOLS / "PLAN.json").read_bytes())
PHASES = {"source", "claim", "inventory", "suite", "cleanup"}
ERRORS = {"Failure", "AssertionError", "RuntimeError", "ValueError", "TypeError", "KeyError",
          "TimeoutExpired", "OperationalError", "ProgrammingError", "IntegrityError", "other"}
REASONS = {node.value for node in ast.walk(ast.parse((TOOLS / "verify.py").read_bytes()))
           if isinstance(node, ast.Constant) and isinstance(node.value, str)
           and re.fullmatch("[a-z][a-z0-9_]{1,110}_required", node.value)} | {"unexpected_exception"}


def require(value):
    if not value:
        raise ValueError("invalid_or_failed_projection_proof")


def pairs(items):
    result = {}
    for key, value in items:
        require(key not in result)
        result[key] = value
    return result


def exact(value, expected):
    require(type(value) is dict and set(value) == set(expected))
    require(all(type(value[key]) is type(item) and value[key] == item for key, item in expected.items()))


def expected_result(connections, sockets, auth_calls, http_requests, async_mocks, sync_mocks):
    return {"status": "PASS", "mode": "internal32", "tests": 32, "http_tests": 20, "gateway_tests": 12,
        "exact_current_source": True, "model_created_test_schema": True, "actual_registered_models": 107,
        "actual_main_imported": False, "actual_existing_auth_calls": auth_calls,
        "inprocess_router_asgi_requests": http_requests, "actual_cors_preflights": 3,
        "origin_actual_session_csrf_identity_assertions_passed": True, "fresh_role_scoped_read_final_guard_assertions_passed": True,
        "rate_deadline_disconnect_held_worker_assertions_passed": True, "actual_test_worker_leases_returned_and_joined": True,
        "public3_internal7_gateway_profile_assertions_passed": True,
        "owned_pg_connections": connections, "loopback_socket_calls": sockets,
        "all_owned_schema_cleanup": True, "public_catalog_sequences_security_unchanged": True,
        "server_start_unchanged": True, "external_provider_attempts": 0,
        "async_mock_calls": async_mocks, "sync_mock_calls": sync_mocks,
        "external_socket_attempts": 0, "genuine_migration_claim": False, "real_http_server_claim": False,
        "inprocess_asgi_claim": True, "app_lifespan_claim": False, "real_model_claim": False,
        "browser_claim": False, "delivery_claim": False}


def parse(raw, mode):
    require(type(raw) is bytes and len(raw) <= 4 * 1024 * 1024 and b"\x00" not in raw and mode == PLAN["mode"] == "internal32")
    require(PLAN["total_cases"] == 32 and set(PLAN["suites"]) == {"http", "gateway"})
    records = []
    for line in raw.decode("utf-8", errors="strict").splitlines():
        if not line: continue
        require(len(line.encode()) <= 4096)
        match = re.fullmatch(r"INTERNAL_ASSISTANT_HTTP_NATIVE_(INVENTORY|COUNTS|FAILED_METHOD|FAILURE|RESULT) (.+)", line)
        require(match is not None)
        kind, value = match[1], json.loads(match[2], object_pairs_hook=pairs,
            parse_constant=lambda _item: (_ for _ in ()).throw(ValueError()))
        require(type(value) is dict)
        if kind == "INVENTORY":
            require(set(value) == {"registered_models", "main_present"}
                and type(value["registered_models"]) is int and 0 <= value["registered_models"] <= 2048
                and type(value["main_present"]) is bool)
        elif kind in {"COUNTS", "FAILED_METHOD"}:
            require(type(value.get("suite")) is str and value["suite"] in PLAN["suites"])
            spec = PLAN["suites"][value["suite"]]; count = spec["count"]
            require(type(count) is int and count == (20 if value["suite"] == "http" else 12)
                and len(spec["methods"]) == len(set(spec["methods"])) == count)
            if kind == "COUNTS":
                require(set(value) == {"suite", "expected", "run", "failures", "errors", "skipped"})
                require(type(value["expected"]) is int and value["expected"] == count)
                for key in ("run", "failures", "errors", "skipped"):
                    require(type(value[key]) is int and 0 <= value[key] <= count + 1)
                require(value["run"] <= count)
            else:
                require(set(value) == {"suite", "method"} and type(value["method"]) is str
                    and value["method"] in set(spec["methods"]) | {"fixture_setup_or_cleanup"})
        elif kind == "FAILURE":
            require(set(value) == {"stage", "error_type", "reason", "sqlstate"})
            require(type(value["stage"]) is str and value["stage"] in PHASES)
            require(type(value["error_type"]) is str and value["error_type"] in ERRORS)
            require(type(value["reason"]) is str and value["reason"] in REASONS)
            require(value["sqlstate"] is None or type(value["sqlstate"]) is str and re.fullmatch("[A-Z0-9]{5}", value["sqlstate"]))
        else:
            for key, low, high in (("owned_pg_connections", 1, 1024), ("loopback_socket_calls", 0, 1024),
                    ("actual_existing_auth_calls", 20, 1024), ("inprocess_router_asgi_requests", 20, 256),
                    ("async_mock_calls", 1, 256), ("sync_mock_calls", 0, 256)):
                require(type(value.get(key)) is int and low <= value[key] <= high)
            exact(value, expected_result(*(value[key] for key in ("owned_pg_connections", "loopback_socket_calls",
                "actual_existing_auth_calls", "inprocess_router_asgi_requests", "async_mock_calls", "sync_mock_calls"))))
        records.append((kind, value)); require(len(records) <= 37)
    for kind in ("INVENTORY", "RESULT", "FAILURE"):
        require(sum(item == kind for item, _value in records) <= 1)
    counts = [value["suite"] for kind, value in records if kind == "COUNTS"]
    require(len(counts) == len(set(counts)) <= 2)
    failed = [(value["suite"], value["method"]) for kind, value in records if kind == "FAILED_METHOD"]
    require(len(failed) == len(set(failed)))
    return records


def accepted(records, mode, client, native, running, oom):
    require(type(client) is int and type(native) is int and 0 <= client <= 255 and 0 <= native <= 255)
    require(type(running) is bool and type(oom) is bool and mode == "internal32")
    if client or native or running or oom or [kind for kind, _value in records] != ["INVENTORY", "COUNTS", "COUNTS", "RESULT"]:
        return False
    if records[0][1] != {"registered_models": 107, "main_present": False}: return False
    return [value for kind, value in records if kind == "COUNTS"] == [
        {"suite": label, "expected": count, "run": count, "failures": 0, "errors": 0, "skipped": 0}
        for label, count in (("http", 20), ("gateway", 12))]


def main():
    require(len(sys.argv) == 7 and sys.argv[1] == PLAN["mode"] == "internal32")
    mode, filename, client, native, running, oom = sys.argv[1:]
    require(all(re.fullmatch(r"(?:0|[1-9][0-9]{0,2})", item) for item in (client, native)))
    require(running in {"true", "false"} and oom in {"true", "false"})
    path = Path(filename)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 4 * 1024 * 1024)
    records = parse(path.read_bytes(), mode)
    good = accepted(records, mode, int(client), int(native), running == "true", oom == "true")
    for kind, value in records:
        if kind != "RESULT" or good:
            print("INTERNAL_ASSISTANT_HTTP_NATIVE_VALIDATED_" + kind + " " + json.dumps(value, sort_keys=True, separators=(",", ":")))
    require(good)
    print("INTERNAL_ASSISTANT_HTTP_NATIVE_CHECK mode=" + mode + " accepted=true")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("INTERNAL_ASSISTANT_HTTP_NATIVE_CHECK_FAILED reason=INVALID_OR_FAILED_NATIVE")
        raise SystemExit(1) from None
