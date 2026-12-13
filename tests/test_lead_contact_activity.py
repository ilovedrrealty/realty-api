"""New private history routes and migration in an owned, disposable loopback PG.

No main lifespan, provider, production connection or local PostgreSQL startup.
The hosted caller supplies SEARCH_FILTER_TEST_DATABASE_URL explicitly.
"""
import importlib.util
import json
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

os.environ.update(DATABASE_URL="sqlite+pysqlite:///:memory:", JWT_SECRET="synthetic-lead-history-only",
                  GHL_ENABLED="false", GHL_API_KEY="", GHL_LOCATION_ID="", RESEND_API_KEY="",
                  LEAD_DELIVERY_WORKER_ENABLED="false", CUSTOMER_MESSAGES_ENABLED="false",
                  SUPABASE_URL="", SUPABASE_SERVICE_KEY="", PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="")

import jwt
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config import settings
from database import Base, get_db
from models.lead import Lead
from models.lead_contact_activity import LeadContactActivity as Activity
from models.listing import Listing
from models.user import User
from routes import lead_contact_activity as routes
from schemas.lead_contact_activity import ContactActivityWrite
from services import lead_contact_activity as service
from utils.limiter import limiter


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires reviewed disposable loopback PostgreSQL")
class LeadContactActivityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        if url.get_backend_name() != "postgresql" or url.host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("Only disposable loopback PostgreSQL is allowed")
        cls.schema = "lead_contact_history_test_" + uuid4().hex
        cls.bootstrap = create_engine(url)
        cls.addClassCleanup(cls.cleanup_owned_schema)
        with cls.bootstrap.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        cls.engine = create_engine(url, connect_args={"options": "-csearch_path=" + cls.schema
                                  + " -clock_timeout=5000 -cstatement_timeout=15000"}, pool_size=8)
        Base.metadata.create_all(cls.engine, tables=[User.__table__, Listing.__table__, Lead.__table__])
        path = Path(__file__).resolve().parents[1] / "alembic/versions/a3c6e9f214b8_private_lead_contact_activity.py"
        spec = importlib.util.spec_from_file_location("owned_lead_history_migration", path)
        cls.migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.migration)
        with cls.engine.begin() as connection:
            # Simulate unsafe new-table defaults only in this owned schema.
            # Existing roles exercise the conditional revocation branches; no
            # roles or existing-table grants are created/changed by the suite.
            connection.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{cls.schema}" GRANT ALL ON TABLES TO PUBLIC'))
            cls.provider_roles = connection.execute(text(
                "SELECT rolname FROM pg_roles WHERE rolname IN ('anon','authenticated','service_role') ORDER BY rolname")).scalars().all()
            for role in cls.provider_roles:
                connection.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{cls.schema}" GRANT ALL ON TABLES TO "{role}"'))
            connection.execute(text("CREATE TABLE acl_canary (id integer PRIMARY KEY)"))
            cls.canary_acl = connection.execute(text("SELECT relacl::text FROM pg_class WHERE oid='acl_canary'::regclass")).scalar_one()
            with patch.object(cls.migration, "op", Operations(MigrationContext.configure(connection))):
                cls.migration.upgrade()
        app = FastAPI()
        app.include_router(routes.router)

        def owned_db():
            with Session(cls.engine) as db:
                yield db

        app.dependency_overrides[get_db] = owned_db
        cls.client = TestClient(app)
        cls.old_limiter, limiter.enabled = limiter.enabled, False

    @classmethod
    def cleanup_owned_schema(cls):
        if hasattr(cls, "client"):
            cls.client.close()
        if hasattr(cls, "old_limiter"):
            limiter.enabled = cls.old_limiter
        if hasattr(cls, "engine"):
            cls.engine.dispose()
        if hasattr(cls, "schema"):
            assert re.fullmatch(r"lead_contact_history_test_[0-9a-f]{32}", cls.schema)
            with cls.bootstrap.begin() as connection:
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{cls.schema}" CASCADE'))
                assert connection.execute(text("SELECT 1 FROM pg_namespace WHERE nspname=:name"),
                                          {"name": cls.schema}).scalar() is None
        if hasattr(cls, "bootstrap"):
            cls.bootstrap.dispose()

    def setUp(self):
        self.client.cookies.clear()
        self.ids, self.headers, self.leads = {}, {}, {}
        self.occurred = datetime.now(timezone.utc).replace(microsecond=123456) - timedelta(minutes=2)
        with Session(self.engine) as db:
            db.query(Activity).delete()
            db.query(Lead).delete()
            db.query(User).delete()
            for name, role, verified, status in (
                ("admin", "admin", True, "active"), ("agent", "realtor", True, "active"),
                ("other", "realtor", True, "active"), ("buyer", "buyer", True, "active"),
                ("owner", "owner", True, "active"), ("unverified", "admin", False, "active"),
                ("suspended", "realtor", True, "suspended"),
            ):
                identifier = uuid4()
                self.ids[name] = identifier
                db.add(User(id=identifier, email=name + "@example.invalid", display_name="Synthetic " + name,
                            role=role, email_verified=verified, status=status))
                self.headers[name] = {"Authorization": "Bearer " + jwt.encode({"sub": str(identifier),
                    "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, settings.jwt_secret, algorithm="HS256")}
            db.flush()
            for key, assignee in (("assigned", "agent"), ("foreign", "other"), ("unassigned", None)):
                identifier = uuid4()
                self.leads[key] = identifier
                db.add(Lead(id=identifier, name="Synthetic " + key, type="buyer_interest", status="new",
                            from_user_id=self.ids["buyer"], assigned_realtor_id=self.ids.get(assignee),
                            email="private-lead@example.invalid", phone="+18095550101",
                            message="PRIVATE-LEAD-MESSAGE", ghl_contact_id="PRIVATE-PROVIDER-ID"))
            db.commit()

    def body(self, **updates):
        return {"request_id": str(uuid4()), "channel": "email", "action": "user_reported_contact",
                "direction": "outbound", "occurred_at": self.occurred.isoformat(),
                "outcome": None, "note": None, **updates}

    def path(self, lead="assigned"):
        return f"/leads/{self.leads.get(lead, lead)}/contact-history"

    def call(self, method="GET", *, actor="agent", lead="assigned", body=None, status=200, suffix="", **kwargs):
        if body is not None and "expected_actor_id" not in body:
            body = {**body, "expected_actor_id": str(self.ids.get(actor, uuid4()))}
        response = self.client.request(method, self.path(lead) + suffix,
                                       headers=self.headers.get(actor, {}), json=body, **kwargs)
        self.assertEqual(response.status_code, status, response.text)
        self.private(response)
        return response.json()

    def private(self, response):
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")
        self.assertEqual(response.headers.get("vary"), "Cookie, Authorization")

    def test_read_never_creates_and_explicit_save_keeps_lead_status(self):
        self.assertEqual(self.call(), {"lead_id": str(self.leads["assigned"]), "viewer_id": str(self.ids["agent"]),
                                      "items": [], "total": 0, "limit": 20, "offset": 0})
        with Session(self.engine) as db:
            self.assertEqual(db.query(Activity).count(), 0)
        result = self.call("POST", body=self.body(note="Private staff context"), status=201)
        self.assertEqual(set(result), {"event", "replayed"})
        self.assertFalse(result["replayed"])
        event = result["event"]
        self.assertEqual(set(event), {"id", "lead_id", "request_id", "actor_id", "actor_name", "channel",
                                     "action", "direction", "occurred_at", "outcome", "note", "created_at"})
        self.assertEqual(event["actor_name"], "Synthetic agent")
        self.assertNotIn("PRIVATE-", str(self.call()))
        self.assertEqual(self.call()["items"], [event])
        with Session(self.engine) as db:
            lead = db.get(Lead, self.leads["assigned"])
            self.assertEqual((lead.status, lead.contacted_at, lead.closed_at), ("new", None, None))
        for method in ("PUT", "PATCH", "DELETE"):
            self.assertEqual(self.client.request(method, self.path(), headers=self.headers["agent"]).status_code, 405)

    def test_supported_actions_channels_directions_and_outcomes(self):
        cases = [(channel, action, "outbound", None) for channel in ("email", "whatsapp")
                 for action in ("draft_copied", "composer_requested")]
        cases += [("call", "call_requested", "outbound", None)]
        cases += [("whatsapp", "user_reported_contact", "inbound", "replied"),
                  ("email", "user_reported_contact", "outbound", "no_reply"),
                  ("call", "user_reported_contact", "inbound", "missed"),
                  ("call", "user_reported_contact", "outbound", "connected")]
        for channel, action, direction, outcome in cases:
            result = self.call("POST", body=self.body(channel=channel, action=action, direction=direction,
                                                      outcome=outcome, note="á" * 1000), status=201)
            self.assertEqual((result["event"]["channel"], result["event"]["action"],
                              result["event"]["direction"], result["event"]["outcome"]),
                             (channel, action, direction, outcome))
        self.assertEqual(self.call()["total"], len(cases))

    def test_invalid_fields_compatibility_and_aware_time_are_rejected(self):
        invalid = [{"channel": "sms"}, {"action": "delivered"}, {"direction": "incoming"},
                   {"channel": "call", "action": "draft_copied"}, {"action": "call_requested"},
                   {"action": "composer_requested", "direction": "inbound"},
                   {"action": "composer_requested", "outcome": "replied"}, {"outcome": "connected"},
                   {"channel": "call", "outcome": "replied"}, {"note": 7}, {"note": "x" * 1001},
                   {"note": "bad\u0000note"}, {"note": "bad\u0085note"},
                   {"occurred_at": 1700000000}, {"occurred_at": "2026-12-13T10:00:00"},
                   {"occurred_at": "1969-12-31T23:59:59Z"},
                   {"occurred_at": (datetime.now(timezone.utc) + timedelta(minutes=6)).isoformat()},
                   {"request_id": "bad-id"}, {"expected_actor_id": "bad-id"},
                   {"actor_id": str(self.ids["admin"])}, {"lead_id": str(uuid4())}]
        for change in invalid:
            with self.subTest(fields=sorted(change)):
                self.call("POST", body=self.body(**change), status=422)
        self.assertEqual(self.call()["total"], 0)

    def test_json_origin_duplicate_body_and_page_bounds(self):
        self.assertEqual(self.call(suffix="?limit=100")["limit"], 100)
        for suffix in ("?limit=0", "?limit=101", "?offset=-1", "?offset=1000001", "?q=x", "?limit=1&limit=2"):
            self.call(suffix=suffix, status=422)
        self.call("POST", suffix="?limit=1", body=self.body(), status=422)
        escaped_surrogate = json.dumps(self.body(note="bad\ud800note", expected_actor_id=str(self.ids["agent"])) ).encode("ascii")
        for raw, status in ((b'{}', 422), (b'{"request_id":"x","request_id":"y"}', 422), (escaped_surrogate, 422),
                            (b'NaN', 422), (b'[]', 422), (b'x' * 8193, 413)):
            reply = self.client.post(self.path(), headers={**self.headers["agent"], "Content-Type": "application/json"}, content=raw)
            self.assertEqual(reply.status_code, status)
            self.private(reply)
        reply = self.client.post(self.path(), headers=self.headers["agent"], content=b'{}')
        self.assertEqual(reply.status_code, 415)
        self.private(reply)
        reply = self.client.post(self.path(), headers={**self.headers["agent"], "Origin": "https://untrusted.invalid"}, json=self.body())
        self.assertEqual(reply.status_code, 403)
        self.private(reply)

    def test_verified_staff_current_assignment_and_no_buyer_owner_access(self):
        for actor, status in ((None, 401), ("buyer", 403), ("owner", 403), ("unverified", 403), ("suspended", 403)):
            self.call(actor=actor, status=status)
            self.call("POST", actor=actor, body=self.body(), status=status)
        for lead in ("foreign", "unassigned", uuid4()):
            self.call(lead=lead, status=404)
            self.call("POST", lead=lead, body=self.body(), status=404)
        for lead in ("assigned", "foreign", "unassigned"):
            self.call(actor="admin", lead=lead)
            self.call("POST", actor="admin", lead=lead, body=self.body(), status=201)

    def test_service_reloads_a_stale_actor_before_read_write_and_replay(self):
        body = ContactActivityWrite.model_validate(self.body(expected_actor_id=str(self.ids["agent"])))
        for field, value in (("role", "buyer"), ("status", "suspended"), ("email_verified", False)):
            with Session(self.engine) as db:
                stale = db.get(User, self.ids["agent"])
                with Session(self.engine) as other:
                    setattr(other.get(User, self.ids["agent"]), field, value)
                    other.commit()
                for write in (False, True):
                    with self.assertRaises(HTTPException) as error:
                        if write:
                            service.save_history(db, stale, self.leads["assigned"], body)
                        else:
                            service.read_history(db, stale, self.leads["assigned"])
                    self.assertEqual(error.exception.status_code, 403)
                    db.rollback()
            with Session(self.engine) as db:
                user = db.get(User, self.ids["agent"])
                user.role, user.status, user.email_verified = "realtor", "active", True
                db.commit()

    def test_reassignment_revokes_read_new_write_and_exact_replay(self):
        body = self.body()
        original = self.call("POST", body=body, status=201)
        with Session(self.engine) as db:
            db.get(Lead, self.leads["assigned"]).assigned_realtor_id = self.ids["other"]
            db.commit()
        self.call(status=404)
        self.call("POST", body=self.body(), status=404)
        self.call("POST", body=body, status=404)
        self.assertEqual(self.call(actor="other")["items"], [original["event"]])
        self.assertEqual(self.call(actor="admin")["total"], 1)

    def test_exact_replay_normalizes_note_time_defaults_and_actor_isolation(self):
        body = self.body(note="  Line one\nLine two\t  ")
        body.pop("direction")
        first = self.call("POST", body=body, status=201)
        normalized = {**body, "direction": "outbound", "note": "Line one\nLine two",
                      "occurred_at": self.occurred.astimezone(timezone(timedelta(hours=-4))).isoformat()}
        replay = self.call("POST", body=normalized)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["event"], first["event"])
        independent = self.call("POST", actor="admin", body=body, status=201)
        self.assertNotEqual(independent["event"]["id"], first["event"]["id"])
        blank = self.call("POST", body=self.body(note=" \t\n"), status=201)
        self.assertIsNone(blank["event"]["note"])
        self.assertEqual(self.call()["total"], 3)

    def test_changed_request_intent_or_target_is_409_without_mutation(self):
        body = self.body()
        first = self.call("POST", actor="admin", body=body, status=201)
        for update in ({"note": "changed"}, {"direction": "inbound"}, {"channel": "whatsapp"},
                       {"outcome": "replied"}, {"action": "draft_copied"},
                       {"occurred_at": (self.occurred - timedelta(seconds=1)).isoformat()}):
            self.call("POST", actor="admin", body={**body, **update}, status=409)
        self.call("POST", actor="admin", lead="foreign", body=body, status=409)
        self.assertEqual(self.call(actor="admin")["items"], [first["event"]])
        self.assertEqual(self.call(actor="admin", lead="foreign")["total"], 0)

    def test_concurrent_same_request_has_one_event_and_changed_target_conflicts(self):
        body = self.body(expected_actor_id=str(self.ids["admin"]))

        def post(lead):
            return self.client.post(self.path(lead), headers=self.headers["admin"], json=body)

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(post, ("assigned", "assigned")))
        self.assertEqual(sorted(reply.status_code for reply in replies), [200, 201])
        self.assertEqual(replies[0].json()["event"]["id"], replies[1].json()["event"]["id"])
        body = self.body(expected_actor_id=str(self.ids["admin"]))
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(post, ("assigned", "foreign")))
        self.assertEqual(sorted(reply.status_code for reply in replies), [201, 409])
        with Session(self.engine) as db:
            self.assertEqual(db.query(Activity).count(), 2)

    def test_uncertain_commit_retries_the_identical_stable_event(self):
        body = self.body(note="explicit private context")
        real_commit = Session.commit
        raised = []

        def committed_then_disconnected(db):
            real_commit(db)
            if not raised:
                raised.append(True)
                raise RuntimeError("PRIVATE COMMIT CONNECTION DETAIL")

        with patch.object(Session, "commit", committed_then_disconnected):
            failed = self.call("POST", body=body, status=503)
        self.assertNotIn("PRIVATE", str(failed))
        with Session(self.engine) as db:
            identifier = db.query(Activity.id).scalar()
            self.assertIsNotNone(identifier)
        retry = self.call("POST", body=body)
        self.assertTrue(retry["replayed"])
        self.assertEqual(retry["event"]["id"], str(identifier))
        self.assertEqual(self.call()["total"], 1)

    def test_account_switch_rejects_frozen_intent_before_insert_or_replay(self):
        viewer = self.call(actor="admin")["viewer_id"]
        body = self.body(expected_actor_id=viewer)
        with Session(self.engine) as db:
            db.get(User, self.ids["other"]).role = "admin"
            db.commit()
        self.call("POST", actor="other", body=body, status=403)
        self.assertEqual(self.call(actor="admin")["total"], 0)
        first = self.call("POST", actor="admin", body=body, status=201)
        self.call("POST", actor="other", body=body, status=403)
        self.assertEqual(self.call(actor="admin")["items"], [first["event"]])
        self.call("POST", actor="admin", body=self.body(expected_actor_id=str(self.ids["buyer"])), status=403)

    def test_bounded_pagination_and_exact_timestamp_uuid_tie_order(self):
        saved = [self.call("POST", body=self.body(note=f"record {i}"), status=201)["event"] for i in range(5)]
        with self.engine.begin() as db:
            db.execute(text("UPDATE lead_contact_activity SET created_at=:created"), {"created": self.occurred + timedelta(minutes=1)})
        expected = sorted((item["id"] for item in saved), key=UUID)
        first = self.call(suffix="?limit=2&offset=0")
        second = self.call(suffix="?limit=2&offset=2")
        last = self.call(suffix="?limit=2&offset=4")
        self.assertEqual([row["id"] for page in (first, second, last) for row in page["items"]], expected)
        self.assertTrue(all(page["total"] == 5 for page in (first, second, last)))
        self.assertEqual(self.call(suffix="?limit=2&offset=1000000")["items"], [])
        with self.engine.begin() as db:
            db.execute(text("UPDATE lead_contact_activity SET occurred_at=:older WHERE id=:id"),
                       {"older": self.occurred - timedelta(minutes=1), "id": UUID(expected[0])})
        self.assertEqual(self.call()["items"][-1]["id"], expected[0])

    def test_author_display_name_only_and_deletion_deidentifies_history(self):
        body = self.body()
        self.call("POST", actor="admin", body=body, status=201)
        for name in (" ", "x" * 101, "invalid\nname"):
            with Session(self.engine) as db:
                db.get(User, self.ids["admin"]).display_name = name
                db.commit()
            event = self.call()["items"][0]
            self.assertIsNone(event["actor_name"])
            self.assertNotIn("admin@example.invalid", str(event))
        with Session(self.engine) as db:
            db.delete(db.get(User, self.ids["admin"]))
            db.commit()
        event = self.call()["items"][0]
        self.assertIsNone(event["actor_id"])
        self.assertIsNone(event["actor_name"])

    def test_lock_timeout_is_private_503_and_fresh_retry_recovers(self):
        with Session(self.engine) as locked:
            locked.query(Lead).filter(Lead.id == self.leads["assigned"]).with_for_update().one()
            failure = self.call(status=503)
            self.assertEqual(set(failure), {"detail"})
            self.assertNotIn(str(self.leads["assigned"]), str(failure))
            locked.rollback()
        self.assertEqual(self.call()["total"], 0)

    def test_new_table_constraints_privacy_and_other_grants_are_preserved(self):
        with self.engine.connect() as db:
            protected = db.execute(text("SELECT relrowsecurity FROM pg_class WHERE oid='lead_contact_activity'::regclass")).scalar_one()
            self.assertTrue(protected)
            self.assertEqual(db.execute(text("SELECT relacl::text FROM pg_class WHERE oid='acl_canary'::regclass")).scalar_one(),
                             self.canary_acl)
            for table in ("lead_contact_activity", "acl_canary"):
                grants = db.execute(text("SELECT count(*) FROM pg_class c, LATERAL aclexplode(c.relacl) a "
                                         "WHERE c.oid=to_regclass(:name) AND a.grantee=0"), {"name": table}).scalar_one()
                if table == "lead_contact_activity":
                    self.assertEqual(grants, 0)
                else:
                    self.assertGreater(grants, 0)
                for role in self.provider_roles:
                    present = db.execute(text("SELECT has_table_privilege(:role,:table,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')"),
                                         {"role": role, "table": table}).scalar_one()
                    self.assertEqual(present, table == "acl_canary")
            self.assertEqual(db.execute(text("SELECT count(*) FROM pg_policy WHERE polrelid='lead_contact_activity'::regclass")).scalar_one(), 0)
        body = self.body()
        self.call("POST", body=body, status=201)
        for assignment in ("direction='incoming'", "channel='sms'", "action='delivered'", "intent_sha256='bad'",
                           "note=''", "note=repeat('x',1001)", "note=chr(128)",
                           "occurred_at=created_at+interval '6 minutes'", "outcome='connected'"):
            with self.engine.connect() as db:
                with self.assertRaises(IntegrityError):
                    db.execute(text("UPDATE lead_contact_activity SET " + assignment))
                db.rollback()
        with self.engine.begin() as db:
            with patch.object(self.migration, "op", Operations(MigrationContext.configure(db))):
                with self.assertRaisesRegex(RuntimeError, "must not be discarded"):
                    self.migration.downgrade()
        self.assertEqual(self.call()["total"], 1)
