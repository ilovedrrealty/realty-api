"""One cold managed-startup seam. No old test suites or provider/main imports."""
import ast
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
import logging
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys

TOOLS = Path(__file__).resolve().parent
PLAN = json.loads((TOOLS / "PLAN.json").read_bytes())
STAGE = "source"
PHASES = {"source", "claim", "construct", "managed_bootstrap", "upgrade", "preservation", "privacy", "repeat_startup"}
CHILD_MODES = {"construct", "bootstrap", "upgrade", "bootstrap_upgrade"}
HEAD = "fb12c7d8e111"
OLD_HEAD = "c4e2a7319b60"


class Failure(RuntimeError):
    pass


def require(value, reason):
    if not value:
        raise Failure(reason)


def emit(kind, value):
    print("COMPOSED_MANAGED_STARTUP_" + kind + " " + json.dumps(value, sort_keys=True, separators=(",", ":")), flush=True)


def load(path, name):
    spec = spec_from_file_location(name, path)
    module = module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def helpers():
    for relative, digest in PLAN["helper_pins"].items():
        path = TOOLS.parent / relative.removeprefix("ci/")
        require(path.is_file() and not path.is_symlink() and os.statvfs(path).f_flag & os.ST_RDONLY
                and sha256(path.read_bytes()).hexdigest() == digest, "exact_readonly_helper_required")
    legacy = load(TOOLS.parent / "assignment-notifications-native/verify.py", "composed_accepted_security")
    guards = load(TOOLS.parent / "internal-assistant-actions-native-20261207/verify.py", "composed_accepted_guards")
    catalog = load(TOOLS.parent / "social-groups-native/catalog.py", "catalog")
    legacy.inventory()
    return legacy, guards, catalog


def identity(fresh=False):
    nonce = os.environ.get("ILDR_BROWSER_CI_NONCE", "")
    require(sys.platform == "linux" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_REPOSITORY") == "ilovedrrealty/realty-api"
            and re.fullmatch("[a-f0-9]{32}", nonce)
            and {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}, "hosted_nonce_loopback_required")
    database = "ildr_composed_ci_" + nonce
    url = "postgresql+psycopg2://postgres@127.0.0.1:55449/" + database
    return database, url, "ildr-composed-managed-startup-ci:" + nonce


def claim(catalog, database, marker, fresh):
    rows = catalog.query(database, """SELECT current_database(),host(inet_server_addr()),inet_server_port(),
        current_setting('server_version_num')::int,shobj_description(oid,'pg_database'),
        NOT EXISTS(SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public'),
        NOT EXISTS(SELECT FROM pg_namespace WHERE nspname NOT IN ('public','information_schema') AND nspname NOT LIKE 'pg_%%')
        FROM pg_database WHERE datname=current_database()""")
    require(len(rows) == 1 and rows[0][:5] == (database, "127.0.0.1", 55449, 170006, marker)
            and rows[0][6] is True and (not fresh or rows[0][5] is True), "marked_exact_database_required")


def verify_checkout(root, label):
    require(root in (Path("/previous"), Path("/application")) and root.resolve(strict=True) == root
            and os.statvfs(root).f_flag & os.ST_RDONLY and not (root / ".env").exists()
            and not (root / ".env").is_symlink(), "readonly_clean_source_required")
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", "-c", "safe.directory=" + str(root), "-C", str(root), *args],
            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"},
            timeout=15, stderr=subprocess.DEVNULL).decode().strip()
    pin = PLAN["sources"][label]
    require(git("rev-parse", "HEAD", "HEAD^{tree}").splitlines() == [pin["commit"], pin["tree"]]
            and not git("status", "--porcelain=v1", "--untracked-files=all"), "exact_source_identity_required")


