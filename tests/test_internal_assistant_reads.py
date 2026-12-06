"""Actual JWT/PG scopes on one owned synthetic schema; no provider or model.

These definitions are intentionally unrun until an isolated hosted review lane
is approved. They neither create application accounts nor touch a live DB.
"""
import asyncio
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

os.environ.update(DATABASE_URL="sqlite+pysqlite:///:memory:", JWT_SECRET="synthetic-internal-assistant-only",
    GHL_ENABLED="false", GHL_API_KEY="", GHL_LOCATION_ID="", RESEND_API_KEY="", SUPABASE_URL="",
    SUPABASE_SERVICE_KEY="", PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="")

import jwt
from fastapi import Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from config import settings
from database import Base
import models
from models.deal_request import DealRequest
from models.lead import Lead
from models.listing import Listing
from models.listing_edit import ListingEdit
from models.property_network import NetworkProject, NetworkProjectMember, NetworkMilestone
from models.user import User
from services import internal_assistant_reads as reads
from services import public_assistant_listing_reads as public_reads
from services.owner_leads import owner_lead_page


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires fixed owned loopback Postgres")
class InternalAssistantReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        if (url.host != "127.0.0.1" or url.port != 55449 or url.database != "ildr_platform_test_20261025"
                or url.get_backend_name() != "postgresql"):
            raise ValueError("Only the fixed disposable loopback Postgres may be used")
        cls.schema = "internal_assistant_test_" + uuid4().hex
        cls.bootstrap = create_engine(url)
        with cls.bootstrap.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        cls.engine = create_engine(url, connect_args={"options": "-csearch_path=" + cls.schema})
        cls.addClassCleanup(cls.cleanup_owned_schema)
        Base.metadata.create_all(cls.engine)
        cls.ids, cls.tokens, cls.listings, cls.leads, cls.projects = {}, {}, {}, {}, {}
        now = datetime.now(timezone.utc)
        with Session(cls.engine) as db:
            for name, role in [("admin", "admin"), ("owner", "owner"), ("other_owner", "owner"),
                               ("agent", "realtor"), ("other_agent", "realtor"), ("buyer", "buyer"),
                               ("other_buyer", "buyer"), ("unverified", "owner"), ("suspended", "owner")]:
                user = User(email=name + "@example.invalid", display_name="PRIVATE-CONTACT-CANARY", phone="PRIVATE-PHONE-CANARY",
                            role=role, email_verified=name != "unverified", status="suspended" if name == "suspended" else "active",
                            password_hash="PRIVATE-HASH-CANARY", paypal_email="PRIVATE-PAYMENT-CANARY")
                db.add(user); db.flush(); cls.ids[name] = user.id
                cls.tokens[name] = jwt.encode({"sub": str(user.id), "exp": now + timedelta(hours=2)}, settings.jwt_secret, algorithm="HS256")
            definitions = [("owned", "owner", "owner", "agent"), ("legacy", None, "owner", "agent"),
                ("transferred", "other_owner", "owner", "other_agent"), ("foreign", "other_owner", "other_owner", "other_agent"),
                ("agent_submitted", "other_owner", "agent", "other_agent"), ("admin_submitted", "other_owner", "admin", "other_agent"),
                ("construction", "owner", "owner", "agent"), ("percent", "owner", "owner", "agent"),
                ("pending", "owner", "owner", "agent")]
            for name, owner, submitter, agent in definitions:
                listing = Listing(title="Work 100% saved" if name == "percent" else "Synthetic " + name,
                    type="villa", transaction="sale", price=199000, location="Synthetic area", status="active",
                    owner_id=cls.ids[owner] if owner else None, submitted_by=cls.ids[submitter], assigned_realtor_id=cls.ids[agent],
                    description="PRIVATE-DESCRIPTION-CANARY", co_listing_notes="PRIVATE-NOTES-CANARY",
                    owner_paypal_email="PRIVATE-PAYMENT-CANARY", co_listing_agent_contact="PRIVATE-CONTACT-CANARY",
                    construction_status="pre  construction" if name == "construction" else None)
                db.add(listing); db.flush(); cls.listings[name] = listing.id
            db.add(DealRequest(listing_id=cls.listings["pending"], requested_by=cls.ids["owner"],
                               discount_value=1000, message="PRIVATE-REQUEST-CANARY", status="pending"))
            db.add(ListingEdit(listing_id=cls.listings["pending"], submitted_by=cls.ids["owner"],
                               proposed_data={"owner_paypal_email": "PRIVATE-PAYMENT-CANARY"}, status="pending"))
            lead_definitions = [("owned", "property_inquiry", "owned", "buyer", "agent"),
                ("legacy", "property_inquiry", "legacy", "buyer", "agent"),
                ("transferred", "property_inquiry", "transferred", "other_buyer", "other_agent"),
                ("foreign", "property_inquiry", "foreign", "other_buyer", "other_agent"),
                ("booking", "booking", "owned", "buyer", "agent"),
                ("buyer_only", "buyer_interest", None, "buyer", "agent"),
                ("unassigned", "buyer_interest", None, None, None)]
            for name, kind, listing, customer, agent in lead_definitions:
                row = Lead(type=kind, name="PRIVATE-CUSTOMER-CANARY", email="PRIVATE-EMAIL-CANARY", phone="PRIVATE-PHONE-CANARY",
                    message="PRIVATE-MESSAGE-CANARY", ghl_contact_id="PRIVATE-CRM-CANARY", tracking={"private": "PRIVATE-TRACKING-CANARY"},
                    property_id=cls.listings[listing] if listing else None, from_user_id=cls.ids[customer] if customer else None,
                    assigned_realtor_id=cls.ids[agent] if agent else None, status="new", created_at=now)
                db.add(row); db.flush(); cls.leads[name] = row.id
            cls.paged_leads = []
            for index in range(35):
                row = Lead(type="property_inquiry", name="PRIVATE-CUSTOMER-CANARY", property_id=cls.listings["owned"],
                           from_user_id=cls.ids["buyer"], assigned_realtor_id=cls.ids["agent"], status="new",
                           created_at=now + timedelta(seconds=index + 1))
                db.add(row); db.flush(); cls.paged_leads.append(row.id)
            for name, owner, listing in [("owned", "owner", "owned"), ("assigned", "other_owner", "foreign"),
                                          ("inactive", "other_owner", "foreign"), ("foreign", "other_owner", "foreign")]:
                row = NetworkProject(owner_id=cls.ids[owner], listing_id=cls.listings[listing], title="Synthetic " + name,
                                     summary="PRIVATE-PROJECT-CANARY", property_class="villa", service_category_ids=["roofing"])
                db.add(row); db.flush(); cls.projects[name] = row.id
            db.add_all([NetworkProjectMember(project_id=cls.projects["assigned"], user_id=cls.ids["buyer"], role="viewer", active=True),
                        NetworkProjectMember(project_id=cls.projects["assigned"], user_id=cls.ids["agent"], role="professional", active=True),
                        NetworkProjectMember(project_id=cls.projects["inactive"], user_id=cls.ids["buyer"], role="viewer", active=False)])
            for state in ("completed", "open", "cancelled"):
                db.add(NetworkMilestone(project_id=cls.projects["owned"], title="PRIVATE-MILESTONE-CANARY", status=state))
            cls.paged_projects = []
            for index in range(24):
                row = NetworkProject(owner_id=cls.ids["owner"], listing_id=cls.listings["owned"], title=f"Work {index:02}",
                                     summary="PRIVATE-PROJECT-CANARY", property_class="villa", service_category_ids=["roofing"])
                db.add(row); db.flush(); cls.paged_projects.append(row.id)
            db.commit()

    @classmethod
    def cleanup_owned_schema(cls):
        cls.engine.dispose()
        if not cls.schema.startswith("internal_assistant_test_") or len(cls.schema.rsplit("_", 1)[-1]) != 32:
            raise ValueError("Unexpected owned schema")
        with cls.bootstrap.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{cls.schema}" CASCADE'))
        cls.bootstrap.dispose()

    def setUp(self):
        self.session_patch = patch.object(reads, "_new_session", side_effect=lambda: Session(self.engine))
        self.public_patch = patch.object(public_reads, "_new_session", side_effect=lambda: Session(self.engine))
        self.session_patch.start(); self.public_patch.start()
        self.addCleanup(self.session_patch.stop); self.addCleanup(self.public_patch.stop)

    def auth(self, actor="admin", *, token=None, cookie=False):
        value = token if token is not None else self.tokens[actor]
        request = Request({"type": "http", "method": "POST", "path": "/prepared-internal-assistant",
                           "headers": [(b"cookie", ("ildr_token=" + value).encode())] if cookie else []})
        return reads.ServerAuthentication(request, None if cookie else HTTPAuthorizationCredentials(scheme="Bearer", credentials=value))

    def read(self, name, arguments=None, actor="admin", **kwargs):
        return reads.execute_read(name, json.dumps(arguments or {}), authentication=self.auth(actor, **kwargs))

    def assert_unavailable(self, callback):
        with self.assertRaises(reads.InternalReadUnavailable) as error:
            callback()
        self.assertRegex(str(error.exception), r"^[a-z_]+$")
        self.assertNotIn("CANARY", str(error.exception))

    def change(self, model, identity, **fields):
        with Session(self.engine) as db:
            row = db.get(model, identity)
            for key, value in fields.items(): setattr(row, key, value)
            db.commit()

    def test_actual_bearer_and_cookie_actor_facts_exclude_private_identity(self):
        for actor in ("buyer", "owner", "agent", "admin"):
            for cookie in (False, True):
                result = self.read("internal_actor_context", actor=actor, cookie=cookie).model_facts()
                self.assertEqual(set(result), {"role", "read_tools", "mutation_tools_available", "capability_state"})
                self.assertEqual(result["role"], "realtor" if actor == "agent" else actor)
                self.assertEqual("internal_my_listings" in result["read_tools"], actor != "buyer")
                self.assertFalse(result["mutation_tools_available"])
                self.assertNotIn("CANARY", json.dumps(result))

    def test_actual_expired_invalid_unverified_suspended_auth_never_falls_back(self):
        for actor in ("unverified", "suspended"):
            self.assert_unavailable(lambda: self.read("internal_actor_context", actor=actor))
        for token in ("", "invalid", jwt.encode({"sub": str(self.ids["admin"]), "exp": 1}, settings.jwt_secret, algorithm="HS256")):
            self.assert_unavailable(lambda: self.read("internal_actor_context", token=token))

    def test_strict_seven_tools_refuse_role_actor_sql_url_write_and_duplicate_arguments(self):
        for name, raw in [("settings_update", "{}"), ("delete_listing", "{}"), ("internal_actor_context", '{"role":"admin"}'),
                          ("internal_lead_work", '{"actor_id":"x"}'), ("internal_projects", '{"url":"https://example.invalid"}'),
                          ("internal_my_listings", '{"sql":"SELECT *"}'), ("internal_lead_work", '{"page":1,"page":2}'),
                          ("internal_lead_work", '{"page":true}'), ("internal_lead_work", '{"page_size":21}')]:
            self.assert_unavailable(lambda: reads.execute_read(name, raw, authentication=self.auth()))
        self.assertEqual(len(reads.tool_definitions()), 7)

    def test_current_my_listing_scopes_match_existing_owner_realtor_admin_mine(self):
        expected = {"owner": {"owned", "legacy", "transferred", "construction", "percent", "pending"},
                    "agent": {"owned", "legacy", "agent_submitted", "construction", "percent", "pending"},
                    "admin": {"admin_submitted"}}
        for actor, names in expected.items():
            result = self.read("internal_my_listings", {"page_size": 20}, actor).model_facts()
            self.assertEqual({row["listing_id"] for row in result["items"]}, {str(self.listings[name]) for name in names})
            self.assertEqual(result["total"], len(names))
        self.assert_unavailable(lambda: self.read("internal_my_listings", actor="buyer"))

    def test_listing_literal_filter_bounded_page_and_private_price_review_projection(self):
        result = self.read("internal_my_listings", {"q": "%"}, "owner").model_facts()
        self.assertEqual([row["listing_id"] for row in result["items"]], [str(self.listings["percent"])])
        result = self.read("internal_my_listings", {"page_size": 20}, "owner").model_facts()
        selected = {row["listing_id"]: row for row in result["items"]}
        self.assertIsNone(selected[str(self.listings["construction"])]["declared_price"])
        self.assertTrue(selected[str(self.listings["pending"])]["pending_edit_review"])
        self.assertTrue(selected[str(self.listings["pending"])]["pending_deal_review"])
        self.assertNotIn("CANARY", json.dumps(result))
        self.assertEqual(len(self.read("internal_my_listings", {"page_size": 2}, "owner").model_facts()["items"]), 2)

    def test_lead_role_matrix_buyer_owner_realtor_admin_minimal_facts(self):
        for actor, expected in [("buyer", {"owned", "legacy", "booking", "buyer_only"}),
                                ("owner", {"owned", "legacy"}), ("agent", {"owned", "legacy", "booking", "buyer_only"}),
                                ("admin", set(self.leads))]:
            found = []
            for page in range(1, 4):
                result = self.read("internal_lead_work", {"page": page, "page_size": 20}, actor).model_facts()
                self.assertNotIn("CANARY", json.dumps(result)); found.extend(row["lead_id"] for row in result["items"])
            self.assertEqual(set(found), {str(self.leads[name]) for name in expected} | set(map(str, self.paged_leads)))
            self.assertEqual(len(found), len(set(found)))

    def test_owner_legacy_and_current_owner_transfer_use_same_existing_feed_rule(self):
        for name in ("transferred", "foreign", "booking"):
            self.assert_unavailable(lambda: self.read("internal_lead_work", {"lead_id": str(self.leads[name])}, "owner"))
        with Session(self.engine) as db:
            page = owner_lead_page(db, db.get(User, self.ids["owner"]))
        expected = {str(self.leads["owned"]), str(self.leads["legacy"]), *map(str, self.paged_leads)}
        self.assertEqual({str(row["id"]) for row in page["items"]}, expected)

    def test_reassignment_refuses_previously_read_lead_at_final_delivery(self):
        receipt = self.read("internal_lead_work", {"lead_id": str(self.leads["owned"])}, "agent")
        self.change(Lead, self.leads["owned"], assigned_realtor_id=self.ids["other_agent"])
        try:
            self.assert_unavailable(lambda: reads.revalidate_reads([receipt], authentication=self.auth("agent")))
            self.read("internal_lead_work", {"lead_id": str(self.leads["owned"])}, "other_agent")
        finally: self.change(Lead, self.leads["owned"], assigned_realtor_id=self.ids["agent"])

    def test_property_transfer_revokes_owner_lead_read_despite_old_submitter(self):
        receipt = self.read("internal_lead_work", {"lead_id": str(self.leads["owned"])}, "owner")
        self.change(Listing, self.listings["owned"], owner_id=self.ids["other_owner"])
        try: self.assert_unavailable(lambda: reads.revalidate_reads([receipt], authentication=self.auth("owner")))
        finally: self.change(Listing, self.listings["owned"], owner_id=self.ids["owner"])

    def test_projects_require_owner_or_active_member_but_allow_assigned_buyer(self):
        page = self.read("internal_projects", actor="buyer").model_facts()
        self.assertEqual([row["project_id"] for row in page["items"]], [str(self.projects["assigned"])])
        self.assertEqual(page["items"][0]["my_role"], "viewer")
        for name in ("owned", "inactive", "foreign"):
            self.assert_unavailable(lambda: self.read("internal_projects", {"operation": "read", "project_id": str(self.projects[name])}, "buyer"))
        self.assertNotIn("CANARY", json.dumps(page))

    def test_project_progress_and_paging_are_bounded_and_minimized(self):
        one = self.read("internal_projects", {"operation": "read", "project_id": str(self.projects["owned"])}, "owner").model_facts()
        self.assertEqual(one["items"][0]["progress"], {"total": 2, "completed": 1, "percent": 50.0})
        first = self.read("internal_projects", actor="owner").model_facts()
        second = self.read("internal_projects", {"page": 2}, "owner").model_facts()
        self.assertEqual(first["total"], 25); self.assertEqual(len(first["items"]), 20); self.assertEqual(len(second["items"]), 5)
        self.assertNotIn("CANARY", json.dumps([first, second]))

    def test_membership_removal_refuses_old_project_receipt(self):
        receipt = self.read("internal_projects", {"operation": "read", "project_id": str(self.projects["assigned"])}, "buyer")
        with Session(self.engine) as db:
            identity = db.query(NetworkProjectMember.id).filter_by(project_id=self.projects["assigned"], user_id=self.ids["buyer"]).scalar()
        self.change(NetworkProjectMember, identity, active=False)
        try: self.assert_unavailable(lambda: reads.revalidate_reads([receipt], authentication=self.auth("buyer")))
        finally: self.change(NetworkProjectMember, identity, active=True)

    def test_suspension_role_change_and_other_identity_refuse_prior_receipts(self):
        receipt = self.read("internal_actor_context", actor="admin")
        for field, value, original in [("status", "suspended", "active"), ("role", "realtor", "admin")]:
            self.change(User, self.ids["admin"], **{field: value})
            try: self.assert_unavailable(lambda: reads.revalidate_reads([receipt], authentication=self.auth("admin")))
            finally: self.change(User, self.ids["admin"], **{field: original})
        self.assert_unavailable(lambda: reads.revalidate_reads([receipt], authentication=self.auth("buyer")))

    def test_same_tool_rechecks_role_after_read_without_orm_cache_authority(self):
        original = reads._READERS["internal_actor_context"]
        def change_during_read(db, user, request):
            payload = original(db, user, request)
            self.change(User, self.ids["admin"], role="realtor")
            return payload
        try:
            with patch.dict(reads._READERS, {"internal_actor_context": change_during_read}):
                self.assert_unavailable(lambda: self.read("internal_actor_context"))
        finally: self.change(User, self.ids["admin"], role="admin")

    def test_help_is_fresh_role_filtered_and_not_a_mutation_executor(self):
        allowed = self.read("internal_feature_help", {"locale": "es", "topic": "lead_assignment"}).model_facts()
        self.assertEqual(allowed["guide_state"], "unpublished_source")
        self.assert_unavailable(lambda: self.read("internal_feature_help", {"locale": "en", "topic": "lead_assignment"}, "buyer"))
        self.assertNotIn("CANARY", json.dumps(allowed))

    def test_actual_public_reader_remains_public_and_withdrawal_refuses_final_answer(self):
        receipt = self.read("read_public_listing", {"locale": "en", "listing_id": str(self.listings["foreign"])}, "buyer")
        self.assertEqual(receipt.model_facts()["item"]["listing_id"], str(self.listings["foreign"]))
        self.assertNotIn("CANARY", json.dumps(receipt.model_facts()))
        self.assertTrue(reads.revalidate_reads([receipt], authentication=self.auth("buyer")))
        self.change(Listing, self.listings["foreign"], status="archived")
        try: self.assert_unavailable(lambda: reads.revalidate_reads([receipt], authentication=self.auth("buyer")))
        finally: self.change(Listing, self.listings["foreign"], status="active")

    def test_actual_public_search_is_available_across_roles_without_private_scope_grants(self):
        request = {"locale": "es", "price_currency": "USD", "rental_period": "month"}
        for actor in ("buyer", "owner", "agent", "admin"):
            result = self.read("search_public_listings", request, actor).model_facts()
            self.assertIn(str(self.listings["foreign"]), {row["listing_id"] for row in result["items"]})
            self.assertNotIn("CANARY", json.dumps(result))
        with patch.object(public_reads, "search_public_listings") as delegate:
            self.assert_unavailable(lambda: self.read("search_public_listings", request, token="invalid"))
            delegate.assert_not_called()

    def test_current_listing_reassignment_refuses_previous_private_list_receipt(self):
        receipt = self.read("internal_my_listings", {"page_size": 20}, "agent")
        self.change(Listing, self.listings["owned"], assigned_realtor_id=self.ids["other_agent"])
        try: self.assert_unavailable(lambda: reads.revalidate_reads([receipt], authentication=self.auth("agent")))
        finally: self.change(Listing, self.listings["owned"], assigned_realtor_id=self.ids["agent"])

    def test_receipts_are_server_held_and_returned_facts_cannot_modify_freshness_proof(self):
        receipt = self.read("internal_actor_context", actor="buyer")
        exposed = receipt.model_facts(); exposed["role"] = "admin"; exposed["read_tools"].append("delete_listing")
        self.assertEqual(receipt.model_facts()["role"], "buyer")
        self.assertTrue(reads.revalidate_reads([receipt], authentication=self.auth("buyer")))
        self.assert_unavailable(lambda: reads.revalidate_reads([exposed], authentication=self.auth("buyer")))
        self.assert_unavailable(lambda: reads.revalidate_reads([receipt] * 9, authentication=self.auth("buyer")))

    def test_sync_db_tools_refuse_event_loop_execution(self):
        async def direct(): self.assert_unavailable(lambda: self.read("internal_actor_context"))
        asyncio.run(direct())
