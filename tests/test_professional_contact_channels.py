"""Finite actual HTTP/PG cases; reuse the existing disposable professional fixture."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import unittest
from uuid import uuid4

# Import the module, not its TestCase: discovery must select only these cases.
import test_professionals as fixtures
from models.professional_profile import ProfessionalProfile
from models.user import User
from sqlalchemy import cast, literal, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session
from utils.professional_contacts import professional_contact_expression

FIXTURE_PATH = Path(__file__).parent / "fixtures/professional-contact-channels.json"
CONTRACT = json.loads(FIXTURE_PATH.read_bytes())


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires disposable loopback Postgres")
class ProfessionalContactChannelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.ProfessionalTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        fixtures.ProfessionalTests.tearDownClass.__func__(cls)

    def setUp(self):
        fixtures.ProfessionalTests.setUp(self)

    call = fixtures.ProfessionalTests.call

    def add_profile(self, db, name, *, contacts=None, areas=None, user=None, listing="published",
                    review="approved", consent=True, published=True, dated=True, draft_contacts=None):
        fields = {"public_phone": "", "public_email": "", "public_whatsapp": "", "website_url": "",
                  "provider_kind_ids": ["supplier"], "property_class_ids": ["hotel_hospitality"],
                  "work_scope_ids": ["supply"], "service_area_ids": areas or ["sosua"],
                  "public_contact_consent": consent, **(contacts or {})}
        data = fixtures.draft(name, **fields)
        private = {**deepcopy(data), "business_name": "PRIVATE draft must not be projected", **(draft_contacts or {})}
        row = ProfessionalProfile(id=uuid4(), user_id=user, version=2, draft_data=private,
                                  published_data=data if published else None, listing_status=listing,
                                  review_status=review, published_at=datetime.now(timezone.utc) if dated else None)
        db.add(row)
        db.flush()
        return str(row.id)

    def fingerprint(self):
        with Session(self.engine) as db:
            profiles = [(str(p.id), deepcopy(p.draft_data), deepcopy(p.published_data), p.listing_status,
                         p.review_status, p.version, p.updated_at, p.published_at)
                        for p in db.query(ProfessionalProfile).order_by(ProfessionalProfile.id)]
            users = [(str(u.id), u.role, u.status, u.email_verified, u.assigned_realtor_id)
                     for u in db.query(User).order_by(User.id)]
            return profiles, users

    def test_shared_contract_vectors_execute_actual_postgres_boolean_predicates(self):
        self.assertEqual(CONTRACT["options"], ["", "phone", "email", "whatsapp", "website", "no_contact"])
        self.assertEqual(len(CONTRACT["cases"]), 17)
        with self.engine.connect() as db:
            for vector in CONTRACT["cases"]:
                with self.subTest(vector=vector["id"]):
                    # A JSON bind is not a typed table column under psycopg2;
                    # cast explicitly and keep each failure's transaction local.
                    with db.begin_nested():
                        published = cast(literal(vector["snapshot"], type_=JSONB), JSONB)
                        expressions = [professional_contact_expression(published, channel).label(channel)
                                       for channel in CONTRACT["options"] if channel]
                        actual = dict(db.execute(select(*expressions)).one()._mapping)
                        self.assertEqual(actual, vector["expected"])
                        self.assertTrue(db.execute(select(professional_contact_expression(published, ""))).scalar_one())
        with self.assertRaises(ValueError):
            professional_contact_expression(literal({}, type_=JSONB), "unknown")

    def test_http_list_pagination_map_and_other_filters_share_full_published_scope(self):
        with Session(self.engine) as db:
            ids = {
                "email": self.add_profile(db, "Alpha email", contacts={"public_email": "public@example.com"}),
                "phone1": self.add_profile(db, "Beta phone", contacts={"public_phone": "+18095550101"}),
                "none": self.add_profile(db, "Charlie legacy", contacts={"public_phone": "bad", "public_email": "bad"}),
                "phone2": self.add_profile(db, "Delta phone", contacts={"public_phone": "+18095550102"}, areas=["cabarete"]),
                "whatsapp": self.add_profile(db, "Echo explicit WhatsApp", contacts={"public_whatsapp": "+18095550103"}, areas=["nationwide"]),
                "website": self.add_profile(db, "Foxtrot website listed", contacts={"website_url": "https://user:password@not a host"}),
            }
            db.commit()
        before = self.fingerprint()
        expected = {"phone": {ids["phone1"], ids["phone2"]}, "email": {ids["email"]},
                    "whatsapp": {ids["whatsapp"]}, "website": {ids["website"]}, "no_contact": {ids["none"]}}
        for channel, wanted in expected.items():
            with self.subTest(channel=channel):
                seen = set()
                for offset in range(len(wanted)):
                    listed = self.call("GET", f"/professionals?contact_channel={channel}&limit=1&offset={offset}")
                    self.assertEqual(listed["total"], len(wanted))
                    self.assertEqual(len(listed["items"]), 1)
                    seen.add(listed["items"][0]["id"])
                self.assertEqual(seen, wanted)
                mapped = self.call("GET", f"/professionals/map?contact_channel={channel}")
                self.assertEqual(mapped["total"], len(wanted))
                self.assertEqual(mapped["unmapped_total"], 1 if channel == "whatsapp" else 0)
                self.assertNotIn("public_phone", str(mapped))
                self.assertNotIn("PRIVATE", str(mapped))
        query = "contact_channel=phone&category=property_law&area=sosua&language=en&provider_kind=supplier&property_class=hotel_hospitality&work_scope=supply&location_status=mapped&map_area=DO:sosua&q=Beta"
        self.assertEqual(self.call("GET", "/professionals?" + query)["items"][0]["id"], ids["phone1"])
        self.assertEqual(self.call("GET", "/professionals/map?" + query)["total"], 1)
        self.assertEqual(self.call("GET", "/professionals/map?contact_channel=whatsapp&location_status=unmapped")["total"], 1)
        self.assertEqual(self.fingerprint(), before)

    def test_approved_snapshot_and_existing_publication_owner_consent_guards_remain_authoritative(self):
        with Session(self.engine) as db:
            visible = self.add_profile(db, "Approved phone unchanged", user=self.accounts["buyer"], review="pending",
                                       contacts={"public_phone": "+18095550101"}, draft_contacts={"public_phone": "", "public_email": "draft@example.com"})
            for name, changes in (("Hidden", {"listing": "hidden"}), ("Suspended", {"listing": "suspended"}),
                                  ("No consent", {"consent": False}), ("Undated", {"dated": False}),
                                  ("No snapshot", {"published": False}),
                                  ("Inactive account", {"user": self.accounts["owner"]}),
                                  ("Unverified account", {"user": self.accounts["unverified"]})):
                self.add_profile(db, name, contacts={"public_phone": "+18095550101"}, **changes)
            db.get(User, self.accounts["owner"]).status = "suspended"
            db.commit()
        before = self.fingerprint()
        for route in ("/professionals", "/professionals/map"):
            self.assertEqual(self.call("GET", route + "?contact_channel=phone")["total"], 1)
            self.assertEqual(self.call("GET", route + "?contact_channel=email")["total"], 0)
            self.assertEqual(self.call("GET", route + "?contact_channel=whatsapp")["total"], 0)
        listed = self.call("GET", "/professionals?contact_channel=phone")
        self.assertEqual(listed["items"][0]["id"], visible)
        self.assertNotIn("draft@example.com", str(listed))
        self.assertEqual(self.fingerprint(), before)

    def test_empty_default_is_unchanged_and_unknown_or_repeated_channel_is_422(self):
        with Session(self.engine) as db:
            self.add_profile(db, "Default has no listed method")
            db.commit()
        for route in ("/professionals", "/professionals/map"):
            self.assertEqual(self.call("GET", route), self.call("GET", route + "?contact_channel="))
            for query in ("contact_channel=any", "contact_channel=PHONE", "contact_channel=null", "contact_channel=unknown",
                          "contact_channel=phone&contact_channel=phone", "contact_channel=&contact_channel=phone"):
                self.call("GET", route + "?" + query, status=422)

    def test_contact_filters_keep_verified_active_auth_for_every_existing_role(self):
        with Session(self.engine) as db:
            self.add_profile(db, "Read only member business", contacts={"public_phone": "+18095550101"})
            db.commit()
        before = self.fingerprint()
        for route in ("/professionals", "/professionals/map"):
            for actor, status in ((None, 401), ("unverified", 403), ("suspended", 403)):
                self.call("GET", route + "?contact_channel=phone", actor, status=status)
            for actor in ("buyer", "other", "owner", "realtor", "admin", "admin_b"):
                self.assertEqual(self.call("GET", route + "?contact_channel=phone", actor)["total"], 1)
        self.assertEqual(self.fingerprint(), before)