def configure(root, url):
    os.environ.update(DATABASE_URL=url, JWT_SECRET=secrets.token_urlsafe(48), ENVIRONMENT="development", COOKIE_DOMAIN="",
        ALLOWED_ORIGINS="http://127.0.0.1:4175", LANDING_URL="http://127.0.0.1:4175", SUPABASE_URL="", SUPABASE_SERVICE_KEY="",
        RESEND_API_KEY="", EMAIL_FROM="rehearsal@example.com", NOTIFY_EMAIL="", GHL_API_KEY="", GHL_LOCATION_ID="",
        GHL_ENABLED="false", GHL_WEBHOOK_SECRET="", LEAD_DELIVERY_ENABLED="false", CUSTOMER_MESSAGES_ENABLED="false",
        PROPERTY_INQUIRY_REQUIRE_CONSENT="false", PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="", PAYPAL_WEBHOOK_ID="",
        TRANSACTION_DOCUMENT_BUCKET="")
    os.chdir(root)
    sys.path.insert(0, str(root))


def counters(legacy, guards):
    require(not legacy.EXTERNAL and not legacy.MOCK_CALLS and not guards.EXTERNAL_SOCKETS and "main" not in sys.modules,
            "no_provider_socket_main_required")
    return {"owned_pg_connections": len(guards.PG_CONNECTIONS), "loopback_socket_calls": len(guards.LOCAL_SOCKETS),
            "external_provider_attempts": 0, "mock_provider_calls": 0, "external_socket_attempts": 0, "main_imported": False}


def child(mode):
    global STAGE
    require(mode in CHILD_MODES, "fixed_child_mode_required")
    legacy, guards, catalog = helpers()
    database, url, marker = identity()
    root, label = (Path("/previous"), "production") if mode == "construct" else (Path("/application"), "application")
    verify_checkout(root, label)
    captured = StringIO()
    with ExitStack() as stack, redirect_stdout(captured), redirect_stderr(captured):
        for guard in (*legacy.provider_patches(), *guards.connection_guards(database)):
            stack.enter_context(guard)
        claim(catalog, database, marker, mode == "construct")
        configure(root, url)
        logging.disable(logging.CRITICAL)
        STAGE = "construct" if mode == "construct" else "managed_bootstrap" if mode == "bootstrap" else "upgrade"
        import bootstrap_db
        from alembic import command
        from alembic.config import Config
        if mode in {"construct", "bootstrap", "bootstrap_upgrade"}:
            bootstrap_db.main()
        if mode in {"construct", "upgrade", "bootstrap_upgrade"}:
            command.upgrade(Config("alembic.ini"), "head")
        seeded = None
        if mode == "construct":
            # Cold production process: no d7 User/Lead/new-column model can leak here.
            require(len(catalog.table_names(database)) == 99 and catalog.query(database,
                    "SELECT version_num FROM alembic_version") == [(OLD_HEAD,)], "actual_production_c4_99_required")
            retained = load(TOOLS.parent / "social-groups-native/records.py", "composed_retained_records")
            seeded = retained.seed_old()
            require(seeded == PLAN["expected_seed"], "exact_accepted_synthetic_seed_required")
        from database import Base, engine
        from config import settings
        require(not settings.lead_delivery_enabled and not settings.customer_messages_enabled and not settings.ghl_enabled
                and str(engine.url) == url, "actual_disabled_worker_owned_engine_required")
        inventory = len(Base.metadata.tables)
        require(inventory == (98 if mode == "construct" else 106), "exact_bootstrap_registered_model_inventory_required")
        # Explicit import adds omitted trade-contact models, never DDL/create_all.
        import models.trade_contact
        require(len(Base.metadata.tables) == (98 if mode == "construct" else 108), "exact_complete_model_inventory_required")
        engine.dispose()
        facts = counters(legacy, guards)
    require(len(captured.getvalue().encode()) <= 2 * 1024 * 1024, "bounded_cold_output_required")
    emit("CHILD", {"status": "PASS", "mode": mode, "source": PLAN["sources"][label]["commit"],
        "registered_models": inventory, "seed": seeded, **facts})


