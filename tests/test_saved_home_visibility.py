"""Authenticated favorites respect current public availability in owned PostgreSQL.

Only a disposable loopback venue and three fresh-schema tables are used. This
router-only app never imports main, starts workers or contacts a provider.
"""
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from uuid import UUID, uuid4

os.environ.update(
    DATABASE_URL="sqlite+pysqlite:///:memory:", JWT_SECRET="synthetic-saved-home-tests-only",
    GHL_ENABLED="false", GHL_API_KEY="", GHL_LOCATION_ID="", RESEND_API_KEY="",
    LEAD_DELIVERY_ENABLED="false", CUSTOMER_MESSAGES_ENABLED="false",
    SUPABASE_URL="", SUPABASE_SERVICE_KEY="", PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="",
)

import jwt
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from config import settings
from database import Base, get_db
from models.listing import Listing
from models.saved_home import SavedHome
from models.user import User
from routes import saved_homes


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires disposable loopback PostgreSQL")
class SavedHomeVisibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        if (url.get_backend_name() != "postgresql" or url.host not in {"127.0.0.1", "localhost"}
                or url.port != 55449 or url.database != "ildr_saved_homes_test"
                or url.username != "saved_homes_ci"):
            raise ValueError("Use the exact disposable saved-home test venue")
        cls.schema = "saved_home_visibility_" + uuid4().hex
        cls.bootstrap = create_engine(url)
        cls.addClassCleanup(cls.cleanup)
        with cls.bootstrap.begin() as db:
            db.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        cls.engine = create_engine(url, pool_size=4, max_overflow=0,
            connect_args={"options": "-csearch_path=" + cls.schema + " -clock_timeout=5000 -cstatement_timeout=10000"})
        Base.metadata.create_all(cls.engine, tables=[User.__table__, Listing.__table__, SavedHome.__table__])
        cls.user_ids, cls.headers, cls.listing_ids = {}, {}, {}
        with Session(cls.engine) as db:
            for name, role in (("buyer", "buyer"), ("other", "buyer"), ("owner", "owner"), ("admin", "admin")):
                actor = User(email=f"saved-{name}@example.invalid", display_name="Synthetic " + name,
                             role=role, email_verified=True, status="active")
                db.add(actor); db.flush(); cls.user_ids[name] = actor.id
                token = jwt.encode({"sub": str(actor.id), "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                                   settings.jwt_secret, algorithm="HS256")
                cls.headers[name] = {"Authorization": "Bearer " + token}
            for status in ("active", "draft", "pending_approval", "rejected", "archived"):
                listing = Listing(title="VISIBLE_" + status, location="AREA_" + status,
                    type="villa", transaction="sale", price=123456, status=status,
                    images=[f"https://synthetic.example.invalid/{status}.jpg"], bedrooms=3, bathrooms=2.5,
                    submitted_by=cls.user_ids["owner"], owner_id=cls.user_ids["owner"])
                db.add(listing); db.flush(); cls.listing_ids[status] = listing.id
            db.commit()
        app = FastAPI(); app.include_router(saved_homes.router)
        def local_db():
            with Session(cls.engine) as db:
                yield db
        app.dependency_overrides[get_db] = local_db
        cls.client = TestClient(app)

    @classmethod
    def cleanup(cls):
        if hasattr(cls, "client"):
            cls.client.close()
        if hasattr(cls, "engine"):
            cls.engine.dispose()
        if hasattr(cls, "schema"):
            assert re.fullmatch(r"saved_home_visibility_[a-f0-9]{32}", cls.schema)
            with cls.bootstrap.begin() as db:
                db.execute(text(f'DROP SCHEMA IF EXISTS "{cls.schema}" CASCADE'))
                assert db.execute(text("SELECT 1 FROM pg_namespace WHERE nspname=:name"), {"name": cls.schema}).scalar() is None
        if hasattr(cls, "bootstrap"):
            cls.bootstrap.dispose()

    def setUp(self):
        with Session(self.engine) as db:
            db.query(SavedHome).delete()
            for user_id in self.user_ids.values():
                actor = db.get(User, user_id); actor.status = "active"; actor.email_verified = True
            for status, listing_id in self.listing_ids.items():
                listing = db.get(Listing, listing_id); listing.status = status
                listing.title = "VISIBLE_" + status; listing.location = "AREA_" + status
                listing.images = [f"https://synthetic.example.invalid/{status}.jpg"]
            db.commit()

    def save(self, listing=None, actor="buyer"):
        return self.client.post("/saved-homes/" + str(listing or self.listing_ids["active"]), headers=self.headers[actor])

    def mine(self, actor="buyer"):
        result = self.client.get("/saved-homes/mine", headers=self.headers[actor])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.headers.get("cache-control"), "no-store")
        return result

    def count(self):
        with Session(self.engine) as db:
            return db.query(SavedHome).count()

    def test_active_property_contract_and_existing_roles_are_preserved(self):
        for actor in ("buyer", "owner", "admin"):
            response = self.save(actor=actor)
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual(response.headers.get("cache-control"), "no-store")
            row = self.mine(actor).json()[0]
            self.assertEqual(row["listing_id"], str(self.listing_ids["active"]))
            self.assertEqual(row["listing_title"], "VISIBLE_active")
            self.assertEqual(row["listing_location"], "AREA_active")
            self.assertEqual(row["listing_price"], 123456)
            self.assertEqual(row["listing_bathrooms"], 2.5)
            self.assertEqual(set(row), {"id", "listing_id", "listing_title", "listing_location", "listing_price",
                "listing_transaction", "listing_images", "listing_bedrooms", "listing_bathrooms", "saved_at"})

    def test_nonpublic_and_missing_properties_have_same_private_failure_without_a_saved_row(self):
        for listing_id in [self.listing_ids[s] for s in ("draft", "pending_approval", "rejected", "archived")] + [uuid4()]:
            response = self.save(listing_id)
            self.assertEqual(response.status_code, 404, response.text)
            self.assertEqual(response.json(), {"detail": "Listing not found"})
            self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(self.count(), 0)

    def test_existing_nonpublic_favorites_and_other_users_rows_are_not_returned(self):
        with Session(self.engine) as db:
            for listing_id in self.listing_ids.values():
                db.add(SavedHome(user_id=self.user_ids["buyer"], listing_id=listing_id))
            db.add(SavedHome(user_id=self.user_ids["other"], listing_id=self.listing_ids["active"]))
            db.commit()
        response = self.mine()
        self.assertEqual(len(response.json()), 1)
        for status in ("draft", "pending_approval", "rejected", "archived"):
            for value in ("VISIBLE_" + status, "AREA_" + status, f"/{status}.jpg", str(self.listing_ids[status])):
                self.assertNotIn(value, response.text)
        self.assertEqual(self.count(), 6, "Reading must not erase historical favorites")

    def test_withdrawal_is_effective_on_next_read_and_reactivation_keeps_same_favorite(self):
        self.assertEqual(self.save().status_code, 201)
        original = self.mine().json()[0]
        with Session(self.engine) as db:
            listing = db.get(Listing, self.listing_ids["active"])
            listing.status = "archived"; listing.title = "WITHDRAWN_PRIVATE_LABEL"; db.commit()
        self.assertEqual(self.mine().json(), [])
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.save().status_code, 404)
        with Session(self.engine) as db:
            listing = db.get(Listing, self.listing_ids["active"]); listing.status = "active"; db.commit()
        restored = self.mine().json()[0]
        self.assertEqual(restored["id"], original["id"])
        self.assertEqual(restored["listing_title"], "WITHDRAWN_PRIVATE_LABEL")

    def test_duplicate_and_unsave_remain_scoped_to_the_current_user(self):
        self.assertEqual(self.save().status_code, 201)
        duplicate = self.save(); self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.headers.get("cache-control"), "no-store")
        self.assertEqual(self.save(actor="other").status_code, 201)
        result = self.client.delete("/saved-homes/" + str(self.listing_ids["active"]), headers=self.headers["buyer"])
        self.assertEqual(result.status_code, 204, result.text)
        self.assertEqual(result.headers.get("cache-control"), "no-store")
        self.assertEqual(self.mine().json(), [])
        self.assertEqual(len(self.mine("other").json()), 1)
        self.assertEqual(self.count(), 1)

    def test_user_can_remove_own_withdrawn_favorite_without_exposing_property_data(self):
        with Session(self.engine) as db:
            db.add(SavedHome(user_id=self.user_ids["buyer"], listing_id=self.listing_ids["archived"])); db.commit()
        url = "/saved-homes/" + str(self.listing_ids["archived"])
        response = self.client.delete(url, headers=self.headers["buyer"])
        self.assertEqual(response.status_code, 204, response.text)
        self.assertEqual(self.count(), 0)
        response = self.client.delete(url, headers=self.headers["buyer"])
        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json(), {"detail": "Not saved"})
        self.assertEqual(response.headers.get("cache-control"), "no-store")

    def test_authentication_and_current_account_checks_still_gate_favorites(self):
        url = "/saved-homes/" + str(self.listing_ids["active"])
        for method, endpoint in (("get", "/saved-homes/mine"), ("post", url), ("delete", url)):
            self.assertEqual(getattr(self.client, method)(endpoint).status_code, 401)
        with Session(self.engine) as db:
            db.get(User, self.user_ids["buyer"]).email_verified = False; db.commit()
        self.assertEqual(self.save().status_code, 403)
        with Session(self.engine) as db:
            actor = db.get(User, self.user_ids["buyer"]); actor.email_verified = True; actor.status = "suspended"; db.commit()
        self.assertEqual(self.save().status_code, 403)
        self.assertEqual(self.count(), 0)

    def test_save_waiting_on_withdrawal_rechecks_status_before_any_insert(self):
        observed = Event()
        def before_cursor(connection, cursor, statement, parameters, context, executemany):
            if "FROM listings" in statement and "FOR UPDATE" in statement:
                observed.set()
        executor = ThreadPoolExecutor(max_workers=1)
        db = Session(self.engine)
        listening = False
        try:
            listing = db.query(Listing).filter(Listing.id == self.listing_ids["active"]).with_for_update().one()
            listing.status = "archived"; db.flush()
            event.listen(self.engine, "before_cursor_execute", before_cursor)
            listening = True
            future = executor.submit(self.save)
            self.assertTrue(observed.wait(5), "The actual save must reach its availability lock")
            db.commit()
            response = future.result(timeout=8)
            self.assertEqual(response.status_code, 404, response.text)
            self.assertEqual(response.headers.get("cache-control"), "no-store")
            self.assertEqual(self.count(), 0)
        finally:
            db.rollback(); db.close()
            if listening:
                event.remove(self.engine, "before_cursor_execute", before_cursor)
            executor.shutdown(wait=True)


if __name__ == "__main__":
    unittest.main()
