"""Focused32 current internal HTTP/auth/PG and Gateway MockTransport; no main/lifespan."""
import ast
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
import logging
import os
from pathlib import Path
import re
import socket
import sys
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parent
PLAN = json.loads((TOOLS / "PLAN.json").read_bytes())
STAGE = "source"
PHASES = {"source", "claim", "inventory", "suite", "cleanup"}
ERRORS = {"Failure", "AssertionError", "RuntimeError", "ValueError", "TypeError", "KeyError",
          "TimeoutExpired", "OperationalError", "ProgrammingError", "IntegrityError", "other"}
PG_CONNECTIONS, LOCAL_SOCKETS, EXTERNAL_SOCKETS = [], [], []
AUTH_CALLS = []
HTTP_DISPATCHES, PREFLIGHTS, LIFESPAN_ENTRIES = [], [], []
INVENTORY = []
INVENTORY_EMITTED = False


class Failure(RuntimeError):
    pass


def require(value, reason):
    if not value:
        raise Failure(reason)


def emit(kind, value):
    print("INTERNAL_ASSISTANT_HTTP_NATIVE_" + kind + " " + json.dumps(value, sort_keys=True, separators=(",", ":")), flush=True)


def emit_inventory():
    global INVENTORY_EMITTED
    if INVENTORY and not INVENTORY_EMITTED:
        emit("INVENTORY", INVENTORY[0])
        INVENTORY_EMITTED = True


def load(path, name):
    spec = spec_from_file_location(name, path)
    module = module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def helpers():
    from importlib.metadata import version
    for relative, digest in PLAN["helper_pins"].items():
        path = TOOLS.parent / relative.removeprefix("ci/")
        require(relative.startswith("ci/") and path.is_file() and not path.is_symlink()
                and os.statvfs(path).f_flag & os.ST_RDONLY and sha256(path.read_bytes()).hexdigest() == digest,
                "exact_readonly_helper_required")
    legacy = load(TOOLS.parent / "assignment-notifications-native/verify.py", "public_http_accepted_helpers")
    legacy.inventory()
    require(version("pydantic") == PLAN["runtime"]["pydantic"], "exact_project_pydantic_required")
    require(version("httpx") == PLAN["runtime"]["httpx"], "exact_project_httpx_required")
    _, base = legacy.helpers(PLAN["application"]["commit"], PLAN["application"]["tree"])
    return legacy, base, base.verified_checkout()


def claim(base):
    global STAGE
    STAGE = "claim"
    nonce = os.environ.get("ILDR_BROWSER_CI_NONCE", "")
    require(re.fullmatch("[a-f0-9]{32}", nonce), "owned_nonce_required")
    database = "ildr_platform_test_20261025"
    marker = "ildr-internal-assistant-http-ci:" + nonce
    catalog, _ = base.frozen_helpers()
    rows = catalog.query(database, """SELECT current_database(),host(inet_server_addr()),inet_server_port(),
        current_setting('server_version_num')::int,shobj_description(oid,'pg_database'),
        NOT EXISTS(SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public'),
        NOT EXISTS(SELECT FROM pg_namespace WHERE nspname NOT IN ('public','information_schema') AND nspname NOT LIKE 'pg_%%')
        FROM pg_database WHERE datname=current_database()""")
    require(rows == [(database, "127.0.0.1", 55449, 170006, marker, True, True)],
            "fresh_marked_loopback_database_required")
    return catalog, database, "postgresql+psycopg2://postgres@127.0.0.1:55449/" + database


def connection_guards(database):
    import psycopg2
    from psycopg2.extensions import parse_dsn
    actual_pg = psycopg2.connect
    actual_connect, actual_connect_ex = socket.socket.connect, socket.socket.connect_ex
    actual_create, actual_resolve = socket.create_connection, socket.getaddrinfo

    def endpoint(address):
        good = (type(address) is tuple and len(address) >= 2 and address[0] == "127.0.0.1"
                and type(address[1]) is int and address[1] == 55449)
        if not good:
            EXTERNAL_SOCKETS.append(1)
            raise Failure("external_socket_refused_required")
        LOCAL_SOCKETS.append(1)

    def connect(sock, address):
        endpoint(address)
        return actual_connect(sock, address)

    def connect_ex(sock, address):
        endpoint(address)
        return actual_connect_ex(sock, address)

    def create(address, *args, **kwargs):
        endpoint(address)
        return actual_create(address, *args, **kwargs)

    def resolve(host, port, *args, **kwargs):
        endpoint((host, port))
        return actual_resolve(host, port, *args, **kwargs)

    def pg(dsn=None, *args, **kwargs):
        params = dict(parse_dsn(dsn or ""))
        params.update({k: v for k, v in kwargs.items() if k not in {"connection_factory", "cursor_factory", "async_", "async"}})
        good = (not params.get("service") and not params.get("hostaddr") and params.get("host") == "127.0.0.1"
                and str(params.get("port")) == "55449" and params.get("dbname", params.get("database")) == database
                and params.get("user") == "postgres" and params.get("password") in (None, ""))
        if not good:
            EXTERNAL_SOCKETS.append(1)
        require(good, "only_owned_loopback_pg_required")
        kwargs.setdefault("connect_timeout", 4)
        connection = actual_pg(dsn, *args, **kwargs)
        PG_CONNECTIONS.append(1)
        return connection

    return (patch.object(psycopg2, "connect", pg), patch.object(socket.socket, "connect", connect),
            patch.object(socket.socket, "connect_ex", connect_ex), patch.object(socket, "create_connection", create),
            patch.object(socket, "getaddrinfo", resolve))


