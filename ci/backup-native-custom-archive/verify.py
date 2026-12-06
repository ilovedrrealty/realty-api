"""Owned native custom-archive client; no Docker, production capture or app."""
import ast
from contextlib import closing, redirect_stdout
from hashlib import sha256
from importlib import metadata, util
import io
import json
import os
from pathlib import Path
import re
import socket
import sys
import time
from types import ModuleType
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parent
CI = TOOLS.parent
OPS = CI.parent
PLAN = json.loads((TOOLS / "PLAN.json").read_bytes())
STAGE = "source"
EXTERNAL = []
PG_CONNECTIONS = []
SCHEMAS = ("public", "storage", "extensions", "owned_archive_probe")
OWNER, READER = "ildr_archive_owner", "ildr_archive_reader"
DEADLINE = time.monotonic() + 480
PROTOCOL = None


class ArchiveRefused(ValueError):
    pass


def require(value, reason):
    if not value:
        raise ArchiveRefused(reason)


def emit(kind, value):
    print("OWNED_NATIVE_ARCHIVE_" + kind + " " + json.dumps(value, separators=(",", ":"), sort_keys=True), flush=True)


def load(path, name):
    spec = util.spec_from_file_location(name, path)
    module = util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def source(path):
    require(path.is_file() and not path.is_symlink() and os.statvfs(path).f_flag & os.ST_RDONLY,
            "readonly_source_required")
    return path.read_bytes()


def selected(raw, names, namespace, expected):
    nodes = [n for n in ast.parse(raw).body if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names]
    require({n.name for n in nodes} == set(names), "complete_selected_AST_required")
    require({n.name: sha256(ast.dump(n, include_attributes=False).encode()).hexdigest() for n in nodes} == expected,
            "exact_selected_AST_required")
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "<exact-owned-fixture-AST>", "exec"), namespace)


def owned_connection(database):
    require(database in DATABASES | {"postgres"}, "fixed_owned_database_required")
    return psycopg2.connect(host="127.0.0.1", port=55449, dbname=database, user="postgres", password="",
        connect_timeout=4, options="-cstatement_timeout=60000 -clock_timeout=1000 -cidle_in_transaction_session_timeout=30000 -cwork_mem=1MB -csearch_path=pg_catalog")


def query(database, statement, parameters=()):
    with closing(owned_connection(database)) as db, db.cursor() as cursor:
        cursor.execute(statement, parameters)
        return cursor.fetchall()


def connection_guards():
    actual = psycopg2.connect
    from psycopg2.extensions import parse_dsn
    def connect(dsn=None, *args, **kwargs):
        values = dict(parse_dsn(dsn or "")); values.update({k: v for k, v in kwargs.items() if k not in {"connection_factory", "cursor_factory"}})
        good = (values.get("host") == "127.0.0.1" and str(values.get("port")) == "55449"
                and values.get("dbname", values.get("database")) in DATABASES | {"postgres"}
                and values.get("user") == "postgres" and values.get("password") == ""
                and not values.get("service") and not values.get("hostaddr"))
        if not good:
            EXTERNAL.append(1)
        require(good, "only_fixed_loopback_PG_required")
        connection = actual(dsn, *args, **kwargs)
        PG_CONNECTIONS.append(1)
        return connection
    def refused(*_args, **_kwargs):
        EXTERNAL.append(1)
        raise ArchiveRefused("external_socket_refused_required")
    # libpq's only connections are validated above; no Python HTTP/socket route is needed.
    return (patch.object(psycopg2, "connect", connect), patch.object(socket.socket, "connect", refused),
            patch.object(socket.socket, "connect_ex", refused), patch.object(socket, "create_connection", refused),
            patch.object(socket, "getaddrinfo", refused))


