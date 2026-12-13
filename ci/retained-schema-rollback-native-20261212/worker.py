"""One cold retained-schema rollback seam; synthetic marked PostgreSQL only."""
import ast
from contextlib import ExitStack, closing, redirect_stdout, redirect_stderr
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
from uuid import UUID

TOOLS = Path(__file__).resolve().parent
PLAN = json.loads((TOOLS / "PLAN.json").read_bytes())
STAGE = "source"
PHASES = {"source", "claim", "construct", "seed_signup", "seed_visuals", "seed_inbox", "seed_assignment", "seed_assistant", "sentinels", "rollback", "preservation"}
CHILD_MODES = {"construct", "rollback"}
HEAD = "fb12c7d8e111"


class Failure(RuntimeError):
    pass


def require(value, reason):
    if not value:
        raise Failure(reason)


def emit(kind, value):
    print("RETAINED_SCHEMA_ROLLBACK_" + kind + " " + json.dumps(value, sort_keys=True, separators=(",", ":")), flush=True)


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
    legacy = load(TOOLS.parent / "assignment-notifications-native/verify.py", "rollback_accepted_security")
    guards = load(TOOLS.parent / "internal-assistant-actions-native-20261207/verify.py", "rollback_accepted_guards")
    catalog = load(TOOLS.parent / "social-groups-native/catalog.py", "catalog")
    legacy.inventory()
    return legacy, guards, catalog


def identity():
    nonce = os.environ.get("ILDR_BROWSER_CI_NONCE", "")
    require(sys.platform == "linux" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_REPOSITORY") == "ilovedrrealty/realty-api"
            and re.fullmatch("[a-f0-9]{32}", nonce)
            and {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}, "hosted_nonce_loopback_required")
    database = "ildr_rollback_ci_" + nonce
    return database, "postgresql+psycopg2://postgres@127.0.0.1:55449/" + database, "ildr-retained-schema-rollback-ci:" + nonce


def claim(catalog, database, marker, fresh):
    rows = catalog.query(database, """SELECT current_database(),host(inet_server_addr()),inet_server_port(),
        current_setting('server_version_num')::int,shobj_description(oid,'pg_database'),
        NOT EXISTS(SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public'),
        NOT EXISTS(SELECT FROM pg_namespace WHERE nspname NOT IN ('public','information_schema') AND nspname NOT LIKE 'pg_%%')
        FROM pg_database WHERE datname=current_database()""")
    require(len(rows) == 1 and rows[0][:5] == (database, "127.0.0.1", 55449, 170006, marker)
            and rows[0][6] is True and (not fresh or rows[0][5] is True), "marked_exact_database_required")


