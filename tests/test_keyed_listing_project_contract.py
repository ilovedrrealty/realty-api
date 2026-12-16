"""Three real HTTP/PostgreSQL contracts for keyed listing projects at unchanged a14.

Reuse the reviewed owned registry fixture only; never inherit its other cases.
No application startup, production data, listening server or real provider I/O.
"""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import os
from pathlib import Path
import threading
import unittest
from uuid import UUID, uuid4

_spec = importlib.util.spec_from_file_location("_keyed_listing_registry_fixture",
    Path(__file__).with_name("test_private_property_registry.py"))
_fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fixture)

from sqlalchemy.orm import Session
from models.user import User
from models.listing import Listing
from models.professional_profile import ProfessionalProfile
from models.property_network import (NetworkProperty, NetworkProject, NetworkAudit,
    NetworkProjectMember)


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires exact owned loopback PostgreSQL")
class KeyedListingProjectContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _fixture.PrivateRegistryRoutes.setUpClass.__func__(cls)

    cleanup_owned_schema = classmethod(_fixture.PrivateRegistryRoutes.cleanup_owned_schema.__func__)
    setUp = _fixture.PrivateRegistryRoutes.setUp
    patched = _fixture.PrivateRegistryRoutes.patched
    stop_patches = _fixture.PrivateRegistryRoutes.stop_patches
    request = _fixture.PrivateRegistryRoutes.request
    revoke = _fixture.PrivateRegistryRoutes.revoke

    def body(self, **changes):
        return {"listing_id": str(self.listing), "submission_id": str(uuid4()),
            "title": "Synthetic keyed listing project", "summary": "Original private scope",
            "property_class": "house_villa", "service_category_ids": ["pool_service"], **changes}

    def counts(self):
        with Session(self.engine) as db:
            return tuple(db.query(model).count() for model in (NetworkProperty, NetworkProject,
                NetworkAudit, NetworkProjectMember, Listing, User, ProfessionalProfile))

    def protected_state(self):
        """Only synthetic source/accounts/profiles, independent of new project rows."""
        with Session(self.engine) as db:
            users = [(u.id, u.role, u.status, u.email_verified, u.email, u.display_name,
                u.assigned_realtor_id) for u in db.query(User).order_by(User.id)]
            listings = [(l.id, l.owner_id, l.submitted_by, l.assigned_realtor_id, l.title,
                l.location, l.status, l.type, l.transaction, l.price, l.currency, l.images,
                l.features) for l in db.query(Listing).order_by(Listing.id)]
            profiles = [(p.id, p.user_id, p.draft_data, p.published_data, p.review_status,
                p.listing_status) for p in db.query(ProfessionalProfile).order_by(ProfessionalProfile.id)]
            return users, listings, profiles

    def response(self, method, path, role="owner", payload=None, status=200):
        result = self.request(method, path, role, payload)
        self.assertEqual(result.status_code, status, result.text)
        self.assertEqual(result.headers.get("cache-control"), "no-store")
        return result

    def test_keyed_listing_http_replay_lookup_and_changed_original_are_atomic(self):
        before = self.protected_state()
        body = self.body()
        first = self.response("POST", "/projects", payload=body, status=201).json()
        self.assertEqual((first["listing_id"], first["property_id"], first["my_role"]),
            (str(self.listing), None, "owner"))
        baseline = self.counts()
        self.assertEqual(baseline, (0, 1, 1, 0, 1, 9, 46))
        replay = self.response("POST", "/projects", payload=body, status=201).json()
        lookup = self.response("GET", "/projects/submissions/" + body["submission_id"]).json()
        self.assertEqual(replay, first)
        self.assertEqual(lookup, first)
        self.response("POST", "/projects", payload={**body, "summary": "Different original scope"}, status=409)
        self.assertEqual(self.response("GET", "/projects/submissions/" + body["submission_id"]).json(), first)
        with Session(self.engine) as db:
            stored = db.get(NetworkProject, UUID(first["id"]))
            self.assertEqual((stored.created_by_id, stored.submission_id, stored.listing_id,
                stored.owner_id), (self.ids["owner"], UUID(body["submission_id"]), self.listing, self.ids["owner"]))
            self.assertRegex(stored.creation_sha256, r"^[0-9a-f]{64}$")
            self.assertEqual((stored.title, stored.summary), (body["title"], body["summary"]))
        self.assertEqual(self.counts(), baseline)
        self.assertEqual(self.protected_state(), before)

    def test_concurrent_identical_keyed_listing_http_requests_create_one_project(self):
        before = self.protected_state()
        body = self.body()
        barrier = threading.Barrier(2, timeout=5)
        def create():
            barrier.wait()
            return self.request("POST", "/projects", payload=body)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(create) for _ in range(2)]
            results = [future.result(timeout=15) for future in futures]
        self.assertEqual([r.status_code for r in results], [201, 201])
        self.assertTrue(all(r.headers.get("cache-control") == "no-store" for r in results))
        self.assertEqual(results[0].json(), results[1].json())
        saved = results[0].json()
        self.assertEqual(self.response("GET", "/projects/submissions/" + body["submission_id"]).json()["id"], saved["id"])
        self.assertEqual(self.response("POST", "/projects", payload=body, status=201).json()["id"], saved["id"])
        self.assertEqual(self.counts(), (0, 1, 1, 0, 1, 9, 46))
        self.assertEqual(self.protected_state(), before)

    def test_listing_source_and_current_project_access_bound_lookup_replay_and_foreign_actor(self):
        # An assigned Realtor creates for the actual owner and gets a separate
        # project-manager grant. Source eligibility and project access differ.
        with Session(self.engine) as db:
            db.get(Listing, self.listing).assigned_realtor_id = self.ids["manager"]
            db.commit()
        original_users = self.protected_state()[0]
        body = self.body()
        first = self.response("POST", "/projects", "manager", body, status=201).json()
        self.assertEqual(first["my_role"], "manager")
        path = "/projects/submissions/" + body["submission_id"]
        self.assertEqual(self.response("GET", path, "manager").json()["id"], first["id"])
        baseline = self.counts()
        for foreign in ("owner", "other", "outsider", "admin"):
            denied = self.response("GET", path, foreign, status=404)
            self.assertNotIn(first["id"], denied.text)
            self.assertNotIn(body["title"], denied.text)
        self.assertEqual(self.counts(), baseline)

        # Removing the listing assignment prevents a NEW creation, but does
        # not silently revoke an independently retained project-history grant.
        with Session(self.engine) as db:
            db.get(Listing, self.listing).assigned_realtor_id = None
            db.commit()
        self.response("POST", "/projects", "manager", self.body(), status=404)
        self.assertEqual(self.response("GET", path, "manager").json()["id"], first["id"])
        self.assertEqual(self.response("POST", "/projects", "manager", body, status=201).json()["id"], first["id"])
        self.assertEqual(self.counts(), baseline)

        # The ordinary owner revoke action removes the original caller's
        # project grant. A saved opaque submission key grants no access itself.
        self.revoke(first, "manager")
        after_revoke = self.counts()
        source_after_revoke = self.protected_state()
        for method, target, payload in (("GET", path, None), ("POST", "/projects", body)):
            denied = self.response(method, target, "manager", payload, status=404)
            self.assertNotIn(first["id"], denied.text)
            self.assertNotIn(body["title"], denied.text)

        for field, blocked in (("status", "suspended"), ("email_verified", False)):
            with self.subTest(caller_field=field):
                with Session(self.engine) as db:
                    setattr(db.get(User, self.ids["manager"]), field, blocked)
                    db.commit()
                self.response("GET", path, "manager", status=403)
                self.response("POST", "/projects", "manager", body, status=403)
                with Session(self.engine) as db:
                    setattr(db.get(User, self.ids["manager"]), field, "active" if field == "status" else True)
                    db.commit()
        self.assertEqual(self.protected_state(), source_after_revoke)
        self.assertEqual(self.protected_state()[0], original_users)
        self.assertEqual(self.counts(), after_revoke)
        self.assertEqual(self.response("GET", "/projects/" + first["id"]).json()["id"], first["id"])

