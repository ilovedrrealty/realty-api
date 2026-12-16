"""Three real-PG bootstrap compatibility cases; owned synthetic schemas only."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import importlib.util
import os
from pathlib import Path
import re
import unittest
from unittest.mock import patch
from uuid import uuid4

os.environ.update(DATABASE_URL="sqlite+pysqlite:///:memory:",JWT_SECRET="synthetic-bootstrap-assistant-only",
    RESEND_API_KEY="",GHL_API_KEY="",GHL_LOCATION_ID="",GHL_ENABLED="false",SUPABASE_URL="",SUPABASE_SERVICE_KEY="",
    NEWSLETTER_INTAKE_ENABLED="false",NEWSLETTER_CONFIRMATION_DELIVERY_ENABLED="false",
    LEAD_DELIVERY_ENABLED="false",CUSTOMER_MESSAGES_ENABLED="false",PUBLIC_ASSISTANT_GATEWAY_KEY="")

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine,event,text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError,IntegrityError
from sqlalchemy.orm import Session
from database import Base
from models.user import User
from models.internal_assistant_action import InternalAssistantAction as Action

ROOT=Path(__file__).resolve().parents[2]
REPORTS=[]


def load_module(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL") and
    os.environ.get("NEWSLETTER_NATIVE_TESTS")=="owned-loopback-only","Reviewed owned loopback PostgreSQL required")
class AssistantBootstrapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url=make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        if (cls.url.get_backend_name()!="postgresql" or cls.url.host!="127.0.0.1" or cls.url.port!=55451
                or cls.url.database!="ildr_newsletter_test"):
            raise ValueError("Exact disposable newsletter PostgreSQL only")
        cls.bootstrap=create_engine(cls.url)
        cls.migration=load_module("assistant_bootstrap_migration",ROOT/"alembic/versions/f8b2d4e6a109_private_internal_assistant_actions.py")
        cls.helpers=load_module("assistant_bootstrap_catalog",Path(__file__).with_name("schema_acceptance.py"))

    @classmethod
    def tearDownClass(cls):
        cls.bootstrap.dispose()

    @contextmanager
    def schema(self,model=False):
        schema="newsletter_assistant_"+uuid4().hex
        assert re.fullmatch(r"newsletter_assistant_[0-9a-f]{32}",schema)
        engine=None
        try:
            with self.bootstrap.begin() as db:
                self.assertEqual(db.execute(text("SELECT count(*) FROM pg_roles WHERE rolname IN ('anon','authenticated','service_role')")).scalar_one(),3)
                db.execute(text(f'CREATE SCHEMA "{schema}"'))
                for role in ("PUBLIC","anon","authenticated","service_role"):
                    db.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{schema}" GRANT ALL ON TABLES TO {role}'))
            engine=create_engine(self.url,connect_args={"options":"-csearch_path="+schema+" -clock_timeout=5000 -cstatement_timeout=15000"})
            Base.metadata.create_all(engine,tables=[User.__table__]+([Action.__table__] if model else []))
            with engine.begin() as db:
                db.execute(text("CREATE TABLE acl_canary (id integer PRIMARY KEY)"))
                db.execute(text("INSERT INTO acl_canary VALUES (71)"))
            yield schema,engine
        finally:
            if engine is not None:engine.dispose()
            with self.bootstrap.begin() as db:
                db.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
                self.assertIsNone(db.execute(text("SELECT 1 FROM pg_namespace WHERE nspname=:schema"),{"schema":schema}).scalar())

    def upgrade(self,engine):
        with engine.begin() as db:
            with patch.object(self.migration,"op",Operations(MigrationContext.configure(db))):self.migration.upgrade()

    def seed(self,engine):
        actor,identifier=uuid4(),uuid4()
        self.stamp=datetime(2026,12,15,12,tzinfo=timezone.utc)
        with Session(engine) as db:
            db.add(User(id=actor,email="synthetic-assistant@example.com",display_name="Synthetic Admin",
                role="admin",status="active",email_verified=True,created_at=self.stamp))
            db.flush()
            db.add(Action(id=identifier,actor_id=actor,actor_role="admin",session_sha256="a"*64,
                request_id=uuid4(),intent_sha256="b"*64,action="listing.edit",target_id=uuid4(),target_sha256="c"*64,
                payload={},payload_sha256="d"*64,preview={},preview_sha256="e"*64,state="pending",
                created_at=self.stamp,expires_at=self.stamp+timedelta(minutes=5)))
            db.commit()
        return actor,identifier

    def snapshot(self,engine,schema):
        with engine.connect() as db:
            tables=self.helpers.names(db,schema)
            return {"catalog":self.helpers.catalog(db,schema),"rows":self.helpers.snapshots(db,schema,tables),
                "sequences":self.helpers.sequences(db,schema)}

    def assert_private(self,engine):
        with engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT count(*) FROM pg_constraint WHERE conrelid='internal_assistant_actions'::regclass AND contype='c'")).scalar_one(),13)
            self.assertTrue(db.execute(text("SELECT relrowsecurity FROM pg_class WHERE oid='internal_assistant_actions'::regclass")).scalar_one())
            for role in ("anon","authenticated","service_role"):
                self.assertFalse(db.execute(text("SELECT has_table_privilege(:role,'internal_assistant_actions','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')"),{"role":role}).scalar_one())
                self.assertFalse(db.execute(text("SELECT has_function_privilege(:role,'internal_assistant_guard_action()','EXECUTE')"),{"role":role}).scalar_one())
            self.assertEqual(db.execute(text("SELECT id FROM acl_canary")).scalar_one(),71)
            self.assertTrue(db.execute(text("SELECT has_table_privilege('anon','acl_canary','SELECT')")).scalar_one())

    def test_absent_path_creates_original_canonical_private_journal(self):
        with self.schema() as (schema,engine):
            before=self.snapshot(engine,schema)
            self.upgrade(engine);self.assert_private(engine)
            self.seed(engine)
            with engine.connect() as db:
                self.assertEqual(self.helpers.names(db,schema),["acl_canary","internal_assistant_actions","users"])
                old_catalog=self.helpers.catalog(db,schema,["users","acl_canary"])
                self.assertEqual({k:v for k,v in old_catalog.items() if k!="functions"},
                    {k:v for k,v in before["catalog"].items() if k!="functions"})
                self.assertEqual(db.execute(text("SELECT count(*) FROM internal_assistant_actions")).scalar_one(),1)
            self.assertEqual(self.migration.revision,"f8b2d4e6a109")
            self.assertEqual(self.migration.down_revision,"f7a9c3e2d114")
            REPORTS.append({"case":"assistant_absent","original_canonical_private_shape":True})

    def test_populated_model_bootstrap_reconciles_repeats_and_preserves_immutable_protection(self):
        with self.schema(True) as (schema,engine):
            actor,identifier=self.seed(engine)
            before=self.snapshot(engine,schema)
            self.upgrade(engine);self.assert_private(engine)
            after=self.snapshot(engine,schema)
            self.assertEqual(after["rows"],before["rows"])
            self.assertEqual(after["sequences"],before["sequences"])
            self.upgrade(engine)
            self.assertEqual(self.snapshot(engine,schema),after)
            for statement,parameters in (("DELETE FROM internal_assistant_actions", {}),
                    ("UPDATE internal_assistant_actions SET payload=CAST(:payload AS jsonb)", {"payload":'{"changed":true}'})):
                with self.assertRaises(DBAPIError),engine.begin() as db:db.execute(text(statement),parameters)
            with self.assertRaises(IntegrityError),engine.begin() as db:
                db.execute(text("""INSERT INTO internal_assistant_actions
                    SELECT :new_id,actor_id,'owner',session_sha256,:new_request,intent_sha256,action,target_id,target_sha256,
                    payload,payload_sha256,preview,preview_sha256,state,result,created_at,expires_at,executed_at
                    FROM internal_assistant_actions WHERE id=:id"""),{"new_id":uuid4(),"new_request":uuid4(),"id":identifier})
            with engine.begin() as db:
                db.execute(text("UPDATE internal_assistant_actions SET state='executed',result='{}'::jsonb,executed_at=created_at WHERE id=:id"),{"id":identifier})
            with self.assertRaises(DBAPIError),engine.begin() as db:
                db.execute(text("UPDATE internal_assistant_actions SET result=CAST(:result AS jsonb) WHERE id=:id"),{"id":identifier,"result":'{"changed":true}'})
            with self.assertRaises(DBAPIError),engine.begin() as db:
                with patch.object(self.migration,"op",Operations(MigrationContext.configure(db))):self.migration.downgrade()
            REPORTS.append({"case":"assistant_bootstrap_and_repeat","rows_sequences_preserved":True,
                "canonical_repeat_catalog_equal":True,"immutable_trigger_and_checks_enforced":True})

    def test_malformed_and_unknown_existing_shapes_refuse_atomically(self):
        vectors=("column","check","foreign_key","index","function","trigger","unknown_check","unknown_policy","relation_swap")
        for vector in vectors:
            with self.subTest(vector=vector),self.schema(True) as (schema,engine):
                self.seed(engine)
                if vector not in {"column","foreign_key"}:self.upgrade(engine)
                if vector=="relation_swap":
                    observed={"fired":False}
                    def swap_before_lock(connection,cursor,statement,parameters,context,executemany):
                        if observed["fired"] or not statement.startswith("LOCK TABLE "):return
                        observed["fired"]=True
                        # A real second connection changes the name/OID after
                        # initial lookup and before the migration's actual lock.
                        with engine.begin() as other:
                            other.execute(text("ALTER TABLE internal_assistant_actions RENAME TO swapped_internal_assistant_actions"))
                            other.execute(text("CREATE TABLE internal_assistant_actions(marker integer NOT NULL)"))
                            other.execute(text("INSERT INTO internal_assistant_actions VALUES(77)"))
                        observed["after_swap"]=self.snapshot(engine,schema)
                    event.listen(engine,"before_cursor_execute",swap_before_lock)
                    try:
                        with self.assertRaisesRegex(RuntimeError,"Incompatible assistant journal bootstrap: relation_changed_before_lock"):
                            self.upgrade(engine)
                    finally:
                        event.remove(engine,"before_cursor_execute",swap_before_lock)
                    self.assertTrue(observed["fired"])
                    self.assertEqual(self.snapshot(engine,schema),observed["after_swap"])
                    REPORTS.append({"case":"assistant_malformed","vector":vector,
                        "real_second_connection_swap":True,"atomic_catalog_rows_grants_equal":True})
                    continue
                with engine.begin() as db:
                    if vector=="column":db.execute(text("ALTER TABLE internal_assistant_actions ALTER COLUMN actor_role TYPE varchar(20)"))
                    elif vector=="check":
                        db.execute(text("ALTER TABLE internal_assistant_actions DROP CONSTRAINT internal_assistant_actions_actor_role_check"))
                        db.execute(text("ALTER TABLE internal_assistant_actions ADD CONSTRAINT internal_assistant_actions_actor_role_check CHECK(actor_role IN ('admin','owner'))"))
                    elif vector=="foreign_key":
                        db.execute(text("ALTER TABLE internal_assistant_actions DROP CONSTRAINT internal_assistant_actions_actor_id_fkey"))
                        db.execute(text("ALTER TABLE internal_assistant_actions ADD CONSTRAINT internal_assistant_actions_actor_id_fkey FOREIGN KEY(actor_id) REFERENCES users(id) ON DELETE CASCADE"))
                    elif vector=="index":
                        db.execute(text("DROP INDEX ix_assistant_actor_history"))
                        db.execute(text("CREATE INDEX ix_assistant_actor_history ON internal_assistant_actions(actor_id,created_at DESC,id)"))
                    elif vector=="function":
                        db.execute(text(self.migration._FUNCTION_SQL.replace("CREATE FUNCTION","CREATE OR REPLACE FUNCTION",1).replace("Assistant journal is retained","Altered journal guard")))
                    elif vector=="trigger":
                        db.execute(text("DROP TRIGGER internal_assistant_action_immutable ON internal_assistant_actions"))
                        db.execute(text("CREATE TRIGGER internal_assistant_action_immutable AFTER INSERT ON internal_assistant_actions FOR EACH ROW EXECUTE FUNCTION internal_assistant_guard_action()"))
                    elif vector=="unknown_check":db.execute(text("ALTER TABLE internal_assistant_actions ADD CONSTRAINT unexpected_check CHECK(true)"))
                    else:db.execute(text("CREATE POLICY unexpected_policy ON internal_assistant_actions USING(true)"))
                before=self.snapshot(engine,schema)
                with self.assertRaisesRegex(RuntimeError,"Incompatible assistant journal bootstrap"):
                    self.upgrade(engine)
                self.assertEqual(self.snapshot(engine,schema),before)
                REPORTS.append({"case":"assistant_malformed","vector":vector,"atomic_catalog_rows_grants_equal":True})