def identity():
    require(sys.platform == "linux" and sys.version_info[:2] == (3, 11), "fixed_linux_python_required")
    require(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_REPOSITORY") == "ilovedrrealty/realty-api",
            "fixed_hosted_repository_required")
    nonce = os.environ.get("ILDR_ARCHIVE_NONCE", "")
    require(re.fullmatch("[a-f0-9]{32}", nonce), "owned_nonce_required")
    require({p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}, "loopback_only_required")
    require(TOOLS.resolve(strict=True) == TOOLS and os.statvfs(TOOLS).f_flag & os.ST_RDONLY,
            "readonly_client_tools_required")
    require(metadata.version("cryptography") == "50.0.2" and metadata.version("psycopg2-binary") == "2.9.9",
            "accepted_crypto_PG_versions_required")
    require(OPS == Path('/owned-sources') and OPS.resolve(strict=True) == OPS,
            "fixed_readonly_source_root_required")
    for relative, digest in PLAN["inherited_pins"].items():
        path = OPS / relative
        require(path.resolve().is_relative_to(OPS) and relative.startswith(('ci/', '.github/'))
                and sha256(source(path)).hexdigest() == digest, "all_inherited_sources_exact_required")
    bundle_raw = source(TOOLS / "frozen-archive-sources.json")
    require(len(bundle_raw) == PLAN["archive_source_bundle"]["bytes"]
            and sha256(bundle_raw).hexdigest() == PLAN["archive_source_bundle"]["sha256"], "exact_archive_source_bundle_required")
    bundle = json.loads(bundle_raw)
    require(bundle["schema"] == "owned_native_archive_exact_source_v1" and set(bundle["files"]) == {"owner-backup-and-restore.py", "setup-encrypted-backups.py"},
            "fixed_two_archive_sources_required")
    modules = {}
    for name, value in bundle["files"].items():
        raw = value["source"].encode()
        want = PLAN["archive_source_bundle"]["sources"][name]
        require(len(raw) == want["bytes"] == value["bytes"] and sha256(raw).hexdigest() == want["sha256"] == value["sha256"],
                "unchanged_original_archive_source_required")
        module = ModuleType("owned_frozen_" + name.replace("-", "_").removesuffix(".py"))
        module.__file__ = "/owned-sources/ci/backup-native-custom-archive/frozen/" + name
        # Both exact sources guard their CLI entrypoint; no capture/restore/main is called.
        exec(compile(raw, module.__file__, "exec"), module.__dict__)
        modules[name] = module
    return nonce, modules["owner-backup-and-restore.py"], modules["setup-encrypted-backups.py"]


def fixture(source_db):
    global STAGE
    STAGE = "profile"
    native_path = "ci/backup-query-v4-native/verify-native.py"
    raw = source(CI / native_path.removeprefix("ci/"))
    namespace = {"__name__": "owned_exact_fixture", "closing": closing, "sha256": sha256, "json": json, "re": re,
                 "psycopg2": psycopg2, "sql": sql, "connect": owned_connection, "first_sqlstate": "unavailable"}
    selected(raw, PLAN["selected_fixture_ASTs"][native_path], namespace, PLAN["selected_fixture_ASTs"][native_path])
    function = next(n for n in ast.parse(raw).body if isinstance(n, ast.FunctionDef) and n.name == "create_fixture")
    blocks = [n for n in function.body if isinstance(n, ast.With)]
    seeds = [n for n in function.body if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
             and isinstance(n.value.func, ast.Name) and n.value.func.id in {"seed_trade", "seed_storage"}]
    require(len(blocks) == len(seeds) == 2, "exact_fixture_initialization_shape_required")
    body = [blocks[1], *seeds]
    require(sha256(ast.dump(ast.Module(body=body, type_ignores=[]), include_attributes=False).encode()).hexdigest()
            == PLAN["initialization_statement_AST_SHA256"], "exact_fixture_initialization_AST_required")
    args = ast.arguments(posonlyargs=[], args=[ast.arg(arg="database"), ast.arg(arg="names")],
        vararg=None, kwonlyargs=[], kw_defaults=[], kwarg=None, defaults=[])
    initialized = ast.fix_missing_locations(ast.Module(body=[ast.FunctionDef(name="initialize_owned",
        args=args, body=body, decorator_list=[])], type_ignores=[]))
    exec(compile(initialized, "<exact-existing-fixture-initialization>", "exec"), namespace)
    native = ModuleType("owned_exact_fixture")
    native.__dict__.update(namespace)
    names = PLAN["current_profile"]["tables"]
    require(len(names) == len(set(names)) == 99 and names == sorted(names), "exact99_names_required")
    namespace["initialize_owned"](source_db, names)
    namespace["seed_trade"](source_db, 5633, 5640, (9317650, 8743189))
    namespace["seed_storage"](source_db, 34315)
    path = "ci/backup-current-pressure-native/verify-native.py"
    pressure_plan = json.loads(source(CI / "backup-current-pressure-native/PLAN.json"))
    require(sha256(source(CI / "backup-current-pressure-native/PLAN.json")).hexdigest() == PLAN["current_profile"]["sha256"],
            "exact_current_numeric_plan_required")
    values = {"__name__": "owned_exact_pressure", "closing": closing, "sha256": sha256, "json": json, "re": re,
              "PLAN": pressure_plan, "OBSERVED": None}
    selected(source(CI / path.removeprefix("ci/")), PLAN["selected_fixture_ASTs"][path], values, PLAN["selected_fixture_ASTs"][path])
    values["seed_public"](native, source_db)
    values["seed_inventory"](native, source_db)
    with redirect_stdout(io.StringIO()):
        values["record_profile"](native, source_db)
    profile = values["OBSERVED"]
    require(type(profile) is dict and profile["production_capture_authority"] is False, "complete_current_numeric_profile_required")
    return profile


