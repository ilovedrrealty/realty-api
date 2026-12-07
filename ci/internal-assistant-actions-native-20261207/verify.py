"""Owned Admin actions33 and actual f8 compatibility; no production/main/model."""
import ast
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from functools import wraps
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
from uuid import uuid4

TOOLS = Path(__file__).resolve().parent
PLAN = json.loads((TOOLS / "PLAN.json").read_bytes())
STAGE = "source"
PHASES = {"source", "claim", "inventory", "suite", "migration", "cleanup"}
ERRORS = {"Failure", "AssertionError", "RuntimeError", "ValueError", "TypeError", "KeyError",
          "TimeoutExpired", "OperationalError", "ProgrammingError", "IntegrityError", "other"}
PG_CONNECTIONS, LOCAL_SOCKETS, EXTERNAL_SOCKETS = [], [], []
AUTH_CALLS, HTTP_DISPATCHES, FIXTURE_LIFESPANS, ORDINARY_DISPATCHES = [], [], [], []
INVENTORY = []
INVENTORY_EMITTED = False

class Failure(RuntimeError):
    pass

def require(value, reason):
    if not value:
        raise Failure(reason)

def emit(kind, value):
    print("INTERNAL_ASSISTANT_ACTIONS_NATIVE_" + kind + " " + json.dumps(value, sort_keys=True, separators=(",", ":")), flush=True)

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
    marker = "ildr-internal-actions-ci:" + sys.argv[1] + ":" + nonce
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

def observe_clients(stack, control):
    # Observe the actual FastAPI fixture dispatch, including default empty
    # fixture lifespan contexts. This is not main/application startup proof.
    import fastapi.testclient as client_module
    actual_client = client_module.TestClient
    def observed_client(application, *args, **kwargs):
        async def observed(scope, receive, send):
            if scope["type"] == "lifespan":
                FIXTURE_LIFESPANS.append(1)
            else:
                path, method = scope.get("path"), scope.get("method")
                action = path in {"/internal/assistant/actions/preview", "/internal/assistant/actions/execute", "/internal/assistant/actions/status"}
                ordinary = path == "/listings" or type(path) is str and re.fullmatch(r"/listings/[a-f0-9-]{36}", path)
                require(scope["type"] == "http" and method in {"POST", "GET", "PUT", "DELETE"}
                        and (action or ordinary), "finite_actual_action_listing_asgi_scope_required")
                HTTP_DISPATCHES.append(1)
                if ordinary: ORDINARY_DISPATCHES.append(1)
            await application(scope, receive, send)
        return actual_client(observed, *args, **kwargs)
    stack.enter_context(patch.object(client_module, "TestClient", observed_client))
    stack.enter_context(patch.object(control, "TestClient", observed_client))


