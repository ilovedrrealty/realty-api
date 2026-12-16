"""Three native a3 bootstrap regressions, owned synthetic PG schemas only."""
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from models.lead_contact_activity import LeadContactActivity


ROOT = Path(__file__).resolve().parents[2]
TABLE = "lead_contact_activity"
USER, LEAD, EVENT, REQUEST = [UUID(int=value) for value in range(8101, 8105)]


def migration_module():
    spec = importlib.util.spec_from_file_location("owned_contact_bootstrap_migration",
        ROOT / "alembic/versions/a3c6e9f214b8_private_lead_contact_activity.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "a3c6e9f214b8" and module.down_revision == "fb12c7d8e111"
    return module


class ContactBootstrapAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = os.environ["SEARCH_FILTER_TEST_DATABASE_URL"]
        url = make_url(cls.url)
        assert url.get_backend_name() == "postgresql" and url.host == "127.0.0.1" and url.port == 55451
        assert url.database == "ildr_newsletter_test" and url.username == "newsletter_ci"
        assert os.environ["NEWSLETTER_NATIVE_TESTS"] == "owned-loopback-only"
        cls.bootstrap = create_engine(cls.url)
        cls.migration = migration_module()
        with cls.bootstrap.connect() as db:
            assert db.execute(text("SHOW server_version_num")).scalar_one() == "170006"
            assert db.execute(text("SELECT count(*) FROM pg_roles WHERE rolname IN ('anon','authenticated','service_role')")).scalar_one() == 3

    @classmethod
    def tearDownClass(cls):
        cls.bootstrap.dispose()

    @contextmanager
    def owned_schema(self, bootstrap_table=False):
        schema = "newsletter_model_" + uuid4().hex
        self.assertRegex(schema, r"^newsletter_model_[0-9a-f]{32}$")
        engine = None
        try:
            with self.bootstrap.begin() as db:
                db.execute(text(f'CREATE SCHEMA "{schema}"'))
                for role in ("PUBLIC", "anon", "authenticated", "service_role"):
                    db.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{schema}" GRANT ALL ON TABLES TO {role}'))
            engine = create_engine(self.url, connect_args={"options": "-csearch_path=" + schema + " -clock_timeout=5000 -cstatement_timeout=15000"})
            with engine.begin() as db:
                self.assertEqual(db.execute(text("SELECT current_schema()")).scalar_one(), schema)
                db.execute(text("CREATE TABLE users(id UUID PRIMARY KEY)"))
                db.execute(text("CREATE TABLE leads(id UUID PRIMARY KEY)"))
                db.execute(text("INSERT INTO users(id) VALUES(:id)"), {"id": USER})
                db.execute(text("INSERT INTO leads(id) VALUES(:id)"), {"id": LEAD})
                if bootstrap_table:
                    # Use the actual registered stock model, not hand-built fixture DDL.
                    LeadContactActivity.__table__.create(db)
                    self.seed(db)
            yield schema, engine
        finally:
            if engine is not None:
                engine.dispose()
            with self.bootstrap.begin() as db:
                db.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
                self.assertIsNone(db.execute(text("SELECT 1 FROM pg_namespace WHERE nspname=:schema"), {"schema": schema}).scalar())

    def seed(self, db):
        db.execute(text("""INSERT INTO lead_contact_activity
            (id,lead_id,actor_id,request_id,intent_sha256,channel,action,direction,occurred_at,note)
            VALUES(:id,:lead,:actor,:request,:intent,'call','call_requested','outbound',now(),:note)"""),
            {"id": EVENT, "lead": LEAD, "actor": USER, "request": REQUEST,
             "intent": "a" * 64, "note": "Synthetic retained contact observation"})

    def upgrade(self, db):
        with patch.object(self.migration, "op", Operations(MigrationContext.configure(db))):
            self.migration.upgrade()

    def rows(self, db):
        return db.execute(text("SELECT to_jsonb(t) FROM lead_contact_activity t ORDER BY id")).scalars().all()

    def catalog(self, db):
        queries = {
            "relation": """SELECT oid,relkind,relpersistence,relrowsecurity,relforcerowsecurity,relowner,relacl::text,
                reloptions,relreplident FROM pg_class WHERE oid='lead_contact_activity'::regclass""",
            "columns": """SELECT a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
                pg_get_expr(d.adbin,d.adrelid),a.attidentity,a.attgenerated,a.attacl::text
                FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
                WHERE a.attrelid='lead_contact_activity'::regclass AND a.attnum>0 ORDER BY a.attnum""",
            "constraints": """SELECT oid,conname,contype,pg_get_constraintdef(oid),convalidated,condeferrable,condeferred
                FROM pg_constraint WHERE conrelid='lead_contact_activity'::regclass ORDER BY conname""",
            "indexes": """SELECT indexrelid,pg_get_indexdef(indexrelid),indisvalid,indisready,indislive
                FROM pg_index WHERE indrelid='lead_contact_activity'::regclass ORDER BY indexrelid""",
            "policies": """SELECT oid,polname,polcmd,polroles::text,pg_get_expr(polqual,polrelid),pg_get_expr(polwithcheck,polrelid)
                FROM pg_policy WHERE polrelid='lead_contact_activity'::regclass ORDER BY polname""",
            "triggers": """SELECT oid,tgname,pg_get_triggerdef(oid),tgenabled FROM pg_trigger
                WHERE tgrelid='lead_contact_activity'::regclass ORDER BY tgname""",
        }
        return {name: [list(row) for row in db.execute(text(sql)).all()] for name, sql in queries.items()}

    def assert_private_canonical(self, db):
        self.assertTrue(db.execute(text("SELECT relrowsecurity FROM pg_class WHERE oid='lead_contact_activity'::regclass")).scalar_one())
        self.assertEqual(db.execute(text("SELECT count(*) FROM pg_constraint WHERE conrelid='lead_contact_activity'::regclass AND contype='c'")).scalar_one(), 6)
        self.assertEqual(db.execute(text("SELECT indoption::text FROM pg_index WHERE indexrelid='ix_lead_contact_activity_page'::regclass")).scalar_one(), "0 3 3 0")
        self.assertEqual(db.execute(text("SELECT count(*) FROM pg_policy WHERE polrelid='lead_contact_activity'::regclass")).scalar_one(), 0)
        for role in ("anon", "authenticated", "service_role"):
            self.assertFalse(db.execute(text("SELECT has_table_privilege(:role,'lead_contact_activity','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')"), {"role": role}).scalar_one())
        self.assertEqual(db.execute(text("""SELECT count(*) FROM pg_class c,
            LATERAL aclexplode(COALESCE(c.relacl,acldefault('r',c.relowner))) a
            WHERE c.oid='lead_contact_activity'::regclass AND a.grantee=0""")).scalar_one(), 0)

    def diagnose_canonical_checks(self, db):
        # Synthetic schema definitions only, never rows or payloads. Retain the
        # bounded evidence for PostgreSQL's proven emitted-definition variant.
        actual = dict(db.execute(text("""SELECT conname,pg_get_expr(conbin,conrelid)
            FROM pg_constraint WHERE conrelid='lead_contact_activity'::regclass AND contype='c'
            ORDER BY conname""")).all())
        expected = self.migration._canonical_checks(db)
        self.assertEqual(set(actual), set(expected))
        entries = []
        for name in sorted(expected):
            reference, definition = expected[name]
            if actual[name] == reference:
                continue
            entry = {"name": name, "actual_expression": actual[name],
                "reference_expression": reference, "reference_definition": definition}
            # Determine whether re-parsing the emitted reference definition on
            # the same actual relation yields the stored canonical expression.
            # NOT VALID does not evaluate or alter any retained contact row.
            try:
                with db.begin_nested():
                    db.execute(text("ALTER TABLE lead_contact_activity ADD CONSTRAINT _ildr_contact_expected_diag "
                        + definition + " NOT VALID"))
                    reparsed = db.execute(text("""SELECT pg_get_expr(conbin,conrelid) FROM pg_constraint
                        WHERE conrelid='lead_contact_activity'::regclass AND conname='_ildr_contact_expected_diag'""")).scalar_one()
                    db.execute(text("ALTER TABLE lead_contact_activity DROP CONSTRAINT _ildr_contact_expected_diag"))
                entry["reparsed_definition_expression"] = reparsed
                entry["reparsed_definition_matches_actual"] = reparsed == actual[name]
            except Exception as error:
                entry["reparse_error_type"] = type(error).__name__
            entries.append(entry)
        report = {"scope": "owned_synthetic_constraint_definitions_only", "actual_checks": len(actual),
            "expected_checks": len(expected), "mismatches": entries, "no_textual_normalization": True}
        encoded = json.dumps(report, ensure_ascii=True, separators=(",", ":"))
        self.assertLessEqual(len(entries), 6)
        line = "CONTACT_CANONICAL_CHECK_DIAGNOSTIC " + encoded
        self.assertLessEqual(len((line + "\n").encode("utf-8")), 16384)
        print(line, flush=True)

    def test_absent_relation_uses_original_creation_and_private_protection(self):
        with self.owned_schema() as (_schema, engine):
            with engine.begin() as db:
                self.assertIsNone(db.execute(text("SELECT to_regclass('lead_contact_activity')")).scalar_one())
                self.upgrade(db)
                self.assert_private_canonical(db)
                self.seed(db)
                self.assertEqual(len(self.rows(db)), 1)
                original_catalog, original_rows = self.catalog(db), self.rows(db)
                # Original absent CREATE stores the original BETWEEN form;
                # it must remain accepted, not only the emitted/reparsed form.
                self.upgrade(db)
                self.assert_private_canonical(db)
                self.assertEqual(self.catalog(db), original_catalog)
                self.assertEqual(self.rows(db), original_rows)

    def test_populated_actual_bootstrap_reconciles_and_canonical_repeat_preserves_rows(self):
        with self.owned_schema(bootstrap_table=True) as (_schema, engine):
            with engine.begin() as db:
                before = self.rows(db)
                self.assertEqual(db.execute(text("SELECT count(*) FROM pg_constraint WHERE conrelid='lead_contact_activity'::regclass AND contype='c'")).scalar_one(), 0)
                self.assertEqual(db.execute(text("SELECT indoption::text FROM pg_index WHERE indexrelid='ix_lead_contact_activity_page'::regclass")).scalar_one(), "0 0 0 0")
                self.upgrade(db)
                self.assert_private_canonical(db)
                self.assertEqual(self.rows(db), before)
                canonical = self.catalog(db)
                self.diagnose_canonical_checks(db)
                self.upgrade(db)
                self.assertEqual(self.catalog(db), canonical)
                self.assertEqual(self.rows(db), before)
                db.execute(text("ALTER TABLE lead_contact_activity DISABLE ROW LEVEL SECURITY"))
                for role in ("PUBLIC", "anon", "authenticated", "service_role"):
                    db.execute(text(f"GRANT ALL ON lead_contact_activity TO {role}"))
                self.upgrade(db)
                self.assert_private_canonical(db)
                self.assertEqual(self.rows(db), before)
                self.assertEqual(self.catalog(db), canonical)

    def test_malformed_existing_column_check_fk_index_policy_and_trigger_refuse_atomically(self):
        variants = {
            "column_default": ["ALTER TABLE lead_contact_activity ALTER COLUMN note SET DEFAULT 'unexpected'::text"],
            "column_type": ["ALTER TABLE lead_contact_activity ALTER COLUMN note TYPE varchar(1000)"],
            "weaker_check": ["ALTER TABLE lead_contact_activity DROP CONSTRAINT ck_lead_contact_activity_intent",
                "ALTER TABLE lead_contact_activity ADD CONSTRAINT ck_lead_contact_activity_intent CHECK(char_length(intent_sha256)>0)"],
            "weaker_note_check": ["ALTER TABLE lead_contact_activity DROP CONSTRAINT ck_lead_contact_activity_note",
                "ALTER TABLE lead_contact_activity ADD CONSTRAINT ck_lead_contact_activity_note CHECK(note IS NULL OR char_length(note)<=1000)"],
            "foreign_key_delete": ["ALTER TABLE lead_contact_activity DROP CONSTRAINT lead_contact_activity_actor_id_fkey",
                "ALTER TABLE lead_contact_activity ADD CONSTRAINT lead_contact_activity_actor_id_fkey FOREIGN KEY(actor_id) REFERENCES users(id) ON DELETE CASCADE"],
            "mixed_index_order": ["DROP INDEX ix_lead_contact_activity_page",
                "CREATE INDEX ix_lead_contact_activity_page ON lead_contact_activity(lead_id,occurred_at,created_at DESC,id)"],
            "policy": ["CREATE POLICY unexpected_contact_read ON lead_contact_activity FOR SELECT USING(true)"],
            "extra_index": ["CREATE INDEX unexpected_contact_note ON lead_contact_activity(note)"],
            "user_trigger": ["CREATE FUNCTION unexpected_contact_trigger() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$",
                "CREATE TRIGGER unexpected_contact_write BEFORE UPDATE ON lead_contact_activity FOR EACH ROW EXECUTE FUNCTION unexpected_contact_trigger()"],
            "partial_checks": ["ALTER TABLE lead_contact_activity DROP CONSTRAINT ck_lead_contact_activity_channel"],
            "not_valid_check": ["ALTER TABLE lead_contact_activity DROP CONSTRAINT ck_lead_contact_activity_intent",
                "ALTER TABLE lead_contact_activity ADD CONSTRAINT ck_lead_contact_activity_intent CHECK(intent_sha256 ~ '^[0-9a-f]{64}$') NOT VALID"],
        }
        for name, statements in variants.items():
            with self.subTest(shape=name), self.owned_schema() as (_schema, engine):
                with engine.begin() as db:
                    self.upgrade(db)
                    self.seed(db)
                    for statement in statements:
                        db.execute(text(statement))
                    # Refusal must preserve even already-present grants/policies and rows.
                    db.execute(text("GRANT SELECT ON lead_contact_activity TO PUBLIC,anon,authenticated,service_role"))
                    before_catalog, before_rows = self.catalog(db), self.rows(db)
                with self.assertRaisesRegex(RuntimeError, "Unexpected existing lead_contact_activity"), engine.begin() as db:
                    self.upgrade(db)
                with engine.connect() as db:
                    self.assertEqual(self.catalog(db), before_catalog)
                    self.assertEqual(self.rows(db), before_rows)
