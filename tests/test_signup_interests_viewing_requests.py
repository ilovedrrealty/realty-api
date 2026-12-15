"""Focused new source definitions: owned loopback PG, synthetic accounts, zero provider dispatch."""
import importlib.util
import io
import json
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from sqlalchemy import text
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import UUID, uuid4
import unittest

# Reuse setup/cleanup helpers, never inherit or rediscover the old test cases.
_spec = importlib.util.spec_from_file_location("_viewing_interest_owned_fixture", Path(__file__).with_name("test_property_inquiry.py"))
_fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fixture)
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from pydantic import ValidationError
from models.pending_user import PendingUser
from models.user import User
from models.lead import Lead
from models.lead_delivery import LeadDeliveryJob
from models.assignment_notification import AssignmentEmailJob, AssignmentEvent
from models.listing import Listing
from routes import auth, viewing_requests
from schemas.auth import RegisterRequest, GoogleAuthRequest
from schemas.signup_interests import normalize_signup_interests
from config import settings
from utils.limiter import limiter


class SignupInterestInputTests(unittest.TestCase):
    def test_finite_multiple_preferences_do_not_accept_privileged_or_duplicate_choices(self):
        self.assertEqual(normalize_signup_interests(["professional", "buyer", "investor"]), ["buyer", "investor", "professional"])
        for bad in (["admin"], ["buyer", "buyer"], ["unknown"], "buyer", None):
            with self.assertRaises(ValueError): normalize_signup_interests(bad)
        request = RegisterRequest(display_name="Synthetic", email="new@example.com", password="Synthetic!123", signup_interests=["realtor", "owner"], role="admin")
        self.assertEqual(request.signup_interests, ["owner", "realtor"])
        self.assertNotIn("role", request.model_dump())
        self.assertEqual(GoogleAuthRequest(access_token="synthetic").signup_interests, [])


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires disposable loopback Postgres")
class SignupViewingRequestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        if url.host not in {"127.0.0.1", "localhost"} or url.port != 55449 or url.database != "ildr_platform_test_20261025":
            raise ValueError("Use the exact disposable owned test venue")
        _fixture.PropertyInquiryTests.setUpClass.__func__(cls)
        cls.client.app.include_router(viewing_requests.router)
        cls.client.app.include_router(auth.router)

    @classmethod
    def tearDownClass(cls):
        _fixture.PropertyInquiryTests.tearDownClass.__func__(cls)

    def setUp(self):
        with Session(self.engine) as db:
            db.query(AssignmentEmailJob).delete(); db.query(AssignmentEvent).delete(); db.commit()
        _fixture.PropertyInquiryTests.setUp(self)
        self.client.cookies.clear()
        p = patch.object(settings, "customer_messages_enabled", True); p.start(); self.addCleanup(p.stop)

    counts = _fixture.PropertyInquiryTests.counts

    def payload(self, **changes):
        listing = str(self.listings["active"])
        return {"submission_id": str(uuid4()), "listing_id": listing, "contact_source": "guest",
            "name": "Synthetic guest", "email": "guest@example.com", "note": "Please arrange a viewing",
            "tracking": {"form": "property_inquiry", "page_path": "/listing/" + listing + "/", "locale": "en",
                "intent": "general", "contact_consent": True, "measurement_consent": "denied"}, **changes}

    def profile(self, **changes):
        value = self.payload(contact_source="profile", profile_user_id=str(self.user_ids["buyer"]), **changes)
        value.pop("name", None); value.pop("email", None)
        return value

    def post(self, payload, **kwargs):
        return self.client.post("/leads/viewing-request", json=payload, **kwargs)

    def test_guest_request_is_a_real_private_lead_with_atomic_outbox_and_no_account_or_calendar_confirmation(self):
        body = self.payload(mode="virtual", preferred_at=(datetime.now(timezone(timedelta(hours=-4))) + timedelta(days=1)).isoformat())
        first = self.post(body); self.assertEqual(first.status_code, 201, first.text)
        self.assertTrue(first.json()["viewing_request_registered"]); self.assertEqual(first.json()["status"], "new")
        self.assertEqual(first.headers["cache-control"], "no-store")
        with Session(self.engine) as db:
            row = db.get(Lead, UUID(first.json()["id"]))
            self.assertEqual(row.viewing_request["mode"], "virtual"); self.assertIn("Viewing request", row.message)
            self.assertEqual(row.type, "property_inquiry"); self.assertIsNone(row.from_user_id)
            self.assertNotIn("virtual", str(row.tracking)); self.assertEqual(db.query(User).count(), 3)
        before = self.counts(); second = self.post(body)
        self.assertEqual(second.json()["id"], first.json()["id"]); self.assertEqual(self.counts(), before)
        self.assertEqual(before, (1, 7))

    def test_profile_contact_is_server_derived_for_current_verified_roles_and_caller_override_is_refused(self):
        for role in ("buyer", "owner", "admin"):
            bad = self.profile(); bad["profile_user_id"] = str(self.user_ids[role]); bad["email"] = "forged@example.com"
            self.assertEqual(self.post(bad, headers=self.headers[role]).status_code, 422)
            good = self.profile(); good["profile_user_id"] = str(self.user_ids[role])
            result = self.post(good, headers=self.headers[role]); self.assertEqual(result.status_code, 201, result.text)
            with Session(self.engine) as db:
                row = db.get(Lead, UUID(result.json()["id"])); user = db.get(User, self.user_ids[role])
                self.assertEqual((row.from_user_id, row.email, row.name), (user.id, user.email, user.display_name))
                self.assertEqual(user.role, role); self.assertEqual(row.viewing_request["contact_source"], "profile")
        self.assertEqual(self.post(self.profile()).status_code, 401)

    def test_guest_requires_explicit_consent_contact_and_plain_finite_fields(self):
        values = [self.payload(name=None), self.payload(email=None), self.payload(email="not-email"), self.payload(phone="+1"), self.payload(note="x" * 1001), self.payload(role="admin"), self.payload(from_user_id=str(self.user_ids["admin"]))]
        denied = self.payload(); denied["tracking"]["contact_consent"] = False; values.append(denied)
        for body in values:
            result = self.post(body); self.assertEqual(result.status_code, 422, result.text)
            self.assertTrue(result.json()["safe_to_edit"]); self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(self.counts(), (0, 0))

    def test_only_current_public_property_accepts_a_new_request_and_private_errors_do_not_disclose_titles(self):
        for state in ("draft", "archived", "pending_approval", "rejected"):
            listing = str(self.listings[state]); body = self.payload(listing_id=listing)
            body["tracking"]["page_path"] = "/listing/" + listing + "/"
            result = self.post(body); self.assertEqual(result.status_code, 404, result.text)
            self.assertNotIn("Synthetic private title", result.text); self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(self.counts(), (0, 0))

    def test_same_actor_retry_keeps_original_contact_after_profile_change_and_withdrawal_without_requeue(self):
        body = self.profile(); first = self.post(body, headers=self.headers["buyer"]); self.assertEqual(first.status_code, 201, first.text)
        with Session(self.engine) as db:
            user = db.get(User, self.user_ids["buyer"]); old = (user.display_name, user.email)
            user.display_name = "Updated profile"; user.email = "updated-profile@example.com"
            db.get(Listing, self.listings["active"]).status = "archived"; db.commit()
        self.addCleanup(self.restore_profile, old)
        body["tracking"]["locale"] = "es"
        retry = self.post(body, headers=self.headers["buyer"])
        self.assertEqual(retry.status_code, 201, retry.text); self.assertEqual(retry.json()["id"], first.json()["id"])
        with Session(self.engine) as db:
            row = db.get(Lead, UUID(first.json()["id"])); self.assertEqual((row.name, row.email), old)
        self.assertEqual(self.counts(), (1, 7))

    def restore_profile(self, old):
        with Session(self.engine) as db:
            u = db.get(User, self.user_ids["buyer"]); u.display_name, u.email = old; db.commit()

    def test_guest_retry_ignores_non_authoritative_attribution_changes_but_not_contact_or_intent_changes(self):
        body = self.payload(); first = self.post(body); self.assertEqual(first.status_code, 201, first.text)
        body["tracking"]["locale"] = "es"
        self.assertEqual(self.post(body).json()["id"], first.json()["id"])
        for changes in ({"email": "other@example.com"}, {"note": "Changed purpose"}, {"contact_source": "profile", "profile_user_id": str(self.user_ids["owner"]), "name": None, "email": None}):
            result = self.post({**body, **changes}, headers=self.headers["owner"] if changes.get("contact_source") == "profile" else {})
            self.assertIn(result.status_code, (401, 409), result.text)
        self.assertEqual(self.counts(), (1, 7))

    def test_concurrent_same_request_has_one_lead_and_one_outbox(self):
        body = self.payload()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [f.result(timeout=8) for f in [pool.submit(self.post, body), pool.submit(self.post, body)]]
        self.assertIn(201, [r.status_code for r in results], [r.text for r in results])
        for result in results:
            self.assertIn(result.status_code, (201, 409), result.text)
            if result.status_code == 409: self.assertNotIn("safe_to_edit", result.json())
        recovered = self.post(body); self.assertEqual(recovered.status_code, 201, recovered.text)
        for result in results:
            if result.status_code == 201: self.assertEqual(result.json()["id"], recovered.json()["id"])
        self.assertEqual(self.counts(), (1, 7))

    def test_proven_pre_storage_time_and_profile_contact_rejections_can_be_corrected(self):
        zone = timezone(timedelta(hours=-4))
        for offset in (timedelta(days=-1), timedelta(days=366)):
            before = self.counts()
            body = self.payload(preferred_at=(datetime.now(zone) + offset).isoformat())
            rejected = self.post(body)
            self.assertEqual(rejected.status_code, 422, rejected.text)
            self.assertTrue(rejected.json()["safe_to_edit"])
            self.assertEqual(rejected.headers["cache-control"], "no-store")
            self.assertEqual(self.counts(), before)
            body["preferred_at"] = (datetime.now(zone) + timedelta(days=1)).isoformat()
            corrected = self.post(body)
            self.assertEqual(corrected.status_code, 201, corrected.text)
            self.assertEqual(self.post(body).json()["id"], corrected.json()["id"])
        with Session(self.engine) as db:
            user = db.get(User, self.user_ids["buyer"])
            old = (user.display_name, user.email); user.display_name = ""; db.commit()
        self.addCleanup(self.restore_profile, old)
        before = self.counts(); body = self.profile()
        rejected = self.post(body, headers=self.headers["buyer"])
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertTrue(rejected.json()["safe_to_edit"]); self.assertEqual(self.counts(), before)
        self.restore_profile(old)
        corrected = self.post(body, headers=self.headers["buyer"])
        self.assertEqual(corrected.status_code, 201, corrected.text)
        self.assertEqual(self.counts(), (3, 21))

    def test_same_uuid_inflight_at_preferred_time_boundary_retains_recovery_until_commit(self):
        base = datetime.now(timezone.utc)
        expired, holding, release = Event(), Event(), Event()
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                value = base + (timedelta(minutes=1) if expired.is_set() else timedelta())
                return value.astimezone(tz) if tz else value.replace(tzinfo=None)
        body = self.payload(preferred_at=(base + timedelta(seconds=30)).astimezone(timezone(timedelta(hours=-4))).isoformat())
        original = viewing_requests.submit_new_lead
        def held_submit(lead, db, user):
            self.assertTrue(db.execute(text("SELECT EXISTS(SELECT FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory' AND granted)" )).scalar())
            holding.set()
            self.assertTrue(release.wait(10), "bounded held pre-commit request")
            return original(lead, db, user)
        with patch.object(viewing_requests, "datetime", Clock), patch.object(viewing_requests, "submit_new_lead", side_effect=held_submit):
            with ThreadPoolExecutor(max_workers=1) as pool:
                first_future = pool.submit(self.post, body)
                try:
                    self.assertTrue(holding.wait(5), "first request passes time check and holds actual transaction lock")
                    expired.set()
                    duplicate = self.post(body)
                    self.assertEqual(duplicate.status_code, 409, duplicate.text)
                    self.assertNotIn("safe_to_edit", duplicate.json())
                    self.assertEqual(self.counts(), (0, 0))
                finally:
                    release.set()
                first = first_future.result(timeout=20)
                self.assertEqual(first.status_code, 201, first.text)
            retry = self.post(body)
            self.assertEqual(retry.status_code, 201, retry.text)
            self.assertEqual(retry.json()["id"], first.json()["id"])
            self.assertNotIn("safe_to_edit", retry.json())
        self.assertEqual(self.counts(), (1, 7))
        # Even an HTTP422 after an actual commit must retain the uncertain UUID.
        ambiguous = self.payload()
        def committed_then_422(lead, db, user):
            original(lead, db, user)
            raise viewing_requests.HTTPException(422, "Synthetic response failure after commit")
        with patch.object(viewing_requests, "submit_new_lead", side_effect=committed_then_422):
            response = self.post(ambiguous)
        self.assertEqual(response.status_code, 422, response.text)
        self.assertNotIn("safe_to_edit", response.json())
        recovered = self.post(ambiguous)
        self.assertEqual(recovered.status_code, 201, recovered.text)
        self.assertEqual(self.counts(), (2, 14))

    def test_assigned_buyer_stays_with_approved_agent_and_never_routes_contact_to_other_listing_agent(self):
        with Session(self.engine) as db:
            other = User(email="other-listing-agent@example.com", display_name="Other listing agent", role="realtor", status="active", email_verified=True)
            db.add(other); db.flush(); other_id = other.id
            buyer = db.get(User, self.user_ids["buyer"]); buyer.assigned_realtor_id = self.user_ids["admin"]
            db.get(Listing, self.listings["active"]).assigned_realtor_id = other_id; db.commit()
        def clean():
            with Session(self.engine) as db:
                db.get(User, self.user_ids["buyer"]).assigned_realtor_id = None
                db.get(Listing, self.listings["active"]).assigned_realtor_id = None
                db.query(AssignmentEmailJob).delete(); db.query(AssignmentEvent).delete()
                db.query(LeadDeliveryJob).delete(); db.query(Lead).delete()
                db.query(User).filter(User.id == other_id).delete(); db.commit()
        self.addCleanup(clean)
        body = self.profile(); result = self.post(body, headers=self.headers["buyer"])
        self.assertEqual(result.status_code, 201, result.text)
        with Session(self.engine) as db:
            lead = db.get(Lead, UUID(result.json()["id"]))
            self.assertEqual(lead.assigned_realtor_id, self.user_ids["admin"])
            self.assertNotEqual(lead.assigned_realtor_id, other_id); self.assertEqual(lead.status, "assigned")
            for job in db.query(LeadDeliveryJob).filter_by(lead_id=lead.id):
                self.assertNotIn("other-listing-agent@example.com", (job.payload.get("body") or {}).get("to", []))
        token = _fixture.jwt.encode({"sub": str(other_id), "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, settings.jwt_secret, algorithm="HS256")
        denied = self.client.get("/realtor/leads", headers={"Authorization": "Bearer " + token})
        self.assertEqual(denied.status_code, 200, denied.text); self.assertEqual(denied.json(), [])
        self.assertEqual(self.post(body, headers=self.headers["owner"]).status_code, 409)

    def test_body_origin_and_shared_rate_limit_refuse_before_new_storage(self):
        wrong = self.post(self.payload(), headers={"Origin": "https://not-authorized.example"})
        self.assertEqual(wrong.status_code, 403)
        self.assertEqual(self.post(self.payload(note="x" * 9000)).status_code, 413)
        limiter._storage.reset()
        try:
            with patch.object(limiter, "enabled", True):
                body = self.payload()
                for _ in range(3): self.assertEqual(self.post(body).status_code, 201)
                generic = _fixture.PropertyInquiryTests.payload(self)
                self.assertEqual(self.client.post("/leads", json=generic).status_code, 429)
        finally:
            limiter._storage.reset()
        self.assertEqual(self.counts(), (1, 7))

    def test_password_signup_interests_survive_verification_without_role_grants(self):
        address = "new-signup@example.com"
        with patch.object(auth, "send_verification_email"):
            registered = self.client.post("/auth/register", json={"display_name": "New applicant", "email": address, "phone": "+5491123456789", "password": "Synthetic!Password123", "signup_interests": ["realtor", "professional", "owner"]})
        self.assertEqual(registered.status_code, 201, registered.text)
        with Session(self.engine) as db:
            pending = db.query(PendingUser).filter_by(email=address).one(); code = pending.verification_code
            self.assertEqual(pending.signup_interests, ["owner", "realtor", "professional"])
        result = self.client.post("/auth/verify", json={"email": address, "code": code, "locale": "es"})
        self.assertEqual(result.status_code, 200, result.text)
        with Session(self.engine) as db:
            user = db.query(User).filter_by(email=address).one(); identity = user.id
            self.assertEqual(user.role, "buyer"); self.assertEqual(user.signup_interests, ["owner", "realtor", "professional"])
            self.assertEqual(user.phone, "+5491123456789")
        self.cleanup_user(identity)

    def cleanup_user(self, identity):
        self.client.cookies.clear()
        with Session(self.engine) as db:
            db.query(LeadDeliveryJob).filter(LeadDeliveryJob.user_id == identity).delete()
            db.query(User).filter(User.id == identity).delete(); db.commit()

    def test_new_google_signup_stores_interests_but_existing_google_login_never_overwrites_them_or_role(self):
        address = "new-google@example.com"
        info = {"sub": "synthetic-google-" + uuid4().hex, "email": address, "name": "Google applicant", "email_verified": True}
        def response(*args, **kwargs): return io.BytesIO(json.dumps(info).encode())
        with patch.object(auth.urllib.request, "urlopen", side_effect=response):
            first = self.client.post("/auth/google", json={"access_token": "synthetic", "locale": "en", "signup_interests": ["investor", "renter"]})
            self.assertEqual(first.status_code, 200, first.text)
            with Session(self.engine) as db:
                user = db.query(User).filter_by(email=address).one(); identity = user.id
                self.assertEqual(user.role, "buyer"); self.assertEqual(user.signup_interests, ["renter", "investor"])
                before = db.query(LeadDeliveryJob).filter(LeadDeliveryJob.user_id == identity).count()
            again = self.client.post("/auth/google", json={"access_token": "synthetic", "locale": "en", "signup_interests": ["realtor"]})
            self.assertEqual(again.status_code, 200, again.text)
        with Session(self.engine) as db:
            user = db.get(User, identity); self.assertEqual(user.signup_interests, ["renter", "investor"]); self.assertEqual(user.role, "buyer")
            self.assertEqual(db.query(LeadDeliveryJob).filter(LeadDeliveryJob.user_id == identity).count(), before)
        self.cleanup_user(identity)