def actions33(legacy, base, application, catalog, database, url):
    global STAGE
    start = catalog.query(database, "SELECT pg_postmaster_start_time()")
    schemas = catalog.query(database, "SELECT nspname FROM pg_namespace ORDER BY nspname")
    definitions = catalog.catalog(database, ("users",))
    rows = catalog.snapshot(database, ())
    access, objects = legacy.security(catalog, database), public_objects(catalog, database)
    source = {label: suite_source(application, label) for label in ("actions", "controls")}
    require([spec[1]["count"] for spec in source.values()] == [24, 9], "exact24_plus9_source_methods_required")
    captured, results = StringIO(), {}
    STAGE = "suite"
    with ExitStack() as stack, redirect_stdout(captured), redirect_stderr(captured):
        for guard in (*legacy.provider_patches(), *connection_guards(database)):
            stack.enter_context(guard)
        modules = {label: load(value[0], "owned_action_" + label) for label, value in source.items()}
        from database import Base
        import models.trade_contact
        from utils import auth as actual_auth
        from services import internal_assistant_actions as action_service
        INVENTORY.append({"registered_models": len(Base.metadata.tables), "main_present": "main" in sys.modules})
        require(len(Base.metadata.tables) == 108 and "main" not in sys.modules, "exact108_models_main_absent_required")
        original_auth = actual_auth.get_current_user
        @wraps(original_auth)
        async def observed_auth(*args, **kwargs):
            AUTH_CALLS.append(1)
            return await original_auth(*args, **kwargs)
        # Both aliases delegate unchanged actual auth. Ordinary route dependency
        # keeps its original function and is verified by the three new tests.
        stack.enter_context(patch.object(actual_auth, "get_current_user", observed_auth))
        stack.enter_context(patch.object(action_service, "get_current_user", observed_auth))
        observe_clients(stack, modules["controls"])
        for label, module in modules.items():
            results[label] = unittest.TestResult()
            selected(module, source[label][1]).run(results[label])
        close_test_workers(modules["actions"])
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
        and len(captured.getvalue().encode()) <= 2 * 1024 * 1024, "all_exact33_cases_required")
    require(not legacy.EXTERNAL and not EXTERNAL_SOCKETS and not legacy.MOCK_CALLS, "zero_live_and_mock_provider_calls_required")
    require(32 <= len(HTTP_DISPATCHES) <= 128 and len(ORDINARY_DISPATCHES) == 8
        and 1 <= len(FIXTURE_LIFESPANS) <= 16, "actual_action_and8_normal_listing_dispatches_required")
    require(33 <= len(AUTH_CALLS) <= 1024, "positive_bounded_actual_auth_calls_required")
    require(0 < len(PG_CONNECTIONS) <= 1024 and len(LOCAL_SOCKETS) <= 1024, "positive_bounded_owned_pg_connections_required")
    STAGE = "cleanup"
    require(catalog.table_names(database) == () and catalog.query(database, "SELECT nspname FROM pg_namespace ORDER BY nspname") == schemas
        and catalog.catalog(database, ("users",)) == definitions and catalog.snapshot(database, ()) == rows
        and legacy.security(catalog, database) == access and public_objects(catalog, database) == objects
        and catalog.query(database, "SELECT pg_postmaster_start_time()") == start,
        "owned_schema_public_security_server_preserved_required")
    require("main" not in sys.modules, "main_lifespan_absent_required")
    base.verified_checkout()
    emit("RESULT", {"status": "PASS", "mode": "actions33", "tests": 33, "action_tests": 24, "control_tests": 9,
        "normal_route_cases": 3, "registered_models": 108, "main_imported": False,
        "actual_existing_auth_calls": len(AUTH_CALLS), "inprocess_asgi_requests": len(HTTP_DISPATCHES),
        "ordinary_listing_requests": len(ORDINARY_DISPATCHES), "empty_fixture_lifespan_contexts": len(FIXTURE_LIFESPANS),
        "actual_test_worker_leases_returned_and_joined": True, "owned_pg_connections": len(PG_CONNECTIONS),
        "loopback_socket_calls": len(LOCAL_SOCKETS), "all_owned_schema_cleanup": True,
        "public_catalog_rows_sequences_security_unchanged": True, "server_start_unchanged": True,
        "external_provider_attempts": 0, "mock_provider_calls": 0, "external_socket_attempts": 0,
        "genuine_historical_migration_claim": False, "real_http_server_claim": False,
        "main_startup_claim": False, "real_model_claim": False, "browser_claim": False, "production_mutation_claim": False})


