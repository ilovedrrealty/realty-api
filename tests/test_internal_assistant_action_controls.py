"""Source-only supplemental definitions, UNRUN: real owned PG/JWT/ASGI seams.

Reuse setup methods without inheriting/discovering the original 24 definitions.
Only the fixed disposable loopback venue is accepted. No main/lifespan, model,
provider, production row, real account or outbound image operation is invoked.
Generic unchanged CORS preflight is credited to its existing tests; this leaf
checks the new action paths' own body/private-error boundary instead.
"""
import ast
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import importlib.util
import os
from pathlib import Path
from threading import BoundedSemaphore, Event
import time
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4


_spec = importlib.util.spec_from_file_location(
    "owned_assistant_action_fixture_helpers", Path(__file__).with_name("test_internal_assistant_actions.py"))
_base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_base)

import jwt
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from database import get_db
from models.listing_edit import ListingEdit
from models.listing_location_review import ListingLocationReview, ListingLocationReviewRevision
from routes import listings as listing_routes
from routes.internal_assistant import router as assistant_router
from services.assistant_read_budget import BudgetUnavailable, ReadBudget, budget_scope
from utils.limiter import limiter

actions, boundary, settings = _base.actions, _base.boundary, _base.settings
User, Listing, ListingEvent, Journal = _base.User, _base.Listing, _base.ListingEvent, _base.Journal


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires fixed disposable loopback PG")
class InternalAssistantActionControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _base.InternalAssistantActionTests.setUpClass.__func__(cls)

    cleanup_schema = classmethod(_base.InternalAssistantActionTests.cleanup_schema.__func__)

    def setUp(self):
        _base.InternalAssistantActionTests.setUp(self)

    auth = _base.InternalAssistantActionTests.auth
    call = _base.InternalAssistantActionTests.call
    preview = _base.InternalAssistantActionTests.preview
    execute_body = _base.InternalAssistantActionTests.execute_body

    def assert_initial_no_event(self):
        with self.factory() as db:
            self.assertEqual(db.get(Listing, self.listing_id).title, "Owned initial")
            self.assertEqual(db.scalar(select(func.count()).select_from(ListingEvent).where(
                ListingEvent.listing_id == self.listing_id)), 0)

    def journal_count(self):
        with self.factory() as db:
            return db.scalar(select(func.count()).select_from(Journal).where(Journal.actor_id == self.ids["admin"]))

    def listings_client(self):
        app = FastAPI()
        app.include_router(listing_routes.router)
        def owned_db():
            with self.factory() as db:
                yield db
        app.dependency_overrides[get_db] = owned_db
        return TestClient(app)

    def authorization(self, name="admin"):
        return {"Authorization": "Bearer " + self.tokens[name]}

    def test_associated_review_and_pending_edit_staleness_refuse_issued_preview(self):
        with self.factory() as db:
            db.add(ListingLocationReview(listing_id=self.listing_id, review_status="unreviewed",
                public_precision="exact", review_note="Owned initial evidence"))
            db.commit()
        preview = self.preview()
        with self.factory() as db:
            db.get(ListingLocationReview, self.listing_id).review_note = "Owned changed evidence"
            db.commit()
        result = self.call("action_execute", self.execute_body(preview))
        self.assertEqual((result["state"], result["result"]["code"]), ("refused", "target_changed"))
        self.assert_initial_no_event()

        preview = self.preview()
        with self.factory() as db:
            pending = ListingEdit(listing_id=self.listing_id, submitted_by=self.ids["owner"],
                proposed_data={"title": "Owned proposal"}, status="pending")
            db.add(pending); db.flush(); pending_id = pending.id; db.commit()
        result = self.call("action_execute", self.execute_body(preview))
        self.assertEqual((result["state"], result["result"]["code"]), ("refused", "target_changed"))
        self.assert_initial_no_event()

        preview = self.preview()
        with self.factory() as db:
            db.get(ListingEdit, pending_id).proposed_data = {"title": "Owned revised proposal"}
            db.commit()
        result = self.call("action_execute", self.execute_body(preview))
        self.assertEqual((result["state"], result["result"]["code"]), ("refused", "target_changed"))
        self.assert_initial_no_event()

    def test_actual_database_expiry_after_held_target_lock_prevents_write(self):
        # Shorten only this fixture preview's interval. Both execute clock reads
        # stay real DB clock_timestamp(), with the actual target lock held.
        with patch.object(actions, "TTL", timedelta(milliseconds=700)):
            preview = self.preview()
        expiry = datetime.fromisoformat(preview["expires_at"])
        reached_target = Event()
        original_target = actions._target
        def signaled_target(db, identity):
            reached_target.set()
            return original_target(db, identity)
        with self.factory() as blocker:
            blocker.query(Listing).filter(Listing.id == self.listing_id).with_for_update().one()
            with ThreadPoolExecutor(max_workers=1) as pool, patch.object(actions, "_target", signaled_target):
                future = pool.submit(self.call, "action_execute", self.execute_body(preview))
                try:
                    self.assertTrue(reached_target.wait(1), "Execution must reach target after the first expiry guard")
                    now = blocker.scalar(select(func.clock_timestamp()))
                    delay = max(0, (expiry - now).total_seconds() + 0.025)
                    self.assertLessEqual(delay, 0.75)
                    blocker.execute(text("SELECT pg_sleep(:delay)"), {"delay": delay})
                finally:
                    blocker.rollback()
                result = future.result(timeout=3)
        self.assertEqual((result["state"], result["result"]["code"]), ("expired", "preview_expired"))
        self.assert_initial_no_event()
        self.assertEqual(self.call("action_status", {"request_id": preview["request_id"]}), result)

    def test_other_current_admin_cannot_access_or_execute_another_actor_request(self):
        preview = self.preview()
        with self.factory() as db:
            other = User(email=uuid4().hex + "@example.invalid", display_name="Owned second Admin",
                role="admin", status="active", email_verified=True, password_hash="SYNTHETIC-NOT-A-CREDENTIAL")
            db.add(other); db.flush(); other_id = other.id; db.commit()
        token = jwt.encode({"sub": str(other_id), "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
            settings.jwt_secret, algorithm="HS256")
        authentication = self.auth(token=token)
        actor = boundary.Actor(other_id, "admin")
        def other_call(kind, value):
            budget = ReadBudget(time.monotonic() + 20)
            with budget_scope(budget):
                return actions.perform(kind, value, authentication=authentication, expected_actor=actor,
                    csrf_values=[boundary._csrf(authentication, actor)], budget=budget)
        for kind, body in (("action_status", {"request_id": preview["request_id"]}),
                           ("action_execute", self.execute_body(preview))):
            with self.subTest(kind=kind), self.assertRaises(boundary.InternalHTTPError) as error:
                other_call(kind, body)
            self.assertEqual(error.exception.status, 409)
        other_preview = other_call("action_preview", {"request_id": preview["request_id"],
            "action": "listing.edit", "target_id": str(self.listing_id), "payload": {"title": "Other owned plan"}})
        self.assertNotEqual(other_preview["preview_id"], preview["preview_id"])
        with self.assertRaises(boundary.InternalHTTPError) as error:
            other_call("action_execute", self.execute_body(preview))
        self.assertEqual(error.exception.status, 409)
        with self.factory() as db:
            rows = db.query(Journal).filter(Journal.request_id == UUID(preview["request_id"])).all()
            self.assertEqual({row.actor_id for row in rows}, {self.ids["admin"], other_id})
            self.assertTrue(all(row.state == "pending" for row in rows))
        self.assert_initial_no_event()

    def test_suspend_or_unverify_current_actor_refuses_retained_confirmation(self):
        for field, value in (("status", "suspended"), ("email_verified", False)):
            with self.subTest(field=field):
                preview = self.preview()
                with self.factory() as db:
                    setattr(db.get(User, self.ids["admin"]), field, value); db.commit()
                try:
                    with self.assertRaises(HTTPException) as error:
                        self.call("action_execute", self.execute_body(preview))
                    self.assertEqual(error.exception.status_code, 403)
                    with self.factory() as db:
                        row = db.query(Journal).filter(Journal.actor_id == self.ids["admin"],
                            Journal.request_id == UUID(preview["request_id"])).one()
                        self.assertEqual(row.state, "pending")
                    self.assert_initial_no_event()
                finally:
                    with self.factory() as db:
                        user = db.get(User, self.ids["admin"])
                        user.status, user.email_verified = "active", True; db.commit()

    def test_new_action_http_body_failures_are_private_and_do_not_submit_workers(self):
        app = FastAPI(); app.include_router(assistant_router); app.state.limiter = limiter
        # Exact existing main middleware keywords, without importing main or its
        # startup. No new CORS behavior is introduced by these action routes.
        source = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf8"))
        matches = [node for node in ast.walk(source) if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute) and node.func.attr == "add_middleware"
            and node.args and isinstance(node.args[0], ast.Name) and node.args[0].id == "CORSMiddleware"]
        self.assertEqual(len(matches), 1)
        options = {kw.arg: ast.literal_eval(kw.value) for kw in matches[0].keywords if kw.arg != "allow_origins"}
        app.add_middleware(CORSMiddleware, allow_origins=["http://testserver"], **options)
        headers = self.authorization() | {"Origin": "http://testserver", "Content-Type": "application/json"}
        with patch.object(settings, "allowed_origins", "http://testserver"), patch.object(limiter, "enabled", False), \
                patch.object(boundary, "submit", wraps=boundary.submit) as submitted, TestClient(app) as client:
            for path, maximum in (("preview", 20000), ("execute", 1024), ("status", 256)):
                url = "/internal/assistant/actions/" + path
                cases = ((url, b"x" * (maximum + 1), headers, 413),
                    (url, b'{"private":"PRIVATE-RAW","private":1}', headers, 422),
                    (url + "?private=PRIVATE-QUERY", b"{}", headers, 422),
                    (url, b"PRIVATE-TEXT", headers | {"Content-Type": "text/plain"}, 415),
                    (url, b"{}", list(headers.items()) + [("Origin", "http://testserver")], 403))
                for target, body, sent_headers, status in cases:
                    with self.subTest(path=path, status=status):
                        result = client.post(target, content=body, headers=sent_headers)
                        self.assertEqual(result.status_code, status)
                        self.assertEqual(result.json(), {"error": "invalid_assistant_request" if status != 403
                            else "assistant_request_refused"})
                        self.assertEqual(result.headers.get("cache-control"), "no-store")
                        self.assertEqual(result.headers.get("pragma"), "no-cache")
                        self.assertTrue({"cookie", "authorization", "origin"}.issubset(
                            {value.strip().lower() for value in result.headers.get("vary", "").split(",")}))
                        self.assertNotIn("PRIVATE", result.text)
            submitted.assert_not_called()
        self.assertEqual(self.journal_count(), 0)
        self.assert_initial_no_event()

    def test_canceled_action_worker_keeps_lease_until_actual_exit_and_rolls_back(self):
        with self.factory() as db:
            second = Listing(title="Owned second target", type="villa", transaction="sale", price=100,
                location="Owned area", submitted_by=self.ids["owner"], status="active")
            db.add(second); db.flush(); second_id = second.id; db.commit()
        requests = [{"request_id": str(uuid4()), "action": "listing.edit", "target_id": str(target),
            "payload": {"title": "Owned blocked preview"}} for target in (self.listing_id, second_id)]
        entered = {body["request_id"]: Event() for body in requests}
        release = Event(); original_preview = actions._preview
        def held_preview(db, request, actor, session_sha, prior, now):
            result = original_preview(db, request, actor, session_sha, prior, now)
            entered[request.request_id].set()
            if not release.wait(2):
                raise AssertionError("Owned test must release its workers within two seconds")
            return result
        authentication = self.auth(); actor = boundary.Actor(self.ids["admin"], "admin")
        csrf = [boundary._csrf(authentication, actor)]
        slots = BoundedSemaphore(2)
        with ThreadPoolExecutor(max_workers=2) as executor, patch.object(boundary, "_EXECUTOR", executor), \
                patch.object(boundary, "_SLOTS", slots), patch.object(boundary, "_new_session", self.factory), \
                patch.object(actions, "_preview", held_preview):
            jobs = []
            try:
                jobs = [boundary.submit("action_preview", value, authentication, csrf) for value in requests]
                self.assertTrue(all(event.wait(1) for event in entered.values()))
                jobs[0].stop()
                with self.assertRaises(boundary.InternalHTTPError) as error:
                    boundary.submit("action_status", {"request_id": requests[0]["request_id"]}, authentication, csrf)
                self.assertEqual((error.exception.status, error.exception.code), (429, "assistant_busy"))
            finally:
                release.set()
                # Drain both workers while the owned semaphore/executor patches
                # still apply; even a failed assertion cannot leak admission.
                outcomes = []
                for job in jobs:
                    try:
                        outcomes.append(job.future.result(timeout=3))
                    except BaseException as error:
                        outcomes.append(error)
            self.assertEqual(len(outcomes), 2)
            self.assertIsInstance(outcomes[0], BudgetUnavailable)
            self.assertEqual(outcomes[1]["state"], "pending")
            self.assertTrue(slots.acquire(blocking=False)); self.assertTrue(slots.acquire(blocking=False))
            self.assertFalse(slots.acquire(blocking=False)); slots.release(); slots.release()
        with self.factory() as db:
            rows = db.query(Journal).filter(Journal.actor_id == self.ids["admin"]).all()
            self.assertEqual([str(row.request_id) for row in rows], [requests[1]["request_id"]])
            self.assertEqual(db.get(Listing, second_id).title, "Owned second target")
        self.assert_initial_no_event()

    def test_normal_create_role_and_moderation_contract_is_preserved(self):
        body = {"title": "Owned normal create", "type": "villa", "transaction": "sale", "price": "100.00",
            "location": "Owned area", "currency": "USD", "images": [], "features": [], "tags": [],
            "video_links": [], "included_utilities": []}
        with patch.object(listing_routes, "generate_share_image", return_value="SYNTHETIC-NORMAL-IMAGE") as image, \
                patch.object(listing_routes, "maybe_regenerate_share_image") as regenerate, self.listings_client() as client:
            self.assertEqual(client.post("/listings", json=body, headers=self.authorization("buyer")).status_code, 403)
            self.assertEqual(client.post("/listings", json=body, headers=self.authorization("owner")).status_code, 422)
            image.assert_not_called()
            created = []
            for role, transaction, status in (("owner", "rent", "pending_approval"),
                    ("realtor", "sale", "pending_approval"), ("admin", "sale", "active")):
                with self.subTest(role=role):
                    response = client.post("/listings", json=body | {"transaction": transaction}, headers=self.authorization(role))
                    self.assertEqual(response.status_code, 201)
                    value = response.json(); created.append(UUID(value["id"]))
                    self.assertEqual(value["status"], status)
                    with self.factory() as db:
                        listing = db.get(Listing, created[-1])
                        self.assertEqual(listing.submitted_by, self.ids[role])
                        self.assertEqual(listing.owner_id, self.ids["owner"] if role == "owner" else None)
                        self.assertEqual(listing.share_image_url, "SYNTHETIC-NORMAL-IMAGE")
                        self.assertEqual(db.scalar(select(func.count()).select_from(ListingEvent).where(
                            ListingEvent.listing_id == listing.id, ListingEvent.event_type == "submitted")), 1)
            self.assertEqual(image.call_count, 3); regenerate.assert_not_called()
        self.assertEqual(self.journal_count(), 0)

    def test_normal_active_owner_edit_stays_pending_without_live_write_or_image(self):
        with self.factory() as db:
            listing = db.get(Listing, self.listing_id)
            listing.transaction, listing.owner_id = "rent", self.ids["owner"]; db.commit()
        with patch.object(listing_routes, "generate_share_image") as create_image, \
                patch.object(listing_routes, "maybe_regenerate_share_image") as regenerate, self.listings_client() as client:
            response = client.put("/listings/" + str(self.listing_id), json={"title": "Owned proposed title"},
                headers=self.authorization("owner"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["title"], "Owned initial")
            create_image.assert_not_called(); regenerate.assert_not_called()
        with self.factory() as db:
            listing = db.get(Listing, self.listing_id)
            self.assertEqual((listing.title, listing.status), ("Owned initial", "active"))
            pending = db.query(ListingEdit).filter(ListingEdit.listing_id == self.listing_id).one()
            self.assertEqual((pending.status, pending.submitted_by), ("pending", self.ids["owner"]))
            self.assertEqual(pending.proposed_data, {"title": "Owned proposed title"})
            self.assertEqual(db.scalar(select(func.count()).select_from(ListingEvent).where(
                ListingEvent.listing_id == listing.id, ListingEvent.event_type == "edit_submitted")), 1)
        self.assertEqual(self.journal_count(), 0)

    def test_normal_admin_edit_and_soft_archive_keep_shared_stage_side_effects(self):
        with self.factory() as db:
            listing = db.get(Listing, self.listing_id)
            listing.status, listing.rejection_reason = "rejected", "Owned rejection"
            listing.images = ["https://example.invalid/old.webp"]
            listing.room_photo_tour_snapshot = {"owned_marker": True}
            listing.latitude, listing.longitude = 19.75, -70.40
            listing.maps_url = "https://www.google.com/maps?q=19.75,-70.40"
            staged = ListingEdit(listing_id=listing.id, submitted_by=self.ids["owner"], status="pending",
                proposed_data={"room_photo_tour": {"owned_marker": True}}, room_photo_tour_base_gallery_sha256="a" * 64)
            db.add(staged); db.flush(); staged_id = staged.id; db.commit()
        with patch.object(listing_routes, "generate_share_image") as create_image, \
                patch.object(listing_routes, "maybe_regenerate_share_image") as regenerate, self.listings_client() as client:
            response = client.put("/listings/" + str(self.listing_id), headers=self.authorization(), json={
                "title": "Owned ordinary direct edit", "images": ["https://example.invalid/new.webp"],
                "latitude": None, "longitude": None, "maps_url": None})
            self.assertEqual(response.status_code, 200)
            regenerate.assert_called_once(); create_image.assert_not_called()
            with self.factory() as db:
                listing = db.get(Listing, self.listing_id)
                self.assertEqual((listing.title, listing.status), ("Owned ordinary direct edit", "pending_approval"))
                self.assertIsNone(listing.rejection_reason)
                self.assertEqual(listing.images, ["https://example.invalid/new.webp"])
                self.assertIsNone(listing.room_photo_tour_snapshot)
                self.assertIsNone(db.get(ListingEdit, staged_id).room_photo_tour_base_gallery_sha256)
                self.assertEqual((listing.latitude, listing.longitude, listing.maps_url), (None, None, None))
                self.assertIsNotNone(db.get(ListingLocationReview, self.listing_id))
                self.assertEqual(db.scalar(select(func.count()).select_from(ListingLocationReviewRevision).where(
                    ListingLocationReviewRevision.listing_id == self.listing_id)), 1)
                # Re-seed a pending gallery binding to independently prove that
                # ordinary archive still invalidates it, even without new images.
                listing.room_photo_tour_snapshot = {"owned_marker": "archive"}
                db.get(ListingEdit, staged_id).room_photo_tour_base_gallery_sha256 = "b" * 64
                db.commit()
            archived = client.delete("/listings/" + str(self.listing_id), headers=self.authorization())
            self.assertEqual((archived.status_code, archived.content), (204, b""))
            self.assertEqual(regenerate.call_count, 1); create_image.assert_not_called()
        with self.factory() as db:
            listing = db.get(Listing, self.listing_id)
            self.assertIsNotNone(listing)
            self.assertEqual(listing.status, "archived")
            self.assertIsNone(listing.room_photo_tour_snapshot)
            self.assertIsNone(db.get(ListingEdit, staged_id).room_photo_tour_base_gallery_sha256)
            self.assertEqual(db.scalar(select(func.count()).select_from(ListingEvent).where(
                ListingEvent.listing_id == self.listing_id)), 0)
        self.assertEqual(self.journal_count(), 0)
