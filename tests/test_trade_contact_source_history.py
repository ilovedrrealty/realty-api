"""Read-only Admin source history in an explicitly supplied loopback PostgreSQL.

Only this router, real authentication dependencies and an owned disposable schema
are used. No application lifespan, providers, production DB or local PG startup.
"""
import copy
import hashlib
import os
import re
import unittest
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

os.environ.update(DATABASE_URL="sqlite+pysqlite:///:memory:", JWT_SECRET="synthetic-source-history-only",
                  GHL_ENABLED="false", GHL_API_KEY="", GHL_LOCATION_ID="", RESEND_API_KEY="",
                  LEAD_DELIVERY_WORKER_ENABLED="false", CUSTOMER_MESSAGES_ENABLED="false",
                  SUPABASE_URL="", SUPABASE_SERVICE_KEY="", PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="")

import jwt
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from config import settings
from database import Base, get_db
from models.trade_contact import TradeContact, TradeContactSource
from models.user import User
from routes import trade_contacts


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires reviewed disposable loopback PostgreSQL")
class TradeContactSourceHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        if url.get_backend_name() != "postgresql" or url.host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("Only disposable loopback PostgreSQL is allowed")
        cls.schema = "source_history_test_" + uuid4().hex
        cls.bootstrap = create_engine(url)
        cls.addClassCleanup(cls.cleanup_owned_schema)
        with cls.bootstrap.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        cls.engine = create_engine(url, connect_args={"options": "-csearch_path=" + cls.schema +
                                  " -clock_timeout=5000 -cstatement_timeout=15000"}, pool_size=4)
        Base.metadata.create_all(cls.engine, tables=[User.__table__, TradeContact.__table__, TradeContactSource.__table__])
        app = FastAPI()
        app.include_router(trade_contacts.router)

        def owned_db():
            with Session(cls.engine) as db:
                yield db

        app.dependency_overrides[get_db] = owned_db
        cls.client = TestClient(app)

    @classmethod
    def cleanup_owned_schema(cls):
        if hasattr(cls, "client"):
            cls.client.close()
        if hasattr(cls, "engine"):
            cls.engine.dispose()
        if hasattr(cls, "schema"):
            assert re.fullmatch(r"source_history_test_[0-9a-f]{32}", cls.schema)
            with cls.bootstrap.begin() as connection:
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{cls.schema}" CASCADE'))
                remains = connection.execute(text("SELECT 1 FROM pg_namespace WHERE nspname=:schema"),
                                             {"schema": cls.schema}).scalar()
                assert remains is None, "Owned source-history schema was not removed"
        if hasattr(cls, "bootstrap"):
            cls.bootstrap.dispose()

    def setUp(self):
        self.client.cookies.clear()
        self.ids, self.headers = {}, {}
        with Session(self.engine) as db:
            db.query(TradeContactSource).delete()
            db.query(TradeContact).delete()
            db.query(User).delete()
            for name, role, verified, status in (
                ("admin", "admin", True, "active"), ("buyer", "buyer", True, "active"),
                ("owner", "owner", True, "active"), ("realtor", "realtor", True, "active"),
                ("unverified", "admin", False, "active"), ("suspended", "admin", True, "suspended"),
            ):
                identifier = uuid4()
                self.ids[name] = identifier
                db.add(User(id=identifier, email=name + "@example.invalid", display_name="Synthetic " + name,
                            role=role, email_verified=verified, status=status))
                self.headers[name] = {"Authorization": "Bearer " + self.token(identifier)}
            db.commit()
        self.contact_id = self.add_contact()

    def token(self, identifier):
        return jwt.encode({"sub": str(identifier), "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                          settings.jwt_secret, algorithm="HS256")

    def evidence(self, **updates):
        return {"name": "Synthetic cooperative", "category": "Cooperativas", "province": "Puerto Plata",
                "locality": "Cabarete", "source_authority": "Synthetic registry",
                "source_url": "https://registry.example.org/record", "verified_on": "2020-01-01",
                "verification_status": "official_registry", **updates}

    def add_contact(self, details=None):
        identifier = uuid4()
        details = self.evidence() if details is None else copy.deepcopy(details)
        with Session(self.engine) as db:
            db.add(TradeContact(id=identifier, identity_key=hashlib.sha256(identifier.bytes).hexdigest(),
                                name=details["name"], category=details["category"],
                                province=details.get("province"), locality=details.get("locality"), details=details))
            db.commit()
        return identifier

    def add_source(self, evidence=None, *, contact_id=None, identifier=None, created_at=None):
        identifier = identifier or uuid4()
        timestamp = created_at or datetime(2023, 1, 1, tzinfo=timezone.utc)
        with Session(self.engine) as db:
            db.add(TradeContactSource(id=identifier, contact_id=contact_id or self.contact_id,
                source_key=hashlib.sha256(identifier.bytes).hexdigest(),
                evidence=copy.deepcopy(self.evidence() if evidence is None else evidence),
                created_at=timestamp, updated_at=timestamp))
            db.commit()
        return identifier

    def call(self, *, actor="admin", contact_id=None, query="", status=200, headers=None):
        response = self.client.get("/admin/trade-contacts/" + str(contact_id or self.contact_id) +
                                   "/sources" + query, headers=self.headers.get(actor, {}) if headers is None else headers)
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")
        return response.json()

    def snapshot(self):
        # Include every column and sequence state, not just the returned fields.
        with self.engine.connect() as connection:
            state = {table: connection.execute(text(f'SELECT to_jsonb(t) FROM "{table}" AS t ORDER BY id')).scalars().all()
                     for table in ("users", "trade_contacts", "trade_contact_sources")}
            state["user_sequence"] = tuple(connection.execute(
                text("SELECT last_value, is_called FROM users_user_code_seq")).one())
            return state

    def test_registry_and_new_public_observation_remain_independent(self):
        original = self.evidence(source_details={"contact_channels": "Registry has no public contact channels"})
        current = self.evidence(source_authority="Synthetic cooperative website", source_url="https://coop.example.org/contact",
            verified_on="2022-02-02", verification_status="public_source", phone="+18096161616 ext. 548",
            email="contacts@example.org", website="https://coop.example.org", source_details={"observation": "Public cooperative office"})
        with Session(self.engine) as db:
            db.get(TradeContact, self.contact_id).details = {**original, "phone": current["phone"], "email": current["email"]}
            db.commit()
        old_id, new_id = self.add_source(original), self.add_source(current)
        result = self.call()
        self.assertEqual(set(result), {"contact_id", "items", "total", "limit", "offset"})
        self.assertEqual((result["contact_id"], result["total"], result["limit"], result["offset"]),
                         (str(self.contact_id), 2, 20, 0))
        self.assertEqual([item["id"] for item in result["items"]], [str(new_id), str(old_id)])
        newest, oldest = result["items"]
        self.assertEqual((newest["phone"], newest["email"], newest["verified_on"]),
                         (current["phone"], current["email"], "2022-02-02"))
        self.assertIsNone(oldest["phone"])
        self.assertIsNone(oldest["email"])
        self.assertEqual(oldest["source_details"], original["source_details"])
        self.assertEqual(oldest["source_authority"], original["source_authority"])
        self.assertEqual(oldest["verified_on"], "2020-01-01")
        for item in result["items"]:
            for field in ("created_at", "updated_at"):
                parsed = datetime.fromisoformat(item[field].replace("Z", "+00:00"))
                self.assertIsNotNone(parsed.tzinfo)
        detail = self.client.get("/admin/trade-contacts/" + str(self.contact_id), headers=self.headers["admin"])
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["phone"], current["phone"])
        self.assertEqual(detail.json()["source_authority"], original["source_authority"])
        self.assertEqual(detail.json()["source_count"], 2)

    def test_checked_date_then_saved_date_then_uuid_produce_stable_pages(self):
        ids = [UUID(int=value) for value in (40, 30, 20, 10)]
        cases = [("2020-01-01", 2025), ("2022-01-01", 2023), ("2022-01-01", 2024), ("2022-01-01", 2024)]
        for identifier, (checked, year) in zip(ids, cases):
            self.add_source(self.evidence(verified_on=checked), identifier=identifier,
                            created_at=datetime(year, 1, 1, tzinfo=timezone.utc))
        expected = [str(ids[index]) for index in (3, 2, 1, 0)]
        first = self.call(query="?limit=2&offset=0")
        second = self.call(query="?limit=2&offset=2")
        self.assertEqual([item["id"] for item in first["items"] + second["items"]], expected)
        self.assertEqual((first["total"], first["limit"], first["offset"]), (4, 2, 0))
        self.assertEqual((second["total"], second["limit"], second["offset"]), (4, 2, 2))
        self.assertEqual(self.call(query="?limit=2&offset=0"), first)

    def test_existing_empty_and_offset_past_end_are_distinct_from_missing_contact(self):
        empty = self.call()
        self.assertEqual((empty["items"], empty["total"]), ([], 0))
        self.add_source()
        past_end = self.call(query="?limit=100&offset=1000000")
        self.assertEqual((past_end["items"], past_end["total"], past_end["limit"], past_end["offset"]), ([], 1, 100, 1000000))
        self.assertEqual(self.call(contact_id=uuid4(), status=404), {"detail": "Contact not found"})

    def test_page_and_contact_validation_are_private_422_and_no_store(self):
        before = self.snapshot()
        for query in ("?limit=0", "?limit=101", "?limit=1.5", "?offset=-1", "?offset=1000001", "?offset=PRIVATE-NUMBER"):
            with self.subTest(query=query):
                result = self.call(query=query, status=422)
                self.assertEqual(result, {"detail": "Check the contact fields and source evidence"})
                self.assertNotIn("PRIVATE-NUMBER", str(result))
        result = self.call(contact_id="PRIVATE-INVALID-UUID", status=422)
        self.assertNotIn("PRIVATE-INVALID-UUID", str(result))
        self.assertEqual(self.snapshot(), before)

    def test_actual_authentication_allows_only_active_verified_admin(self):
        before = self.snapshot()
        self.call(actor=None, status=401)
        self.call(headers={"Authorization": "Bearer synthetic-invalid-token"}, status=401)
        self.call(headers={"Authorization": "Bearer " + self.token(uuid4())}, status=401)
        for actor in ("buyer", "owner", "realtor", "unverified", "suspended"):
            with self.subTest(actor=actor):
                self.call(actor=actor, status=403)
        self.call()
        token = self.headers["admin"]["Authorization"].removeprefix("Bearer ")
        self.client.cookies.set("ildr_token", token)
        self.call(actor=None)
        self.client.cookies.clear()
        self.assertEqual(self.snapshot(), before)

    def test_cross_contact_projection_and_multiple_gets_never_mutate_any_rows(self):
        own_source = self.add_source()
        other_contact = self.add_contact(self.evidence(name="Other cooperative"))
        other_source = self.add_source(self.evidence(source_details={"private_fixture_sentinel": "OTHER-CONTACT-SOURCE"}),
                                       contact_id=other_contact)
        before = self.snapshot()
        result = self.call()
        self.assertEqual([item["id"] for item in result["items"]], [str(own_source)])
        self.assertNotIn("OTHER-CONTACT-SOURCE", str(result))
        self.assertNotIn(str(other_source), str(result))
        self.assertEqual(set(result["items"][0]), {"name", "category", "subtype", "province", "locality", "contact_name",
            "contact_title", "phone", "email", "website", "address", "postal_code", "service_area", "external_id",
            "source_authority", "source_url", "verified_on", "verification_status", "source_details", "id", "created_at", "updated_at"})
        self.assertEqual(self.call(contact_id=other_contact)["items"][0]["id"], str(other_source))
        self.call(query="?limit=1&offset=1")
        self.call(contact_id=uuid4(), status=404)
        self.assertEqual(self.snapshot(), before)

    def test_malformed_stored_observations_fail_generic_without_echo_or_changes(self):
        source_id = self.add_source()
        bad_rows = [None, ["PRIVATE-STORED-EVIDENCE"],
            self.evidence(email="PRIVATE-STORED-EVIDENCE"),
            self.evidence(source_key="PRIVATE-STORED-EVIDENCE"),
            self.evidence(source_url="https://user:PRIVATE-STORED-EVIDENCE@example.org"),
            self.evidence(source_url=" https://example.org/PRIVATE-STORED-EVIDENCE"),
            self.evidence(source_url="https://example.org/PRIVATE\x00-STORED-EVIDENCE"),
            self.evidence(source_details={"note": "PRIVATE-STORED-EVIDENCE" + "x" * 1000})]
        for evidence in bad_rows:
            with self.subTest(evidence_type=type(evidence).__name__):
                with Session(self.engine) as db:
                    db.get(TradeContactSource, source_id).evidence = evidence
                    db.commit()
                before = self.snapshot()
                result = self.call(status=503)
                self.assertEqual(result, {"detail": "Source history is temporarily unavailable. Existing evidence has not been changed."})
                self.assertNotIn("PRIVATE-STORED-EVIDENCE", str(result))
                self.assertEqual(self.snapshot(), before)

    def test_http_https_and_existing_optional_field_bounds_are_preserved(self):
        details = {"k" * 157 + str(index).zfill(3): "v" * 1000 for index in range(20)}
        evidence = self.evidence(name="N" * 240, contact_name="C" * 240, category="G" * 160,
            subtype="S" * 160, province="P" * 160, locality="L" * 160, contact_title="T" * 160,
            phone="1" * 160, source_authority="A" * 160, external_id="E" * 160,
            address="a" * 500, postal_code="p" * 24, service_area="s" * 320, source_details=details,
            source_url="http://archive.example.org/" + "a" * (1400 - len("http://archive.example.org/")),
            website="https://company.example.org/" + "w" * (1400 - len("https://company.example.org/")))
        self.add_source(evidence)
        source = self.call()["items"][0]
        for field, value in evidence.items():
            self.assertEqual(source[field], value)
        self.assertIsNone(source["email"])


if __name__ == "__main__":
    unittest.main()