def cold(mode):
    result = subprocess.run(["/usr/local/bin/python", "-I", "-B", str(TOOLS / "worker.py"), mode],
        env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=240)
    require(len(result.stdout) <= 2 * 1024 * 1024, "bounded_cold_process_required")
    lines = result.stdout.decode("utf-8").splitlines()
    if result.returncode:
        # Finite fixed-source failure codes only; no captured SQL/row/trace text.
        require(len(lines) == 1 and lines[0].startswith("COMPOSED_MANAGED_STARTUP_FAILURE "), "cold_process_success_required")
        failure = json.loads(lines[0].split(" ", 1)[1])
        require(set(failure) == {"stage", "reason", "error_type"} and failure["stage"] in PHASES
                and failure["reason"] in failure_reasons(), "finite_cold_failure_required")
        raise Failure(failure["reason"])
    require(len(lines) == 1 and lines[0].startswith("COMPOSED_MANAGED_STARTUP_CHILD "), "one_finite_cold_result_required")
    value = json.loads(lines[0].split(" ", 1)[1])
    require(value["status"] == "PASS" and value["mode"] == mode and value["external_provider_attempts"] == 0
            and value["mock_provider_calls"] == 0 and value["external_socket_attempts"] == 0 and value["main_imported"] is False,
            "guarded_cold_result_required")
    emit("CHILD", value)
    return value


def failure_reasons():
    paths = [TOOLS / "worker.py", *(TOOLS.parent / p.removeprefix("ci/") for p in PLAN["helper_pins"] if p.endswith(".py"))]
    return {node.value for path in paths for node in ast.walk(ast.parse(path.read_bytes()))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            and re.fullmatch("[a-z0-9_]{1,120}_required", node.value)} | {"unexpected_exception"}


def security(legacy, catalog, database):
    result = legacy.security(catalog, database)
    result["relation_owners"] = catalog.query(database, """SELECT c.relname,c.relkind,c.relowner,c.relpersistence
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' ORDER BY c.relname,c.relkind""")
    result["namespace_names"] = catalog.query(database, "SELECT nspname FROM pg_namespace ORDER BY nspname")
    return result


def state(legacy, catalog, database, tables, columns=None):
    return {"rows": catalog.snapshot(database, tables, columns=columns), "catalog": catalog.catalog(database, tables),
            "security": security(legacy, catalog, database),
            "head": catalog.query(database, "SELECT version_num FROM alembic_version"),
            "start": catalog.query(database, "SELECT pg_postmaster_start_time()")}


def preserve_original(legacy, catalog, database, tables, before, columns):
    observed = state(legacy, catalog, database, tables, columns)
    require(observed["rows"] == before["rows"] and observed["start"] == before["start"]
            and observed["head"] == [(HEAD,)], "all_original_rows_sequences_start_preserved_required")
    definition = observed["catalog"]
    additions = PLAN["old_additions"]
    for section, position in (("columns", 1), ("constraints", 1), ("indexes", 1), ("triggers", 1)):
        allowed = {(table, name) for table, names in additions[section].items() for name in names}
        removed = [row for row in definition[section] if (row[0], row[position]) in allowed]
        require({(row[0], row[position]) for row in removed} == allowed and len(removed) == len(allowed),
                "exact_old_table_additive_inventory_required")
        definition[section] = [row for row in definition[section] if (row[0], row[position]) not in allowed]
    functions = set(PLAN["new_functions"])
    new = [row for row in definition["functions"] if row[0] in functions]
    require({(row[0], row[1]) for row in new} == {(name, "") for name in functions} and len(new) == 5,
            "exact_five_additive_functions_required")
    definition["functions"] = [row for row in definition["functions"] if row[0] not in functions]
    require(definition == before["catalog"], "all_original_catalog_definitions_preserved_required")
    access = observed["security"]
    access["functions"] = [row for row in access["functions"] if row[0] not in functions]
    types = set(PLAN["new_tables"]) | {"_" + name for name in PLAN["new_tables"]}
    access["types"] = [row for row in access["types"] if row[0] not in types]
    old_relation_names = {row[0] for row in before["security"]["relation_owners"]}
    access["relation_owners"] = [row for row in access["relation_owners"] if row[0] in old_relation_names]
    require(access == before["security"], "old_owners_roles_default_acl_security_preserved_required")