def verify_checkout(root, label):
    require(root in (Path("/fallback"), Path("/application")) and root.resolve(strict=True) == root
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
    root = Path("/fallback")
    verify_checkout(root, "fallback")
    captured = StringIO()
    with ExitStack() as stack, redirect_stdout(captured), redirect_stderr(captured):
        for guard in (*legacy.provider_patches(), *guards.connection_guards(database)):
            stack.enter_context(guard)
        claim(catalog, database, marker, mode == "construct")
        configure(root, url)
        logging.disable(logging.CRITICAL)
        STAGE = mode
        import bootstrap_db
        from alembic import command
        from alembic.config import Config
        # These are the exact unchanged production Docker command's two setup steps.
        bootstrap_db.main()
        command.upgrade(Config("alembic.ini"), "head")
        require(len(catalog.table_names(database)) == 109 and catalog.query(database,
                "SELECT version_num FROM alembic_version") == [(HEAD,)], "actual_retained109_head_required")
        seeded = None
        if mode == "construct":
            retained = load(TOOLS.parent / "social-groups-native/records.py", "rollback_retained_records")
            seeded = retained.seed_old()
            require(seeded == PLAN["expected_seed"], "exact_accepted_synthetic_seed_required")
        from database import Base, engine
        from config import settings
        require(not settings.lead_delivery_enabled and not settings.customer_messages_enabled and not settings.ghl_enabled
                and str(engine.url) == url, "actual_disabled_worker_owned_engine_required")
        import models.trade_contact  # Complete old mapped registry after actual startup.
        inventory = len(Base.metadata.tables)
        require(inventory == 98, "exact_old_business_model_inventory_required")
        require(len(Base.metadata.tables) == 98, "exact_old_complete_model_inventory_required")
        engine.dispose()
        facts = counters(legacy, guards)
    require(len(captured.getvalue().encode()) <= 2 * 1024 * 1024, "bounded_cold_output_required")
    emit("CHILD", {"status": "PASS", "mode": mode, "source": PLAN["sources"]["fallback"]["commit"],
        "registered_models": inventory, "seed": seeded, **facts})


def cold(mode):
    result = subprocess.run(["/usr/local/bin/python", "-I", "-B", str(TOOLS / "worker.py"), mode],
        env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=240)
    require(len(result.stdout) <= 2 * 1024 * 1024, "bounded_cold_process_required")
    lines = result.stdout.decode("utf-8").splitlines()
    if result.returncode:
        require(len(lines) == 1 and lines[0].startswith("RETAINED_SCHEMA_ROLLBACK_FAILURE "), "cold_process_success_required")
        failure = json.loads(lines[0].split(" ", 1)[1])
        require(set(failure) == {"stage", "reason", "error_type", "sqlstate"} and failure["stage"] in PHASES
                and failure["reason"] in failure_reasons(), "finite_cold_failure_required")
        raise Failure(failure["reason"])
    require(len(lines) == 1 and lines[0].startswith("RETAINED_SCHEMA_ROLLBACK_CHILD "), "one_finite_cold_result_required")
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
    result["relation_owners"] = catalog.query(database, """SELECT c.relname,c.relkind,c.relowner,c.relpersistence,c.relacl::text
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' ORDER BY c.relname,c.relkind""")
    result["namespace_names"] = catalog.query(database, "SELECT nspname FROM pg_namespace ORDER BY nspname")
    result["role_memberships"] = catalog.query(database, "SELECT roleid,member,grantor,admin_option,inherit_option,set_option FROM pg_auth_members ORDER BY 1,2,3")
    return result


def state(legacy, catalog, database, tables):
    return {"rows": catalog.snapshot(database, tables), "catalog": catalog.catalog(database, tables),
            "security": security(legacy, catalog, database), "head": catalog.query(database, "SELECT version_num FROM alembic_version"),
            "start": catalog.query(database, "SELECT pg_postmaster_start_time()")}


def seed_new(catalog, database):
    global STAGE
    ids = {name: str(UUID(int=value)) for name, value in {"admin":101,"owner":102,"buyer":103,"realtor":104,"listing":201,"lead":301,
        "pending":9001,"avatar":9002,"cover":9003,"conversation":9101,"request":9102,"entry":9103,"audit":9104,
        "assignment":9201,"assignment_request":9202,"notice":9203,"action":9301,"action_request":9302}.items()}
    from psycopg2.extras import Json
    stamp = "2025-01-01T00:00:00+00:00"
    with closing(catalog.connection(database)) as db, db, db.cursor() as cur:
        STAGE = "seed_signup"
        cur.execute("UPDATE users SET signup_interests=%s WHERE id=%s", (Json(["owner","investor"]),ids["owner"]))
        cur.execute("UPDATE users SET signup_interests=%s WHERE id=%s", (Json(["buyer","renter"]),ids["buyer"]))
        cur.execute("INSERT INTO pending_users(id,email,password_hash,display_name,expires_at,created_at,signup_interests) VALUES(%s,'synthetic-pending@example.com','synthetic-no-login','Synthetic pending owner','2035-01-01T00:00:00Z',%s,%s)", (ids["pending"],stamp,Json(["professional","owner"])))
        cur.execute("UPDATE leads SET viewing_request=%s WHERE id=%s", (Json({"mode":"in_person","sentinel":"retained-viewing"}),ids["lead"]))
        STAGE = "seed_visuals"
        for key in ("avatar","cover"):
            cur.execute("INSERT INTO network_media(id,uploader_id,object_key,sha256,byte_count,width,height,created_at,profile_user_id,profile_kind) VALUES(%s,%s,%s,%s,256,16,16,%s,%s,%s)", (ids[key],ids["owner"],"synthetic/rollback/"+key+".webp","a"*64,stamp,ids["owner"],key))
        cur.execute("INSERT INTO social_network_profiles(user_id,display_name,bio,status_text,visibility,wall_policy,comments_enabled,version,avatar_media_id,cover_media_id) VALUES(%s,'Synthetic retained private profile','Synthetic private biography','Synthetic private status','private','own_only',true,1,%s,%s)", (ids["owner"],ids["avatar"],ids["cover"]))
        STAGE = "seed_inbox"
        cur.execute("INSERT INTO inbox_preferences(user_id,visibility,version) VALUES(%s,'private',1)", (ids["owner"],))
        cur.execute("INSERT INTO inbox_blocks(blocker_id,blocked_id,created_at) VALUES(%s,%s,%s)", (ids["owner"],ids["realtor"],stamp))
        cur.execute("INSERT INTO inbox_conversations(id,user_low_id,user_high_id,created_by_id,brokerage_subject_id,policy_version,last_sequence,created_at,last_entry_at) VALUES(%s,%s,%s,%s,%s,'native-inbox-v1',1,%s,%s)", (ids["conversation"],ids["owner"],ids["buyer"],ids["owner"],ids["buyer"],stamp,stamp))
        cur.execute("INSERT INTO inbox_commands(actor_id,submission_id,action,payload_sha256,target_id,conversation_id,created_at) VALUES(%s,%s,'entry_created',%s,%s,%s,%s)", (ids["owner"],ids["request"],"a"*64,ids["entry"],ids["conversation"],stamp))
        cur.execute("INSERT INTO inbox_entries(id,conversation_id,sequence,author_id,submission_id,author_role,kind,body,created_at) VALUES(%s,%s,1,%s,%s,'owner','message','Synthetic retained private inbox entry',%s)", (ids["entry"],ids["conversation"],ids["owner"],ids["request"],stamp))
        cur.execute("INSERT INTO inbox_audit(id,actor_id,submission_id,actor_role,policy_version,action,target_id,conversation_id,result_sequence,created_at) VALUES(%s,%s,%s,'owner','native-inbox-v1','entry_created',%s,%s,1,%s)", (ids["audit"],ids["owner"],ids["request"],ids["entry"],ids["conversation"],stamp))
        cur.execute("INSERT INTO inbox_read_states(conversation_id,user_id,last_read_sequence,updated_at) VALUES(%s,%s,1,%s)", (ids["conversation"],ids["buyer"],stamp))
        STAGE = "seed_assignment"
        cur.execute("INSERT INTO assignment_events(id,source_kind,lead_id,actor_id,request_id,request_sha256,agent_id,cycle,action,created_at) VALUES(%s,'lead',%s,%s,%s,%s,%s,1,'assigned',%s)", (ids["assignment"],ids["lead"],ids["admin"],ids["assignment_request"],"a"*64,ids["realtor"],stamp))
        cur.execute("INSERT INTO assignment_email_jobs(id,event_id,kind,recipient_user_id,payload,payload_sha256,status,attempt_count,attempted_at,accepted_at,outcome_uncertain,provider_id,created_at,updated_at) VALUES(%s,%s,'lead_assigned_agent',%s,%s,%s,'accepted',1,%s,%s,false,'synthetic-existing-provider',%s,%s)", (ids["notice"],ids["assignment"],ids["realtor"],Json({"synthetic":"retained"}),"a"*64,stamp,stamp,stamp,stamp))
        STAGE = "seed_assistant"
        cur.execute("INSERT INTO internal_assistant_actions(id,actor_id,actor_role,session_sha256,request_id,intent_sha256,action,target_id,target_sha256,payload,payload_sha256,preview,preview_sha256,state,created_at,expires_at) VALUES(%s,%s,'admin',%s,%s,%s,'listing.edit',%s,%s,%s,%s,%s,%s,'pending',%s,'2025-01-01T00:05:00Z')", (ids["action"],ids["admin"],"a"*64,ids["action_request"],"b"*64,ids["listing"],"c"*64,Json({"synthetic":"retained"}),"d"*64,Json({"synthetic":"retained-preview"}),"e"*64,stamp))


def sentinel_counts(catalog, database):
    new = tuple(sorted(PLAN["new_tables"]))
    counts = {name: catalog.query(database, "SELECT count(*) FROM public." + name)[0][0] for name in new}
    require(counts == {name:1 for name in new}, "all_ten_nonempty_retained_tables_required")
    fields = catalog.query(database, """SELECT
        (SELECT count(*) FROM users WHERE signup_interests<>'[]'::jsonb),
        (SELECT count(*) FROM pending_users WHERE signup_interests<>'[]'::jsonb),
        (SELECT count(*) FROM leads WHERE viewing_request IS NOT NULL),
        (SELECT count(*) FROM social_network_profiles WHERE avatar_media_id IS NOT NULL AND cover_media_id IS NOT NULL),
        (SELECT count(*) FROM network_media WHERE profile_user_id IS NOT NULL AND profile_kind IN ('avatar','cover')),
        (SELECT count(*) FROM assignment_email_jobs WHERE status='accepted' AND attempt_count=1),
        (SELECT count(*) FROM internal_assistant_actions WHERE state='pending')""")
    require(fields == [(2,1,1,1,2,1,1)], "exact_nondefault_new_field_sentinels_required")
    private = catalog.catalog(database, new)
    require(private["rls"] == [(name,True,False) for name in new] and not private["policies"]
            and not [row for row in private["acl"] if row[1] in {"PUBLIC","anon","authenticated","service_role"}], "private_sentinel_tables_no_client_grants_required")
    return {"private_tables_nonempty":10,"private_rows":10,"users_with_interests":2,"pending_with_interests":1,"viewing_leads":1,
            "selected_visual_profiles":1,"profile_media":2,"accepted_assignment_jobs":1,"pending_assistant_actions":1}


def rollback_case():
    global STAGE
    legacy, guards, catalog = helpers()
    database, url, marker = identity()
    verify_checkout(Path("/fallback"), "fallback")
    verify_checkout(Path("/application"), "application")
    with ExitStack() as stack:
        for guard in (*legacy.provider_patches(), *guards.connection_guards(database)):
            stack.enter_context(guard)
        STAGE = "claim"
        claim(catalog, database, marker, True)
        STAGE = "construct"
        constructed = cold("construct")
        tables = catalog.table_names(database)
        require(len(tables) == 109 and set(PLAN["new_tables"]).issubset(tables), "exact_retained109_inventory_required")
        seed_new(catalog, database)
        STAGE = "sentinels"
        seeded = sentinel_counts(catalog, database)
        before = state(legacy, catalog, database, tables)
        require(before["head"] == [(HEAD,)], "baseline_head_exact_required")
        STAGE = "rollback"
        rolled = cold("rollback")
        STAGE = "preservation"
        require(catalog.table_names(database) == tables and state(legacy, catalog, database, tables) == before,
                "all109_rows_sequences_catalog_security_exact_noop_required")
        require(sentinel_counts(catalog, database) == seeded and constructed["seed"] == PLAN["expected_seed"] and rolled["seed"] is None,
                "all_retained_sentinels_after_cold_rollback_required")
        facts = counters(legacy, guards)
    emit("RESULT", {"status":"PASS","case":PLAN["case"],"tests":1,"current_tables":109,"current_head":HEAD,
        "cold_processes":2,"original_business_models":98,"unchanged_original_source_paths":360,"retained_migration_files":5,
        "already_upgraded_before_rollback":True,"actual_bootstrap_and_alembic_executed":True,
        "all109_rows_sequences_catalog_security_exact_noop":True,"private_rls_no_client_grants_preserved":True,
        "all_sentinels_preserved":True,"sentinels":seeded,"old_suites_replayed":0,
        "database_left_for_marker_guarded_host_removal":True,"production_mutation_claim":False,"restore_claim":False,**facts})


if __name__ == "__main__":
    try:
        require(len(sys.argv)==2 and sys.argv[1] in CHILD_MODES|{"case"}, "one_fixed_mode_required")
        child(sys.argv[1]) if sys.argv[1] in CHILD_MODES else rollback_case()
    except Exception as exc:
        reason = str(exc) if str(exc) in failure_reasons() else "unexpected_exception"
        kind = type(exc).__name__ if type(exc).__name__ in {"Failure","AssertionError","RuntimeError","ValueError","TypeError","KeyError","TimeoutExpired","OperationalError","ProgrammingError","IntegrityError"} else "other"
        sqlstate = getattr(getattr(exc,"orig",exc),"pgcode",None)
        sqlstate = sqlstate if isinstance(sqlstate,str) and re.fullmatch("[A-Z0-9]{5}",sqlstate) else None
        emit("FAILURE", {"stage":STAGE if STAGE in PHASES else "source","reason":reason,"error_type":kind,"sqlstate":sqlstate})
        raise SystemExit(1) from None