def migration109(legacy, base, application, catalog, database, url):
    global STAGE
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session
    from sqlalchemy.exc import DBAPIError
    from alembic import command
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from database import Base
    import models
    import models.trade_contact
    from models.user import User
    from models.internal_assistant_action import InternalAssistantAction as Journal
    INVENTORY.append({"registered_models": len(Base.metadata.tables), "main_present": "main" in sys.modules})
    require(len(Base.metadata.tables) == 108 and "main" not in sys.modules, "exact108_models_main_absent_required")
    STAGE = "migration"
    captured = StringIO()
    with ExitStack() as stack, redirect_stdout(captured), redirect_stderr(captured):
        for guard in (*legacy.provider_patches(), *connection_guards(database)):
            stack.enter_context(guard)
        engine = create_engine(url)
        try:
            # Explicit model-created prior107 tables. Real Alembic stamps f7,
            # so prior catalog108 is not credited as historical migrations.
            Base.metadata.create_all(engine, tables=[t for t in Base.metadata.sorted_tables if t.name != Journal.__tablename__])
            config = Config(str(application / "alembic.ini"))
            command.stamp(config, "f7a9c3e2d114")
            tables = catalog.table_names(database)
            require(len(tables) == 108 and Journal.__tablename__ not in tables
                and catalog.query(database, "SELECT version_num FROM alembic_version") == [("f7a9c3e2d114",)],
                "actual_model_created_prior108_stamp_required")
            old_rows, old_catalog = catalog.snapshot(database, tables), catalog.catalog(database, tables)
            old_security, old_objects = legacy.security(catalog, database), public_objects(catalog, database)
            start = catalog.query(database, "SELECT pg_postmaster_start_time()")
            schemas = catalog.query(database, "SELECT nspname FROM pg_namespace ORDER BY nspname")
            command.upgrade(config, "f8b2d4e6a109")
            current = catalog.table_names(database)
            require(current == tuple(sorted((*tables, Journal.__tablename__))) and len(current) == 109
                and catalog.query(database, "SELECT version_num FROM alembic_version") == [("f8b2d4e6a109",)],
                "actual_alembic_f8_catalog109_required")
            def preserved():
                actual = catalog.catalog(database, tables)
                actual["functions"] = [row for row in actual["functions"] if row[0] != "internal_assistant_guard_action"]
                secure = legacy.security(catalog, database)
                secure["functions"] = [row for row in secure["functions"] if row[0] != "internal_assistant_guard_action"]
                secure["types"] = [row for row in secure["types"] if row[0] not in {"internal_assistant_actions", "_internal_assistant_actions"}]
                names = {row[0] for row in old_objects}
                require(actual == old_catalog and catalog.snapshot(database, tables) == old_rows
                    and secure == old_security and [row for row in public_objects(catalog, database) if row[0] in names] == old_objects
                    and catalog.query(database, "SELECT nspname FROM pg_namespace ORDER BY nspname") == schemas
                    and catalog.query(database, "SELECT pg_postmaster_start_time()") == start,
                    "prior108_rows_catalog_security_server_preserved_required")
            preserved()
            new = catalog.catalog(database, (Journal.__tablename__,))
            require(new["rls"] == [(Journal.__tablename__, True, False)] and not new["policies"]
                and len(new["triggers"]) == 1 and new["triggers"][0][1:3] == ("internal_assistant_action_immutable", "O")
                and not [row for row in new["acl"] if row[1] in {"PUBLIC", "anon", "authenticated", "service_role"}],
                "private_journal_rls_no_policy_public_grants_required")
            require(catalog.query(database, "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid='public.internal_assistant_actions'::regclass") == [("postgres",)]
                and catalog.query(database, "SELECT rolname,has_function_privilege(rolname,'public.internal_assistant_guard_action()','EXECUTE') FROM pg_roles WHERE rolname IN ('anon','authenticated','service_role') ORDER BY rolname")
                    == [("anon", False), ("authenticated", False), ("service_role", False)], "private_journal_owner_function_acl_required")
            # An empty real Alembic downgrade restores all old catalog/security.
            command.downgrade(config, "f7a9c3e2d114")
            require(catalog.table_names(database) == tables and catalog.catalog(database, tables) == old_catalog
                and catalog.snapshot(database, tables) == old_rows and legacy.security(catalog, database) == old_security
                and public_objects(catalog, database) == old_objects
                and catalog.query(database, "SELECT version_num FROM alembic_version") == [("f7a9c3e2d114",)],
                "actual_empty_downgrade_exact_prior108_restored_required")
            command.upgrade(config, "f8b2d4e6a109")
            require(catalog.catalog(database, (Journal.__tablename__,)) == new, "actual_empty_reupgrade_definition_equal_required")
            preserved()
            # All populated trigger/refusal probes are one rollback-only owned
            # transaction; even the immutable journal leaves no retained rows.
            migration = load(application / "alembic/versions/f8b2d4e6a109_private_internal_assistant_actions.py", "owned_f8_direct_probe")
            with engine.connect() as db:
                tx = db.begin()
                try:
                    user = uuid4(); identity = uuid4(); now = datetime.now(timezone.utc)
                    db.execute(text("INSERT INTO users (id,email,password_hash,display_name,role,status,email_verified,created_at) VALUES (:id,:email,'SYNTHETIC','Owned migration','admin','active',true,:now)"),
                        {"id": user, "email": uuid4().hex + "@example.invalid", "now": now})
                    values = {"id": identity, "actor_id": user, "actor_role": "admin", "session_sha256": "a"*64,
                        "request_id": uuid4(), "intent_sha256": "b"*64, "action": "listing.edit", "target_id": uuid4(),
                        "target_sha256": "c"*64, "payload": {}, "payload_sha256": "d"*64, "preview": {},
                        "preview_sha256": "e"*64, "state": "pending", "created_at": now, "expires_at": now + timedelta(minutes=1)}
                    db.execute(Journal.__table__.insert().values(**values))
                    rejected = 0
                    def refused(statement=None, invoke=None, expected="23000"):
                        nonlocal rejected
                        savepoint = db.begin_nested()
                        try:
                            if invoke: invoke()
                            else: db.execute(text(statement), {"id": identity})
                        except DBAPIError as error:
                            require(getattr(error.orig, "pgcode", None) == expected, "exact_private_probe_sqlstate_required")
                            rejected += 1
                        else:
                            raise Failure("private_probe_must_refuse_required")
                        finally:
                            savepoint.rollback()
                    for role in ("anon", "authenticated", "service_role"):
                        savepoint = db.begin_nested()
                        try:
                            db.execute(text("SET LOCAL ROLE " + role))
                            refused("SELECT count(*) FROM public.internal_assistant_actions", expected="42501")
                        finally: savepoint.rollback()
                    refused("UPDATE internal_assistant_actions SET payload='{" + '"title":"changed"' + "}'::jsonb WHERE id=:id")
                    db.execute(text("UPDATE internal_assistant_actions SET state='refused',result='{}'::jsonb WHERE id=:id"), {"id": identity})
                    refused("UPDATE internal_assistant_actions SET result='{" + '"code":"changed"' + "}'::jsonb WHERE id=:id")
                    refused("DELETE FROM internal_assistant_actions WHERE id=:id")
                    with patch.object(migration, "op", Operations(MigrationContext.configure(db))):
                        refused(invoke=migration.downgrade)
                    require(rejected == 7, "all7_actual_private_trigger_downgrade_probes_required")
                finally: tx.rollback()
            preserved()
            require(catalog.snapshot(database, (Journal.__tablename__,))[Journal.__tablename__] == "[]"
                and len(catalog.table_names(database)) == 109 and "main" not in sys.modules,
                "rollback_only_journal_fixture_absent_catalog109_required")
        finally: engine.dispose()
    require(len(captured.getvalue().encode()) <= 2*1024*1024 and not legacy.EXTERNAL and not EXTERNAL_SOCKETS
        and not legacy.MOCK_CALLS and 0 < len(PG_CONNECTIONS) <= 1024 and len(LOCAL_SOCKETS) <= 1024,
        "bounded_actual_migration_zero_provider_required")
    emit_inventory()
    base.verified_checkout()
    emit("MIGRATION", {"prior_tables": 108, "current_tables": 109, "orm_models": 108,
        "prior_baseline_model_created": True, "actual_alembic_stamp_upgrade_downgrade_reupgrade": True,
        "private_rls": True, "public_policies": 0, "public_role_table_function_grants": 0,
        "owner_preserved": True, "actual_permission_trigger_refusals": 7,
        "old108_rows_catalog_security_preserved": True, "empty_downgrade_restores_prior108": True,
        "reupgrade_definition_equal": True, "synthetic_transaction_rolled_back": True,
        "postmaster_preserved": True, "main_imported": False, "genuine_historical_chain_replayed": False})
    emit("RESULT", {"status": "PASS", "mode": "migration109", "owned_pg_connections": len(PG_CONNECTIONS),
        "loopback_socket_calls": len(LOCAL_SOCKETS), "external_provider_attempts": 0, "mock_provider_calls": 0,
        "external_socket_attempts": 0, "old108_preserved": True, "journal_fixture_absent": True,
        "database_left_for_marker_guarded_host_removal": True, "production_migration_claim": False})


def run():
    global STAGE
    logging.disable(logging.CRITICAL)
    require(len(sys.argv) == 2 and sys.argv[1] in PLAN["modes"] == ["actions33", "migration109"], "explicit_finite_modes_required")
    require(list(PLAN["suites"]) == ["actions", "controls"] and PLAN["total_cases"] == 33, "exact_current33_suite_plan_required")
    legacy, base, application = helpers()
    catalog, database, url = claim(base)
    base.configure(application, url)
    os.environ["SEARCH_FILTER_TEST_DATABASE_URL"] = url
    os.environ.update(INTERNAL_ASSISTANT_ENABLED="false", INTERNAL_ASSISTANT_ACTIONS_ENABLED="false", PUBLIC_ASSISTANT_GATEWAY_KEY="")
    STAGE = "inventory"
    if sys.argv[1] == "actions33": actions33(legacy, base, application, catalog, database, url)
    else: migration109(legacy, base, application, catalog, database, url)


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