def public_objects(catalog, database):
    return catalog.query(database, """SELECT c.relname,c.relkind,c.relpersistence,c.relrowsecurity,c.relforcerowsecurity,c.relacl::text
      FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' ORDER BY c.relname,c.relkind""")


def suite_source(application, label):
    spec = PLAN["suites"][label]
    filename = application / spec["file"]
    require(sha256(filename.read_bytes()).hexdigest() == spec["sha256"], "exact_suite_source_required")
    classes = {node.name: [item.name for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        and item.name.startswith("test_")] for node in ast.parse(filename.read_bytes()).body if isinstance(node, ast.ClassDef)}
    classes = {name: methods for name, methods in classes.items() if methods}
    require(classes == spec["classes"] and [name + "." + method for name, methods in classes.items() for method in methods]
        == spec["methods"] and len(spec["methods"]) == len(set(spec["methods"])) == spec["count"],
        "whole_source_class_method_inventory_required")
    return filename, spec


def observe_clients(stack, module):
    actual_client = module.TestClient
    def observed_client(application, *args, **kwargs):
        async def observed(scope, receive, send):
            if scope["type"] == "lifespan":
                LIFESPAN_ENTRIES.append(1)
                raise Failure("application_lifespan_forbidden_required")
            require(scope["type"] == "http" and scope["method"] in {"POST", "GET", "OPTIONS"}
                and scope["path"] in {"/internal/assistant/session", "/internal/assistant/turn"},
                "finite_actual_testclient_http_scope_required")
            HTTP_DISPATCHES.append(1)
            if scope["method"] == "OPTIONS": PREFLIGHTS.append(1)
            await application(scope, receive, send)
        return actual_client(observed, *args, **kwargs)
    stack.enter_context(patch.object(module, "TestClient", observed_client))


def selected(module, spec):
    cases = []
    for name, methods in spec["classes"].items():
        case = getattr(module, name)
        require(getattr(case, "__unittest_skip__", False) is False and all(callable(getattr(case, method, None))
            and getattr(getattr(case, method), "__unittest_skip__", False) is False for method in methods),
            "exact_selected_methods_no_skip_required")
        cases.extend(case(method) for method in methods)
    require(len(cases) == spec["count"], "all_selected_cases_required")
    return unittest.TestSuite(cases)


def close_test_workers(module):
    # Probe and return only the two known test leases. Admission is never freed
    # by the waiter; successful probes prove actual worker finalizers finished.
    reserved = 0
    try:
        for _ in range(2):
            require(module.boundary._SLOTS.acquire(blocking=False), "all_actual_test_worker_leases_returned_required")
            reserved += 1
    finally:
        for _ in range(reserved): module.boundary._SLOTS.release()
    module.boundary._EXECUTOR.shutdown(wait=True, cancel_futures=False)


