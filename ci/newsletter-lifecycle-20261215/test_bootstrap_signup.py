"""Three real PostgreSQL cases for the original signup/viewing migration only.

Imported only by the reviewed disposable native lane; no main/models/provider.
"""
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError


ROOT = Path(__file__).resolve().parents[2]
TABLES = ("leads", "pending_users", "users")
SIGNUP_CHECK = ("jsonb_typeof(signup_interests) = 'array' AND "
    "jsonb_array_length(signup_interests) <= 8 AND signup_interests <@ "
    "'[\"buyer\",\"seller\",\"renter\",\"owner\",\"investor\",\"realtor\",\"professional\",\"property_manager\"]'::jsonb")
VIEWING_CHECK = "viewing_request IS NULL OR jsonb_typeof(viewing_request) = 'object'"
OWNED = os.environ.get("NEWSLETTER_NATIVE_TESTS") == "owned-loopback-only"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str,
        separators=(",", ":")).encode()).hexdigest()


@unittest.skipUnless(OWNED, "Requires the reviewed disposable newsletter PostgreSQL lane")
class SignupBootstrapCompatibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        assert url.get_backend_name() == "postgresql" and url.host == "127.0.0.1" and url.port == 55451
        assert url.database == "ildr_newsletter_test" and url.username == "newsletter_ci"
        cls.bootstrap = create_engine(url)
        with cls.bootstrap.connect() as db:
            assert db.execute(text("SHOW server_version_num")).scalar_one() == "170006"
            assert set(db.execute(text("SELECT rolname FROM pg_roles WHERE rolname IN ('anon','authenticated','service_role')")).scalars()) == {"anon", "authenticated", "service_role"}
        path = ROOT / "alembic/versions/fb12c7d8e111_signup_interests_and_viewing_requests.py"
        spec = importlib.util.spec_from_file_location("owned_signup_bootstrap_migration", path)
        cls.migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.migration)
        assert cls.migration.revision == "fb12c7d8e111" and cls.migration.down_revision == "f8b2d4e6a109"

    @classmethod
    def tearDownClass(cls):
        cls.bootstrap.dispose()

    @contextmanager
    def owned(self, columns):
        schema = "newsletter_forward_" + uuid4().hex
        engine = None
        try:
            with self.bootstrap.begin() as db:
                db.execute(text(f'CREATE SCHEMA "{schema}"'))
                for role in ("PUBLIC", "anon", "authenticated", "service_role"):
                    db.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{schema}" GRANT ALL ON TABLES TO {role}'))
            engine = create_engine(self.bootstrap.url, connect_args={"options":
                "-csearch_path=" + schema + " -clock_timeout=5000 -cstatement_timeout=15000"})
            with engine.begin() as db:
                for table in TABLES:
                    extra = ""
                    if columns:
                        extra = ", viewing_request JSONB" if table == "leads" else ", signup_interests JSONB NOT NULL DEFAULT '[]'::jsonb"
                    db.execute(text(f'CREATE TABLE "{table}" (id INTEGER PRIMARY KEY, note TEXT NOT NULL{extra})'))
                    db.execute(text(f'INSERT INTO "{table}" (id,note) VALUES (1,:note),(2,:second)'),
                        {"note": "Owned existing " + table, "second": "Second existing " + table})
                if columns:
                    db.execute(text("UPDATE users SET signup_interests='[\"buyer\",\"investor\"]'::jsonb WHERE id=1"))
                    db.execute(text("UPDATE pending_users SET signup_interests='[\"realtor\"]'::jsonb WHERE id=1"))
                    db.execute(text("UPDATE leads SET viewing_request='{\"date\":\"2026-12-20\"}'::jsonb"))
            yield engine
        finally:
            if engine is not None:
                engine.dispose()
            with self.bootstrap.begin() as db:
                db.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
                self.assertIsNone(db.execute(text("SELECT 1 FROM pg_namespace WHERE nspname=:schema"), {"schema": schema}).scalar())

    def apply(self, engine):
        with engine.begin() as db:
            with patch.object(self.migration, "op", Operations(MigrationContext.configure(db))):
                self.migration.upgrade()

    def columns(self, db):
        return [tuple(row) for row in db.execute(text("""SELECT c.relname,a.attnum,a.attname,
            format_type(a.atttypid,a.atttypmod),a.attnotnull,pg_get_expr(d.adbin,d.adrelid),
            a.attidentity,a.attgenerated,a.attacl::text
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_attribute a ON a.attrelid=c.oid
            LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
            WHERE n.nspname=current_schema() AND c.relkind='r' AND a.attnum>0 AND NOT a.attisdropped
            ORDER BY c.relname,a.attnum"""))]

    def grants(self, db):
        return [tuple(row) for row in db.execute(text("""SELECT c.relname,c.relrowsecurity,c.relforcerowsecurity,
            pg_get_userbyid(c.relowner),c.relacl::text FROM pg_class c
            JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=current_schema() AND c.relkind='r' ORDER BY c.relname"""))]

    def snapshot(self, engine):
        with engine.connect() as db:
            checks = [tuple(row) for row in db.execute(text("""SELECT c.relname,k.conname,k.contype,
                k.convalidated,k.connoinherit,pg_get_constraintdef(k.oid)
                FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
                JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=current_schema() ORDER BY c.relname,k.conname"""))]
            indexes = [tuple(row) for row in db.execute(text("""SELECT tablename,indexname,indexdef FROM pg_indexes
                WHERE schemaname=current_schema() ORDER BY tablename,indexname"""))]
            rows = {table: db.execute(text(f'SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM "{table}" t')).scalar_one()
                for table in TABLES}
            return {"columns": self.columns(db), "grants": self.grants(db), "constraints": checks,
                "indexes": indexes, "rows_sha256": digest(rows), "rows": rows}

    def assert_original_checks(self, engine):
        with engine.begin() as db:
            names = db.execute(text("""SELECT c.relname,k.conname FROM pg_constraint k
                JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=current_schema() AND k.contype='c' ORDER BY c.relname,k.conname""")).all()
            self.assertEqual([tuple(row) for row in names], [("leads", "ck_leads_viewing_request_object"),
                ("pending_users", "ck_pending_users_signup_interests"), ("users", "ck_users_signup_interests")])
            invalid = [("users", "signup_interests", "'\"buyer\"'::jsonb"),
                ("pending_users", "signup_interests", "'[\"admin\"]'::jsonb"),
                ("users", "signup_interests", "'[\"buyer\",\"buyer\",\"buyer\",\"buyer\",\"buyer\",\"buyer\",\"buyer\",\"buyer\",\"buyer\"]'::jsonb"),
                ("leads", "viewing_request", "'[]'::jsonb")]
            for table, column, value in invalid:
                with self.subTest(protection=table + "." + column + ":" + value):
                    with self.assertRaises(IntegrityError), db.begin_nested():
                        db.execute(text(f'UPDATE "{table}" SET "{column}"={value} WHERE id=1'))

    def test_absent_columns_apply_original_schema_and_checks(self):
        with self.owned(False) as engine:
            before = self.snapshot(engine)
            self.apply(engine)
            after = self.snapshot(engine)
            self.assertEqual(after["grants"], before["grants"])
            self.assertEqual([row for row in after["columns"] if row[2] in ("id", "note")], before["columns"])
            for table in TABLES:
                self.assertEqual([{key: row[key] for key in ("id", "note")} for row in after["rows"][table]], before["rows"][table])
                column = next(row for row in after["columns"] if row[0] == table and row[2] in ("signup_interests", "viewing_request"))
                self.assertEqual(column[3:8], ("jsonb", table != "leads", None if table == "leads" else "'[]'::jsonb", "", ""))
                key = "viewing_request" if table == "leads" else "signup_interests"
                self.assertTrue(all(row[key] == (None if table == "leads" else []) for row in after["rows"][table]))
            self.assert_original_checks(engine)

    def test_populated_bootstrap_and_canonical_repeat_preserve_rows_and_protection(self):
        with self.owned(True) as engine:
            before = self.snapshot(engine)
            self.apply(engine)
            canonical = self.snapshot(engine)
            for key in ("rows", "rows_sha256", "columns", "grants", "indexes"):
                self.assertEqual(canonical[key], before[key])
            self.apply(engine)
            self.assertEqual(self.snapshot(engine), canonical)
            self.assert_original_checks(engine)
            self.assertEqual(self.snapshot(engine), canonical)
            with self.assertRaises(RuntimeError), engine.begin() as db:
                with patch.object(self.migration, "op", Operations(MigrationContext.configure(db))):
                    self.migration.downgrade()
            self.assertEqual(self.snapshot(engine), canonical)

    def test_malformed_existing_shapes_refuse_atomically_preserving_catalog_rows_and_grants(self):
        vectors = [
            ("signup_wrong_type", ["ALTER TABLE users ALTER COLUMN signup_interests DROP DEFAULT",
                "ALTER TABLE users ALTER COLUMN signup_interests TYPE TEXT USING signup_interests::text",
                "ALTER TABLE users ALTER COLUMN signup_interests SET DEFAULT '[]'"]),
            ("signup_nullable", ["ALTER TABLE pending_users ALTER COLUMN signup_interests DROP NOT NULL"]),
            ("signup_wrong_default", ["ALTER TABLE users ALTER COLUMN signup_interests SET DEFAULT '[\"buyer\"]'::jsonb"]),
            ("signup_missing_default", ["ALTER TABLE pending_users ALTER COLUMN signup_interests DROP DEFAULT"]),
            ("viewing_wrong_type", ["ALTER TABLE leads ALTER COLUMN viewing_request TYPE TEXT USING viewing_request::text"]),
            ("viewing_not_null", ["ALTER TABLE leads ALTER COLUMN viewing_request SET NOT NULL"]),
            ("viewing_default", ["ALTER TABLE leads ALTER COLUMN viewing_request SET DEFAULT '{}'::jsonb"]),
            ("signup_wrong_check", ["ALTER TABLE users ADD CONSTRAINT ck_users_signup_interests CHECK (signup_interests IS NOT NULL)"]),
            ("signup_wrong_members", ["ALTER TABLE pending_users ADD CONSTRAINT ck_pending_users_signup_interests CHECK (" + SIGNUP_CHECK.replace('"property_manager"', '"admin"') + ")"]),
            ("viewing_wrong_check", ["ALTER TABLE leads ADD CONSTRAINT ck_leads_viewing_request_object CHECK (viewing_request IS NOT NULL)"]),
            ("signup_not_valid", ["ALTER TABLE users ADD CONSTRAINT ck_users_signup_interests CHECK (" + SIGNUP_CHECK + ") NOT VALID"]),
            ("viewing_no_inherit", ["ALTER TABLE leads ADD CONSTRAINT ck_leads_viewing_request_object CHECK (" + VIEWING_CHECK + ") NO INHERIT"]),
        ]
        for label, statements in vectors:
            with self.subTest(vector=label), self.owned(True) as engine:
                with engine.begin() as db:
                    for statement in statements:
                        db.execute(text(statement))
                before = self.snapshot(engine)
                with self.assertRaises(RuntimeError):
                    self.apply(engine)
                self.assertEqual(self.snapshot(engine), before)
