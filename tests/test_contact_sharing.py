"""Actual private routes/assignment queries in a disposable loopback-only schema."""
import os
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

os.environ.update(DATABASE_URL="sqlite+pysqlite:///:memory:", JWT_SECRET="synthetic-contact-sharing-only",
    GHL_ENABLED="false", GHL_API_KEY="", GHL_LOCATION_ID="", RESEND_API_KEY="", SUPABASE_URL="",
    SUPABASE_SERVICE_KEY="", PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="")
import jwt
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from config import settings
from database import Base, get_db
import models
from models.user import User
from models.lead import Lead
from models.trade_contact import TradeContact
from routes import contact_sharing


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires disposable loopback Postgres")
class ContactSharingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        if url.host not in ("127.0.0.1", "localhost", "::1") or url.get_backend_name() != "postgresql":
            raise ValueError("Contact sharing tests require disposable loopback-only Postgres")
        cls.schema = "contact_sharing_test_" + uuid4().hex
        cls.bootstrap = create_engine(url)
        with cls.bootstrap.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        cls.engine = create_engine(url, connect_args={"options": "-csearch_path=" + cls.schema})
        Base.metadata.create_all(cls.engine)
        app = FastAPI(); app.include_router(contact_sharing.router)
        def local_db():
            with Session(cls.engine) as db:
                yield db
        app.dependency_overrides[get_db] = local_db
        cls.client = TestClient(app)
        cls.ids, cls.headers, cls.leads = {}, {}, {}
        with Session(cls.engine) as db:
            for name, role, verified, status in [("admin", "admin", True, "active"),
                ("agent", "realtor", True, "active"), ("other", "realtor", True, "active"),
                ("buyer", "buyer", True, "active"), ("owner", "owner", True, "active"),
                ("unverified", "realtor", False, "active"), ("suspended", "realtor", True, "suspended")]:
                user = User(email=name + "@example.invalid", display_name="Synthetic " + name,
                    phone="+18095550101", role=role, email_verified=verified, status=status)
                db.add(user); db.flush(); cls.ids[name] = user.id
                cls.headers[name] = {"Authorization": "Bearer " + jwt.encode({"sub": str(user.id),
                    "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, settings.jwt_secret, algorithm="HS256")}
            cls.client_ids = []
            for index in range(53):
                user = User(email=f"client{index}@example.invalid", display_name=f"Client {index:03}",
                    phone="+18095550101", role="owner" if index == 0 else "buyer", status="active",
                    email_verified=True, assigned_realtor_id=cls.ids["agent"], password_hash="PRIVATE-HASH",
                    paypal_email="PRIVATE-PAYMENT@example.invalid")
                db.add(user); db.flush(); cls.client_ids.append(user.id)
            foreign = User(email="foreign@example.invalid", display_name="Foreign client", role="buyer",
                status="active", email_verified=True, assigned_realtor_id=cls.ids["other"])
            db.add(foreign); db.flush(); cls.ids["foreign_client"] = foreign.id
            for key, assignee in [("assigned", cls.ids["agent"]), ("foreign", cls.ids["other"]), ("unassigned", None)]:
                lead = Lead(name="Synthetic " + key, email=key + "@example.invalid", phone="+18095550101",
                    type="buyer_interest", status="new", assigned_realtor_id=assignee,
                    message="PRIVATE-REQUEST", ghl_contact_id="PRIVATE-CRM", tracking={"private": "PRIVATE-TRACKING"})
                db.add(lead); db.flush(); cls.leads[key] = lead.id
            cls.trade = uuid4()
            db.add(TradeContact(id=cls.trade, identity_key="a" * 64, name="Synthetic business", category="legal",
                details={"email": "business@example.invalid", "phone": "+18095550101", "source_details": {"notes": "PRIVATE-NOTES"}}))
            db.commit()

    @classmethod
    def tearDownClass(cls):
        cls.client.close(); cls.engine.dispose()
        if not cls.schema.startswith("contact_sharing_test_"):
            raise ValueError("Unexpected disposable schema")
        with cls.bootstrap.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{cls.schema}" CASCADE'))
        cls.bootstrap.dispose()

    def read(self, path, actor="agent", status=200):
        response = self.client.get(path, headers=self.headers.get(actor, {}))
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")
        self.assertEqual(response.headers.get("vary"), "Cookie, Authorization")
        return response.json()

    def preview(self, kind, key, **options):
        return self.read(f"/contacts/share-preview/{kind}/{key}", **options)

    def test_admin_can_review_assigned_unassigned_lead_user_and_trade_minimally(self):
        for kind, key in [("lead", self.leads["assigned"]), ("lead", self.leads["unassigned"]),
                          ("user", self.ids["foreign_client"]), ("trade", self.trade)]:
            data = self.preview(kind, key, actor="admin")
            self.assertEqual(set(data), {"name", "email", "phone"})
            self.assertNotIn("PRIVATE", str(data))

    def test_realtor_can_review_their_new_assigned_lead(self):
        data = self.preview("lead", self.leads["assigned"])
        self.assertEqual(data["name"], "Synthetic assigned")
        self.assertEqual(set(data), {"name", "email", "phone"})

    def test_realtor_cannot_review_foreign_or_unassigned_leads(self):
        for key in [self.leads["foreign"], self.leads["unassigned"], uuid4()]:
            self.assertEqual(self.preview("lead", key, status=404), {"detail": "Contact unavailable"})

    def test_realtor_can_review_their_assigned_client_but_not_another(self):
        self.assertEqual(self.preview("user", self.client_ids[0])["name"], "Client 000")
        self.preview("user", self.ids["foreign_client"], status=404)

    def test_realtor_cannot_review_private_trade_or_unassigned_staff_contact(self):
        self.preview("trade", self.trade, status=404)
        self.preview("user", self.ids["admin"], status=404)

    def test_current_lead_reassignment_revokes_the_next_preview(self):
        key = self.leads["assigned"]
        self.preview("lead", key)
        with Session(self.engine) as db:
            db.get(Lead, key).assigned_realtor_id = self.ids["other"]; db.commit()
        try:
            self.preview("lead", key, status=404)
            self.preview("lead", key, actor="other")
        finally:
            with Session(self.engine) as db:
                db.get(Lead, key).assigned_realtor_id = self.ids["agent"]; db.commit()

    def test_current_client_reassignment_revokes_preview_and_list(self):
        key = self.client_ids[0]; self.preview("user", key)
        with Session(self.engine) as db:
            db.get(User, key).assigned_realtor_id = self.ids["other"]; db.commit()
        try:
            self.preview("user", key, status=404)
            data = self.read("/realtor/clients?q=Client%20000")
            self.assertEqual(data["items"], [])
        finally:
            with Session(self.engine) as db:
                db.get(User, key).assigned_realtor_id = self.ids["agent"]; db.commit()

    def test_current_actor_role_change_revokes_contact_access(self):
        with Session(self.engine) as db:
            db.get(User, self.ids["agent"]).role = "buyer"; db.commit()
        try:
            self.preview("lead", self.leads["assigned"], status=403)
        finally:
            with Session(self.engine) as db:
                db.get(User, self.ids["agent"]).role = "realtor"; db.commit()

    def test_authentication_verified_active_and_role_are_required(self):
        for actor, status in [("anonymous", 401), ("unverified", 403), ("suspended", 403), ("buyer", 403), ("owner", 403)]:
            self.preview("lead", self.leads["assigned"], actor=actor, status=status)
            self.read("/realtor/clients", actor=actor, status=status)

    def test_client_page_is_bounded_stable_and_only_currently_assigned(self):
        first = self.read("/realtor/clients")
        second = self.read("/realtor/clients?page=2")
        self.assertEqual((first["total"], len(first["items"]), len(second["items"])), (53, 50, 3))
        self.assertEqual(first["page_size"], 50)
        ids = [item["id"] for item in first["items"] + second["items"]]
        self.assertEqual(len(set(ids)), 53)
        self.assertNotIn(str(self.ids["foreign_client"]), ids)
        for item in first["items"] + second["items"]:
            self.assertEqual(set(item), {"id", "name", "email", "phone"})
        self.assertNotIn("PRIVATE", str(first))

    def test_client_search_treats_wildcards_literally_and_never_broadens_scope(self):
        self.assertEqual(self.read("/realtor/clients?q=client%20001")["total"], 1)
        self.assertEqual(self.read("/realtor/clients?q=%25")["total"], 0)
        self.assertEqual(self.read("/realtor/clients?q=foreign")["total"], 0)

    def test_invalid_identifiers_filters_and_foreign_kinds_are_finite(self):
        self.preview("lead", "not-an-id", status=422)
        self.preview("secret", self.leads["assigned"], status=422)
        self.read("/realtor/clients?page=0", status=422)
        self.read("/realtor/clients?page=10001", status=422)
        self.read("/realtor/clients?q=" + "x" * 161, status=422)


if __name__ == "__main__":
    unittest.main()
