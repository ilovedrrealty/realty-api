"""Private onboarding preferences and viewing-interest details; no role changes.

Revision ID: fb12c7d8e111
Revises: f8b2d4e6a109
"""
from alembic import op
import json
import re
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "fb12c7d8e111"
down_revision = "f8b2d4e6a109"
branch_labels = None
depends_on = None

_ALLOWED = '["buyer","seller","renter","owner","investor","realtor","professional","property_manager"]'
_SIGNUP_CHECK = "jsonb_typeof(signup_interests) = 'array' AND jsonb_array_length(signup_interests) <= 8 AND signup_interests <@ '" + _ALLOWED + "'::jsonb"
_VIEWING_CHECK = "viewing_request IS NULL OR jsonb_typeof(viewing_request) = 'object'"
_SIGNUP_PARSED = "((jsonb_typeof(signup_interests) = 'array'::text) AND (jsonb_array_length(signup_interests) <= 8) AND (signup_interests <@ '" + json.dumps(json.loads(_ALLOWED)) + "'::jsonb))"
_VIEWING_PARSED = "((viewing_request IS NULL) OR (jsonb_typeof(viewing_request) = 'object'::text))"
_TOKENS = re.compile(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|[A-Za-z_][A-Za-z_0-9]*|[0-9]+|::|<=|<@|[^\s]")


def _expression(value):
    # Compare PostgreSQL's parsed form, retaining every literal/operator and all
    # meaningful grouping. Only whitespace and enclosing parentheses may vary.
    tokens = tuple(_TOKENS.findall(value))
    while len(tokens) > 1 and tokens[0] == "(" and tokens[-1] == ")":
        depth = 0
        for index, token in enumerate(tokens):
            depth += (token == "(") - (token == ")")
            if depth == 0:
                break
        if index != len(tokens) - 1:
            break
        tokens = tokens[1:-1]
    return tokens


def _existing(db, table, column, nullable, default, check_name, parsed_check):
    relation = db.execute(sa.text("""SELECT c.oid, c.relkind, c.relispartition,
        n.nspname = current_schema() AS current_schema
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.oid=to_regclass(:table)"""), {"table": table}).mappings().one()
    if relation["relkind"] != "r" or relation["relispartition"] or not relation["current_schema"]:
        raise RuntimeError("Onboarding bootstrap requires ordinary current-schema tables")
    found = db.execute(sa.text("""SELECT a.attnum, a.atttypid='pg_catalog.jsonb'::regtype AS jsonb,
        a.attnotnull, a.attidentity, a.attgenerated, a.attislocal, a.attinhcount,
        pg_get_expr(d.adbin,d.adrelid) AS default_sql
        FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
        WHERE a.attrelid=CAST(:oid AS oid) AND a.attname=:column
        AND a.attnum>0 AND NOT a.attisdropped"""), {"oid": relation["oid"], "column": column}).mappings().one_or_none()
    if found is not None and (not found["jsonb"] or found["attnotnull"] != (not nullable)
            or found["attidentity"] or found["attgenerated"] or not found["attislocal"] or found["attinhcount"]
            or found["default_sql"] != default):
        raise RuntimeError("Existing onboarding column does not match the original schema")
    check = db.execute(sa.text("""SELECT contype, convalidated, connoinherit, conislocal, coninhcount,
        conkey, pg_get_expr(conbin,conrelid) AS expression
        FROM pg_constraint WHERE conrelid=CAST(:oid AS oid) AND conname=:name"""),
        {"oid": relation["oid"], "name": check_name}).mappings().one_or_none()
    if check is not None and (found is None or check["contype"] != "c" or not check["convalidated"]
            or check["connoinherit"] or not check["conislocal"] or check["coninhcount"]
            or list(check["conkey"] or []) != [found["attnum"]]
            or _expression(check["expression"] or "") != _expression(parsed_check)):
        raise RuntimeError("Existing onboarding check does not match the original constraint")
    return found is not None, check is not None


def upgrade():
    db = op.get_bind()
    # Validate every existing shape before any DDL, holding the same fixed
    # relation locks as downgrade through Alembic's original transaction.
    db.execute(sa.text("LOCK TABLE leads, pending_users, users IN ACCESS EXCLUSIVE MODE"))
    existing = {}
    for table in ("pending_users", "users"):
        existing[table] = _existing(db, table, "signup_interests", False, "'[]'::jsonb",
            "ck_" + table + "_signup_interests", _SIGNUP_PARSED)
    existing["leads"] = _existing(db, "leads", "viewing_request", True, None,
        "ck_leads_viewing_request_object", _VIEWING_PARSED)
    for table in ("pending_users", "users"):
        column, check = existing[table]
        if not column:
            op.add_column(table, sa.Column("signup_interests", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")))
        if not check:
            op.create_check_constraint("ck_" + table + "_signup_interests", table, _SIGNUP_CHECK)
    column, check = existing["leads"]
    if not column:
        op.add_column("leads", sa.Column("viewing_request", postgresql.JSONB(), nullable=True))
    if not check:
        op.create_check_constraint("ck_leads_viewing_request_object", "leads", _VIEWING_CHECK)


def downgrade():
    db = op.get_bind()
    # Hold these fixed, ordered relation locks through the existing Alembic
    # transaction: no writer may populate a checked column before its DDL.
    # Unqualified names preserve the migration's configured schema/search_path.
    db.execute(sa.text("LOCK TABLE leads, pending_users, users IN ACCESS EXCLUSIVE MODE"))
    populated = db.execute(sa.text("SELECT EXISTS(SELECT FROM users WHERE signup_interests <> '[]'::jsonb) OR EXISTS(SELECT FROM pending_users WHERE signup_interests <> '[]'::jsonb) OR EXISTS(SELECT FROM leads WHERE viewing_request IS NOT NULL)")).scalar()
    if populated:
        raise RuntimeError("Retained onboarding or viewing-request data must not be discarded")
    op.drop_constraint("ck_leads_viewing_request_object", "leads", type_="check")
    op.drop_column("leads", "viewing_request")
    for table in ("pending_users", "users"):
        op.drop_constraint("ck_" + table + "_signup_interests", table, type_="check")
        op.drop_column(table, "signup_interests")