def probe(source_db):
    with closing(owned_connection(source_db)) as db, db.cursor() as cursor:
        cursor.execute("""CREATE SCHEMA owned_archive_probe AUTHORIZATION ildr_archive_owner;
          CREATE SEQUENCE owned_archive_probe.marker_sequence START 17 INCREMENT 5;
          ALTER SEQUENCE owned_archive_probe.marker_sequence OWNER TO ildr_archive_owner;
          SELECT nextval('owned_archive_probe.marker_sequence');
          CREATE TABLE owned_archive_probe.snapshot_marker(id integer PRIMARY KEY,
            value text NOT NULL,CONSTRAINT positive_probe CHECK(id>0));
          ALTER TABLE owned_archive_probe.snapshot_marker OWNER TO ildr_archive_owner;
          INSERT INTO owned_archive_probe.snapshot_marker VALUES(1,'before'),(2,'private');
          ALTER TABLE owned_archive_probe.snapshot_marker ENABLE ROW LEVEL SECURITY;
          ALTER TABLE owned_archive_probe.snapshot_marker FORCE ROW LEVEL SECURITY;
          CREATE POLICY visible_probe ON owned_archive_probe.snapshot_marker
            FOR SELECT TO ildr_archive_reader USING(id=1);
          GRANT USAGE ON SCHEMA owned_archive_probe TO ildr_archive_reader;
          GRANT SELECT ON owned_archive_probe.snapshot_marker TO ildr_archive_reader;
          CREATE FUNCTION owned_archive_probe.read_marker() RETURNS text LANGUAGE sql
            SECURITY INVOKER STABLE SET search_path=pg_catalog,owned_archive_probe
            AS 'SELECT value FROM owned_archive_probe.snapshot_marker WHERE id=1';
          ALTER FUNCTION owned_archive_probe.read_marker() OWNER TO ildr_archive_owner;
          REVOKE ALL ON FUNCTION owned_archive_probe.read_marker() FROM PUBLIC;
          GRANT EXECUTE ON FUNCTION owned_archive_probe.read_marker() TO ildr_archive_reader""")
        db.commit()


def reader_probe(database, expected):
    with closing(owned_connection(database)) as db, db.cursor() as cursor:
        cursor.execute("SET LOCAL ROLE ildr_archive_reader")
        cursor.execute("SELECT id,value FROM owned_archive_probe.snapshot_marker ORDER BY id")
        require(cursor.fetchall() == [(1, expected)], "actual_RLS_reader_projection_required")
        cursor.execute("SELECT owned_archive_probe.read_marker()")
        require(cursor.fetchall() == [(expected,)], "actual_invoker_function_permission_required")
        cursor.execute("SELECT has_table_privilege(current_user,'owned_archive_probe.snapshot_marker','UPDATE')")
        require(cursor.fetchall() == [(False,)], "reader_write_permission_absent_required")


def frame_hash(rows):
    digest = sha256(); count = 0
    for row in rows:
        data = row[0].encode("utf-8")
        require(len(data) <= PLAN["runtime"]["max_row_bytes"], "bounded_canonical_row_required")
        digest.update(len(data).to_bytes(8, "big")); digest.update(data); count += 1
    return {"rows": count, "sha256": digest.hexdigest()}


