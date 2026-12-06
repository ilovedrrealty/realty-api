"""Owned PG/JWT + in-process internal router definitions, no main/lifespan/model.

All definitions remain unrun until a separately reviewed hosted lane. Gateway
requests below use only MockTransport; no provider credential or real send.
"""
import asyncio
import ast
import json
import os
from pathlib import Path
from threading import Event
import time
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from uuid import uuid4

os.environ.update(DATABASE_URL="sqlite+pysqlite:///:memory:", JWT_SECRET="synthetic-internal-http-signing-key-" + "x" * 32,
    ENVIRONMENT="development", ALLOWED_ORIGINS="http://testserver", GHL_ENABLED="false", GHL_API_KEY="", GHL_LOCATION_ID="",
    RESEND_API_KEY="", SUPABASE_URL="", SUPABASE_SERVICE_KEY="", PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="",
    INTERNAL_ASSISTANT_ENABLED="false", PUBLIC_ASSISTANT_ENABLED="false", PUBLIC_ASSISTANT_GATEWAY_KEY="",
    PUBLIC_ASSISTANT_NO_NEW_SPEND_VERIFIED="false")

import httpx
import jwt
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from config import settings
from database import Base
import models
import models.trade_contact
from models.user import User
from models.listing import Listing
from models.lead import Lead
from routes import internal_assistant as routes
from services import internal_assistant_http as boundary
from services import internal_assistant_orchestrator as loop
from services import internal_assistant_reads as reads
from services import public_assistant_listing_reads as public_reads
from services import assistant_gateway_transport as gateway
from services.assistant_read_budget import BudgetUnavailable, ReadBudget, budget_scope
from utils.limiter import limiter

MODEL = "openai/owned-internal-test"


