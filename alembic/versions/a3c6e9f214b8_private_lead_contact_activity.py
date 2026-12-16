"""Private lead contact observations only; existing access/provider settings unchanged."""
from alembic import op
import sqlalchemy as sa
from uuid import uuid4

revision = "a3c6e9f214b8"
down_revision = "fb12c7d8e111"
branch_labels = None
depends_on = None


_TABLE_SQL = """CREATE TABLE lead_contact_activity (
        id UUID PRIMARY KEY,
        lead_id UUID NOT NULL REFERENCES leads(id) ON DELETE RESTRICT,
        actor_id UUID REFERENCES users(id) ON DELETE SET NULL,
        request_id UUID NOT NULL,
        intent_sha256 TEXT NOT NULL,
        channel TEXT NOT NULL,
        action TEXT NOT NULL,
        direction TEXT NOT NULL,
        occurred_at TIMESTAMPTZ NOT NULL,
        outcome TEXT,
        note TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT uq_lead_contact_activity_request UNIQUE(actor_id,request_id),
        CONSTRAINT ck_lead_contact_activity_intent CHECK(intent_sha256 ~ '^[0-9a-f]{64}$'),
        CONSTRAINT ck_lead_contact_activity_channel CHECK(channel IN ('email','whatsapp','call')),
        CONSTRAINT ck_lead_contact_activity_direction CHECK(direction IN ('inbound','outbound')),
        CONSTRAINT ck_lead_contact_activity_action CHECK(
            (action IN ('draft_copied','composer_requested') AND channel IN ('email','whatsapp') AND direction='outbound' AND outcome IS NULL)
            OR (action='call_requested' AND channel='call' AND direction='outbound' AND outcome IS NULL)
            OR (action='user_reported_contact' AND (outcome IS NULL
                OR (channel IN ('email','whatsapp') AND outcome IN ('replied','no_reply'))
                OR (channel='call' AND outcome IN ('connected','voicemail','missed','no_answer','declined'))))),
        CONSTRAINT ck_lead_contact_activity_note CHECK(note IS NULL OR (
            char_length(note) BETWEEN 1 AND 1000 AND note=btrim(note,' '||chr(9)||chr(10)||chr(13))
            AND translate(note,chr(9)||chr(10)||chr(13),'') COLLATE "C" !~ '[[:cntrl:]]'
            AND note !~ ('['||chr(128)||'-'||chr(159)||']'))),
        CONSTRAINT ck_lead_contact_activity_time CHECK(
            occurred_at>='1970-01-01T00:00:00Z'::timestamptz AND occurred_at<=created_at+interval '5 minutes')
    )"""
_INDEX_SQL = "CREATE INDEX ix_lead_contact_activity_page ON lead_contact_activity(lead_id,occurred_at DESC,created_at DESC,id ASC)"
_CHECK_NAMES = {
    "ck_lead_contact_activity_intent", "ck_lead_contact_activity_channel",
    "ck_lead_contact_activity_direction", "ck_lead_contact_activity_action",
    "ck_lead_contact_activity_note", "ck_lead_contact_activity_time",
}


def _require(value, detail):
    if not value:
        raise RuntimeError("Unexpected existing lead_contact_activity " + detail)


def _canonical_checks(db):
    # Ask this PostgreSQL server to parse the original checks. An empty temporary
    # reference avoids guessed deparser spelling and never contains client data.
    name = "_ildr_contact_" + uuid4().hex
    quoted = db.dialect.identifier_preparer.quote_identifier(name)
    sql = _TABLE_SQL.replace("CREATE TABLE lead_contact_activity", "CREATE TEMPORARY TABLE " + quoted, 1)
    sql = sql.replace("id UUID PRIMARY KEY,", "id UUID,", 1)
    sql = sql.replace(" REFERENCES leads(id) ON DELETE RESTRICT", "", 1)
    sql = sql.replace(" REFERENCES users(id) ON DELETE SET NULL", "", 1)
    sql = sql.replace("        CONSTRAINT uq_lead_contact_activity_request UNIQUE(actor_id,request_id),\n", "", 1)
    db.execute(sa.text(sql + " ON COMMIT DROP"))
    rows = db.execute(sa.text("""SELECT conname,pg_get_expr(conbin,conrelid) AS expression,
        pg_get_constraintdef(oid) AS definition FROM pg_constraint
        WHERE conrelid=to_regclass(:name) AND contype='c' ORDER BY conname"""),
        {"name": "pg_temp." + quoted}).mappings().all()
    db.execute(sa.text("DROP TABLE pg_temp." + quoted))
    expected = {row["conname"]: (row["expression"], row["definition"]) for row in rows}
    _require(set(expected) == _CHECK_NAMES, "reference checks")
    return expected


