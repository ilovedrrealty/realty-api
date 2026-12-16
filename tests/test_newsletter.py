"""Real service/router cases for an explicitly owned, disposable loopback PG only.

No main lifespan, live transport, production database or local PG startup.
Root supplies SEARCH_FILTER_TEST_DATABASE_URL and NEWSLETTER_NATIVE_TESTS.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

os.environ.update(DATABASE_URL="sqlite+pysqlite:///:memory:", JWT_SECRET="synthetic-newsletter-only",
                  RESEND_API_KEY="", GHL_ENABLED="false", GHL_API_KEY="", GHL_LOCATION_ID="",
                  NEWSLETTER_INTAKE_ENABLED="false", NEWSLETTER_CONFIRMATION_DELIVERY_ENABLED="false",
                  LEAD_DELIVERY_ENABLED="false", CUSTOMER_MESSAGES_ENABLED="false", SUPABASE_URL="",
                  SUPABASE_SERVICE_KEY="", PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="")

import httpx
import jwt
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, create_engine, event, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from config import settings
from database import Base, get_db
from models.newsletter import NewsletterSubscription as Subscription
from models.user import User
from routes import newsletter as routes
from services import newsletter
from utils.limiter import limiter

REVISION = "e6aa7d97d516"
OWNED = (os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL")
         and os.environ.get("NEWSLETTER_NATIVE_TESTS") == "owned-loopback-only")


@unittest.skipUnless(OWNED, "Requires reviewed disposable loopback PostgreSQL and explicit newsletter intent")
class NewsletterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        if url.get_backend_name() != "postgresql" or url.host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("Only disposable loopback PostgreSQL is allowed")
        cls.schema = "newsletter_test_" + uuid4().hex
        cls.bootstrap = create_engine(url)
        cls.addClassCleanup(cls.cleanup_owned_schema)
        with cls.bootstrap.begin() as db:
            db.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        cls.engine = create_engine(url, connect_args={"options": "-csearch_path=" + cls.schema
            + " -clock_timeout=5000 -cstatement_timeout=15000"}, pool_size=8)
        Base.metadata.create_all(cls.engine, tables=[User.__table__])
        path = Path(__file__).resolve().parents[1] / f"alembic/versions/{REVISION}_private_newsletter_subscriptions.py"
        spec = importlib.util.spec_from_file_location("owned_newsletter_migration", path)
        cls.migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.migration)
        with cls.engine.begin() as db:
            db.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{cls.schema}" GRANT ALL ON TABLES TO PUBLIC'))
            cls.roles = db.execute(text("SELECT rolname FROM pg_roles WHERE rolname IN ('anon','authenticated','service_role') ORDER BY rolname")).scalars().all()
            if set(cls.roles) != {"anon", "authenticated", "service_role"}:
                raise ValueError("Reviewed owned fixture must supply all three synthetic data-API roles")
            for role in cls.roles:
                db.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{cls.schema}" GRANT ALL ON TABLES TO "{role}"'))
            db.execute(text("CREATE TABLE acl_canary (id integer PRIMARY KEY)"))
            db.execute(text("INSERT INTO acl_canary VALUES (71)"))
            cls.canary_acl = db.execute(text("SELECT relacl::text FROM pg_class WHERE oid='acl_canary'::regclass")).scalar_one()
            with patch.object(cls.migration, "op", Operations(MigrationContext.configure(db))):
                cls.migration.upgrade()
        cls.app = FastAPI()
        cls.app.include_router(routes.router)

        def owned_db():
            with Session(cls.engine) as db:
                yield db

        cls.app.dependency_overrides[get_db] = owned_db
        cls.owned_db = owned_db
        cls.client = TestClient(cls.app)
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
            assert re.fullmatch(r"newsletter_test_[0-9a-f]{32}", cls.schema)
            with cls.bootstrap.begin() as db:
                db.execute(text(f'DROP SCHEMA IF EXISTS "{cls.schema}" CASCADE'))
                assert db.execute(text("SELECT 1 FROM pg_namespace WHERE nspname=:schema"), {"schema": cls.schema}).scalar() is None
        if hasattr(cls, "bootstrap"):
            cls.bootstrap.dispose()

    def setUp(self):
        self.client.cookies.clear()
        self.now = datetime.now(timezone.utc)
        self.email = f"newsletter-{uuid4()}@example.com"
        self.addCleanup(patch.stopall)
        for attribute, value in (("newsletter_intake_enabled", True), ("newsletter_confirmation_delivery_enabled", True),
                                 ("resend_api_key", "synthetic-provider-only"), ("email_from", "newsletter@example.invalid"),
                                 ("landing_url", "http://127.0.0.1:8917"), ("environment", "development")):
            patch.object(settings, attribute, value).start()
        patch.object(newsletter, "now_utc", side_effect=lambda: self.now).start()
        self.sender = newsletter.send_confirmation
        self.mail = patch.object(newsletter, "send_confirmation", return_value=newsletter.DeliveryOutcome("accepted", provider_id="synthetic-accepted")).start()
        patch.object(newsletter.httpx, "AsyncClient", side_effect=AssertionError("A fake transport is mandatory")).start()
        self.ids, self.headers = {}, {}
        with Session(self.engine) as db:
            db.query(Subscription).delete()
            db.query(User).delete()
            for name, role, verified, status in (("admin", "admin", True, "active"), ("agent", "realtor", True, "active"),
                    ("buyer", "buyer", True, "active"), ("owner", "owner", True, "active"),
                    ("unverified", "admin", False, "active"), ("suspended", "admin", True, "suspended")):
                identifier = uuid4()
                self.ids[name] = identifier
                db.add(User(id=identifier, email=name+"@example.invalid", display_name="Synthetic "+name,
                            role=role, status=status, email_verified=verified))
                self.headers[name] = {"Authorization": "Bearer " + jwt.encode({"sub": str(identifier),
                    "exp": datetime.now(timezone.utc)+timedelta(hours=1)}, settings.jwt_secret, algorithm="HS256")}
            db.commit()

    def body(self, **changes):
        return {"email": self.email, "language": "en", "consent": True,
                "consent_version": "property_updates_weekly_v1", **changes}

    def call(self, action, data, **kwargs):
        response = self.client.post("/newsletter/"+action, json=data, **kwargs)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("referrer-policy"), "no-referrer")
        return response

    def read(self):
        with Session(self.engine) as db:
            return db.scalar(select(Subscription).where(Subscription.email == self.email))

    def subscribe(self, **changes):
        response = self.call("subscribe", self.body(**changes))
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json(), {"status": "accepted"})
        return self.read()

    def test_gates_and_global_configuration_refuse_before_database_or_transport(self):
        class ForbiddenDatabase:
            def __getattr__(self, name):
                raise AssertionError("Database touched while disabled: "+name)

        for intake, delivery, key in ((False, False, "present"), (False, True, "present"), (True, False, "present"), (True, True, "")):
            with patch.object(settings, "newsletter_intake_enabled", intake), patch.object(settings, "newsletter_confirmation_delivery_enabled", delivery), patch.object(settings, "resend_api_key", key):
                with self.assertRaises(newsletter.ConfirmationUnavailable):
                    newsletter.subscribe(ForbiddenDatabase(), email=self.email, language="en", consent_version=newsletter.CONSENT_VERSION)
        for attribute, value in (("email_from", "bad\r\nfrom@example.invalid"), ("landing_url", "https://example.invalid/path"),
                                 ("landing_url", "https://example.invalid:bad")):
            with patch.object(settings, attribute, value), self.assertRaises(newsletter.ConfirmationUnavailable):
                newsletter.subscribe(ForbiddenDatabase(), email=self.email, language="en", consent_version=newsletter.CONSENT_VERSION)
        self.mail.assert_not_called()
        self.assertIsNone(self.read())

    def test_strict_current_consent_and_generic_committed_receipt(self):
        self.assertEqual(newsletter.CONSENT_TEXT_SHA256, {"en": "4bcab133f682f711095e919f24ee36a2c1d1951a74b5d81731959f2f0fc0c566", "es": "ab9f6be65e613856dafe6c2728aee0b20ad7639331cd377b482621f804f56e2b"})
        for change in ({"consent": 1}, {"consent": "true"}, {"consent": False}, {"consent_version": "old"}, {"extra": "no"}):
            self.assertEqual(self.call("subscribe", self.body(**change)).status_code, 400)
        self.assertIsNone(self.read())
        row = self.subscribe(language="es")
        self.assertEqual((row.status, row.consent_version, row.consent_source, row.consent_text_sha256),
                         ("pending", newsletter.CONSENT_VERSION, "blog_newsletter", newsletter.CONSENT_TEXT_SHA256["es"]))
        self.subscribe(email=self.email.upper())
        self.assertEqual(self.mail.call_count, 1)
        with Session(self.engine) as db:
            self.assertEqual(db.query(Subscription).count(), 1)

    def test_initial_commit_failure_has_no_success_receipt_or_transport(self):
        with patch.object(Session, "commit", side_effect=RuntimeError("synthetic commit failure")):
            response = self.call("subscribe", self.body())
        self.assertEqual(response.status_code, 503)
        self.assertIsNone(self.read())
        self.mail.assert_not_called()

    def test_explicit_purpose_separated_confirm_stop_and_paused_actions(self):
        row = self.subscribe()
        confirm = newsletter.action_token(row.id, "confirm", row.confirmation_nonce)
        stop = newsletter.action_token(row.id, "unsubscribe")
        self.assertEqual(len(confirm), 101)
        self.assertEqual(self.client.get("/newsletter/confirm").status_code, 405)
        self.assertEqual(self.call("confirm", {"token": stop}).status_code, 400)
        settings.newsletter_intake_enabled = settings.newsletter_confirmation_delivery_enabled = False
        for _ in range(2):
            self.assertEqual(self.call("confirm", {"token": confirm}).json(), {"status": "subscribed"})
        row = self.read()
        self.assertEqual(row.delivery_outcome, "recipient_confirmed")
        self.assertIsNone(row.confirmation_payload)
        for _ in range(2):
            self.assertEqual(self.call("unsubscribe", {"token": stop}).json(), {"status": "unsubscribed"})
        self.assertEqual(self.call("confirm", {"token": confirm}).status_code, 400)
        self.assertEqual(self.mail.call_count, 1)

    def test_unknown_result_survives_expiry_stop_locale_and_fresh_requests(self):
        self.mail.return_value = newsletter.DeliveryOutcome("needs_review", "provider_outcome_unknown")
        row = self.subscribe()
        identity = row.delivery_reference, row.delivery_payload_sha256
        stop = newsletter.action_token(row.id, "unsubscribe")
        self.now += timedelta(hours=21)
        with patch.object(newsletter, "uuid4", side_effect=AssertionError("No new nonce/reference around uncertainty")):
            after = self.subscribe(language="es")
            self.assertEqual((after.delivery_reference, after.delivery_payload_sha256), identity)
            self.assertEqual(after.delivery_outcome, "needs_review")
            self.assertIsNone(after.confirmation_payload)
            self.assertEqual(self.call("unsubscribe", {"token": stop}).status_code, 200)
            after = self.subscribe()
        self.assertEqual(after.status, "unsubscribed")
        self.assertEqual((after.delivery_reference, after.delivery_payload_sha256), identity)
        self.assertEqual(self.mail.call_count, 1)

    def test_known_unsent_explicit_retry_is_identical_and_bounded_to_four(self):
        self.mail.return_value = newsletter.DeliveryOutcome("known_unsent", "connection_not_established")
        first = self.subscribe()
        body_and_reference = self.mail.call_args.args
        self.subscribe(language="es")
        self.assertEqual(self.mail.call_count, 1)
        settings.landing_url, settings.email_from = "http://localhost:7777", "changed@example.invalid"
        for _ in range(4):
            self.now += timedelta(minutes=6)
            row = self.subscribe(language="es")
        self.assertEqual(self.mail.call_count, 4)
        self.assertEqual(row.delivery_attempt_count, 4)
        self.assertTrue(all(call.args == body_and_reference for call in self.mail.call_args_list))
        self.assertEqual(row.delivery_reference, first.delivery_reference)
        self.assertEqual(row.consent_text_sha256, newsletter.CONSENT_TEXT_SHA256["en"])

    def test_stale_claim_never_becomes_an_ordinary_retry(self):
        with Session(self.engine) as db:
            claim = newsletter._prepare(db, self.email, "en", newsletter.require_intake_configuration())
        self.now += timedelta(seconds=31)
        row = self.subscribe()
        self.assertEqual(row.delivery_outcome, "needs_review")
        self.assertEqual(row.delivery_reference, claim.reference)
        self.now += timedelta(hours=21)
        self.subscribe(language="es")
        self.mail.assert_not_called()

    def test_stop_during_send_preserves_opaque_evidence_and_late_acceptance_cannot_restore(self):
        seen = {}

        def during_send(body, reference):
            with Session(self.engine) as db:
                row = db.scalar(select(Subscription).where(Subscription.email == self.email))
                seen["hash"] = row.delivery_payload_sha256
                seen["confirm"] = newsletter.action_token(row.id, "confirm", row.confirmation_nonce)
                self.assertEqual(newsletter.finish(db, action="unsubscribe", token=newsletter.action_token(row.id, "unsubscribe")), "unsubscribed")
            return newsletter.DeliveryOutcome("accepted", provider_id="synthetic-late-ack")

        self.mail.side_effect = during_send
        row = self.subscribe()
        self.assertEqual((row.status, row.delivery_outcome), ("unsubscribed", "accepted"))
        self.assertEqual(row.delivery_payload_sha256, seen["hash"])
        self.assertIsNotNone(row.delivery_reference)
        self.assertIsNotNone(row.unsubscribed_at)
        for value in (row.confirmation_nonce, row.confirmation_payload, row.confirmation_expires_at):
            self.assertIsNone(value)
        self.assertEqual(self.call("confirm", {"token": seen["confirm"]}).status_code, 400)

    def test_suppression_cannot_be_cleared_by_subscribe_or_confirm(self):
        row = self.subscribe()
        confirm = newsletter.action_token(row.id, "confirm", row.confirmation_nonce)
        with Session(self.engine) as db:
            saved = db.get(Subscription, row.id)
            saved.suppressed_at, saved.suppression_reason = self.now, "hard_bounce"
            saved.version += 1
            db.commit()
        self.now += timedelta(hours=21)
        after = self.subscribe(language="es")
        self.assertEqual(after.delivery_reference, row.delivery_reference)
        self.assertEqual(after.suppression_reason, "hard_bounce")
        self.assertEqual(self.call("confirm", {"token": confirm}).status_code, 400)
        self.assertEqual(self.mail.call_count, 1)

    def test_final_preflight_blocks_new_suppression_or_paused_delivery(self):
        for reason in ("suppressed", "paused"):
            self.email = f"newsletter-{uuid4()}@example.com"
            with Session(self.engine) as db:
                claim = newsletter._prepare(db, self.email, "en", newsletter.require_intake_configuration())
            if reason == "suppressed":
                with Session(self.engine) as db:
                    actor = db.get(User, self.ids["admin"])
                    newsletter.suppress(db, actor, claim.row_id, expected_version=self.read().version, reason="manual")
            else:
                settings.newsletter_confirmation_delivery_enabled = False
            with Session(self.engine) as db:
                self.assertFalse(newsletter._preflight(db, claim))
            settings.newsletter_confirmation_delivery_enabled = True
        self.mail.assert_not_called()

    def test_post_commit_record_failure_leaves_hold_without_false_resend(self):
        with patch.object(newsletter, "_record_outcome", side_effect=RuntimeError("synthetic state uncertainty")):
            row = self.subscribe()
        self.assertEqual(row.delivery_outcome, "dispatching")
        self.now += timedelta(seconds=31)
        after = self.subscribe()
        self.assertEqual(after.delivery_outcome, "needs_review")
        self.assertEqual(after.delivery_reference, row.delivery_reference)
        self.assertEqual(self.mail.call_count, 1)

    def test_concurrent_same_email_requests_have_one_row_and_one_transport(self):
        def submit(email):
            with Session(self.engine) as db:
                newsletter.subscribe(db, email=email, language="en", consent_version=newsletter.CONSENT_VERSION)
        with ThreadPoolExecutor(max_workers=2) as workers:
            futures = [workers.submit(submit, email) for email in (self.email, self.email.upper())]
            for future in futures:
                future.result(timeout=15)
        with Session(self.engine) as db:
            self.assertEqual(db.query(Subscription).count(), 1)
        self.assertEqual(self.mail.call_count, 1)
        self.assertEqual(self.read().delivery_attempt_count, 1)

    def test_admin_metadata_masking_versioned_suppress_and_actual_non_admin_denial(self):
        row = self.subscribe()
        path = "/newsletter/admin/subscriptions"
        for actor in ("buyer", "owner", "agent", "unverified", "suspended"):
            self.assertEqual(self.client.get(path, headers=self.headers[actor]).status_code, 403)
            self.assertEqual(self.call(f"admin/subscriptions/{row.id}/suppress", {"expected_version": row.version, "reason": "manual"}, headers=self.headers[actor]).status_code, 403)
        selects = []

        def observe_columns(connection, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT") and "newsletter_subscriptions" in statement:
                selects.append(statement)

        event.listen(self.engine, "before_cursor_execute", observe_columns)
        try:
            response = self.client.get(path, headers=self.headers["admin"])
        finally:
            event.remove(self.engine, "before_cursor_execute", observe_columns)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(selects)
        for private in ("confirmation_payload", "confirmation_nonce", "confirmation_expires_at", "delivery_reference",
                        "delivery_claim_token", "delivery_claim_until", "delivery_payload_sha256", "delivery_provider_id"):
            self.assertTrue(all(private not in statement for statement in selects), private)
        self.assertNotIn(self.email, response.text)
        for private in ("confirmation_payload", "confirmation_nonce", "delivery_reference", "delivery_claim_token", "delivery_payload_sha256", "provider_id"):
            self.assertNotIn(private, response.text)
        self.assertEqual(response.json()["items"][0]["email_masked"], "n***@e***")
        result = self.call(f"admin/subscriptions/{row.id}/suppress", {"expected_version": row.version, "reason": "manual"}, headers=self.headers["admin"])
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["suppressed_by"], str(self.ids["admin"]))
        self.assertEqual(self.call(f"admin/subscriptions/{row.id}/suppress", {"expected_version": row.version, "reason": "manual"}, headers=self.headers["admin"]).status_code, 409)
        self.assertEqual(self.client.get(path+"?limit=101", headers=self.headers["admin"]).status_code, 400)

    def test_cached_admin_actor_is_revalidated_after_role_revocation(self):
        self.subscribe()
        with Session(self.engine) as request_db:
            cached_actor = request_db.get(User, self.ids["admin"])
            self.assertEqual(cached_actor.role, "admin")
            with Session(self.engine) as other_db:
                changed = other_db.get(User, self.ids["admin"])
                changed.role = "buyer"
                other_db.commit()
            with self.assertRaises(routes.HTTPException) as denied:
                newsletter.admin_page(request_db, cached_actor, limit=20, offset=0)
            self.assertEqual(denied.exception.status_code, 403)
            request_db.rollback()
        self.assertEqual(self.read().status, "pending")

    def test_request_shape_origin_and_no_get_mutations(self):
        duplicate = '{"email":"'+self.email+'","language":"en","consent":false,"consent":true,"consent_version":"property_updates_weekly_v1"}'
        self.assertEqual(self.client.post("/newsletter/subscribe", content=duplicate, headers={"Content-Type": "application/json"}).status_code, 400)
        self.assertEqual(self.client.post("/newsletter/subscribe", json=self.body(), headers={"Origin": "https://untrusted.example.invalid"}).status_code, 403)
        self.assertEqual(self.client.post("/newsletter/subscribe?token=not-allowed", json=self.body()).status_code, 400)
        self.assertEqual(self.client.post("/newsletter/subscribe", content="x"*2049, headers={"Content-Type": "application/json"}).status_code, 413)
        for action in ("subscribe", "confirm", "unsubscribe"):
            self.assertEqual(self.client.get("/newsletter/"+action).status_code, 405)
        self.assertIsNone(self.read())
        self.mail.assert_not_called()

    def test_transport_is_bounded_and_only_proven_pre_dispatch_failure_retries(self):
        class Response:
            status_code = 201
            headers = {"content-type": "application/json"}
            def __init__(self, body=b'{"id":"synthetic-ack"}', error=None, delay=False):
                self.body, self.error, self.delay = body, error, delay
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return None
            async def aiter_raw(self, chunk_size):
                if self.error: raise self.error
                if self.delay: await asyncio.sleep(2)
                yield self.body

        class Client:
            def __init__(self, response, calls): self.response, self.calls = response, calls
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return None
            def stream(self, method, url, **kwargs):
                self.calls.append((method, url, kwargs))
                if isinstance(self.response, Exception): raise self.response
                return self.response

        body = b'{"frozen":"synthetic"}'
        reference = uuid4()
        for response, expected in ((Response(), "accepted"), (httpx.ConnectError("synthetic"), "known_unsent"),
                (Response(error=httpx.ReadTimeout("synthetic")), "needs_review"), (httpx.WriteTimeout("synthetic"), "needs_review"),
                (Response(b'{}'), "needs_review"), (Response(b'{"id":"one","id":"two"}'), "needs_review"),
                (Response(b'x'*16385), "needs_review"), (Response(delay=True), "needs_review")):
            calls = []
            with patch.object(newsletter.httpx, "AsyncClient", return_value=Client(response, calls)), patch.object(newsletter, "ABSOLUTE_TRANSPORT_SECONDS", 0.05):
                result = self.sender(body, reference)
            self.assertEqual(result.outcome, expected)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0:2], ("POST", "https://api.resend.com/emails"))
            self.assertEqual(calls[0][2]["content"], body)
            self.assertEqual(calls[0][2]["headers"]["Idempotency-Key"], f"ildr-newsletter-confirm-{reference}")

    def test_model_migration_catalog_privacy_and_empty_rollback_parity(self):
        def catalog(db, schema):
            columns = db.execute(text("""SELECT column_name,ordinal_position,data_type,udt_name,is_nullable,column_default
                FROM information_schema.columns WHERE table_schema=:schema AND table_name='newsletter_subscriptions'
                ORDER BY ordinal_position"""), {"schema": schema}).all()
            checks = db.execute(text("""SELECT c.conname,c.contype,pg_get_constraintdef(c.oid)
                FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace
                WHERE n.nspname=:schema AND t.relname='newsletter_subscriptions' ORDER BY c.conname"""), {"schema": schema}).all()
            return columns, checks
        schema = "newsletter_model_"+uuid4().hex
        with self.engine.connect() as db:
            transaction = db.begin()
            try:
                db.execute(text(f'CREATE SCHEMA "{schema}"'))
                Subscription.__table__.to_metadata(MetaData(), schema=schema).create(db)
                self.assertEqual(catalog(db, schema), catalog(db, self.schema))
                db.execute(text(f'SET LOCAL search_path="{schema}"'))
                with patch.object(self.migration, "op", Operations(MigrationContext.configure(db))):
                    self.migration.upgrade()
                self.assertEqual(catalog(db, schema), catalog(db, self.schema))
            finally:
                transaction.rollback()
        with Session(self.engine) as db:
            self.assertTrue(db.execute(text("SELECT relrowsecurity FROM pg_class WHERE oid='newsletter_subscriptions'::regclass")).scalar_one())
            for role in self.roles:
                self.assertFalse(db.execute(text("SELECT has_table_privilege(:role,'newsletter_subscriptions','SELECT,INSERT,UPDATE,DELETE')"), {"role": role}).scalar_one())
            self.assertEqual(db.execute(text("SELECT relacl::text FROM pg_class WHERE oid='acl_canary'::regclass")).scalar_one(), self.canary_acl)
            self.assertEqual(db.execute(text("SELECT id FROM acl_canary")).scalar_one(), 71)
        self.subscribe()
        with self.assertRaises(RuntimeError), self.engine.begin() as db:
            with patch.object(self.migration, "op", Operations(MigrationContext.configure(db))):
                self.migration.downgrade()
        with self.engine.begin() as db:
            db.execute(text("DELETE FROM newsletter_subscriptions"))
            with patch.object(self.migration, "op", Operations(MigrationContext.configure(db))):
                self.migration.downgrade()
                self.migration.upgrade()
        self.assertEqual(self.migration.down_revision, "a3c6e9f214b8")
