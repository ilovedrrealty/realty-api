"""Real viewing intake/assignment outbox contracts in owned loopback PostgreSQL.

Reuse only fixture helpers, never inherit the old cases. Real external transport,
application startup, production data and historical notification replay are forbidden.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

_spec = importlib.util.spec_from_file_location("_automatic_assignment_owned_fixture",
    Path(__file__).with_name("test_assignment_notification.py"))
_fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fixture)

import httpx
from sqlalchemy.exc import SQLAlchemyError
from config import settings
from models.assignment_notification import AssignmentEmailJob as Job, AssignmentEvent as Event
from models.lead import Lead
from models.lead_delivery import LeadDeliveryJob
from models.listing import Listing
from models.site_settings import SiteSettings
from models.user import User
from routes import leads, viewing_requests
from services import assignment_notification as service
from utils.limiter import limiter


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires fixed owned loopback PostgreSQL")
class AutomaticAssignmentNotificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _fixture.AssignmentNotificationTests.setUpClass.__func__(cls)
        cls.app.state.limiter = limiter
        cls.app.include_router(viewing_requests.router)

    cleanup_schema = classmethod(_fixture.AssignmentNotificationTests.cleanup_schema.__func__)
    mock_transport = _fixture.AssignmentNotificationTests.mock_transport
    jobs = _fixture.AssignmentNotificationTests.jobs

    def setUp(self):
        _fixture.AssignmentNotificationTests.setUp(self)
        for patcher in (
            patch.object(limiter, "enabled", False),
            patch.object(settings, "customer_messages_enabled", True),
            patch.object(settings, "ghl_enabled", False),
            patch.object(leads.ghl, "create_contact"),
            patch.object(leads, "send_lead_notification"),
        ):
            patcher.start(); self.addCleanup(patcher.stop)
        with self.Session.begin() as db:
            db.add(SiteSettings(id=1, data={"notify_email": "team-one@example.com,team-two@example.com"}))
            buyer = db.get(User, self.ids["buyer"])
            buyer.assigned_realtor_id = self.ids["agent"]
            buyer.phone = "+5491123456789"
            db.get(Listing, self.listing_id).assigned_realtor_id = self.ids["second"]

    def body(self, source="profile"):
        value = {"submission_id": str(uuid4()), "listing_id": str(self.listing_id),
            "contact_source": source, "mode": "virtual", "note": "Synthetic viewing request",
            "tracking": {"form": "property_inquiry", "page_path": f"/listing/{self.listing_id}/",
                "locale": "es", "intent": "general", "contact_consent": True,
                "measurement_consent": "denied"}}
        if source == "profile":
            value["profile_user_id"] = str(self.ids["buyer"])
        else:
            value.update(name="Synthetic guest contact", email="guest@example.com", phone="+5491123456789")
        return value

    def post(self, body, actor="buyer"):
        return self.client.post("/leads/viewing-request", json=body,
            headers=self.headers[actor] if actor else {})

    def counts(self):
        with self.Session() as db:
            return tuple(db.query(model).count() for model in (Lead, Event, Job, LeadDeliveryJob))

    def test_both_contact_sources_record_approved_agent_once_and_preserve_team_customer_and_roles(self):
        for number, source in enumerate(("profile", "guest"), 1):
            with self.subTest(source=source):
                body = self.body(source)
                first = self.post(body)
                self.assertEqual(first.status_code, 201, first.text)
                retry = self.post(body)
                self.assertEqual(retry.status_code, 201, retry.text)
                self.assertEqual(first.json()["id"], retry.json()["id"])
                with self.Session() as db:
                    lead = db.get(Lead, UUID(first.json()["id"]))
                    event = db.query(Event).filter_by(lead_id=lead.id).one()
                    job = db.query(Job).filter_by(event_id=event.id).one()
                    self.assertEqual((lead.assigned_realtor_id, lead.status), (self.ids["agent"], "assigned"))
                    self.assertEqual((event.actor_id, event.agent_id, event.previous_agent_id, event.cycle),
                        (self.ids["buyer"], self.ids["agent"], None, 1))
                    self.assertEqual((job.kind, job.recipient_user_id, job.attempt_count),
                        ("lead_assigned_agent", self.ids["agent"], 0))
                    self.assertEqual(job.payload["body"]["to"], ["agent@example.com"])
                    self.assertIn("+5491123456789", job.payload["body"]["html"])
                    self.assertNotIn("second@example.com", json.dumps(job.payload))
                    ordinary = db.query(LeadDeliveryJob).filter_by(lead_id=lead.id).all()
                    actual = {row.step: row.payload["body"]["to"] for row in ordinary if row.provider == "resend"}
                    self.assertEqual(actual, {"email_1": ["team-one@example.com"],
                        "email_2": ["team-two@example.com"],
                        "customer_email": ["buyer@example.com" if source == "profile" else "guest@example.com"]})
                    self.assertTrue(all(row.payload["body"].get("reply_to") == "ilovedrrealty@gmail.com"
                        for row in ordinary if row.step == "customer_email"))
                    buyer = db.get(User, self.ids["buyer"])
                    self.assertEqual((buyer.role, buyer.assigned_realtor_id), ("buyer", self.ids["agent"]))
                    self.assertEqual(db.get(Listing, self.listing_id).assigned_realtor_id, self.ids["second"])
                self.assertEqual(self.counts(), (number, number, number, 7 * number))

    def test_concurrent_identical_viewing_and_recovery_create_one_event_and_notice(self):
        body = self.body()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [f.result(timeout=15) for f in (pool.submit(self.post, body), pool.submit(self.post, body))]
        self.assertIn(201, [r.status_code for r in results], [r.text for r in results])
        for result in results:
            self.assertIn(result.status_code, (201, 409), result.text)
            if result.status_code == 409:
                self.assertNotIn("safe_to_edit", result.json())
        recovered = self.post(body)
        self.assertEqual(recovered.status_code, 201, recovered.text)
        for result in results:
            if result.status_code == 201:
                self.assertEqual(result.json()["id"], recovered.json()["id"])
        self.assertEqual(self.counts(), (1, 1, 1, 7))

    def test_lost_response_and_uncertain_provider_outcome_never_reenqueue_or_resend(self):
        body = self.body()
        original = viewing_requests.submit_new_lead
        def committed_but_response_lost(*args, **kwargs):
            original(*args, **kwargs)
            raise viewing_requests.HTTPException(503, "Synthetic lost response after commit")
        with patch.object(viewing_requests, "submit_new_lead", side_effect=committed_but_response_lost):
            uncertain = self.post(body)
        self.assertEqual(uncertain.status_code, 503, uncertain.text)
        recovered = self.post(body)
        self.assertEqual(recovered.status_code, 201, recovered.text)
        self.assertEqual(self.counts(), (1, 1, 1, 7))
        saved = self.jobs()[0]
        frozen = (saved.id, saved.event_id, saved.payload, saved.payload_sha256)
        def timeout(request):
            raise httpx.ReadTimeout("Synthetic uncertain response", request=request)
        with self.mock_transport(timeout) as transport:
            service.run_batch(self.Session, transport=transport)
            self.assertEqual(self.post(body).status_code, 201)
            service.run_batch(self.Session, transport=transport)
        self.assertEqual(len(self.calls), 1)
        final = self.jobs()[0]
        self.assertEqual((final.status, final.attempt_count, final.outcome_uncertain), ("needs_review", 1, True))
        self.assertEqual((final.id, final.event_id, final.payload, final.payload_sha256), frozen)
        self.assertEqual(self.counts(), (1, 1, 1, 7))

    def test_later_outbox_failure_rolls_back_lead_assignment_event_and_notice_together(self):
        observed = []
        def fail(db, *_args, **_kwargs):
            observed.append((db.query(Lead).count(), db.query(Event).count(), db.query(Job).count()))
            raise SQLAlchemyError("Synthetic ordinary outbox failure")
        with patch.object(leads.lead_delivery, "enqueue_lead_delivery", side_effect=fail):
            result = self.post(self.body())
        self.assertEqual(result.status_code, 503, result.text)
        self.assertEqual(observed, [(1, 1, 1)])
        self.assertEqual(self.counts(), (0, 0, 0, 0))
        with self.Session() as db:
            buyer = db.get(User, self.ids["buyer"])
            self.assertEqual((buyer.role, buyer.assigned_realtor_id), ("buyer", self.ids["agent"]))

    def test_invalid_agent_and_unrelated_roles_never_receive_automatic_notice(self):
        for field, value in (("status", "suspended"), ("email_verified", False), ("role", "owner")):
            with self.subTest(field=field):
                with self.Session.begin() as db:
                    agent = db.get(User, self.ids["agent"])
                    agent.status, agent.role, agent.email_verified = "active", "realtor", True
                    setattr(agent, field, value)
                result = self.post(self.body())
                self.assertEqual(result.status_code, 409, result.text)
                self.assertEqual(self.counts(), (0, 0, 0, 0))
        with self.Session.begin() as db:
            agent = db.get(User, self.ids["agent"])
            agent.status, agent.role, agent.email_verified = "active", "realtor", True
            db.get(User, self.ids["buyer"]).assigned_realtor_id = None
            db.get(User, self.ids["owner"]).assigned_realtor_id = self.ids["agent"]
        unassigned = self.post(self.body())
        self.assertEqual(unassigned.status_code, 201, unassigned.text)
        owner = self.body(); owner["profile_user_id"] = str(self.ids["owner"])
        self.assertEqual(self.post(owner, "owner").status_code, 201)
        self.assertEqual(self.post(self.body("guest"), None).status_code, 201)
        self.assertEqual(self.counts(), (3, 0, 0, 21))

    def test_worker_rechecks_new_automatic_destination_before_any_provider_request(self):
        for number, change in enumerate(("reassigned", "suspended", "email_changed"), 1):
            with self.Session.begin() as db:
                agent = db.get(User, self.ids["agent"])
                agent.status, agent.email = "active", "agent@example.com"
            result = self.post(self.body())
            self.assertEqual(result.status_code, 201, result.text)
            with self.Session.begin() as db:
                lead = db.get(Lead, UUID(result.json()["id"]))
                if change == "reassigned":
                    lead.assigned_realtor_id = self.ids["second"]
                elif change == "suspended":
                    db.get(User, self.ids["agent"]).status = "suspended"
                else:
                    db.get(User, self.ids["agent"]).email = "changed@example.com"
            with self.mock_transport() as transport:
                service.run_batch(self.Session, transport=transport)
            self.assertEqual(self.calls, [])
            self.assertEqual(self.jobs()[-1].status, "skipped")
            self.assertEqual(self.counts(), (number, number, number, 7 * number))

    def test_helper_is_new_transaction_only_and_second_call_keeps_original_notice(self):
        with self.Session() as db:
            users = service.lock_users(db, (self.ids["buyer"], self.ids["agent"]), read=True)
            lead = Lead(type="property_inquiry", name="Synthetic", email="buyer@example.com",
                from_user_id=self.ids["buyer"], property_id=self.listing_id, status="assigned",
                assigned_realtor_id=self.ids["agent"], viewing_request={"contact_source": "profile"})
            db.add(lead); db.flush()
            first = service.record_new_viewing_assignment(db, lead=lead, buyer=users[self.ids["buyer"]])
            second = service.record_new_viewing_assignment(db, lead=lead, buyer=users[self.ids["buyer"]])
            self.assertEqual(first.id, second.id)
            self.assertEqual((db.query(Event).count(), db.query(Job).count()), (1, 1))
            db.commit(); identity = lead.id
        with self.Session() as db:
            with self.assertRaises(ValueError):
                service.record_new_viewing_assignment(db, lead=db.get(Lead, identity), buyer=db.get(User, self.ids["buyer"]))
            self.assertEqual((db.query(Event).count(), db.query(Job).count()), (1, 1))

    def test_paused_worker_keeps_one_new_notice_without_activating_a_provider(self):
        with patch.object(settings, "lead_delivery_enabled", False):
            result = self.post(self.body())
            self.assertEqual(result.status_code, 201, result.text)
            with self.mock_transport() as transport:
                outcome = service.run_batch(self.Session, transport=transport)
            self.assertEqual(outcome, {"enabled": False, "processed": 0})
            self.assertEqual(self.calls, [])
        self.assertEqual(self.counts(), (1, 1, 1, 0))
        self.assertEqual((self.jobs()[0].status, self.jobs()[0].attempt_count), ("pending", 0))


if __name__ == "__main__":
    unittest.main()