def _matches_canonical_check(db, table, oid, actual, canonical):
    original, definition = canonical
    if actual == original:
        return True
    # PostgreSQL's emitted CHECK definition can flatten the nested AND from
    # BETWEEN when parsed again. Accept only that exact server-derived form,
    # not hand-normalized SQL or a constraint matched merely by its name.
    name = "_ildr_contact_expected_" + uuid4().hex
    quoted = db.dialect.identifier_preparer.quote_identifier(name)
    # The caller already holds ACCESS EXCLUSIVE on this exact relation. A
    # savepoint removes the probe even if parsing/reading/dropping raises.
    with db.begin_nested():
        db.execute(sa.text("ALTER TABLE " + table + " ADD CONSTRAINT " + quoted
            + " " + definition + " NOT VALID"))
        reparsed = db.execute(sa.text("""SELECT pg_get_expr(conbin,conrelid) FROM pg_constraint
            WHERE conrelid=:oid AND conname=:name"""), {"oid": oid, "name": name}).scalar_one()
        db.execute(sa.text("ALTER TABLE " + table + " DROP CONSTRAINT " + quoted))
    return actual == reparsed


def _reconcile_existing(db, schema, relation):
    quote = db.dialect.identifier_preparer.quote_identifier
    table = quote(schema) + '."lead_contact_activity"'
    _require(relation["relkind"] == "r" and relation["relpersistence"] == "p"
        and not relation["relispartition"] and not relation["relforcerowsecurity"]
        and relation["relreplident"] == "d" and relation["reloptions"] is None
        and relation["owned"], "relation kind/ownership/options")
    db.execute(sa.text("LOCK TABLE " + table + " IN ACCESS EXCLUSIVE MODE"))
    oid = relation["oid"]
    _require(db.execute(sa.text("SELECT to_regclass(:name)::oid"), {"name": table}).scalar_one() == oid,
        "relation changed before lock")
    relation = db.execute(sa.text("""SELECT relkind,relpersistence,relispartition,relforcerowsecurity,
        relreplident,reloptions,relowner=(SELECT oid FROM pg_roles WHERE rolname=current_user) AS owned
        FROM pg_class WHERE oid=:oid"""), {"oid": oid}).mappings().one()
    _require(relation["relkind"] == "r" and relation["relpersistence"] == "p"
        and not relation["relispartition"] and not relation["relforcerowsecurity"]
        and relation["relreplident"] == "d" and relation["reloptions"] is None
        and relation["owned"], "locked relation kind/ownership/options")
    _require(not db.execute(sa.text("SELECT EXISTS(SELECT FROM pg_inherits WHERE inhrelid=:oid OR inhparent=:oid)"),
        {"oid": oid}).scalar_one(), "inheritance")
    columns = db.execute(sa.text("""SELECT a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),
        a.attnotnull,pg_get_expr(d.adbin,d.adrelid),a.attisdropped,a.attidentity,a.attgenerated,
        a.atthasmissing,a.attcollation=t.typcollation AS default_collation,a.attacl::text
        FROM pg_attribute a JOIN pg_type t ON t.oid=a.atttypid
        LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
        WHERE a.attrelid=:oid AND a.attnum>0 ORDER BY a.attnum"""), {"oid": oid}).all()
    expected = [
        ("id", "uuid", True, None), ("lead_id", "uuid", True, None),
        ("actor_id", "uuid", False, None), ("request_id", "uuid", True, None),
        ("intent_sha256", "text", True, None), ("channel", "text", True, None),
        ("action", "text", True, None), ("direction", "text", True, None),
        ("occurred_at", "timestamp with time zone", True, None), ("outcome", "text", False, None),
        ("note", "text", False, None), ("created_at", "timestamp with time zone", True, "now()"),
    ]
    _require([tuple(row) for row in columns] == [
        (index, *column, False, "", "", False, True, None) for index, column in enumerate(expected, 1)
    ], "columns/defaults/collations/column grants")
    _require(not db.execute(sa.text("SELECT EXISTS(SELECT FROM pg_policy WHERE polrelid=:oid)"),
        {"oid": oid}).scalar_one(), "policies")
    _require(not db.execute(sa.text("SELECT EXISTS(SELECT FROM pg_trigger WHERE tgrelid=:oid AND NOT tgisinternal)"),
        {"oid": oid}).scalar_one(), "user triggers")
    _require(not db.execute(sa.text("SELECT EXISTS(SELECT FROM pg_rewrite WHERE ev_class=:oid)"),
        {"oid": oid}).scalar_one(), "rules")
    constraints = db.execute(sa.text("""SELECT conname,contype,conkey::text,condeferrable,condeferred,
        convalidated,conislocal,coninhcount,connoinherit,confrelid,confkey::text,confupdtype,
        confdeltype,confmatchtype,confdelsetcols::text,conindid,pg_get_expr(conbin,conrelid) AS expression
        FROM pg_constraint WHERE conrelid=:oid ORDER BY conname"""), {"oid": oid}).mappings().all()
    fixed = {
        "lead_contact_activity_pkey": ("p", "{1}"),
        "uq_lead_contact_activity_request": ("u", "{3,4}"),
        "lead_contact_activity_lead_id_fkey": ("f", "{2}"),
        "lead_contact_activity_actor_id_fkey": ("f", "{3}"),
    }
    seen, checks, constraint_indexes = set(), {}, {}
    for row in constraints:
        name = row["conname"]
        _require(not row["condeferrable"] and not row["condeferred"] and row["convalidated"]
            and row["conislocal"] and row["coninhcount"] == 0, "constraint flags")
        if row["contype"] == "c":
            _require(name in _CHECK_NAMES and not row["connoinherit"] and row["conindid"] == 0,
                "check names/flags")
            checks[name] = row["expression"]
            continue
        _require(name in fixed and (row["contype"], row["conkey"]) == fixed[name], "constraint shape")
        seen.add(name)
        if row["contype"] in ("p", "u"):
            constraint_indexes[name] = row["conindid"]
            continue
        parent, deletion = ("leads", "r") if name.endswith("lead_id_fkey") else ("users", "n")
        target = quote(schema) + "." + quote(parent)
        _require(row["confrelid"] == db.execute(sa.text("SELECT to_regclass(:name)::oid"), {"name": target}).scalar_one()
            and row["confupdtype"] == "a" and row["confdeltype"] == deletion
            and row["confmatchtype"] == "s" and row["confdelsetcols"] is None, "foreign-key target/actions")
        names = db.execute(sa.text("""SELECT a.attname FROM unnest(CAST(:keys AS smallint[])) WITH ORDINALITY AS k(num,ord)
            JOIN pg_attribute a ON a.attrelid=:target AND a.attnum=k.num ORDER BY k.ord"""),
            {"keys": row["confkey"], "target": row["confrelid"]}).scalars().all()
        _require(names == ["id"], "foreign-key columns")
    _require(seen == set(fixed) and (not checks or set(checks) == _CHECK_NAMES), "constraint set")
    canonical = _canonical_checks(db)
    _require(all(_matches_canonical_check(db, table, oid, expression, canonical[name])
        for name, expression in checks.items()), "check expressions")
    indexes = db.execute(sa.text("""SELECT c.oid,c.relname,c.relkind,c.relpersistence,c.relispartition,c.reloptions,
        c.reltablespace,am.amname,i.indisunique,i.indisprimary,i.indisvalid,i.indisready,i.indislive,
        i.indisclustered,i.indisreplident,i.indisexclusion,i.indnullsnotdistinct,i.indnkeyatts,i.indnatts,
        i.indkey::text,i.indoption::text,i.indcollation::text,pg_get_expr(i.indexprs,i.indrelid) AS expressions,
        pg_get_expr(i.indpred,i.indrelid) AS predicate,
        ARRAY(SELECT n.nspname||'.'||o.opcname FROM unnest(i.indclass::oid[]) WITH ORDINALITY AS k(num,ord)
            JOIN pg_opclass o ON o.oid=k.num JOIN pg_namespace n ON n.oid=o.opcnamespace ORDER BY k.ord) AS opclasses
        FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid JOIN pg_am am ON am.oid=c.relam
        WHERE i.indrelid=:oid ORDER BY c.relname"""), {"oid": oid}).mappings().all()
    shapes = {
        "lead_contact_activity_pkey": (True, True, "1", "0", "0", ["pg_catalog.uuid_ops"]),
        "uq_lead_contact_activity_request": (True, False, "3 4", "0 0", "0 0", ["pg_catalog.uuid_ops", "pg_catalog.uuid_ops"]),
        "ix_lead_contact_activity_page": (False, False, "2 9 12 1", "0 3 3 0" if checks else "0 0 0 0",
            "0 0 0 0", ["pg_catalog.uuid_ops", "pg_catalog.timestamptz_ops", "pg_catalog.timestamptz_ops", "pg_catalog.uuid_ops"]),
    }
    _require({row["relname"] for row in indexes} == set(shapes) and len(indexes) == 3, "index set")
    for row in indexes:
        name = row["relname"]
        unique, primary, keys, options, collations, opclasses = shapes[name]
        _require(row["relkind"] == "i" and row["relpersistence"] == "p" and not row["relispartition"]
            and row["reloptions"] is None and row["reltablespace"] == 0 and row["amname"] == "btree"
            and row["indisunique"] == unique and row["indisprimary"] == primary
            and row["indisvalid"] and row["indisready"] and row["indislive"]
            and not row["indisclustered"] and not row["indisreplident"] and not row["indisexclusion"]
            and not row["indnullsnotdistinct"] and row["indnkeyatts"] == row["indnatts"] == len(keys.split())
            and row["indkey"] == keys and row["indoption"] == options and row["indcollation"] == collations
            and row["expressions"] is None and row["predicate"] is None and row["opclasses"] == opclasses,
            "index shape")
        if name in constraint_indexes:
            _require(row["oid"] == constraint_indexes[name], "constraint index ownership")
    if not checks:
        for name in sorted(canonical):
            db.execute(sa.text("ALTER TABLE " + table + " ADD CONSTRAINT " + quote(name) + " " + canonical[name][1]))
        db.execute(sa.text("DROP INDEX " + quote(schema) + '."ix_lead_contact_activity_page"'))
        db.execute(sa.text("CREATE INDEX ix_lead_contact_activity_page ON " + table
            + "(lead_id,occurred_at DESC,created_at DESC,id ASC)"))


