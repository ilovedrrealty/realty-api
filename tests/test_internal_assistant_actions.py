"""Definitions only: actual JWT + owned PG journal/domain integration, UNRUN.

The fixed disposable loopback venue is mandatory. No production data, provider,
real user, main/lifespan or model is invoked. A future hosted lane must also
prove catalog/security preservation, resource containment and owned cleanup.
"""
import importlib.util
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

os.environ.update(DATABASE_URL="sqlite+pysqlite:///:memory:", JWT_SECRET="synthetic-action-only-" + "x" * 40,
    PUBLIC_ASSISTANT_GATEWAY_KEY="", INTERNAL_ASSISTANT_ENABLED="false", INTERNAL_ASSISTANT_ACTIONS_ENABLED="false",
    GHL_ENABLED="false", GHL_API_KEY="", GHL_LOCATION_ID="", RESEND_API_KEY="", SUPABASE_URL="",
    SUPABASE_SERVICE_KEY="", PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="")

import jwt
from fastapi import Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import create_engine, text, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from config import settings
from database import Base
import models
import models.trade_contact
from models.user import User
from models.listing import Listing
from models.listing_event import ListingEvent
from models.activity_log import ActivityLog
from models.internal_assistant_action import InternalAssistantAction as Journal
from schemas.internal_assistant_actions import PreviewInput, ExecuteInput
from services import internal_assistant_actions as actions
from services import internal_assistant_http as boundary
from services.internal_assistant_reads import ServerAuthentication
from services.assistant_read_budget import ReadBudget, BudgetUnavailable, budget_scope


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires fixed disposable loopback PG")
class InternalAssistantActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        if (url.host != "127.0.0.1" or url.port != 55449 or url.database != "ildr_platform_test_20261025"
                or url.get_backend_name() != "postgresql"):
            raise ValueError("Only fixed disposable loopback Postgres is allowed")
        cls.schema = "internal_actions_test_" + uuid4().hex
        cls.bootstrap = create_engine(url)
        with cls.bootstrap.begin() as db:
            db.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        cls.engine = create_engine(url, connect_args={"options": "-csearch_path=" + cls.schema})
        cls.addClassCleanup(cls.cleanup_schema)
        Base.metadata.create_all(cls.engine, tables=[t for t in Base.metadata.sorted_tables if t.name != Journal.__tablename__])
        spec = importlib.util.spec_from_file_location("owned_actions_migration",
            Path(__file__).parents[1] / "alembic/versions/f8b2d4e6a109_private_internal_assistant_actions.py")
        migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
        with cls.engine.begin() as db, patch.object(migration, "op", SimpleNamespace(execute=lambda sql: db.execute(text(sql)))):
            migration.upgrade()
        cls.factory = sessionmaker(bind=cls.engine, autoflush=False)

    @classmethod
    def cleanup_schema(cls):
        cls.engine.dispose()
        if not cls.schema.startswith("internal_actions_test_") or len(cls.schema.rsplit("_", 1)[1]) != 32:
            raise ValueError("Owned schema required")
        with cls.bootstrap.begin() as db:
            db.execute(text(f'DROP SCHEMA "{cls.schema}" CASCADE'))
        cls.bootstrap.dispose()

    def setUp(self):
        self.ids, self.tokens = {}, {}
        now = datetime.now(timezone.utc)
        with self.factory() as db:
            for name, role in (("admin", "admin"), ("owner", "owner"), ("realtor", "realtor"), ("buyer", "buyer")):
                user = User(email=uuid4().hex + "@example.invalid", display_name="Owned " + name,
                    role=role, status="active", email_verified=True, password_hash="SYNTHETIC-NOT-A-CREDENTIAL")
                db.add(user); db.flush(); self.ids[name] = user.id
                self.tokens[name] = jwt.encode({"sub": str(user.id), "exp": now + timedelta(hours=1)}, settings.jwt_secret, algorithm="HS256")
            listing = Listing(title="Owned initial", type="villa", transaction="sale", price=100,
                location="Owned area", submitted_by=self.ids["owner"], status="active", share_image_url="SYNTHETIC-OLD-IMAGE")
            db.add(listing); db.flush(); self.listing_id = listing.id; db.commit()
        self.session_patch = patch.object(actions, "_new_session", self.factory)
        self.session_patch.start(); self.addCleanup(self.session_patch.stop)
        for name in ("internal_assistant_enabled", "internal_assistant_actions_enabled"):
            guard = patch.object(settings, name, True); guard.start(); self.addCleanup(guard.stop)

    def auth(self, name="admin", token=None):
        return ServerAuthentication(Request({"type": "http", "method": "POST", "path": "/owned-action", "headers": []}),
            HTTPAuthorizationCredentials(scheme="Bearer", credentials=token or self.tokens[name]))

    def call(self, kind, value, name="admin", *, token=None, budget=None, csrf=None):
        authentication = self.auth(name, token)
        actor = boundary.Actor(self.ids[name], name)
        budget = budget or ReadBudget(time.monotonic() + 20)
        with budget_scope(budget):
            return actions.perform(kind, value, authentication=authentication, expected_actor=actor,
                csrf_values=[csrf or boundary._csrf(authentication, actor)], budget=budget)

    def preview(self, action="listing.edit", payload=None, request_id=None):
        body = {"request_id": request_id or str(uuid4()), "action": action,
                "payload": payload if payload is not None else {"title": "Owned changed"}}
        if action != "listing.create_draft":
            body["target_id"] = str(self.listing_id)
        return self.call("action_preview", body)

    def execute_body(self, preview):
        return {"request_id": preview["request_id"], "preview_id": preview["preview_id"],
            "preview_sha256": preview["preview_sha256"], "confirmed": True,
            "confirmation": preview["preview"]["confirmation"]}

    def test_preview_durable_without_domain_mutation(self):
        preview = self.preview()
        with self.factory() as db:
            self.assertEqual(db.get(Listing, self.listing_id).title, "Owned initial")
            row = db.query(Journal).filter(Journal.request_id == preview["request_id"]).one()
            self.assertEqual(row.state, "pending"); self.assertNotIn(self.tokens["admin"], repr(row.__dict__))
            self.assertEqual(db.scalar(select(func.count()).select_from(ListingEvent).where(ListingEvent.listing_id == self.listing_id)), 0)

    def test_confirm_edit_atomic_history_and_retained_retry(self):
        preview = self.preview(); body = self.execute_body(preview)
        first = self.call("action_execute", body); second = self.call("action_execute", body)
        self.assertEqual(first, second); self.assertEqual(first["state"], "executed")
        with self.factory() as db:
            listing = db.get(Listing, self.listing_id)
            self.assertEqual(listing.title, "Owned changed"); self.assertIsNone(listing.share_image_url)
            self.assertEqual(db.scalar(select(func.count()).select_from(ListingEvent).where(ListingEvent.listing_id == listing.id)), 1)
            self.assertEqual(db.scalar(select(func.count()).select_from(ActivityLog).where(ActivityLog.actor_id == self.ids["admin"])), 1)

    def test_concurrent_same_request_executes_once(self):
        preview = self.preview(); body = self.execute_body(preview)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outputs = list(pool.map(lambda _: self.call("action_execute", body), range(2)))
        self.assertEqual(outputs[0], outputs[1]); self.assertEqual(outputs[0]["state"], "executed")
        with self.factory() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(ListingEvent).where(ListingEvent.listing_id == self.listing_id)), 1)

    def test_uncertain_response_after_commit_recovers_without_reexecution(self):
        preview = self.preview(); body = self.execute_body(preview)
        def uncertain_session():
            db = self.factory(); original = db.commit
            def commit_then_lose_response():
                original(); raise OSError("Owned post-commit response loss")
            db.commit = commit_then_lose_response
            return db
        with patch.object(actions, "_new_session", side_effect=uncertain_session), self.assertRaises(OSError):
            self.call("action_execute", body)
        status = self.call("action_status", {"request_id": preview["request_id"]})
        replay = self.call("action_execute", body)
        self.assertEqual(status, replay); self.assertEqual(status["state"], "executed")
        with self.factory() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(ListingEvent).where(ListingEvent.listing_id == self.listing_id)), 1)

    def test_changed_target_refused_and_journal_retained(self):
        preview = self.preview()
        with self.factory() as db:
            db.get(Listing, self.listing_id).price = 125; db.commit()
        result = self.call("action_execute", self.execute_body(preview))
        self.assertEqual(result["state"], "refused"); self.assertEqual(result["result"]["code"], "target_changed")
        with self.factory() as db:
            self.assertEqual(db.get(Listing, self.listing_id).title, "Owned initial")

    def test_view_counter_does_not_change_business_preview(self):
        preview = self.preview()
        with self.factory() as db:
            db.get(Listing, self.listing_id).view_count = 9; db.commit()
        self.assertEqual(self.call("action_execute", self.execute_body(preview))["state"], "executed")

    def test_expired_confirmation_retains_no_write_outcome(self):
        # Only fixture preview time is old; confirmation uses actual DB clock.
        with patch.object(actions, "_clock", return_value=datetime.now(timezone.utc) - timedelta(minutes=11)):
            preview = self.preview()
        result = self.call("action_execute", self.execute_body(preview))
        self.assertEqual(result["state"], "expired")
        with self.factory() as db:
            self.assertEqual(db.get(Listing, self.listing_id).title, "Owned initial")

    def test_preview_request_payload_mismatch_refused(self):
        preview = self.preview()
        with self.assertRaises(boundary.InternalHTTPError) as error:
            self.preview(payload={"price": "200.00"}, request_id=preview["request_id"])
        self.assertEqual(error.exception.status, 409)

    def test_foreign_session_cannot_execute_retained_preview(self):
        preview = self.preview()
        token = jwt.encode({"sub": str(self.ids["admin"]), "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            "jti": str(uuid4())}, settings.jwt_secret, algorithm="HS256")
        with self.assertRaises(boundary.InternalHTTPError):
            self.call("action_execute", self.execute_body(preview), token=token)

    def test_reauthentication_keeps_actor_request_deduplication_and_status(self):
        request_id = str(uuid4()); preview = self.preview(request_id=request_id)
        token = jwt.encode({"sub": str(self.ids["admin"]), "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            "jti": str(uuid4())}, settings.jwt_secret, algorithm="HS256")
        with self.assertRaises(boundary.InternalHTTPError):
            self.call("action_preview", {"request_id": request_id, "action": "listing.edit",
                "target_id": str(self.listing_id), "payload": {"title": "Owned changed"}}, token=token)
        status = self.call("action_status", {"request_id": request_id}, token=token)
        self.assertEqual(status["preview_id"], preview["preview_id"])
        with self.factory() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(Journal).where(Journal.actor_id == self.ids["admin"],
                Journal.request_id == request_id)), 1)

    def test_non_admin_roles_do_not_gain_action_capability(self):
        for role in ("owner", "realtor", "buyer"):
            with self.subTest(role=role), self.assertRaises(boundary.InternalHTTPError):
                self.call("action_preview", {"request_id": str(uuid4()), "action": "listing.archive",
                    "target_id": str(self.listing_id), "payload": {}}, name=role)

    def test_current_role_demotion_refuses_confirmation(self):
        preview = self.preview()
        with self.factory() as db:
            db.get(User, self.ids["admin"]).role = "buyer"; db.commit()
        with self.assertRaises(boundary.InternalHTTPError):
            self.call("action_execute", self.execute_body(preview))

    def test_confirmation_and_csrf_are_independent_required_gates(self):
        preview = self.preview(); body = self.execute_body(preview)
        with self.assertRaises(boundary.InternalHTTPError):
            self.call("action_execute", body, csrf="0" * 64)
        for change in ({"confirmed": False}, {"confirmation": "yes"}, {"preview_sha256": "0" * 64}, {"payload": {"title": "injected"}}):
            with self.subTest(change=change), self.assertRaises(boundary.InternalHTTPError):
                self.call("action_execute", body | change)

    def test_draft_create_is_private_and_retry_does_not_duplicate(self):
        preview = self.preview("listing.create_draft", {"title": "Owned draft", "type": "villa", "transaction": "sale",
            "price": "1000", "location": "Owned area"})
        first = self.call("action_execute", self.execute_body(preview))
        self.assertEqual(first, self.call("action_execute", self.execute_body(preview)))
        with self.factory() as db:
            listing = db.get(Listing, first["result"]["listing_id"])
            self.assertEqual(listing.status, "draft"); self.assertEqual(listing.submitted_by, self.ids["admin"])
            self.assertEqual(db.scalar(select(func.count()).select_from(Listing).where(Listing.id == listing.id)), 1)

    def test_delete_contract_soft_archives_and_preserves_identity(self):
        preview = self.preview("listing.archive", {})
        result = self.call("action_execute", self.execute_body(preview))
        self.assertEqual(result["state"], "executed")
        with self.factory() as db:
            self.assertEqual(db.get(Listing, self.listing_id).status, "archived")
            self.assertEqual(db.scalar(select(func.count()).select_from(ListingEvent).where(ListingEvent.listing_id == self.listing_id)), 1)

    def test_canceled_after_staging_rolls_back_domain_and_history(self):
        preview = self.preview(); budget = ReadBudget(time.monotonic() + 20)
        original = actions.listing_writes.stage_direct_edit
        def stage_then_stop(*args, **kwargs):
            value = original(*args, **kwargs); budget.stop(); return value
        with patch.object(actions.listing_writes, "stage_direct_edit", side_effect=stage_then_stop), self.assertRaises(BudgetUnavailable):
            self.call("action_execute", self.execute_body(preview), budget=budget)
        with self.factory() as db:
            self.assertEqual(db.get(Listing, self.listing_id).title, "Owned initial")
            self.assertEqual(db.query(Journal).filter(Journal.request_id == preview["request_id"]).one().state, "pending")
            self.assertEqual(db.scalar(select(func.count()).select_from(ListingEvent).where(ListingEvent.listing_id == self.listing_id)), 0)

    def test_terminal_journal_payload_and_outcome_cannot_be_modified(self):
        preview = self.preview(); self.call("action_execute", self.execute_body(preview))
        for sql in ("UPDATE internal_assistant_actions SET payload='{}'::jsonb WHERE request_id=:request",
                    "UPDATE internal_assistant_actions SET state='pending',result=NULL,executed_at=NULL WHERE request_id=:request",
                    "DELETE FROM internal_assistant_actions WHERE request_id=:request"):
            with self.factory() as db, self.assertRaises(DBAPIError):
                db.execute(text(sql), {"request": preview["request_id"]}); db.commit()

    def test_new_journal_rls_and_public_roles_have_no_grants(self):
        with self.factory() as db:
            self.assertTrue(db.scalar(text("SELECT relrowsecurity FROM pg_class WHERE oid='internal_assistant_actions'::regclass")))
            grants = db.scalar(text("SELECT count(*) FROM information_schema.table_privileges WHERE table_schema=:schema AND table_name='internal_assistant_actions' AND grantee IN ('PUBLIC','anon','authenticated','service_role')"), {"schema": self.schema})
            self.assertEqual(grants, 0)

    def test_disabled_gate_prevents_preview_or_write(self):
        with patch.object(settings, "internal_assistant_actions_enabled", False), self.assertRaises(boundary.InternalHTTPError) as error:
            self.preview()
        self.assertEqual(error.exception.code, "assistant_disabled")

    def test_actual_http_origin_csrf_confirm_and_private_result(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from routes.internal_assistant import router
        from utils.limiter import limiter
        app = FastAPI(); app.include_router(router); app.state.limiter = limiter
        authentication = self.auth()
        headers = {"Authorization": "Bearer " + self.tokens["admin"], "Origin": "http://testserver"}
        body = {"request_id": str(uuid4()), "action": "listing.edit", "target_id": str(self.listing_id),
                "payload": {"title": "Owned HTTP changed"}}
        with patch.object(boundary, "_new_session", self.factory), patch.object(settings, "allowed_origins", "http://testserver"), \
                patch.object(limiter, "enabled", False), TestClient(app) as client:
            bad_origin = client.post("/internal/assistant/actions/preview", json=body,
                headers=headers | {"Origin": "https://foreign.example"})
            self.assertEqual(bad_origin.status_code, 403)
            self.assertEqual(bad_origin.headers["Cache-Control"], "no-store")
            self.assertEqual(client.post("/internal/assistant/actions/preview", json=body, headers=headers).status_code, 403)
            headers["X-Internal-Assistant-CSRF"] = boundary._csrf(authentication, boundary.Actor(self.ids["admin"], "admin"))
            preview = client.post("/internal/assistant/actions/preview", json=body, headers=headers)
            self.assertEqual(preview.status_code, 200); self.assertEqual(preview.json()["state"], "pending")
            execute = self.execute_body(preview.json())
            self.assertEqual(client.post("/internal/assistant/actions/execute", json=execute | {"confirmed": False}, headers=headers).status_code, 422)
            result = client.post("/internal/assistant/actions/execute", json=execute, headers=headers)
            self.assertEqual(result.status_code, 200); self.assertEqual(result.json()["state"], "executed")
            status = client.post("/internal/assistant/actions/status", json={"request_id": body["request_id"]}, headers=headers)
            self.assertEqual(status.json(), result.json()); self.assertEqual(status.headers["Cache-Control"], "no-store")

    def test_new_http_wrong_methods_remain_private_without_execution(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from routes.internal_assistant import router
        from utils.limiter import limiter
        app = FastAPI(); app.include_router(router); app.state.limiter = limiter
        with TestClient(app) as client:
            for path in ("preview", "execute", "status"):
                result = client.get("/internal/assistant/actions/" + path)
                self.assertEqual(result.status_code, 405); self.assertEqual(result.headers["Cache-Control"], "no-store")


class ActionInputTests(unittest.TestCase):
    def test_no_settings_media_role_or_status_fields_smuggled_into_property_patch(self):
        for payload in ({"status": "active"}, {"owner_id": str(uuid4())}, {"images": ["https://untrusted.example/a.jpg"]},
                        {"settings": {"role": "admin"}}, {"price": True}, {"price": "-1"}, {"price": "NaN"}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                actions.payload_for("listing.edit", payload)

    def test_execute_rejects_integer_confirmation_and_extra_payload(self):
        body = {"request_id": str(uuid4()), "preview_id": str(uuid4()), "preview_sha256": "a" * 64,
            "confirmed": True, "confirmation": "EDIT LISTING " + str(uuid4())}
        for changed in ({"confirmed": 1}, {"confirmed": "true"}, {"payload": {"title": "injected"}}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                ExecuteInput.model_validate(body | changed)

    def test_archive_rejects_overrides_and_draft_rejects_existing_target(self):
        with self.assertRaises(ValueError):
            actions.payload_for("listing.archive", {"delete_permanently": True})
        with self.assertRaises(ValueError):
            PreviewInput.model_validate({"request_id": str(uuid4()), "action": "listing.create_draft",
                "target_id": str(uuid4()), "payload": {}})
