"""Exact production-function contracts, without app/config/DB/provider imports.

Compile the complete enqueue/dispatch function AST nodes from the actual source.
Only persistence, team-template builders and HTTP collaborators are in-memory
doubles. This verifies generated bodies and pass-through, not ORM/PG or delivery.
"""
import __future__
import ast
import copy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock
from uuid import UUID, uuid4


ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 13, 8, tzinfo=timezone.utc)
PUBLIC_REPLY_TO = "ilovedrrealty@gmail.com"
OWNERS = ["owner-one@example.com", "owner-two@example.com"]


def customer_templates():
    name = "_customer_reply_routing_templates"
    spec = importlib.util.spec_from_file_location(name, ROOT / "utils/customer_messages.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module.customer_message


@dataclass
class Outcome:
    status: str
    code: str | None = None
    provider_id: str | None = None


class MemorySession:
    def __init__(self, *, lead=None, user=None):
        self.info = {"new_lead_delivery_ids": {lead.id} if lead else set(),
                     "new_signup_delivery_ids": {user.id} if user else set()}
        self.jobs = []
        self.query = MagicMock()
        self.query.return_value.filter.return_value.scalar.return_value = (
            lead.property_id if lead else None)

    def add(self, job):
        self.jobs.append(job)


class RecordingProvider:
    """A plain recorder: no HTTP library, socket, credentials or real transport."""
    def __init__(self):
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, copy.deepcopy(kwargs)))
        return SimpleNamespace(is_success=True, status_code=200,
                               json=lambda: {"id": "synthetic-accepted-email"})


def source_functions():
    functions = {"utcnow", "payload_digest", "enabled", "signup_enabled",
                 "enqueue_lead_delivery", "enqueue_signup_delivery",
                 "_stopping", "_provider_result"}
    constants = {"CUSTOMER_REPLY_TO", "PROVIDER_ID"}
    module = ast.parse((ROOT / "services/lead_delivery.py").read_text(encoding="utf-8"))
    nodes = [node for node in module.body if
             isinstance(node, ast.FunctionDef) and node.name in functions or
             isinstance(node, ast.Assign) and any(
                 isinstance(target, ast.Name) and target.id in constants for target in node.targets)]
    assert {node.name for node in nodes if isinstance(node, ast.FunctionDef)} == functions
    actual_constants = {target.id for node in nodes if isinstance(node, ast.Assign)
                        for target in node.targets if isinstance(target, ast.Name)}
    assert "PROVIDER_ID" in actual_constants and actual_constants <= constants
    assert len(nodes) == len(functions) + len(actual_constants)
    settings = SimpleNamespace(lead_delivery_enabled=True, customer_messages_enabled=True,
                               email_from="noreply@sender.example", resend_api_key="synthetic-not-a-key")
    namespace = {"datetime": datetime, "timedelta": timedelta, "timezone": timezone,
                 "UUID": UUID, "uuid4": uuid4, "hashlib": hashlib, "json": json, "re": re,
                 "settings": settings, "LeadDeliveryJob": SimpleNamespace,
                 "Listing": SimpleNamespace(id=object(), status=object()),
                 "customer_message": customer_templates(), "Outcome": Outcome,
                 "PROVIDER_TIMEOUT": "synthetic-timeout-token",
                 "notification_recipients": lambda db: OWNERS.copy(),
                 "parse_notification_recipients": lambda value: value.split(","),
                 "_single_recipient": lambda value: value if value and "@" in value else None,
                 "build_lead_notification": lambda lead, prop: ("Team lead", "Team lead HTML"),
                 "build_new_user_notification": lambda user: ("Team signup", "Team signup HTML")}
    code = compile(ast.Module(body=nodes, type_ignores=[]), "<actual-lead-delivery-functions>",
                   "exec", flags=__future__.annotations.compiler_flag)
    exec(code, namespace)
    return namespace