def upgrade():
    db = op.get_bind()
    schema = db.execute(sa.text("SELECT current_schema()")).scalar_one()
    _require(schema is not None, "current schema")
    relation = db.execute(sa.text("""SELECT c.oid,c.relkind,c.relpersistence,c.relispartition,
        c.relforcerowsecurity,c.relreplident,c.reloptions,c.relowner=(SELECT oid FROM pg_roles WHERE rolname=current_user) AS owned
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=:schema AND c.relname='lead_contact_activity'"""), {"schema": schema}).mappings().one_or_none()
    resolved = db.execute(sa.text("SELECT to_regclass('lead_contact_activity')::oid")).scalar_one()
    _require(resolved == (relation["oid"] if relation is not None else None), "search-path shadow relation")
    if relation is None:
        op.execute(_TABLE_SQL)
        op.execute(_INDEX_SQL)
    else:
        _reconcile_existing(db, schema, relation)
    # Supabase default ACLs grant newly created tables to these roles. Revoke
    # only this new private table, matching the existing native Inbox pattern.
    op.execute("ALTER TABLE lead_contact_activity ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON lead_contact_activity FROM PUBLIC")
    for role in ("anon", "authenticated", "service_role"):
        op.execute(f"""DO $$ BEGIN IF EXISTS(SELECT FROM pg_roles WHERE rolname='{role}') THEN
            REVOKE ALL ON lead_contact_activity FROM {role}; END IF; END $$""")


def downgrade():
    db = op.get_bind()
    db.execute(sa.text("LOCK TABLE lead_contact_activity IN ACCESS EXCLUSIVE MODE"))
    if db.execute(sa.text("SELECT EXISTS(SELECT FROM lead_contact_activity)")).scalar():
        raise RuntimeError("Retained lead contact history must not be discarded")
    op.drop_table("lead_contact_activity")