def canonical_rows(db, schema, table):
    name = "owned_archive_rows"
    with db.cursor(name=name) as cursor:
        cursor.itersize = 1
        cursor.execute(sql.SQL("SELECT row_text FROM (SELECT to_jsonb(t)::text row_text FROM {} t) q ORDER BY row_text COLLATE \"C\"").format(sql.Identifier(schema, table)))
        return frame_hash(cursor)


def wait(bridge, name, phase, keeper=None):
    while time.monotonic() < DEADLINE:
        if bridge.path(name).exists():
            return bridge.read(name, phase)
        if keeper is not None:
            with keeper.cursor() as cursor:
                cursor.execute("SELECT 1")
        time.sleep(0.1)
    raise ArchiveRefused("bounded_handoff_deadline_required")


CATALOG_QUERIES = {
    "schemas": "SELECT nspname,pg_get_userbyid(nspowner),nspacl IS NULL FROM pg_namespace WHERE nspname=ANY(%s) ORDER BY 1",
    "relations": """SELECT n.nspname,c.relname,c.relkind,c.relpersistence,pg_get_userbyid(c.relowner),
      c.relrowsecurity,c.relforcerowsecurity,c.relreplident,c.reloptions,c.relacl IS NULL
      FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=ANY(%s) ORDER BY 1,2""",
    "columns": """SELECT n.nspname,c.relname,row_number() OVER(PARTITION BY c.oid ORDER BY a.attnum),
      a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,a.attidentity,a.attgenerated,
      pg_get_expr(d.adbin,d.adrelid),a.attstorage,a.attcompression,a.attacl IS NULL,
      co.collname,cn.nspname FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
      JOIN pg_namespace n ON n.oid=c.relnamespace LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
      LEFT JOIN pg_collation co ON co.oid=a.attcollation LEFT JOIN pg_namespace cn ON cn.oid=co.collnamespace
      WHERE n.nspname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped ORDER BY 1,2,3""",
    "constraints": """SELECT n.nspname,c.relname,k.conname,k.contype,k.condeferrable,k.condeferred,
      k.convalidated,pg_get_constraintdef(k.oid) FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
      JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=ANY(%s) ORDER BY 1,2,3""",
    "indexes": """SELECT n.nspname,c.relname,i.relname,x.indisunique,x.indisprimary,x.indisvalid,
      x.indisready,x.indisclustered,x.indisreplident,pg_get_indexdef(i.oid) FROM pg_index x
      JOIN pg_class c ON c.oid=x.indrelid JOIN pg_class i ON i.oid=x.indexrelid
      JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=ANY(%s) ORDER BY 1,2,3""",
    "triggers": """SELECT n.nspname,c.relname,CASE WHEN t.tgisinternal AND t.tgconstraint<>0
      THEN k.conname ELSE t.tgname END,t.tgisinternal,t.tgenabled,pn.nspname,p.proname,
      t.tgtype,t.tgdeferrable,t.tginitdeferred,CASE WHEN NOT t.tgisinternal THEN pg_get_triggerdef(t.oid) ELSE NULL END
      FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
      JOIN pg_proc p ON p.oid=t.tgfoid JOIN pg_namespace pn ON pn.oid=p.pronamespace
      LEFT JOIN pg_constraint k ON k.oid=t.tgconstraint WHERE n.nspname=ANY(%s)
      ORDER BY 1,2,3,6,7,8""",
    "policies": "SELECT schemaname,tablename,policyname,permissive,roles,cmd,qual,with_check FROM pg_policies WHERE schemaname=ANY(%s) ORDER BY 1,2,3",
    "functions": """SELECT n.nspname,p.proname,pg_get_function_identity_arguments(p.oid),
      pg_get_userbyid(p.proowner),p.prosecdef,p.proleakproof,p.provolatile,p.proparallel,p.proconfig,
      p.proacl IS NULL,pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
      WHERE n.nspname=ANY(%s) AND p.prokind IN('f','p') ORDER BY 1,2,3""",
    "types": """SELECT n.nspname,t.typname,t.typtype,pg_get_userbyid(t.typowner),t.typacl IS NULL,
      e.enumlabel,e.enumsortorder FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
      LEFT JOIN pg_enum e ON e.enumtypid=t.oid WHERE n.nspname=ANY(%s) ORDER BY 1,2,7 NULLS FIRST""",
    "views": """SELECT n.nspname,c.relname,pg_get_viewdef(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
      WHERE n.nspname=ANY(%s) AND c.relkind IN('v','m') ORDER BY 1,2""",
    "extensions": """SELECT e.extname,e.extversion,n.nspname,pg_get_userbyid(e.extowner),e.extrelocatable
      FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace WHERE n.nspname=ANY(%s) ORDER BY 1""",
    "sequences": """SELECT n.nspname,c.relname,pg_get_userbyid(c.relowner),format_type(s.seqtypid,NULL),
      s.seqstart,s.seqincrement,s.seqmax,s.seqmin,s.seqcache,s.seqcycle FROM pg_sequence s
      JOIN pg_class c ON c.oid=s.seqrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=ANY(%s) ORDER BY 1,2""",
    "default_acl": """SELECT coalesce(n.nspname,''),pg_get_userbyid(d.defaclrole),d.defaclobjtype,
      pg_get_userbyid(a.grantor),CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
      a.privilege_type,a.is_grantable FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace
      CROSS JOIN LATERAL aclexplode(d.defaclacl) a WHERE n.nspname=ANY(%s) OR d.defaclnamespace=0 ORDER BY 1,2,3,4,5,6,7""",
    "acl": """WITH objects AS(
      SELECT 'schema' kind,n.nspname ns,'' name,'' sub,n.nspacl acl FROM pg_namespace n WHERE n.nspname=ANY(%s)
      UNION ALL SELECT 'relation',n.nspname,c.relname,'',c.relacl FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=ANY(%s)
      UNION ALL SELECT 'column',n.nspname,c.relname,a.attname,a.attacl FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped
      UNION ALL SELECT 'function',n.nspname,p.proname,pg_get_function_identity_arguments(p.oid),p.proacl FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname=ANY(%s)
      UNION ALL SELECT 'type',n.nspname,t.typname,'',t.typacl FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace WHERE n.nspname=ANY(%s))
      SELECT o.kind,o.ns,o.name,o.sub,o.acl IS NULL,pg_get_userbyid(a.grantor),
      CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,a.privilege_type,a.is_grantable
      FROM objects o LEFT JOIN LATERAL aclexplode(o.acl) a ON true ORDER BY 1,2,3,4,6,7,8,9""",
}


