"""UNRUN focused owned-PG definitions: durable status expiry and queued execute.

Reuse the accepted fixture without inheriting or discovering its33 cases. Only
fixed disposable loopback PG is admitted by that fixture. No actual clock,
identity, journal lock, commit, expiry comparison or domain stage is mocked.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import importlib.util
import os
from pathlib import Path
from threading import Event, Lock
import time
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

_spec = importlib.util.spec_from_file_location(
    "owned_status_expiry_fixture_helpers", Path(__file__).with_name("test_internal_assistant_actions.py"))
_base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_base)

import jwt
from sqlalchemy import func, select, text

from models.activity_log import ActivityLog

actions, boundary, settings = _base.actions, _base.boundary, _base.settings
Listing, ListingEvent, Journal = _base.Listing, _base.ListingEvent, _base.Journal


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires fixed disposable loopback PG")
class InternalAssistantStatusExpiryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _base.InternalAssistantActionTests.setUpClass.__func__(cls)

    cleanup_schema = classmethod(_base.InternalAssistantActionTests.cleanup_schema.__func__)

    def setUp(self):
        _base.InternalAssistantActionTests.setUp(self)

    auth = _base.InternalAssistantActionTests.auth
    call = _base.InternalAssistantActionTests.call
    preview = _base.InternalAssistantActionTests.preview
    execute_body = _base.InternalAssistantActionTests.execute_body

    def reauthenticated(self):
        return jwt.encode({"sub": str(self.ids["admin"]), "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            "jti": str(uuid4())}, settings.jwt_secret, algorithm="HS256")

    def after_actual_expiry(self, preview):
        expiry = datetime.fromisoformat(preview["expires_at"])
        with self.factory() as db:
            now = db.scalar(text("SELECT clock_timestamp()"))
            remaining = max(0.0, (expiry - now).total_seconds())
            self.assertLessEqual(remaining, 0.75)
            # Native DB wait bounded by the known short fixture TTL. Both
            # service now/expiry checks remain actual DB clock_timestamp().
            db.execute(text("SELECT pg_sleep(:seconds)"), {"seconds": remaining + 0.025})
            self.assertGreaterEqual(db.scalar(text("SELECT clock_timestamp()")), expiry)

    def assert_no_domain_write(self, before):
        with self.factory() as db:
            self.assertEqual(actions._columns(db.get(Listing, self.listing_id)), before)
            self.assertEqual(db.scalar(select(func.count()).select_from(ListingEvent).where(
                ListingEvent.listing_id == self.listing_id)), 0)
            self.assertEqual(db.scalar(select(func.count()).select_from(ActivityLog).where(
                ActivityLog.actor_id == self.ids["admin"])), 0)

    def test_reauthenticated_status_preserves_valid_pending_and_durably_expires_overdue_preview(self):
        token = self.reauthenticated()
        with self.factory() as db:
            before = actions._columns(db.get(Listing, self.listing_id))
        valid = self.preview()
        self.assertEqual(self.call("action_status", {"request_id": valid["request_id"]}, token=token), valid)
        with patch.object(actions, "TTL", timedelta(milliseconds=250)):
            preview = self.preview()
        self.after_actual_expiry(preview)
        result = self.call("action_status", {"request_id": preview["request_id"]}, token=token)
        self.assertEqual((result["state"], result["result"], result["executed_at"]),
            ("expired", {"code": "preview_expired"}, None))
        self.assertEqual(result["preview_sha256"], preview["preview_sha256"])
        self.assertEqual(result["preview"], preview["preview"])
        self.assertEqual(self.call("action_status", {"request_id": preview["request_id"]}, token=token), result)
        # The original issued session can still ask to execute the same key;
        # the terminal retained outcome is returned, never a domain mutation.
        self.assertEqual(self.call("action_execute", self.execute_body(preview)), result)
        with self.factory() as db:
            row = db.query(Journal).filter(Journal.actor_id == self.ids["admin"],
                Journal.request_id == UUID(preview["request_id"])).one()
            self.assertEqual((row.state, row.result, row.executed_at), ("expired", {"code": "preview_expired"}, None))
            self.assertEqual(db.query(Journal).filter(Journal.request_id == UUID(valid["request_id"])).one().state, "pending")
        self.assert_no_domain_write(before)

    def test_status_expiry_under_request_lock_prevents_queued_same_key_confirmation_from_writing(self):
        with self.factory() as db:
            before = actions._columns(db.get(Listing, self.listing_id))
        with patch.object(actions, "TTL", timedelta(milliseconds=700)):
            preview = self.preview()
        status_locked, execute_entered, release = Event(), Event(), Event()
        first = True; gate = Lock(); queued_pid = []
        original = actions._serialize_request
        def held_status_lock(db, actor, request_id):
            nonlocal first
            with gate:
                is_status = first
                first = False
            if is_status:
                row = original(db, actor, request_id)
                self.assertEqual(row.state, "pending")
                status_locked.set()
                if not release.wait(3):
                    raise AssertionError("Owned status lock must be released within three seconds")
                return row
            queued_pid.append(db.scalar(text("SELECT pg_backend_pid()")))
            execute_entered.set()
            return original(db, actor, request_id)
        # The wrapper observes and temporarily holds the real first lock. The
        # second call still enters the original advisory/FOR UPDATE path. No
        # journal row, current account, actual clock or execute stage is faked.
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(actions, "_serialize_request", held_status_lock), \
                patch.object(actions, "_target", wraps=actions._target) as target:
            status = pool.submit(self.call, "action_status", {"request_id": preview["request_id"]}, token=self.reauthenticated())
            execute = None
            try:
                self.assertTrue(status_locked.wait(1))
                execute = pool.submit(self.call, "action_execute", self.execute_body(preview))
                self.assertTrue(execute_entered.wait(1))
                self.assertEqual(len(queued_pid), 1)
                waiting = False
                for _ in range(40):
                    with self.factory() as db:
                        waiting = db.scalar(text("SELECT EXISTS(SELECT FROM pg_stat_activity WHERE pid=:pid AND datname=current_database() AND wait_event_type='Lock' AND wait_event='advisory')"), {"pid": queued_pid[0]})
                    if waiting: break
                    time.sleep(0.01)
                self.assertTrue(waiting)
                self.assertFalse(execute.done())
                self.after_actual_expiry(preview)
            finally:
                release.set()
                # Drain while every owned observer is still installed. A failed
                # assertion cannot leave a held worker/lock in another test.
                status_outcome = status.result(timeout=4)
                execute_outcome = execute.result(timeout=4) if execute is not None else None
            self.assertEqual(status_outcome["state"], "expired")
            self.assertEqual(status_outcome["result"], {"code": "preview_expired"})
            self.assertEqual(execute_outcome, status_outcome)
            self.assertEqual(target.call_count, 0)
        self.assertEqual(self.call("action_status", {"request_id": preview["request_id"]}, token=self.reauthenticated()), status_outcome)
        self.assert_no_domain_write(before)
