"""Synthetic current catalog/delta gates; never an all-historical-migrations proof."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
REVISION = "e6aa7d97d516"
PARENT = "a3c6e9f214b8"
CATALOG_SHA256 = "99618f2d1e498e8c4175330cae93cf0c5d0231f7c4cd51373db610ea26d05af2"
REPORTS = []


def migration_module():
    spec = importlib.util.spec_from_file_location("newsletter_owned_migration",
        ROOT / f"alembic/versions/{REVISION}_private_newsletter_subscriptions.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == REVISION and module.down_revision == PARENT
    return module


def bootstrap_child(schema):
    """Fresh process: do not import legacy models before the supported bootstrap."""
    assert re.fullmatch(r"newsletter_(fresh|forward)_[0-9a-f]{32}", schema)
    sys.path.insert(0, str(ROOT))
    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from alembic import command
    from alembic.config import Config
    url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
    assert url.host == "127.0.0.1" and url.port == 55451 and url.database == "ildr_newsletter_test"
    assert not (ROOT / ".env").exists()
    # Keep the URL free of percent-encoded options: Alembic's ConfigParser
    # consumes it verbatim. Libpq's process-local options select only this schema.
    os.environ["DATABASE_URL"] = url.render_as_string(hide_password=False)
    os.environ["PGOPTIONS"] = "-csearch_path="+schema+" -clock_timeout=5000 -cstatement_timeout=15000"
    import bootstrap_db
    from database import Base
    # This is a real supported-path gate; explicit legacy imports here are forbidden.
    assert len(Base.metadata.tables) == 110, "STOCK_BOOTSTRAP_REGISTRATION_REQUIRES_110_ORM_TABLES"
    forward = schema.startswith("newsletter_forward_")
    if forward:
        # A disclosed source-derived prior-model fixture, not a production dump.
        Base.metadata.remove(Base.metadata.tables["newsletter_subscriptions"])
    bootstrap_db.main()
    with bootstrap_db.engine.begin() as db:
        assert db.execute(text("SELECT current_schema()")).scalar_one() == schema
        actual = db.execute(text("SELECT count(*) FROM pg_tables WHERE schemaname=:schema"), {"schema": schema}).scalar_one()
        assert actual == (109 if forward else 110), "BOOTSTRAP_MUST_CREATE_COMPLETE_EXPECTED_ORM_CATALOG"
        assert not db.execute(text("SELECT EXISTS(SELECT FROM pg_tables WHERE schemaname=:schema AND tablename='alembic_version')"), {"schema":schema}).scalar_one()
    target = PARENT if forward else REVISION
    # Execute all actual ancestors of this explicit managed target, never stamp or heads.
    command.upgrade(Config(str(ROOT / "alembic.ini")), target)
    with bootstrap_db.engine.connect() as db:
        assert db.execute(text("SELECT version_num FROM alembic_version")).scalars().all() == [target]
        assert db.execute(text("SELECT count(*) FROM pg_tables WHERE schemaname=:schema"), {"schema": schema}).scalar_one() == (110 if forward else 111)
    bootstrap_db.engine.dispose()
    print("NEWSLETTER_BOOTSTRAP_CHILD " + json.dumps({"tables":110 if forward else 111, "orm_tables":109 if forward else 110,
        "actual_bootstrap_main":True, "explicit_selected_target":target, "selected_ancestor_chain_executed":True,
        "source_derived_prior_model_fixture":forward,"upgrade_heads_invoked":False,
        "selected_legacy_ancestor_revisions":["bc364345c64b","e5f6a7b8c9d1"]}, sort_keys=True))


if __name__ == "__main__":
    assert len(sys.argv) == 3 and sys.argv[1] == "--bootstrap-child"
    bootstrap_child(sys.argv[2])
    raise SystemExit(0)

import asyncio
import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from config import settings
from database import Base
import models
import models.trade_contact  # Explicit legacy loader for the disclosed forward model fixture only.
from models.newsletter import NewsletterSubscription as Subscription
from models.user import User
from models.listing import Listing
from models.lead import Lead
from models.lead_delivery import LeadDeliveryJob, LeadDeliveryWorkerState
from models.assignment_notification import AssignmentEvent, AssignmentEmailJob
from models.site_settings import SiteSettings
from models.activity_log import ActivityLog
from services import newsletter


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def names(db, schema):
    return db.execute(text("SELECT tablename FROM pg_tables WHERE schemaname=:schema ORDER BY tablename"), {"schema":schema}).scalars().all()


def catalog(db, schema, selected=None):
    """All table/column/default/check/FK/index/ACL/enum definitions, schema-normalized."""
    queries = {
        "tables": """SELECT c.relname,c.relkind,c.relrowsecurity,c.relforcerowsecurity,pg_get_userbyid(c.relowner),
            (SELECT jsonb_agg(v ORDER BY v::text) FROM unnest(COALESCE(c.relacl,acldefault('r',c.relowner))) v)
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=:schema AND c.relkind IN ('r','p') ORDER BY c.relname""",
        "columns": """SELECT c.relname,a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
            pg_get_expr(d.adbin,d.adrelid),a.attidentity,a.attgenerated
            FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
            WHERE n.nspname=:schema AND c.relkind IN ('r','p') AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum""",
        "constraints": """SELECT c.relname,k.conname,k.contype,pg_get_constraintdef(k.oid)
            FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=:schema ORDER BY c.relname,k.conname""",
        "indexes": """SELECT t.relname,c.relname,pg_get_indexdef(c.oid)
            FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid JOIN pg_class t ON t.oid=i.indrelid
            JOIN pg_namespace n ON n.oid=t.relnamespace WHERE n.nspname=:schema ORDER BY t.relname,c.relname""",
        "enums": """SELECT t.typname,e.enumsortorder,e.enumlabel FROM pg_type t
            JOIN pg_namespace n ON n.oid=t.typnamespace JOIN pg_enum e ON e.enumtypid=t.oid
            WHERE n.nspname=:schema ORDER BY t.typname,e.enumsortorder""",
        "policies": """SELECT c.relname,p.polname,p.polpermissive,p.polcmd,p.polroles::text,
            pg_get_expr(p.polqual,p.polrelid),pg_get_expr(p.polwithcheck,p.polrelid)
            FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=:schema ORDER BY c.relname,p.polname""",
        "triggers": """SELECT c.relname,t.tgname,t.tgenabled,pg_get_triggerdef(t.oid)
            FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=:schema AND NOT t.tgisinternal ORDER BY c.relname,t.tgname""",
        "functions": """SELECT p.proname,pg_get_function_identity_arguments(p.oid),pg_get_userbyid(p.proowner),
            p.proacl::text,pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname=:schema AND p.prokind IN ('f','p') ORDER BY p.proname,pg_get_function_identity_arguments(p.oid)""",
        "default_acls": """SELECT pg_get_userbyid(d.defaclrole),d.defaclobjtype,d.defaclacl::text
            FROM pg_default_acl d JOIN pg_namespace n ON n.oid=d.defaclnamespace
            WHERE n.nspname=:schema ORDER BY d.defaclrole,d.defaclobjtype""",
    }
    output = {}
    for key, query in queries.items():
        rows = [list(row) for row in db.execute(text(query), {"schema":schema}).all()]
        if selected is not None and key not in {"enums","functions","default_acls"}:
            rows = [row for row in rows if row[0] in selected]
        output[key] = json.loads(canonical(rows).replace(schema, "<owned-schema>"))
    return output


def snapshots(db, schema, selected):
    result = {}
    for name in selected:
        assert re.fullmatch(r"[a-z][a-z0-9_]*", name)
        value = db.execute(text(f'SELECT COALESCE(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)::text COLLATE "C"),\'[]\'::jsonb) FROM "{schema}"."{name}" t')).scalar_one()
        result[name] = {"rows":len(value), "sha256":digest(value)}
    return result


def sequences(db, schema):
    rows = db.execute(text("""SELECT c.relname,s.seqtypid::regtype::text,s.seqstart,s.seqincrement,s.seqmax,s.seqmin,s.seqcache,s.seqcycle,
        pg_get_userbyid(c.relowner),c.relacl::text,
        (SELECT string_agg(t.relname||'.'||a.attname,',' ORDER BY t.relname,a.attname)
         FROM pg_depend d JOIN pg_class t ON t.oid=d.refobjid JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=d.refobjsubid
         WHERE d.objid=c.oid AND d.deptype IN ('a','i'))
        FROM pg_sequence s JOIN pg_class c ON c.oid=s.seqrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=:schema ORDER BY c.relname"""), {"schema":schema}).all()
    output=[]
    for row in rows:
        assert re.fullmatch(r"[a-z][a-z0-9_]*",row[0])
        state=db.execute(text(f'SELECT last_value,is_called FROM "{schema}"."{row[0]}"')).one()
        output.append(list(row)+list(state))
    return output


class NewsletterSchemaAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = os.environ["SEARCH_FILTER_TEST_DATABASE_URL"]
        cls.bootstrap = create_engine(cls.url)
        cls.migration = migration_module()
        registered=sorted(Base.metadata.tables)
        assert len(registered)==110 and hashlib.sha256(json.dumps(registered,separators=(",",":")).encode()).hexdigest()==CATALOG_SHA256
        cls.expected=sorted(registered+["alembic_version"])

    @classmethod
    def tearDownClass(cls):
        cls.bootstrap.dispose()

    @contextmanager
    def owned_schema(self, kind, create_old=False):
        schema="newsletter_"+kind+"_"+uuid4().hex
        self.assertRegex(schema,r"^newsletter_(fresh|forward)_[0-9a-f]{32}$")
        engine=None
        try:
            with self.bootstrap.begin() as db:
                db.execute(text(f'CREATE SCHEMA "{schema}"'))
                for role in ("PUBLIC","anon","authenticated","service_role"):
                    db.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{schema}" GRANT ALL ON TABLES TO {role}'))
            engine=create_engine(self.url,connect_args={"options":"-csearch_path="+schema+" -clock_timeout=5000 -cstatement_timeout=15000"})
            if create_old:
                self.run_bootstrap_child(schema,110)
            yield schema,engine
        finally:
            if engine is not None: engine.dispose()
            with self.bootstrap.begin() as db:
                db.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
                self.assertIsNone(db.execute(text("SELECT 1 FROM pg_namespace WHERE nspname=:schema"),{"schema":schema}).scalar())

    def upgrade(self,engine):
        with engine.begin() as db:
            self.assertEqual(db.execute(text("SELECT version_num FROM alembic_version")).scalar_one(),PARENT)
            with patch.object(self.migration,"op",Operations(MigrationContext.configure(db))): self.migration.upgrade()
            db.execute(text("UPDATE alembic_version SET version_num=:revision"),{"revision":REVISION})

    def run_bootstrap_child(self,schema,expected):
        child=subprocess.run([sys.executable,"-I","-B",str(Path(__file__).resolve()),"--bootstrap-child",schema],
            env=dict(os.environ),cwd=ROOT,capture_output=True,text=True,timeout=90)
        self.assertLess(len(child.stdout)+len(child.stderr),65536)
        self.assertEqual(child.returncode,0,(child.stdout+child.stderr)[-8000:])
        line=next(line for line in child.stdout.splitlines() if line.startswith("NEWSLETTER_BOOTSTRAP_CHILD "))
        receipt=json.loads(line.partition(" ")[2]);self.assertEqual(receipt["tables"],expected)
        self.assertTrue(receipt["selected_ancestor_chain_executed"])
        return receipt

    def assert_private(self,db):
        self.assertTrue(db.execute(text("SELECT relrowsecurity FROM pg_class WHERE oid='newsletter_subscriptions'::regclass")).scalar_one())
        for role in ("anon","authenticated","service_role"):
            self.assertFalse(db.execute(text("SELECT has_table_privilege(:role,'newsletter_subscriptions','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')"),{"role":role}).scalar_one())
        self.assertEqual(db.execute(text("SELECT count(*) FROM pg_attribute WHERE attrelid='newsletter_subscriptions'::regclass AND attnum>0 AND NOT attisdropped")).scalar_one(),28)
        self.assertEqual(db.execute(text("SELECT count(*) FROM pg_constraint WHERE conrelid='newsletter_subscriptions'::regclass AND contype='c'")).scalar_one(),12)

    def test_fresh_supported_bootstrap_and_new_migration_match_full_111_catalog(self):
        # Never leave another fixture's tables/constraints visible to old
        # database-wide migration existence checks while bootstrapping a schema.
        with self.owned_schema("fresh") as (fresh,fe):
            self.run_bootstrap_child(fresh,111)
            with fe.connect() as fd:
                self.assertEqual(names(fd,fresh),self.expected);self.assert_private(fd)
                a=catalog(fd,fresh);a["sequence_definitions"]=[row[:-2] for row in sequences(fd,fresh)]
        with self.owned_schema("forward",True) as (forward,me):
            self.upgrade(me)
            with me.connect() as md:
                self.assertEqual(names(md,forward),self.expected);self.assert_private(md)
                b=catalog(md,forward);b["sequence_definitions"]=[row[:-2] for row in sequences(md,forward)]
                self.assertEqual(a,b)
        REPORTS.append({"check":"fresh_supported_bootstrap_vs_selected_new_migration","tables":111,
            "catalog_sha256":digest(a),"actual_bootstrap_main":True,"explicit_child_legacy_import":False,
            "forward_baseline":"source-derived prior full models excluding newsletter; actual selected a3 ancestors",
            "selected_ancestor_chain_executed":True,"upgrade_heads_invoked":False,
            "selected_legacy_ancestor_revisions":["bc364345c64b","e5f6a7b8c9d1"],"newsletter_columns":28,"newsletter_checks":12})

    def seed_old(self,engine):
        stamp=datetime(2026,12,15,12,tzinfo=timezone.utc)
        admin,agent,buyer,listing,lead,event=[UUID(int=n) for n in range(101,107)]
        payload={"body":{"to":["synthetic@example.com"],"html":"Owned queued canary"}}
        payload_hash=digest(payload)
        with Session(engine) as db:
            for identifier,role in ((admin,"admin"),(agent,"realtor"),(buyer,"buyer")):
                db.add(User(id=identifier,email=role+"@example.com",display_name="Synthetic "+role,
                    role=role,status="active",email_verified=True,created_at=stamp))
            db.flush()
            db.add(Listing(id=listing,title="Owned synthetic legacy listing",type="condo",transaction="sale",price=95000,
                location="Synthetic Cabarete",status="active",submitted_by=buyer,created_at=stamp,updated_at=stamp))
            db.flush()
            db.add(Lead(id=lead,type="buyer_interest",name="Synthetic legacy buyer",email="buyer@example.com",property_id=listing,
                from_user_id=buyer,assigned_realtor_id=agent,status="assigned",created_at=stamp,tracking={"canary":"preserve"}))
            db.flush()
            for number,status in ((1,"pending"),(2,"needs_review")):
                db.add(LeadDeliveryJob(id=UUID(int=200+number),lead_id=lead,step="email_"+str(number),provider="resend",
                    payload=payload,payload_sha256=payload_hash,status=status,attempt_count=number-1,
                    outcome_uncertain=status=="needs_review",safe_to_retry=False,next_attempt_at=stamp,created_at=stamp,updated_at=stamp))
            db.add(AssignmentEvent(id=event,source_kind="lead",lead_id=lead,actor_id=admin,request_id=UUID(int=301),
                request_sha256="a"*64,agent_id=agent,cycle=1,action="assigned",created_at=stamp))
            db.flush()
            db.add(AssignmentEmailJob(id=UUID(int=302),event_id=event,kind="lead_assigned_agent",recipient_user_id=agent,
                payload=payload,payload_sha256=payload_hash,status="pending",attempt_count=0,outcome_uncertain=False,created_at=stamp,updated_at=stamp))
            db.add(LeadDeliveryWorkerState(id=1,last_poll_at=stamp,last_batch_count=0))
            existing_settings = db.get(SiteSettings, 1)
            self.assertIsNotNone(existing_settings, "The real selected ancestors seed settings row1")
            self.assertIsInstance(existing_settings.data, dict)
            existing_settings.data = {**existing_settings.data, "newsletter_canary":"preserve", "lead_delivery_enabled":False}
            existing_settings.updated_at = stamp
            db.add(ActivityLog(id=UUID(int=303),event_type="synthetic_canary",description="Preserve audit row",created_at=stamp))
            db.commit()
        with engine.begin() as db:
            self.assertEqual(db.execute(text("SELECT setval('users_user_code_seq',4100,true)")).scalar_one(),4100)

    def test_forward_110_to_111_preserves_all_old_catalog_rows_sequences_queues_and_rollback(self):
        with self.owned_schema("forward",True) as (schema,engine):
            self.seed_old(engine)
            with engine.connect() as db:
                old=names(db,schema);self.assertEqual(len(old),110)
                before_catalog=catalog(db,schema);before_rows=snapshots(db,schema,[n for n in old if n!="alembic_version"])
                before_sequences=sequences(db,schema)
                self.assertTrue(before_sequences)
                self.assertEqual(before_rows["lead_delivery_jobs"]["rows"],2)
                self.assertEqual(before_rows["assignment_email_jobs"]["rows"],1)
            self.upgrade(engine)
            with engine.connect() as db:
                self.assertEqual(names(db,schema),self.expected);self.assert_private(db)
                self.assertEqual(catalog(db,schema,old),before_catalog)
                self.assertEqual(snapshots(db,schema,list(before_rows)),before_rows)
                self.assertEqual(sequences(db,schema),before_sequences)
                self.assertEqual(db.execute(text("SELECT count(*) FROM newsletter_subscriptions")).scalar_one(),0)
            identifier=uuid4()
            with Session(engine) as db:
                db.add(Subscription(id=identifier,email="retained@example.com",language="en",status="pending",
                    consent_at=datetime(2026,12,15,tzinfo=timezone.utc),consent_version=newsletter.CONSENT_VERSION,
                    consent_source=newsletter.CONSENT_SOURCE,consent_text_sha256=newsletter.CONSENT_TEXT_SHA256["en"],
                    delivery_reference=uuid4(),delivery_payload_sha256="b"*64,delivery_outcome="needs_review"))
                db.commit()
            with self.assertRaises(RuntimeError),engine.begin() as db:
                with patch.object(self.migration,"op",Operations(MigrationContext.configure(db))):self.migration.downgrade()
            with engine.begin() as db:
                self.assertEqual(db.execute(text("SELECT id FROM newsletter_subscriptions")).scalar_one(),identifier)
                self.assertEqual(catalog(db,schema,old),before_catalog)
                self.assertEqual(snapshots(db,schema,list(before_rows)),before_rows)
                self.assertEqual(sequences(db,schema),before_sequences)
                db.execute(text("DELETE FROM newsletter_subscriptions WHERE id=:id"),{"id":identifier})
                with patch.object(self.migration,"op",Operations(MigrationContext.configure(db))):self.migration.downgrade()
                db.execute(text("UPDATE alembic_version SET version_num=:parent"),{"parent":PARENT})
                self.assertEqual(names(db,schema),old)
                self.assertEqual(catalog(db,schema),before_catalog)
                self.assertEqual(snapshots(db,schema,list(before_rows)),before_rows)
                self.assertEqual(sequences(db,schema),before_sequences)
            self.upgrade(engine)
            with engine.connect() as db:
                self.assertEqual(names(db,schema),self.expected);self.assert_private(db)
                self.assertEqual(snapshots(db,schema,list(before_rows)),before_rows)
                self.assertEqual(sequences(db,schema),before_sequences)
            REPORTS.append({"check":"synthetic_model_baseline_forward_and_rollback","before_tables":110,"after_tables":111,
                "baseline":"source-derived prior models excluding newsletter plus actual selected a3 ancestors",
                "selected_ancestor_chain_executed":True,"upgrade_heads_invoked":False,
                "selected_legacy_ancestor_revisions":["bc364345c64b","e5f6a7b8c9d1"],"preserved_existing_tables":110,"preserved_data_tables":109,
                "version_row_only_expected_old_data_change":True,"all_old_row_fingerprints_equal":True,
                "old_catalog_sha256":digest(before_catalog),"old_rows_sha256":digest(before_rows),
                "sequence_count":len(before_sequences),"sequence_state_sha256":digest(before_sequences),
                "lead_delivery_jobs_preserved":2,"assignment_email_jobs_preserved":1,
                "populated_downgrade_refused":True,"empty_downgrade_and_reupgrade":True})

    def test_real_generated_en_es_confirmation_wire_and_provider_reference(self):
        class Links(HTMLParser):
            def __init__(self):super().__init__();self.links=[]
            def handle_starttag(self,tag,attrs):
                if tag=="a":self.links.append(dict(attrs)["href"])
        class Ack(httpx.AsyncByteStream):
            async def __aiter__(self):yield b'{"id":"synthetic-wire-ack"}'
        original_client=httpx.AsyncClient
        observed=[]
        def handle(request):
            self.assertEqual(str(request.url),"https://api.resend.com/emails")
            observed.append((request.content,request.headers["Idempotency-Key"]))
            return httpx.Response(201,headers={"Content-Type":"application/json"},stream=Ack())
        def client(**kwargs):
            self.assertIs(kwargs["follow_redirects"],False);self.assertIs(kwargs["trust_env"],False)
            return original_client(transport=httpx.MockTransport(handle),**kwargs)
        with patch.object(settings,"email_from","newsletter@example.com"),patch.object(settings,"jwt_secret","synthetic-wire-only"),patch.object(settings,"resend_api_key","synthetic-wire-only"),patch.object(newsletter.httpx,"AsyncClient",side_effect=client):
            for language in ("en","es"):
                row_id=uuid4();email="synthetic-"+language+"@example.com"
                generation=newsletter._generation(row_id,email,language,datetime(2026,12,15,tzinfo=timezone.utc),"https://example.com/newsletter/")
                body=newsletter.payload_bytes(generation["confirmation_payload"])
                result=asyncio.run(newsletter._exchange(body,generation["delivery_reference"]))
                self.assertEqual((result.outcome,result.provider_id),("accepted","synthetic-wire-ack"))
                wire=json.loads(observed[-1][0]);self.assertEqual(set(wire),{"from","to","subject","html"})
                self.assertEqual(wire["to"],[email]);self.assertEqual(wire["from"],"newsletter@example.com")
                self.assertEqual(wire["subject"],newsletter.COPY[language][0]);self.assertIn(newsletter.COPY[language][1],wire["html"])
                links=Links();links.feed(wire["html"]);self.assertEqual(len(links.links),2)
                self.assertEqual(links.links,["https://example.com/newsletter/#confirm="+newsletter.action_token(row_id,"confirm",generation["confirmation_nonce"]),
                    "https://example.com/newsletter/#unsubscribe="+newsletter.action_token(row_id,"unsubscribe")])
                self.assertTrue(all(not urlsplit(link).query and urlsplit(link).fragment for link in links.links))
                self.assertEqual(hashlib.sha256(body).hexdigest(),generation["delivery_payload_sha256"])
                self.assertEqual(observed[-1][1],"ildr-newsletter-confirm-"+str(generation["delivery_reference"]))
        self.assertEqual(len(observed),2)
        REPORTS.append({"check":"actual_generated_localized_wire","languages":["en","es"],"fake_http_attempts":2,
            "exact_to_subject_from_body_hash_reference":True,"purpose_separated_fragment_links":True,"real_provider_calls":0})