def state(db):
    """All application rows are streamed; only small owned metadata uses fetchall."""
    value = {}
    with db.cursor() as cursor:
        for name, statement in CATALOG_QUERIES.items():
            cursor.execute(statement, tuple([list(SCHEMAS)] * statement.count("%s")))
            value[name] = cursor.fetchall()
        cursor.execute("SELECT n.nspname,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=ANY(%s) AND c.relkind='r' ORDER BY 1,2", (list(SCHEMAS),))
        tables = cursor.fetchall()
        expected = {("public", name) for name in PLAN["current_profile"]["tables"]} | {("storage", "objects"), ("storage", "buckets"), ("owned_archive_probe", "snapshot_marker")}
        require(set(tables) == expected and len(tables) == 102, "all102_table_identities_required")
        cursor.execute("SELECT version_num FROM public.alembic_version")
        require(cursor.fetchall() == [("synthetic_backup_v3",)], "explicit_synthetic_version_row_required")
        cursor.execute("SELECT rolname,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,rolreplication,rolbypassrls,rolconnlimit,rolvaliduntil,rolconfig FROM pg_roles ORDER BY rolname")
        value["roles"] = cursor.fetchall()
        cursor.execute("SELECT pg_get_userbyid(roleid),pg_get_userbyid(member),pg_get_userbyid(grantor),admin_option,inherit_option,set_option FROM pg_auth_members ORDER BY 1,2,3")
        value["memberships"] = cursor.fetchall()
        cursor.execute("SELECT pg_get_userbyid(datdba),pg_encoding_to_char(encoding),datcollate,datctype,datistemplate,datallowconn,datconnlimit,datacl IS NULL FROM pg_database WHERE datname=current_database()")
        value["database"] = cursor.fetchall()
        cursor.execute("SELECT pg_get_userbyid(a.grantor),CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,a.privilege_type,a.is_grantable FROM pg_database d LEFT JOIN LATERAL aclexplode(d.datacl) a ON true WHERE d.datname=current_database() ORDER BY 1,2,3,4")
        value["database_acl"] = cursor.fetchall()
        catalog_path = CI / "backup-query-compatibility/workspace/outputs/website-growth-20261022/backups/daily-schema-catalog-read-only.sql"
        cursor.execute(source(catalog_path).decode())
        value["reviewed_public_catalog"] = cursor.fetchone()[0]
        require(value["reviewed_public_catalog"]["table_names"] == PLAN["current_profile"]["tables"], "reviewed_public99_catalog_required")
    value["rows"] = {schema + "." + table: canonical_rows(db, schema, table) for schema, table in tables}
    value["sequence_values"] = []
    with db.cursor() as cursor:
        for schema, name, *_ in value["sequences"]:
            cursor.execute(sql.SQL("SELECT last_value,is_called FROM {}").format(sql.Identifier(schema, name)))
            value["sequence_values"].append((schema, name, *cursor.fetchone()))
    return value