def run():
    global STAGE
    logging.disable(logging.CRITICAL)
    require(len(sys.argv) == 2 and sys.argv[1] == PLAN["mode"] == "internal32", "explicit_mode_required")
    require(list(PLAN["suites"]) == ["http", "gateway"] and PLAN["total_cases"] == 32,
            "exact_current32_suite_plan_required")
    legacy, base, application = helpers()
    catalog, database, url = claim(base)
    base.configure(application, url)
    os.environ["SEARCH_FILTER_TEST_DATABASE_URL"] = url
    STAGE = "inventory"
    start = catalog.query(database, "SELECT pg_postmaster_start_time()")
    schemas = catalog.query(database, "SELECT nspname FROM pg_namespace ORDER BY nspname")
    definitions, sequences, access = catalog.catalog(database, ("users",)), catalog.snapshot(database, ()), legacy.security(catalog, database)
    objects = public_objects(catalog, database)
    source = {label: suite_source(application, label) for label in ("http", "gateway")}
    require(source["http"][1]["count"] == 20 and source["gateway"][1]["count"] == 12, "exact20plus12_methods_required")
    captured, results = StringIO(), {}
    STAGE = "suite"
    with ExitStack() as stack, redirect_stdout(captured), redirect_stderr(captured):
        for guard in (*legacy.provider_patches(), *connection_guards(database)):
            stack.enter_context(guard)
        http_module = load(source["http"][0], "owned_internal_assistant_http")
        from database import Base
        import models.trade_contact
        from utils import auth as actual_auth
        INVENTORY.append({"registered_models": len(Base.metadata.tables), "main_present": "main" in sys.modules})
        require(len(Base.metadata.tables) == 107 and "main" not in sys.modules, "exact107_models_main_absent_required")
        original_auth = actual_auth.get_current_user
        async def observed_auth(*args, **kwargs):
            AUTH_CALLS.append(1)
            return await original_auth(*args, **kwargs)
        stack.enter_context(patch.object(actual_auth, "get_current_user", observed_auth))
        observe_clients(stack, http_module)
        for label in ("http", "gateway"):
            module = http_module if label == "http" else load(source[label][0], "owned_internal_assistant_gateway")
            results[label] = unittest.TestResult()
            selected(module, source[label][1]).run(results[label])
        close_test_workers(http_module)
    emit_inventory()
    for label, result in results.items():
        spec = source[label][1]
        emit("COUNTS", {"suite": label, "expected": spec["count"], "run": result.testsRun,
            "failures": len(result.failures), "errors": len(result.errors), "skipped": len(result.skipped)})
        failed = {type(item).__name__ + "." + getattr(item, "_testMethodName", "") for item, _detail in result.failures + result.errors}
        for name in sorted({name if name in spec["methods"] else "fixture_setup_or_cleanup" for name in failed}):
            emit("FAILED_METHOD", {"suite": label, "method": name})
    require(all(result.testsRun == source[label][1]["count"] and result.wasSuccessful() and not result.skipped
        and not result.expectedFailures and not result.unexpectedSuccesses for label, result in results.items())
        and len(captured.getvalue().encode()) <= 2 * 1024 * 1024, "all_exact32_cases_required")
    require(not legacy.EXTERNAL and not EXTERNAL_SOCKETS and 1 <= legacy.MOCK_CALLS.count("async") <= 256
        and 0 <= legacy.MOCK_CALLS.count("sync") <= 256, "bounded_mock_zero_live_provider_socket_required")
    require(not LIFESPAN_ENTRIES and 20 <= len(HTTP_DISPATCHES) <= 256 and len(PREFLIGHTS) == 3,
            "actual_bounded_internal_http_and3preflights_no_lifespan_required")
    require(20 <= len(AUTH_CALLS) <= 1024, "positive_bounded_actual_auth_calls_required")
    require(0 < len(PG_CONNECTIONS) <= 1024 and len(LOCAL_SOCKETS) <= 1024, "positive_bounded_owned_pg_connections_required")
    STAGE = "cleanup"
    require(catalog.table_names(database) == () and catalog.query(database, "SELECT nspname FROM pg_namespace ORDER BY nspname") == schemas
        and catalog.catalog(database, ("users",)) == definitions and catalog.snapshot(database, ()) == sequences
        and legacy.security(catalog, database) == access and public_objects(catalog, database) == objects
        and catalog.query(database, "SELECT pg_postmaster_start_time()") == start,
        "owned_schema_public_security_server_preserved_required")
    require("main" not in sys.modules, "main_lifespan_absent_required")
    base.verified_checkout()
    emit("RESULT", {"status": "PASS", "mode": "internal32", "tests": 32, "http_tests": 20, "gateway_tests": 12,
        "exact_current_source": True, "model_created_test_schema": True, "actual_registered_models": 107,
        "actual_main_imported": False, "actual_existing_auth_calls": len(AUTH_CALLS),
        "inprocess_router_asgi_requests": len(HTTP_DISPATCHES), "actual_cors_preflights": len(PREFLIGHTS),
        "origin_actual_session_csrf_identity_assertions_passed": True, "fresh_role_scoped_read_final_guard_assertions_passed": True,
        "rate_deadline_disconnect_held_worker_assertions_passed": True, "actual_test_worker_leases_returned_and_joined": True,
        "public3_internal7_gateway_profile_assertions_passed": True,
        "owned_pg_connections": len(PG_CONNECTIONS), "loopback_socket_calls": len(LOCAL_SOCKETS),
        "all_owned_schema_cleanup": True, "public_catalog_sequences_security_unchanged": True,
        "server_start_unchanged": True, "external_provider_attempts": 0,
        "async_mock_calls": legacy.MOCK_CALLS.count("async"), "sync_mock_calls": legacy.MOCK_CALLS.count("sync"),
        "external_socket_attempts": 0, "genuine_migration_claim": False, "real_http_server_claim": False,
        "inprocess_asgi_claim": True, "app_lifespan_claim": False, "real_model_claim": False,
        "browser_claim": False, "delivery_claim": False})


if __name__ == "__main__":
    try:
        run()
    except Exception as error:
        emit_inventory()
        kind = type(error).__name__ if type(error).__name__ in ERRORS else "other"
        state = getattr(getattr(error, "orig", error), "pgcode", None)
        emit("FAILURE", {"stage": STAGE if STAGE in PHASES else "source", "error_type": kind,
            "reason": str(error) if isinstance(error, Failure) else "unexpected_exception",
            "sqlstate": state if isinstance(state, str) and re.fullmatch("[A-Z0-9]{5}", state) else None})
        raise SystemExit(1) from None