def private_additions(catalog, database, old_tables, old_columns):
    new_tables = tuple(sorted(PLAN["new_tables"]))
    require(catalog.table_names(database) == tuple(sorted((*old_tables, *new_tables)))
            and len(catalog.table_names(database)) == 109, "exact_composed109_table_inventory_required")
    observed = catalog.catalog(database, new_tables)
    require(observed["rls"] == [(name, True, False) for name in new_tables] and not observed["policies"]
            and not [row for row in observed["acl"] if row[1] in {"PUBLIC", "anon", "authenticated", "service_role"}],
            "all_ten_private_rls_no_policies_grants_required")
    for name, spec in PLAN["new_tables"].items():
        for section, position in (("columns", 1), ("constraints", 1), ("indexes", 1), ("triggers", 1)):
            require(sorted(row[position] for row in observed[section] if row[0] == name) == sorted(spec[section]),
                    "exact_source_bound_new_table_objects_required")
        require(all(row[2] == "O" for row in observed["triggers"] if row[0] == name), "enabled_private_trigger_required")
        require(catalog.query(database, 'SELECT count(*) FROM public.' + name) == [(0,)], "no_new_history_or_outbox_rows_required")
    owner_rows = catalog.query(database, """SELECT c.relname,pg_get_userbyid(c.relowner) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relkind='r' AND c.relname=ANY(%s) ORDER BY c.relname""", (list(new_tables),))
    require(owner_rows == [(name, "postgres") for name in new_tables], "private_table_owner_required")
    functions = PLAN["new_functions"]
    grants = catalog.query(database, """SELECT p.proname,coalesce(r.rolname,'PUBLIC'),a.privilege_type
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        CROSS JOIN LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a LEFT JOIN pg_roles r ON r.oid=a.grantee
        WHERE n.nspname='public' AND p.proname=ANY(%s) AND (a.grantee=0 OR r.rolname IN ('anon','authenticated','service_role'))""", (functions,))
    require(not grants, "five_new_function_execute_grants_absent_required")
    function_owners = catalog.query(database, """SELECT p.proname,pg_get_userbyid(p.proowner),p.prosecdef
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname=ANY(%s) ORDER BY p.proname""", (functions,))
    require(function_owners == [(name, "postgres", False) for name in sorted(functions)],
            "five_private_invoker_function_owners_required")
    new_types = catalog.query(database, """SELECT t.typname FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
        WHERE n.nspname='public' AND t.typname=ANY(%s) ORDER BY t.typname""", (sorted((*new_tables, *("_"+n for n in new_tables))),))
    require(new_types == [(name,) for name in sorted((*new_tables, *("_"+n for n in new_tables)))], "exact_twenty_additive_row_types_required")
    columns = catalog.catalog(database, old_tables)["columns"]
    wanted = {
        ("social_network_profiles", "avatar_media_id"): ("uuid", False, None),
        ("social_network_profiles", "cover_media_id"): ("uuid", False, None),
        ("network_media", "profile_user_id"): ("uuid", False, None),
        ("network_media", "profile_kind"): ("text", False, None),
        ("users", "signup_interests"): ("jsonb", True, "'[]'::jsonb"),
        ("pending_users", "signup_interests"): ("jsonb", True, "'[]'::jsonb"),
        ("leads", "viewing_request"): ("jsonb", False, None),
    }
    require({(r[0], r[1]): r[2:] for r in columns if (r[0], r[1]) in wanted} == wanted,
            "exact_seven_column_types_defaults_nullability_required")
    for table, names in PLAN["old_additions"]["columns"].items():
        for name in names:
            test = name + " <> '[]'::jsonb" if name == "signup_interests" else name + " IS NOT NULL"
            require(catalog.query(database, "SELECT count(*) FROM public." + table + " WHERE " + test) == [(0,)],
                    "no_backfill_or_profile_account_photo_copy_required")
    # Every public relation must be an original object, a finite new table/index,
    # or the one explicit old-table index. No extra views/sequences/relations.
    expected = set(old_columns)
    for table, spec in PLAN["new_tables"].items():
        expected.add(table)
        expected.update(spec["indexes"])
    expected.add("ix_network_media_profile_user")
    actual = catalog.query(database, """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' ORDER BY c.relname""")
    require({row[0] for row in actual} == expected and len(actual) == len(expected), "exact_all_public_relation_objects_required")