def same_database_markers(nonce):
    expected = [(SOURCE_DB, "ildr-backup-v5:" + nonce + ":stress"), (TARGET_DB, "ildr-native-archive-target:" + nonce)]
    for database, marker in expected:
        require(query("postgres", "SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=%s", (database,)) == [(marker,)], "two_exact_database_markers_required")
    require(query("postgres", "SELECT rolsuper,rolinherit,rolcanlogin,rolbypassrls FROM pg_roles WHERE rolname=ANY(%s) ORDER BY rolname", ([OWNER, READER],)) == [(False, False, False, False)] * 2,
            "two_owned_nologin_roles_required")


def run():
    global psycopg2, sql, DATABASES, SOURCE_DB, TARGET_DB, STAGE, PROTOCOL
    import psycopg2
    from psycopg2 import sql
    os.umask(0o077)
    nonce, owner, fmt = identity()
    PROTOCOL = load(TOOLS / "check-result.py", "owned_archive_protocol")
    SOURCE_DB, TARGET_DB = PROTOCOL.databases(nonce)
    DATABASES = {SOURCE_DB, TARGET_DB}
    bridge = PROTOCOL.Bridge("/handoff", nonce)
    bridge.only({"dump.pgcustom"})
    bridge.write("client-ready.json", "client_ready")
    start = wait(bridge, "start.json", "start")
    require(set(start) == {"nonce", "phase"}, "fixed_phase_start_required")
    bridge.remove("client-ready.json"); bridge.remove("start.json")
    from contextlib import ExitStack
    with ExitStack() as stack:
        for guard in connection_guards():
            stack.enter_context(guard)
        same_database_markers(nonce)
        for name in DATABASES:
            require(query(name, "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN('r','S','v','m','p')") == [(0,)], "fresh_owned_databases_required")
        profile = fixture(SOURCE_DB)
        probe(SOURCE_DB)
        reader_probe(SOURCE_DB, "before")
        STAGE = "snapshot"
        with closing(owned_connection(SOURCE_DB)) as keeper:
            keeper.set_session(isolation_level="REPEATABLE READ", readonly=True)
            with keeper.cursor() as cursor:
                cursor.execute("SELECT pg_export_snapshot()")
                snapshot = cursor.fetchone()[0]
                require(PROTOCOL.SNAPSHOT.fullmatch(snapshot), "actual_exported_snapshot_required")
                cursor.execute("SELECT current_setting('transaction_read_only'),current_setting('transaction_isolation')")
                require(cursor.fetchone() == ("on", "repeatable read"), "readonly_repeatable_snapshot_required")
            baseline = state(keeper)
            bridge.write("ready.json", "ready", snapshot=snapshot, source=SOURCE_DB, target=TARGET_DB)
            dumped = wait(bridge, "dump-done.json", "dump_done", keeper)
            require(set(dumped) == {"nonce", "phase", "archive"}, "fixed_dump_done_required")
            original_descriptor = bridge.exact_descriptor(dumped["archive"], "dump.pgcustom")
            keeper.rollback()
        STAGE = "cipher"
        raw = bridge.path("dump.pgcustom").read_bytes()
        require(sha256(raw).hexdigest() == original_descriptor["sha256"] and len(raw) == original_descriptor["bytes"], "same_native_archive_bytes_required")
        from cryptography.hazmat.primitives.asymmetric import rsa
        private = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        sealed = owner.seal_file(bridge.root, "sealed.ildrenc", raw, private.public_key(), fmt)
        require(owner.checked_blob(bridge.path("sealed.ildrenc"), sealed).startswith(fmt.MAGIC), "original_checked_ciphertext_required")
        recovered = owner.recover_saved_ciphertext(bridge.root, sealed, raw, private, fmt)
        require(recovered == raw, "full_original_cipher_roundtrip_required")
        bridge.write_raw("recovered.pgcustom", recovered)
        bridge.write("restore-ready.json", "restore_ready", original=original_descriptor,
                     sealed=bridge.describe("sealed.ildrenc"), recovered=bridge.describe("recovered.pgcustom"))
        del raw, recovered, private
        STAGE = "restore"
        restored = wait(bridge, "restore-done.json", "restore_done")
        require(set(restored) == {"nonce", "phase"}, "fixed_restore_done_required")
        PROTOCOL.bridge_restorable(bridge)
        STAGE = "equality"
        reader_probe(TARGET_DB, "before")
        reader_probe(SOURCE_DB, "after")
        with closing(owned_connection(TARGET_DB)) as target:
            target.set_session(isolation_level="REPEATABLE READ", readonly=True)
            require(state(target) == baseline, "full_restored_rows_catalog_sequences_security_owner_equality_required")
        # The sole host-declared canary UPDATE is undone, never a restore repair.
        with closing(owned_connection(SOURCE_DB)) as db, db.cursor() as cursor:
            cursor.execute("UPDATE owned_archive_probe.snapshot_marker SET value='before' WHERE id=1 AND value='after'")
            require(cursor.rowcount == 1, "only_declared_source_probe_reset_required")
            db.commit()
        with closing(owned_connection(SOURCE_DB)) as final:
            final.set_session(isolation_level="REPEATABLE READ", readonly=True)
            require(state(final) == baseline, "complete_final_source_equality_required")
        same_database_markers(nonce)
        require(not EXTERNAL and time.monotonic() < DEADLINE, "bounded_zero_external_calls_required")
        STAGE = "files"
        for name in sorted(PROTOCOL.RAW | {"ready.json", "dump-done.json", "restore-ready.json", "restore-done.json"}):
            bridge.remove(name)
        bridge.only(set())
        emit("PROFILE", profile)
        emit("PROOF", {"status": "PASS", "tables": 102, "calibrated_tables": 101,
            "snapshot_canary": True, "full_cipher_roundtrip": True, "restored_state_equal": True,
            "final_source_equal": True, "owner_acl_rls_functions_equal": True,
            "original_seal_checked_recover": True, "original_format": True,
            "raw_files_removed": 3, "metadata_files_removed": 4,
            "external_calls": 0, "PG_connections": len(PG_CONNECTIONS),
            "production_capture_authority": False, "genuine_c4": False, "media_bytes": False})
        bridge.write("proof-ready.json", "proof_ready")
        STAGE = "release"
        release = wait(bridge, "release.json", "release")
        require(set(release) == {"nonce", "phase"}, "fixed_resource_release_required")
        bridge.remove("proof-ready.json"); bridge.remove("release.json"); bridge.only(set())
        emit("FILES", {"status": "PASS", "raw_files_remaining": 0, "metadata_files_remaining": 0})
        emit("CLIENT_KERNEL", PROTOCOL.kernel_current())


if __name__ == "__main__":
    try:
        run()
    except BaseException as error:
        sqlstate = getattr(error, "pgcode", None)
        if not (type(sqlstate) is str and re.fullmatch("[0-9A-Z]{5}", sqlstate)):
            sqlstate = "unavailable"
        reason = str(error) if isinstance(error, (ArchiveRefused, PROTOCOL.Refused if PROTOCOL else ArchiveRefused)) else "owned_archive_phase_failed"
        if not re.fullmatch("[A-Za-z0-9_]{1,96}", reason):
            reason = "owned_archive_phase_failed"
        emit("FAILURE", {"stage": STAGE, "error_type": type(error).__name__ if type(error).__name__ in {"ArchiveRefused", "Refused", "OperationalError", "ProgrammingError", "IntegrityError", "ValueError", "OSError", "TimeoutError", "MemoryError"} else "OtherError", "reason": reason, "sqlstate": sqlstate})
        raise SystemExit(1)
