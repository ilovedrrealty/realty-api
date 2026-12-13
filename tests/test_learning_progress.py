"""Practice progress and legacy worksheet isolation in disposable loopback PG.

No main lifespan, provider requests, storage, production DB or DDL migration.
The caller supplies the existing reviewed disposable test database explicitly.
"""
import json
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

os.environ.update(DATABASE_URL="sqlite+pysqlite:///:memory:", JWT_SECRET="synthetic-learning-only",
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
from models.user import User
from models.research_workspace import ResearchWorkspace
from routes import learning, research_workspaces
from schemas.learning import CURRICULUM_VERSION
from services import learning as service
from utils.learning_storage import LEARNING_KIND, learning_workspace_id
from utils.limiter import limiter

FIXTURE = {"version": CURRICULUM_VERSION, "lessons": {
    "title-and-registry": {"correct": [0, 1, 2], "option_counts": [3, 3, 4]},
    "offers-and-closing": {"correct": [2, 0, 1], "option_counts": [3, 2, 3]},
}}


class LearningCatalogTests(unittest.TestCase):
    def test_catalog_strict_question_bounds_and_duplicate_rejection(self):
        parsed = service.parse_catalog(json.dumps(FIXTURE).encode())
        self.assertEqual(parsed.lessons["title-and-registry"].correct, (0, 1, 2))
        invalid = [b"{}", b"[]", b"{\"version\":1,\"version\":2}", b"NaN", b"x" * 65537]
        for change in (
            {"version": "old", "lessons": FIXTURE["lessons"]},
            {"version": CURRICULUM_VERSION, "lessons": {}},
            {"version": CURRICULUM_VERSION, "lessons": {"bad/key": FIXTURE["lessons"]["title-and-registry"]}},
            {"version": CURRICULUM_VERSION, "lessons": {"a": {"correct": [True, 1, 2], "option_counts": [3, 3, 4]}}},
            {"version": CURRICULUM_VERSION, "lessons": {"a": {"correct": [3, 1, 2], "option_counts": [3, 3, 4]}}},
            {"version": CURRICULUM_VERSION, "lessons": {"a": {"correct": [0, 1], "option_counts": [3, 3]}}},
        ):
            invalid.append(json.dumps(change).encode())
        for raw in invalid:
            with self.subTest(raw_length=len(raw)), self.assertRaises(service.CatalogUnavailable):
                service.parse_catalog(raw)

    def test_shipped_catalog_is_bounded_and_has_no_ungraded_lessons(self):
        catalog = service.get_catalog()
        self.assertEqual(catalog.version, CURRICULUM_VERSION)
        self.assertGreaterEqual(len(catalog.lessons), 20)
        self.assertLessEqual(len(catalog.lessons), 250)
        self.assertTrue(all(len(item.correct) == len(item.option_counts) == 3 for item in catalog.lessons.values()))


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires reviewed disposable loopback PostgreSQL")
class LearningProgressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        if url.get_backend_name() != "postgresql" or url.host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("Only disposable loopback PostgreSQL is allowed")
        cls.schema = "learning_test_" + uuid4().hex
        cls.bootstrap = create_engine(url)
        cls.addClassCleanup(cls.cleanup_owned_schema)
        with cls.bootstrap.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        cls.engine = create_engine(url, connect_args={"options": "-csearch_path=" + cls.schema + " -clock_timeout=5000 -cstatement_timeout=15000"}, pool_size=8)
        Base.metadata.create_all(cls.engine, tables=[User.__table__, ResearchWorkspace.__table__])
        app = FastAPI()
        app.include_router(learning.router)
        app.include_router(research_workspaces.router)

        def owned_db():
            with Session(cls.engine) as db:
                yield db

        app.dependency_overrides[get_db] = owned_db
        cls.client = TestClient(app)
        cls.old_limiter = limiter.enabled
        limiter.enabled = False
        cls.catalog_patch = patch.object(service, "get_catalog", return_value=service.parse_catalog(json.dumps(FIXTURE).encode()))
        cls.catalog_patch.start()
        cls.addClassCleanup(cls.catalog_patch.stop)

    @classmethod
    def cleanup_owned_schema(cls):
        if hasattr(cls, "client"):
            cls.client.close()
        if hasattr(cls, "old_limiter"):
            limiter.enabled = cls.old_limiter
        if hasattr(cls, "engine"):
            cls.engine.dispose()
        if hasattr(cls, "schema"):
            assert re.fullmatch(r"learning_test_[0-9a-f]{32}", cls.schema)
            with cls.bootstrap.begin() as connection:
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{cls.schema}" CASCADE'))
        if hasattr(cls, "bootstrap"):
            cls.bootstrap.dispose()

    def setUp(self):
        self.client.cookies.clear()
        self.ids, self.headers = {}, {}
        with Session(self.engine) as db:
            db.query(ResearchWorkspace).delete()
            db.query(User).delete()
            for name, role, verified, status in (
                ("buyer", "buyer", True, "active"), ("other", "buyer", True, "active"),
                ("realtor", "realtor", True, "active"), ("owner", "owner", True, "active"),
                ("admin", "admin", True, "active"), ("unverified", "buyer", False, "active"),
                ("suspended", "buyer", True, "suspended"),
            ):
                identifier = uuid4()
                self.ids[name] = identifier
                db.add(User(id=identifier, email=name + "@example.invalid", display_name="Synthetic " + name,
                            role=role, email_verified=verified, status=status))
                self.headers[name] = {"Authorization": "Bearer " + jwt.encode({"sub": str(identifier),
                    "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, settings.jwt_secret, algorithm="HS256")}
            db.commit()

    def body(self, expected=0, **updates):
        return {"expected_version": expected, "curriculum_version": CURRICULUM_VERSION,
                "selected_track": "realtor", "lesson_id": "title-and-registry",
                "read_completed": True, "answers": None, **updates}

    def call(self, method="GET", actor="buyer", body=None, status=200, suffix=""):
        response = self.client.request(method, "/learning/progress" + suffix,
                                       headers=self.headers.get(actor, {}), json=body)
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")
        return response.json()

    def test_get_missing_all_roles_has_no_insert_or_account_mutation(self):
        for actor, track in (("buyer", "buyer"), ("realtor", "realtor"), ("owner", "seller"), ("admin", "all")):
            result = self.call(actor=actor)
            self.assertEqual(result, {"version": 0, "curriculum_version": CURRICULUM_VERSION,
                                      "selected_track": track, "lessons": {}, "updated_at": None})
        with Session(self.engine) as db:
            self.assertEqual(db.query(ResearchWorkspace).count(), 0)
            for actor in ("buyer", "owner", "realtor", "admin"):
                self.assertEqual(db.get(User, self.ids[actor]).role, actor)

    def test_explicit_reading_and_server_graded_best_score_completion(self):
        row = self.call("PUT", body=self.body())
        self.assertEqual(row["version"], 1)
        self.assertIsNotNone(row["updated_at"])
        self.assertEqual(row["lessons"]["title-and-registry"], {"read_completed": True,
            "best_score": None, "last_score": None, "last_answers": None, "attempts": 0, "complete": False})
        good = self.call("PUT", body=self.body(1, read_completed=None, answers=[0, 1, 0]))
        self.assertEqual(good["lessons"]["title-and-registry"]["best_score"], 2)
        self.assertTrue(good["lessons"]["title-and-registry"]["complete"])
        lower = self.call("PUT", body=self.body(2, read_completed=None, answers=[1, 0, 0]))
        progress = lower["lessons"]["title-and-registry"]
        self.assertEqual((progress["last_score"], progress["best_score"], progress["attempts"]), (0, 2, 2))
        unread = self.call("PUT", body=self.body(3, read_completed=False))
        self.assertFalse(unread["lessons"]["title-and-registry"]["complete"])
        self.assertEqual(unread, self.call())
        with Session(self.engine) as db:
            saved = db.get(ResearchWorkspace, learning_workspace_id(self.ids["buyer"]))
            self.assertEqual(saved.user_id, self.ids["buyer"])
            self.assertEqual(saved.data["kind"], LEARNING_KIND)

    def test_track_only_save_is_explicit_and_does_not_change_role(self):
        result = self.call("PUT", body=self.body(selected_track="admin", lesson_id=None, read_completed=None))
        self.assertEqual(result["selected_track"], "admin")
        self.assertEqual(result["lessons"], {})
        with Session(self.engine) as db:
            self.assertEqual(db.get(User, self.ids["buyer"]).role, "buyer")

    def test_authentication_owner_scope_and_admin_has_only_own_progress(self):
        for actor, status in ((None, 401), ("unverified", 403), ("suspended", 403)):
            self.call(actor=actor, status=status)
            self.call("PUT", actor=actor, body=self.body(), status=status)
        row = self.call("PUT", body=self.body(answers=[0, 1, 2]))
        for actor in ("other", "realtor", "owner", "admin"):
            self.assertEqual(self.call(actor=actor)["version"], 0)
        self.call(suffix="?user_id=" + str(self.ids["buyer"]), actor="admin", status=422)
        self.call("PUT", actor="other", body=self.body(user_id=str(self.ids["buyer"])), status=422)
        self.assertEqual(self.call(), row)

    def test_stale_create_and_update_do_not_overwrite_or_duplicate(self):
        self.call("PUT", body=self.body(1), status=409)
        self.assertEqual(self.call()["version"], 0)
        with ThreadPoolExecutor(max_workers=2) as executor:
            created = list(executor.map(lambda _: self.client.put("/learning/progress",
                headers=self.headers["buyer"], json=self.body()), range(2)))
        self.assertEqual(sorted(reply.status_code for reply in created), [200, 409])
        saved = next(reply.json() for reply in created if reply.status_code == 200)
        self.call("PUT", body=self.body(0, answers=[0, 1, 2]), status=409)
        self.assertEqual(self.call(), saved)
        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(lambda _: self.client.put("/learning/progress",
                headers=self.headers["buyer"], json=self.body(1, answers=[0, 1, 2])), range(2)))
        self.assertEqual(sorted(reply.status_code for reply in responses), [200, 409])
        result = self.call()
        self.assertEqual((result["version"], result["lessons"]["title-and-registry"]["attempts"]), (2, 1))
        with Session(self.engine) as db:
            self.assertEqual(db.query(ResearchWorkspace).count(), 1)

    def test_catalog_edition_unknown_lesson_and_invalid_answers_never_write(self):
        for updates in ({"curriculum_version": "other"}, {"lesson_id": "unknown"}, {"answers": [0, 3, 1]},
                        {"answers": [0, 1]}, {"answers": [True, 1, 2]}, {"answers": ["0", 1, 2]},
                        {"answers": [0, 1, 8]}, {"expected_version": True}, {"read_completed": "yes"},
                        {"selected_track": "owner"}, {"last_score": 3}, {"complete": True},
                        {"lesson_id": None, "answers": [0, 1, 2]}, {"read_completed": None, "answers": None}):
            self.call("PUT", body=self.body(**updates), status=422)
        self.assertEqual(self.call()["version"], 0)

    def test_old_worksheets_and_limit_are_preserved_learning_row_hidden(self):
        with Session(self.engine) as db:
            worksheets = [ResearchWorkspace(user_id=self.ids["buyer"], title="Case " + str(i),
                data={"title": "Case " + str(i), "notes": "PRIVATE SAVED NOTES"}) for i in range(100)]
            db.add_all(worksheets)
            db.commit()
            existing = [(row.id, row.data.copy(), row.version) for row in worksheets]
        self.call("PUT", body=self.body())
        response = self.client.get("/research-workspaces", headers=self.headers["buyer"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 100)
        learning_id = str(learning_workspace_id(self.ids["buyer"]))
        self.assertNotIn(learning_id, [row["id"] for row in response.json()])
        self.assertEqual(self.client.post("/research-workspaces", headers=self.headers["buyer"],
                                          json={"title": "Extra"}).status_code, 409)
        self.assertEqual(self.client.get("/research-workspaces/" + learning_id,
                                         headers=self.headers["buyer"]).status_code, 404)
        self.assertEqual(self.client.put("/research-workspaces/" + learning_id, headers=self.headers["buyer"],
            json={"title": "Clobber", "expected_version": 1}).status_code, 404)
        with Session(self.engine) as db:
            self.assertEqual(db.query(ResearchWorkspace).count(), 101)
            for identifier, data, version in existing:
                row = db.get(ResearchWorkspace, identifier)
                self.assertEqual((row.data, row.version), (data, version))

    def test_learning_record_does_not_consume_ordinary_research_capacity(self):
        self.call("PUT", body=self.body())
        with Session(self.engine) as db:
            db.add_all([ResearchWorkspace(user_id=self.ids["buyer"], title="Case " + str(i),
                        data={"title": "Case " + str(i)}) for i in range(99)])
            db.commit()
        reply = self.client.post("/research-workspaces", headers=self.headers["buyer"], json={"title": "Hundredth case"})
        self.assertEqual(reply.status_code, 201, reply.text)
        full = self.client.post("/research-workspaces", headers=self.headers["buyer"], json={"title": "Extra case"})
        self.assertEqual(full.status_code, 409)
        self.assertEqual(len(self.client.get("/research-workspaces", headers=self.headers["buyer"]).json()), 100)

    def test_wrong_marker_or_owner_collision_never_overwrites_or_hides_worksheet(self):
        identifier = learning_workspace_id(self.ids["buyer"])
        with Session(self.engine) as db:
            db.add(ResearchWorkspace(id=identifier, user_id=self.ids["buyer"], title="Original case",
                                    data={"title": "Original case", "notes": "KEEP PRIVATE NOTES"}))
            db.commit()
        self.call(status=409)
        self.call("PUT", body=self.body(), status=409)
        legacy = self.client.get("/research-workspaces/" + str(identifier), headers=self.headers["buyer"])
        self.assertEqual(legacy.status_code, 200)
        self.assertEqual(legacy.json()["data"]["notes"], "KEEP PRIVATE NOTES")
        with Session(self.engine) as db:
            row = db.get(ResearchWorkspace, identifier)
            row.user_id = self.ids["other"]
            db.commit()
        reply = self.call(status=409)
        self.assertNotIn("KEEP PRIVATE NOTES", str(reply))
        self.call("PUT", body=self.body(), status=409)
        with Session(self.engine) as db:
            self.assertEqual(db.get(ResearchWorkspace, identifier).data["notes"], "KEEP PRIVATE NOTES")

    def test_research_exclusion_requires_both_reserved_identifier_and_marker(self):
        self.call("PUT", body=self.body())
        # An unrelated historical JSON record must not disappear merely because
        # it happens to have the same marker. Only our exact reserved row is hidden.
        unrelated = uuid4()
        with Session(self.engine) as db:
            db.add(ResearchWorkspace(id=unrelated, user_id=self.ids["buyer"], title="Unrelated record",
                                    data={"kind": LEARNING_KIND, "title": "Unrelated record"}))
            db.commit()
        listed = self.client.get("/research-workspaces", headers=self.headers["buyer"])
        self.assertEqual(listed.status_code, 200)
        self.assertEqual([item["id"] for item in listed.json()], [str(unrelated)])
        self.assertEqual(self.call()["version"], 1)

    def test_unknown_or_different_stored_edition_is_not_reset(self):
        self.call("PUT", body=self.body(answers=[0, 1, 2]))
        identifier = learning_workspace_id(self.ids["buyer"])
        for edit in ("edition", "lesson"):
            with Session(self.engine) as db:
                row = db.get(ResearchWorkspace, identifier)
                data = json.loads(json.dumps(row.data))
                if edit == "edition":
                    data["curriculum_version"] = "a-newer-edition"
                else:
                    data["curriculum_version"] = CURRICULUM_VERSION
                    data["lessons"]["unknown-newer-lesson"] = data["lessons"].pop("title-and-registry")
                row.data = data
                db.commit()
                original = row.data.copy()
            self.call(status=409)
            self.call("PUT", body=self.body(1), status=409)
            with Session(self.engine) as db:
                row = db.get(ResearchWorkspace, identifier)
                self.assertEqual((row.version, row.data), (1, original))

    def test_private_validation_body_bounds_and_json_origin_rules(self):
        headers = self.headers["buyer"]
        for raw in (b'{"private_notes":"DO NOT ECHO"}', b'{"expected_version":0,"expected_version":1}',
                    b'{"answers":[NaN,1,2]}', b'not-json'):
            reply = self.client.put("/learning/progress", content=raw,
                                    headers={**headers, "Content-Type": "application/json"})
            self.assertEqual(reply.status_code, 422)
            self.assertNotIn("DO NOT ECHO", reply.text)
            self.assertEqual(reply.headers.get("cache-control"), "no-store")
        oversized = self.client.put("/learning/progress", content=b"x" * (32 * 1024 + 1),
                                    headers={**headers, "Content-Type": "application/json"})
        self.assertEqual(oversized.status_code, 413)
        simple = self.client.put("/learning/progress", content=json.dumps(self.body()), headers=headers)
        self.assertEqual(simple.status_code, 415)
        cookie = {"ildr_token": headers["Authorization"].removeprefix("Bearer ")}
        for origin in (None, "https://unrelated.invalid"):
            reply = self.client.put("/learning/progress", json=self.body(), cookies=cookie,
                                    headers={"Origin": origin} if origin else {})
            self.assertEqual(reply.status_code, 403)
        allowed = self.client.put("/learning/progress", json=self.body(), cookies=cookie,
                                  headers={"Origin": settings.origins_list[0]})
        self.assertEqual(allowed.status_code, 200, allowed.text)
        self.client.cookies.clear()

    def test_invalid_catalog_is_generic_503_and_does_not_modify_progress(self):
        saved = self.call("PUT", body=self.body())
        with patch.object(service, "get_catalog", side_effect=service.CatalogUnavailable("PRIVATE INTERNAL DETAIL")):
            for method in ("GET", "PUT"):
                reply = self.call(method, body=self.body(1) if method == "PUT" else None, status=503)
                self.assertNotIn("PRIVATE INTERNAL DETAIL", str(reply))
        self.assertEqual(self.call(), saved)


if __name__ == "__main__":
    unittest.main()