def composed():
    global STAGE
    legacy, guards, catalog = helpers()
    database, url, marker = identity(True)
    verify_checkout(Path("/previous"), "production")
    verify_checkout(Path("/application"), "application")
    children = []
    with ExitStack() as stack:
        for guard in (*legacy.provider_patches(), *guards.connection_guards(database)):
            stack.enter_context(guard)
        STAGE = "claim"
        claim(catalog, database, marker, True)
        STAGE = "construct"
        children.append(cold("construct"))
        tables = catalog.table_names(database)
        require(len(tables) == 99, "genuine_original99_inventory_required")
        before = state(legacy, catalog, database, tables)
        columns = {table: [row[1] for row in before["catalog"]["columns"] if row[0] == table] for table in tables}
        STAGE = "managed_bootstrap"
        children.append(cold("bootstrap"))
        require(state(legacy, catalog, database, tables) == before, "managed_c4_bootstrap_full_noop_required")
        STAGE = "upgrade"
        children.append(cold("upgrade"))
        STAGE = "preservation"
        preserve_original(legacy, catalog, database, tables, before, columns)
        STAGE = "privacy"
        relation_names = [row[0] for row in before["security"]["relation_owners"]]
        private_additions(catalog, database, tables, relation_names)
        all_tables = catalog.table_names(database)
        final = state(legacy, catalog, database, all_tables)
        STAGE = "repeat_startup"
        children.append(cold("bootstrap_upgrade"))
        require(state(legacy, catalog, database, all_tables) == final, "managed_full_head_repeat_full_noop_required")
        facts = counters(legacy, guards)
    require(len(children) == 4 and children[0]["seed"] == PLAN["expected_seed"]
            and all(row["seed"] is None for row in children[1:]), "one_seed_four_cold_startups_required")
    emit("RESULT", {"status": "PASS", "case": PLAN["case"], "tests": 1, "old_tables": 99, "current_tables": 109,
        "old_head": OLD_HEAD, "current_head": HEAD, "actual_pending_revisions": 5, "new_private_tables": 10,
        "new_old_columns": 7, "new_old_constraints": 8, "new_functions": 5, "cold_processes": 4,
        "genuine_production_constructor": True, "managed_c4_bootstrap_full_noop": True,
        "original99_rows_sequences_catalog_security_preserved": True, "explicit_additive_object_inventory": True,
        "no_backfill_new_jobs_or_history": True, "all_private_rls_no_client_grants": True,
        "managed_head_startup_full_noop": True, "database_left_for_marker_guarded_host_removal": True,
        "old_suites_replayed": 0, "production_mutation_claim": False, "restore_claim": False,
        **facts})


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2 and sys.argv[1] in CHILD_MODES | {"composed"}, "one_fixed_mode_required")
        child(sys.argv[1]) if sys.argv[1] in CHILD_MODES else composed()
    except Exception as exc:
        reason = str(exc) if str(exc) in failure_reasons() else "unexpected_exception"
        emit("FAILURE", {"stage": STAGE if STAGE in PHASES else "source", "reason": reason,
            "error_type": type(exc).__name__ if type(exc).__name__ in {"Failure", "AssertionError", "RuntimeError", "ValueError", "TypeError", "KeyError", "TimeoutExpired", "OperationalError", "ProgrammingError", "IntegrityError"} else "other"})
        raise SystemExit(1) from None