class CustomerReplyRoutingTests(unittest.TestCase):
    def setUp(self):
        self.service = source_functions()

    def lead(self, event="buyer_interest", locale="en", **changes):
        fields = {"id": uuid4(), "name": "Synthetic Customer", "email": "customer@example.com",
                  "property_id": uuid4(), "type": event,
                  "tracking": {"contact_consent": True, "internal_test": False, "locale": locale}}
        fields.update(changes)
        return SimpleNamespace(**fields)

    def signup(self):
        return SimpleNamespace(id=uuid4(), email="signup@example.com", display_name="Synthetic Signup",
                               status="active", email_verified=True)

    def enqueue_lead(self, lead, db=None):
        db = db or MemorySession(lead=lead)
        self.service["enqueue_lead_delivery"](db, lead, include_crm=False, now=NOW)
        return db

    def assert_team(self, jobs, kind):
        team = [job for job in jobs if job.step.startswith("email_")]
        self.assertEqual(len(team), len(OWNERS))
        for number, (job, address) in enumerate(zip(team, OWNERS), 1):
            self.assertEqual(job.step, f"email_{number}")
            self.assertEqual(job.payload["body"], {"from": "noreply@sender.example", "to": [address],
                             "subject": f"Team {kind}", "html": f"Team {kind} HTML"})

    def test_all_four_customer_lead_types_and_locales_route_reply_to_public_mailbox(self):
        for event in ("buyer_interest", "seller_interest", "rental_interest", "property_inquiry"):
            for locale in ("en", "es"):
                with self.subTest(event=event, locale=locale):
                    lead = self.lead(event, locale)
                    db = self.enqueue_lead(lead)
                    customer = next(job for job in db.jobs if job.step == "customer_email")
                    message = self.service["customer_message"](event, lead.name, locale,
                                                               public_listing_id=lead.property_id)
                    self.assertEqual(customer.payload["body"], {"from": "noreply@sender.example",
                                     "to": [lead.email], "reply_to": PUBLIC_REPLY_TO, "subject": message.subject,
                                     "html": message.html, "text": message.text})
                    self.assertEqual(customer.payload_sha256, self.service["payload_digest"](customer.payload))
                    self.assert_team(db.jobs, "lead")

    def test_verified_signup_locales_route_customer_replies_without_changing_team(self):
        for locale in ("en", "es"):
            with self.subTest(locale=locale):
                user = self.signup()
                db = MemorySession(user=user)
                self.service["enqueue_signup_delivery"](db, user, locale=locale, now=NOW)
                customer = next(job for job in db.jobs if job.step == "customer_email")
                message = self.service["customer_message"]("signup", user.display_name, locale)
                self.assertEqual(customer.payload["body"], {"from": "noreply@sender.example",
                                 "to": [user.email], "reply_to": PUBLIC_REPLY_TO, "subject": message.subject,
                                 "html": message.html, "text": message.text})
                self.assertEqual(customer.payload["signup_email"], user.email)
                self.assert_team(db.jobs, "signup")

    def test_existing_customer_eligibility_and_booking_scope_are_unchanged(self):
        for changes in ({"tracking": {"contact_consent": False}}, {"tracking": {"contact_consent": True, "internal_test": True}},
                        {"type": "booking"}, {"email": None}):
            with self.subTest(changes=changes):
                db = self.enqueue_lead(self.lead(**changes))
                self.assertEqual([job.step for job in db.jobs], ["email_1", "email_2"])
                self.assert_team(db.jobs, "lead")
        self.service["settings"].customer_messages_enabled = False
        self.assertNotIn("customer_email", [job.step for job in self.enqueue_lead(self.lead()).jobs])

    def test_new_enqueue_does_not_change_existing_job_bodies_digests_or_states(self):
        lead = self.lead()
        db = MemorySession(lead=lead)
        old = [SimpleNamespace(id=uuid4(), payload={"body": {"from": "old@example.com", "to": ["old-customer@example.com"],
                              "subject": "Already queued", "html": "Old HTML"}}, payload_sha256="old-digest",
                              status=status, attempt_count=number)
               for number, status in enumerate(("pending", "accepted", "needs_review"))]
        db.jobs.extend(old)
        before = copy.deepcopy([vars(job) for job in old])
        self.enqueue_lead(lead, db)
        self.assertEqual([vars(job) for job in old], before)
        self.assertEqual(len(db.jobs), len(old) + 3)
        db.info["new_lead_delivery_ids"].clear()
        with self.assertRaisesRegex(ValueError, "original new lead transaction"):
            self.enqueue_lead(lead, db)
        self.assertEqual([vars(job) for job in old], before)
        self.assertEqual(len(db.jobs), len(old) + 3)

    def test_dispatch_forwards_each_frozen_new_customer_body_and_existing_idempotency(self):
        lead = self.lead()
        lead_job = next(job for job in self.enqueue_lead(lead).jobs if job.step == "customer_email")
        lead_job.user_id = None
        user = self.signup()
        signup_db = MemorySession(user=user)
        self.service["enqueue_signup_delivery"](signup_db, user, now=NOW)
        signup_job = next(job for job in signup_db.jobs if job.step == "customer_email")
        for job, prefix, identity in ((lead_job, "website-lead", lead.id), (signup_job, "website-signup", user.id)):
            with self.subTest(prefix=prefix):
                before = copy.deepcopy(vars(job))
                recorder = RecordingProvider()
                result = self.service["_provider_result"](job, recorder, NOW, None)
                self.assertEqual(result.status, "accepted")
                self.assertEqual(len(recorder.calls), 1)
                url, options = recorder.calls[0]
                self.assertEqual(url, "https://api.resend.com/emails")
                self.assertEqual(options["json"], before["payload"]["body"])
                self.assertEqual(options["json"]["reply_to"], PUBLIC_REPLY_TO)
                self.assertEqual(options["headers"]["Idempotency-Key"], f"{prefix}/{identity}/customer_email/v1")
                self.assertEqual(vars(job), before)

    def test_dispatch_never_rewrites_an_already_queued_customer_body(self):
        body = {"from": "old@example.com", "to": ["old-customer@example.com"], "subject": "Old", "html": "Old HTML"}
        job = SimpleNamespace(user_id=None, lead_id=uuid4(), step="customer_email", provider="resend",
                              outcome_uncertain=False, payload={"body": copy.deepcopy(body)})
        before = copy.deepcopy(vars(job))
        recorder = RecordingProvider()
        for _ in range(2):
            self.assertEqual(self.service["_provider_result"](job, recorder, NOW, None).status, "accepted")
        self.assertEqual([call[1]["json"] for call in recorder.calls], [body, body])
        self.assertEqual(recorder.calls[0][1]["headers"]["Idempotency-Key"], recorder.calls[1][1]["headers"]["Idempotency-Key"])
        self.assertEqual(vars(job), before)


if __name__ == "__main__":
    unittest.main()