def completion(content=None, *, name=None, arguments=None, call_id="owned_call"):
    message = {"role": "assistant", "content": content}
    if name is not None:
        message = {"role": "assistant", "content": None, "tool_calls": [{"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments or {})}}]}
    return {"object": "chat.completion", "model": MODEL, "choices": [{"index": 0,
        "finish_reason": "tool_calls" if name is not None else "stop", "message": message}]}


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires fixed owned loopback PG")
class OwnedInternalFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        if url.host != "127.0.0.1" or url.port != 55449 or url.database != "ildr_platform_test_20261025" or url.get_backend_name() != "postgresql":
            raise ValueError("Only fixed disposable loopback Postgres is allowed")
        cls.schema = "internal_http_test_" + uuid4().hex
        cls.bootstrap = create_engine(url)
        with cls.bootstrap.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        cls.engine = create_engine(url, connect_args={"options": "-csearch_path=" + cls.schema})
        cls.addClassCleanup(cls.cleanup_owned_schema)
        Base.metadata.create_all(cls.engine)
        cls.factory = sessionmaker(bind=cls.engine, autoflush=False)

    @classmethod
    def cleanup_owned_schema(cls):
        cls.engine.dispose()
        if not cls.schema.startswith("internal_http_test_") or len(cls.schema.rsplit("_", 1)[-1]) != 32:
            raise ValueError("Unexpected disposable schema")
        with cls.bootstrap.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{cls.schema}" CASCADE'))
        cls.bootstrap.dispose()

    def setUp(self):
        with self.engine.begin() as connection:
            names = [table.name for table in Base.metadata.sorted_tables]
            self.assertTrue(all(name.replace("_", "").isalnum() for name in names))
            connection.execute(text("TRUNCATE " + ",".join('"' + name + '"' for name in names)))
        self.ids, self.tokens = {}, {}
        now = datetime.now(timezone.utc)
        with self.factory() as db:
            for name, role, verified, status in [("admin", "admin", True, "active"), ("agent", "realtor", True, "active"),
                ("buyer", "buyer", True, "active"), ("unverified", "buyer", False, "active"), ("suspended", "buyer", True, "suspended")]:
                user = User(email=name + "@example.invalid", display_name="PRIVATE-PERSON-CANARY", role=role,
                            email_verified=verified, status=status, phone="PRIVATE-PHONE-CANARY", password_hash="PRIVATE-HASH-CANARY")
                db.add(user); db.flush(); self.ids[name] = user.id
                self.tokens[name] = jwt.encode({"sub": str(user.id), "exp": now + timedelta(hours=1)}, settings.jwt_secret, algorithm="HS256")
            listing = Listing(title="Owned work property", type="villa", transaction="sale", price=120000, location="Owned area",
                status="active", submitted_by=self.ids["admin"], owner_paypal_email="PRIVATE-PAYMENT-CANARY")
            db.add(listing); db.flush(); self.listing_id = listing.id
            lead = Lead(type="property_inquiry", name="PRIVATE-CUSTOMER-CANARY", email="PRIVATE-EMAIL-CANARY", phone="PRIVATE-PHONE-CANARY",
                message="PRIVATE-MESSAGE-CANARY", tracking={"private": "PRIVATE-TRACKING-CANARY"}, property_id=listing.id,
                from_user_id=self.ids["buyer"], assigned_realtor_id=self.ids["agent"])
            db.add(lead); db.flush(); self.lead_id = lead.id; db.commit()
        for name, value in {"environment": "development", "allowed_origins": "http://testserver", "internal_assistant_enabled": False,
            "public_assistant_no_new_spend_verified": False, "public_assistant_model": MODEL,
            "public_assistant_gateway_key": "synthetic-internal-owned-key", "public_assistant_verified_models": MODEL}.items():
            self.enterContext(patch.object(settings, name, value))
        for module in (boundary, reads, public_reads):
            self.enterContext(patch.object(module, "_new_session", side_effect=self.factory))
        self.enterContext(patch.object(limiter, "enabled", True))

    def auth(self, actor="admin", token=None):
        request = Request({"type": "http", "method": "POST", "path": "/internal/assistant/turn", "headers": []})
        return reads.ServerAuthentication(request, HTTPAuthorizationCredentials(scheme="Bearer", credentials=token or self.tokens[actor]))

    def change(self, model, identity, **fields):
        with self.factory() as db:
            row = db.get(model, identity)
            for name, value in fields.items(): setattr(row, name, value)
            db.commit()

    def client(self):
        app = FastAPI(); app.include_router(routes.router); app.state.limiter = limiter
        # Read the actual application middleware's fixed fields without ever
        # importing main, its lifespan or any production app startup path.
        source = ast.parse((Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8"))
        matches = [value for value in ast.walk(source) if isinstance(value, ast.Call)
                   and isinstance(value.func, ast.Attribute) and value.func.attr == "add_middleware"
                   and value.args and isinstance(value.args[0], ast.Name) and value.args[0].id == "CORSMiddleware"]
        self.assertEqual(len(matches), 1)
        config = {key.arg: ast.literal_eval(key.value) for key in matches[0].keywords if key.arg != "allow_origins"}
        self.assertEqual(set(config), {"allow_credentials", "allow_methods", "allow_headers"})
        app.add_middleware(CORSMiddleware, allow_origins=settings.origins_list, **config)
        peer = "owned_internal_" + uuid4().hex
        async def isolated_peer(scope, receive, send):
            if scope["type"] == "http": scope = {**scope, "client": (peer, 50000)}
            await app(scope, receive, send)
        result = TestClient(isolated_peer); self.addCleanup(result.close)
        return result

    def headers(self, actor="admin", csrf=None):
        value = {"Origin": "http://testserver", "Authorization": "Bearer " + self.tokens[actor]}
        if csrf is not None: value["X-Internal-Assistant-CSRF"] = csrf
        return value

    def session(self, client, actor="admin"):
        result = client.post("/internal/assistant/session", headers=self.headers(actor), json={})
        self.assertEqual(result.status_code, 200); self.private_response(result)
        return result.json()["csrf_token"]

    def private_response(self, response):
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")
        # Actual credentialed CORS also appends Origin on approved Origins.
        expected = {"cookie", "authorization"}
        origin = next((value.decode("latin-1") for name, value in response.request.headers.raw if name.lower() == b"origin"), None)
        if origin in settings.origins_list: expected.add("origin")
        self.assertEqual({part.strip().lower() for part in response.headers.get("vary", "").split(",")}, expected)
        self.assertNotIn("CANARY", response.text)

    def enable_mock_binding(self):
        settings.internal_assistant_enabled = True
        settings.public_assistant_no_new_spend_verified = True


class InternalAssistantHTTPTests(OwnedInternalFixture):
    def test_actual_main_cors_preflight_allows_only_current_origin_and_declared_csrf_header(self):
        client = self.client()
        base = {"Origin": "http://testserver", "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type,x-internal-assistant-csrf"}
        with patch.object(boundary, "submit") as submit:
            allowed = client.options("/internal/assistant/turn", headers=base)
            self.assertEqual(allowed.status_code, 200)
            self.assertEqual(allowed.headers.get("access-control-allow-origin"), "http://testserver")
            self.assertEqual(allowed.headers.get("access-control-allow-credentials"), "true")
            headers = {part.strip().lower() for part in allowed.headers.get("access-control-allow-headers", "").split(",")}
            self.assertIn("x-internal-assistant-csrf", headers); self.assertIn("x-assistant-csrf", headers)
            foreign = client.options("/internal/assistant/turn", headers={**base, "Origin": "https://foreign.invalid"})
            self.assertEqual(foreign.status_code, 400); self.assertIsNone(foreign.headers.get("access-control-allow-origin"))
            extra = client.options("/internal/assistant/turn", headers={**base, "Access-Control-Request-Headers": "x-arbitrary-authority"})
            self.assertEqual(extra.status_code, 400)
            submit.assert_not_called()

    def test_same_role_cookie_swap_reports_current_identity_and_refuses_old_csrf(self):
        with self.factory() as db:
            other = User(email="other-admin@example.invalid", display_name="PRIVATE-OTHER-CANARY", role="admin",
                         email_verified=True, status="active", password_hash="PRIVATE-HASH-CANARY")
            db.add(other); db.flush(); other_id = other.id; db.commit()
        other_token = jwt.encode({"sub": str(other_id), "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                                 settings.jwt_secret, algorithm="HS256")
        client = self.client(); client.cookies.set("ildr_token", self.tokens["admin"])
        headers = {"Origin": "http://testserver"}
        first = client.post("/internal/assistant/session", headers=headers, json={})
        self.assertEqual(first.status_code, 200); self.private_response(first)
        self.assertEqual(first.json()["user_id"], str(self.ids["admin"]))
        client.cookies.set("ildr_token", other_token)
        second = client.post("/internal/assistant/session", headers=headers, json={})
        self.assertEqual(second.status_code, 200); self.private_response(second)
        self.assertEqual(second.json()["user_id"], str(other_id)); self.assertEqual(second.json()["role"], first.json()["role"])
        self.assertNotEqual(second.json()["csrf_token"], first.json()["csrf_token"])
        result = client.post("/internal/assistant/turn", headers={**headers, "X-Internal-Assistant-CSRF": first.json()["csrf_token"]},
                             json={"locale": "en", "message": "Help"})
        self.assertEqual(result.status_code, 403); self.private_response(result)
        forged = client.post("/internal/assistant/session", headers=headers, json={"user_id": str(self.ids["admin"])})
        self.assertEqual(forged.status_code, 422); self.private_response(forged)

    def test_actual_bearer_cookie_and_disabled_gate_are_private(self):
        client = self.client(); csrf = self.session(client)
        result = client.post("/internal/assistant/turn", headers=self.headers(csrf=csrf), json={"locale": "en", "message": "Help"})
        self.assertEqual(result.status_code, 503); self.assertEqual(result.json(), {"error": "assistant_disabled"}); self.private_response(result)
        client.cookies.set("ildr_token", self.tokens["buyer"])
        cookie = client.post("/internal/assistant/session", headers={"Origin": "http://testserver"}, json={})
        self.assertEqual(cookie.status_code, 200); self.assertEqual(cookie.json()["role"], "buyer"); self.private_response(cookie)

    def test_actual_missing_invalid_unverified_suspended_and_public_cookie_auth(self):
        client = self.client()
        for headers, expected in [({"Origin": "http://testserver"}, 401),
            ({"Origin": "http://testserver", "Authorization": "Bearer invalid"}, 401),
            (self.headers("unverified"), 403), (self.headers("suspended"), 403)]:
            result = client.post("/internal/assistant/session", headers=headers, json={})
            self.assertEqual(result.status_code, expected); self.private_response(result)
        client.cookies.set("ildr_public_assistant", "unrelated-anonymous-cookie")
        result = client.post("/internal/assistant/session", headers={"Origin": "http://testserver"}, json={})
        self.assertEqual(result.status_code, 401); self.private_response(result)

    def test_csrf_is_bound_to_actual_jwt_and_current_role(self):
        client = self.client(); csrf = self.session(client)
        newer = jwt.encode({"sub": str(self.ids["admin"]), "exp": datetime.now(timezone.utc) + timedelta(hours=2)}, settings.jwt_secret, algorithm="HS256")
        result = client.post("/internal/assistant/turn", headers={"Origin": "http://testserver", "Authorization": "Bearer " + newer,
            "X-Internal-Assistant-CSRF": csrf}, json={"locale": "en", "message": "Help"})
        self.assertEqual(result.status_code, 403); self.private_response(result)
        self.change(User, self.ids["admin"], role="buyer")
        result = client.post("/internal/assistant/turn", headers=self.headers(csrf=csrf), json={"locale": "en", "message": "Help"})
        self.assertEqual(result.status_code, 403); self.private_response(result)
        self.assertNotEqual(self.session(client), csrf)

    def test_origin_csrf_extra_fields_and_bounded_invalid_bodies_refuse_privately(self):
        client = self.client(); csrf = self.session(client)
        for origin in (None, "https://foreign.invalid", "null"):
            headers = self.headers(csrf=csrf); headers.pop("Origin") if origin is None else headers.update(Origin=origin)
            result = client.post("/internal/assistant/turn", headers=headers, json={"locale": "en", "message": "Help"})
            self.assertEqual(result.status_code, 403); self.private_response(result)
        for token in (None, "0" * 64, "not-a-csrf-token"):
            result = client.post("/internal/assistant/turn", headers=self.headers(csrf=token), json={"locale": "en", "message": "Help"})
            self.assertEqual(result.status_code, 403); self.private_response(result)
        for body, status in [(b'{"locale":"en","message":"help","role":"admin"}', 422),
            (b'{"locale":"en","message":"help","history":[]}', 422), (b'{"locale":"en","locale":"es","message":"x"}', 422),
            (b'{"locale":"en","message":"\\ud800"}', 422), (b' ' * 4097, 413)]:
            # Fresh synthetic peer preserves the actual rate limiter.
            target = self.client(); result = target.post("/internal/assistant/turn", headers={**self.headers(csrf=csrf), "Content-Type": "application/json"}, content=body)
            self.assertEqual(result.status_code, status); self.private_response(result)
        wrong_method = self.client().get("/internal/assistant/turn", headers=self.headers())
        self.assertEqual(wrong_method.status_code, 405); self.private_response(wrong_method)

    def test_actual_gateway_mock_and_scoped_pg_reads_return_no_contact_payload(self):
        self.enable_mock_binding(); client = self.client(); csrf = self.session(client); requests = []
        def wire(request):
            data = json.loads(request.content); requests.append(data)
            if len(requests) == 1: return httpx.Response(200, json=completion(name="internal_lead_work", arguments={}))
            return httpx.Response(200, json=completion(json.dumps({"answer": "Review your current lead work.", "citation_indices": [0]})))
        transport = httpx.MockTransport(wire)
        def perform(value, **kwargs): return loop.run_internal_turn(value, **kwargs, transport=transport)
        with patch.object(boundary, "run_internal_turn", side_effect=perform):
            result = client.post("/internal/assistant/turn", headers=self.headers(csrf=csrf), json={"locale": "en", "message": "Show my work"})
        self.assertEqual(result.status_code, 200); self.private_response(result)
        self.assertEqual(result.json()["actions_performed"], []); self.assertTrue(result.json()["read_only"])
        self.assertEqual(len(requests), 2); self.assertNotIn("CANARY", json.dumps(requests))
        self.assertTrue(all(data["parallel_tool_calls"] is False for data in requests))

    def test_duplicate_origin_csrf_and_wrong_request_shape_fail_privately(self):
        client = self.client(); csrf = self.session(client)
        for headers, suffix, content, status in [
            (list(self.headers(csrf=csrf).items()) + [("Origin", "http://testserver")], "", b'{}', 403),
            (list(self.headers(csrf=csrf).items()) + [("X-Internal-Assistant-CSRF", csrf)], "", b'{}', 403),
            (self.headers(csrf=csrf), "?role=admin", b'{}', 422),
            ({**self.headers(csrf=csrf), "Content-Type": "text/plain"}, "", b'{}', 415),
        ]:
            values = list(headers.items()) if type(headers) is dict else headers
            if not any(name.lower() == "content-type" for name, _ in values): values.append(("Content-Type", "application/json"))
            result = self.client().post("/internal/assistant/turn" + suffix, headers=values, content=content)
            self.assertEqual(result.status_code, status); self.private_response(result)

    def test_actual_turn_rate_limit_returns_private429_without_model_calls(self):
        client = self.client(); self.session(client)
        # Actual decorated route and actual limiter; twelve CSRF refusals must
        # not disable the per-peer cap or create any model invocation.
        for _ in range(12):
            result = client.post("/internal/assistant/turn", headers=self.headers(), json={"locale": "en", "message": "Help"})
            self.assertEqual(result.status_code, 403); self.private_response(result)
        result = client.post("/internal/assistant/turn", headers=self.headers(), json={"locale": "en", "message": "Help"})
        self.assertEqual(result.status_code, 429); self.private_response(result)

    def test_auth_revoked_during_final_model_step_drops_old_answer_with403(self):
        self.enable_mock_binding(); client = self.client(); csrf = self.session(client); calls = []
        def wire(request):
            calls.append(1)
            if len(calls) == 1: return httpx.Response(200, json=completion(name="internal_lead_work", arguments={}))
            self.change(User, self.ids["admin"], status="suspended")
            return httpx.Response(200, json=completion(json.dumps({"answer": "OLD ANSWER MUST NOT LEAVE", "citation_indices": [0]})))
        transport = httpx.MockTransport(wire)
        def perform(value, **kwargs): return loop.run_internal_turn(value, **kwargs, transport=transport)
        with patch.object(boundary, "run_internal_turn", side_effect=perform):
            result = client.post("/internal/assistant/turn", headers=self.headers(csrf=csrf), json={"locale": "en", "message": "Show my work"})
        self.assertEqual(result.status_code, 403); self.private_response(result); self.assertNotIn("OLD ANSWER", result.text)


class InternalAssistantLoopTests(OwnedInternalFixture):
    def run_loop(self, wire, *, actor="admin", message="Help", seconds=5):
        budget = ReadBudget(time.monotonic() + seconds)
        with budget_scope(budget):
            return loop.run_internal_turn({"locale": "en", "message": message}, authentication=self.auth(actor),
                binding=gateway.Binding(MODEL, "synthetic-internal-key", True, True, frozenset({MODEL})),
                expected_actor=(self.ids[actor], "realtor" if actor == "agent" else actor),
                budget=budget, transport=httpx.MockTransport(wire))

    def test_public_gateway_profile_refuses_internal_names_and_internal_profile_is_fixed(self):
        seen = []
        transport = httpx.MockTransport(lambda request: seen.append(1) or httpx.Response(200, json=completion("{}")))
        definitions = tuple(gateway.Tool(value["name"], value["description"], json.dumps(value["parameters"])) for value in reads.tool_definitions())
        with self.assertRaises(gateway.GatewayError):
            asyncio.run(gateway.complete(gateway.Binding(MODEL, "synthetic-key", True, True, frozenset({MODEL})),
                [{"role": "system", "content": "test"}, {"role": "user", "content": "test"}], definitions, transport=transport))
        self.assertEqual(seen, [])

    def test_buyer_tool_catalog_cannot_select_private_listing_tool(self):
        observed = []
        def wire(request):
            data = json.loads(request.content); observed.append(data)
            return httpx.Response(200, json=completion(name="internal_my_listings", arguments={}))
        with self.assertRaises((gateway.GatewayError, loop.InternalTurnUnavailable)):
            self.run_loop(wire, actor="buyer")
        self.assertNotIn("internal_my_listings", {value["function"]["name"] for value in observed[0]["tools"]})

    def test_unknown_write_parallel_replayed_or_role_arguments_are_refused(self):
        for name, args in [("delete_listing", {}), ("internal_lead_work", {"role": "admin"}),
                            ("internal_projects", {"url": "https://foreign.invalid"})]:
            with self.assertRaises((loop.InternalTurnUnavailable, reads.InternalReadUnavailable)):
                self.run_loop(lambda request: httpx.Response(200, json=completion(name=name, arguments=args)))
        count = []
        def repeated(request):
            count.append(1); return httpx.Response(200, json=completion(name="internal_actor_context", arguments={}, call_id="same"))
        with self.assertRaises(loop.InternalTurnUnavailable): self.run_loop(repeated)
        self.assertEqual(len(count), 2)

    def test_final_answer_urls_invented_indices_and_changed_facts_are_refused(self):
        for final in [{"answer": "https://foreign.invalid", "citation_indices": []}, {"answer": "Invented", "citation_indices": [0]}]:
            with self.assertRaises(loop.InternalTurnUnavailable):
                self.run_loop(lambda request: httpx.Response(200, json=completion(json.dumps(final))))
        count = []
        def changed(request):
            count.append(1)
            if len(count) == 1: return httpx.Response(200, json=completion(name="internal_lead_work", arguments={}))
            self.change(Lead, self.lead_id, status="closed")
            return httpx.Response(200, json=completion(json.dumps({"answer": "Stale", "citation_indices": [0]})))
        with self.assertRaises(reads.InternalReadUnavailable): self.run_loop(changed)

    def test_expired_or_canceled_budget_cannot_call_model_or_return_late_result(self):
        seen = []
        with self.assertRaises(BudgetUnavailable): self.run_loop(lambda request: seen.append(1), seconds=-1)
        self.assertEqual(seen, [])
        canceled = ReadBudget(time.monotonic() + 5); canceled.stop()
        with self.assertRaises(BudgetUnavailable):
            with budget_scope(canceled): self.fail("Canceled budget entered work")

    def test_four_serial_model_steps_and_total_context_bound_are_enforced(self):
        calls = []
        def endless(request):
            calls.append(json.loads(request.content))
            return httpx.Response(200, json=completion(name="internal_actor_context", arguments={}, call_id="step_" + str(len(calls))))
        with self.assertRaises(loop.InternalTurnUnavailable): self.run_loop(endless)
        self.assertEqual(len(calls), 4)
        self.assertTrue(all(value["parallel_tool_calls"] is False for value in calls))
        seen = []
        with patch.object(loop, "MAX_MESSAGES_BYTES", 1):
            with self.assertRaises(loop.InternalTurnUnavailable): self.run_loop(lambda request: seen.append(1))
        self.assertEqual(seen, [])


class InternalAssistantBudgetTests(OwnedInternalFixture):
    def test_many_queries_share_absolute_budget_and_ordinary_queries_have_no_budget(self):
        budget = ReadBudget(time.monotonic() + 0.5)
        finished = 0
        with self.assertRaises((BudgetUnavailable, DBAPIError)) as error:
            with budget_scope(budget), self.factory() as db:
                for _ in range(50): db.execute(text("SELECT pg_sleep(0.03)")); finished += 1
        if isinstance(error.exception, DBAPIError):
            self.assertEqual(getattr(error.exception.orig, "pgcode", None), "57014")
        self.assertGreaterEqual(finished, 1); self.assertLess(finished, 50)
        with self.factory() as db:
            self.assertEqual(db.execute(text("SELECT 1")).scalar_one(), 1)

    def test_canceled_waiter_does_not_release_running_worker_admission(self):
        held, started = Event(), Event()
        def operation(*args): started.set(); held.wait(2); return {}
        jobs = []
        try:
            with patch.object(boundary, "_perform", side_effect=operation):
                jobs.append(boundary.submit("session", {}, self.auth())); self.assertTrue(started.wait(1))
                jobs.append(boundary.submit("session", {}, self.auth())); jobs[0].stop()
                with self.assertRaises(boundary.InternalHTTPError) as error: boundary.submit("session", {}, self.auth())
                self.assertEqual(error.exception.status, 429); self.assertFalse(jobs[0].future.done()); self.assertFalse(jobs[0].future.cancelled())
                held.set()
                for job in jobs:
                    try: job.future.result(timeout=2)
                    except BudgetUnavailable: pass
        finally:
            held.set()
            for job in jobs:
                try: job.future.result(timeout=2)
                except BudgetUnavailable: pass

    def test_actual_http_deadline_discards_answer_but_keeps_slot_until_worker_exits(self):
        held, started = Event(), Event(); jobs = []
        def operation(*args): started.set(); held.wait(2); return {"csrf_token": "0" * 64, "role": "admin", "model_enabled": False}
        original = boundary.submit
        def observe(*args): job = original(*args); jobs.append(job); return job
        try:
            with patch.object(boundary, "TURN_SECONDS", 0.1), patch.object(boundary, "_perform", side_effect=operation), patch.object(boundary, "submit", side_effect=observe):
                client = self.client(); reply = client.post("/internal/assistant/session", headers=self.headers(), json={})
                self.assertEqual(reply.status_code, 503); self.private_response(reply)
                self.assertTrue(started.is_set()); self.assertFalse(jobs[0].future.done()); self.assertFalse(jobs[0].future.cancelled())
                held.set()
                with self.assertRaises(BudgetUnavailable): jobs[0].future.result(timeout=2)
        finally:
            held.set()
            for job in jobs:
                try: job.future.result(timeout=2)
                except BudgetUnavailable: pass

    def test_disconnected_waiter_requests_stop_without_canceling_executor_future(self):
        held, started = Event(), Event(); job = None
        def operation(*args): started.set(); held.wait(2); return {}
        class Disconnected:
            async def is_disconnected(self): return True
        try:
            with patch.object(boundary, "_perform", side_effect=operation):
                job = boundary.submit("session", {}, self.auth()); self.assertTrue(started.wait(1))
                with self.assertRaises(BudgetUnavailable) as error: asyncio.run(routes.await_job(Disconnected(), job))
                self.assertEqual(error.exception.code, "assistant_canceled")
                self.assertFalse(job.future.cancelled()); self.assertFalse(job.future.done())
                held.set()
                with self.assertRaises(BudgetUnavailable): job.future.result(timeout=2)
        finally:
            held.set()
            if job is not None:
                try: job.future.result(timeout=2)
                except BudgetUnavailable: pass
