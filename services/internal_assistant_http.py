"""Authenticated internal boundary, actual-session CSRF and held worker leases.

Default disabled. Canceling an HTTP waiter requests a cooperative stop; it
neither cancels a submitted executor future nor releases a running worker slot.
No user/tool/model data configures identity, model, credentials or execution.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import re
from threading import BoundedSemaphore
import time
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text

from config import settings
from schemas.internal_assistant_http import InternalSessionResponse, InternalTurnInput
from services import assistant_gateway_transport as gateway
from services import internal_assistant_reads as readers
from services.assistant_read_budget import BudgetUnavailable, ReadBudget, budget_scope
from services.internal_assistant_orchestrator import InternalTurnUnavailable, run_internal_turn
from services.public_assistant_http import PublicHTTPError, require_origin as public_origin

TURN_SECONDS = 25
_SLOTS = BoundedSemaphore(2)
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ildr-internal-assistant")
_ERRORS = {"assistant_unavailable", "assistant_disabled", "assistant_busy", "assistant_timeout", "assistant_canceled",
           "not_authenticated", "account_unavailable", "assistant_request_refused", "invalid_assistant_request",
           "assistant_scope_changed"}


class InternalHTTPError(ValueError):
    def __init__(self, status, code):
        valid = type(status) is int and status in {401, 403, 408, 409, 413, 415, 422, 429, 503} and code in _ERRORS
        self.status, self.code = (status, code) if valid else (503, "assistant_unavailable")
        super().__init__(self.code)


@dataclass(frozen=True, slots=True)
class Actor:
    identity: UUID = field(repr=False)
    role: str


@dataclass(frozen=True, slots=True)
class Job:
    future: object = field(repr=False)
    budget: ReadBudget = field(repr=False)

    def stop(self):
        self.budget.stop()


def _pairs(values):
    result = {}
    for key, value in values:
        if key in result:
            raise ValueError("duplicate")
        result[key] = value
    return result


def parse_object(raw, maximum):
    try:
        if type(raw) is not bytes or not 1 <= len(raw) <= maximum:
            raise ValueError("bound")
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                           parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
        if type(value) is not dict:
            raise ValueError("object")
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return value
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise InternalHTTPError(422, "invalid_assistant_request") from None


def require_origin(values):
    try:
        public_origin(values)
    except PublicHTTPError:
        raise InternalHTTPError(403, "assistant_request_refused") from None


def _new_session():
    from database import SessionLocal
    return SessionLocal()


def _authenticate(authentication, budget):
    from utils.auth import get_current_user
    db = None
    failure = None
    actor = None
    try:
        budget.checkpoint()
        if type(authentication) is not readers.ServerAuthentication:
            raise InternalHTTPError(401, "not_authenticated")
        db = _new_session()
        if db.get_bind().dialect.name != "postgresql" or db.in_transaction() or db.new or db.dirty or db.deleted:
            raise InternalHTTPError(503, "assistant_unavailable")
        db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY"))
        user = asyncio.run(get_current_user(authentication.request, credentials=authentication.credentials, db=db))
        if user.role not in readers.ROLES:
            raise InternalHTTPError(403, "account_unavailable")
        actor = Actor(user.id, user.role)
        budget.checkpoint()
    except HTTPException as error:
        failure = InternalHTTPError(401, "not_authenticated") if error.status_code == 401 else InternalHTTPError(403, "account_unavailable")
    except (InternalHTTPError, BudgetUnavailable) as error:
        failure = error
    except Exception:
        failure = InternalHTTPError(503, "assistant_unavailable")
    finally:
        if db is not None:
            for cleanup in (db.rollback, db.close):
                try:
                    cleanup()
                except Exception:
                    failure = InternalHTTPError(503, "assistant_unavailable")
    if failure is not None:
        raise failure from None
    return actor


def _csrf(authentication, actor):
    try:
        token = (authentication.credentials.credentials if authentication.credentials is not None
                 else authentication.request.cookies.get("ildr_token"))
        secret = settings.jwt_secret
        if (type(token) is not str or not 1 <= len(token.encode("utf-8")) <= 8192
                or type(secret) is not str or not 32 <= len(secret.encode("utf-8")) <= 4096):
            raise ValueError("key")
        body = json.dumps([str(actor.identity), actor.role, hashlib.sha256(token.encode("utf-8")).hexdigest()],
                          separators=(",", ":")).encode("ascii")
        return hmac.new(secret.encode("utf-8"), b"ildr-internal-assistant-csrf-v1\0" + body, hashlib.sha256).hexdigest()
    except (ValueError, TypeError, UnicodeError, AttributeError):
        raise InternalHTTPError(503, "assistant_unavailable") from None


def _require_csrf(values, authentication, actor):
    if (type(values) not in (list, tuple) or len(values) != 1 or type(values[0]) is not str
            or re.fullmatch(r"[a-f0-9]{64}", values[0]) is None
            or not hmac.compare_digest(values[0], _csrf(authentication, actor))):
        raise InternalHTTPError(403, "assistant_request_refused")


def model_enabled():
    return bool(settings.internal_assistant_enabled is True and settings.public_assistant_no_new_spend_verified is True
                and settings.public_assistant_model and settings.public_assistant_gateway_key
                and settings.public_assistant_model in {value.strip() for value in settings.public_assistant_verified_models.split(",") if value.strip()})


def _perform(kind, value, authentication, csrf_values, budget):
    actor = _authenticate(authentication, budget)
    if kind == "session":
        if value:
            raise InternalHTTPError(422, "invalid_assistant_request")
        return InternalSessionResponse(user_id=str(actor.identity), csrf_token=_csrf(authentication, actor),
                                       role=actor.role, model_enabled=model_enabled()).model_dump()
    if kind in {"action_preview", "action_execute", "action_status"}:
        _require_csrf(csrf_values, authentication, actor)
        from services.internal_assistant_actions import perform
        return perform(kind, value, authentication=authentication, expected_actor=actor,
                       csrf_values=csrf_values, budget=budget)
    if kind != "turn":
        raise InternalHTTPError(422, "invalid_assistant_request")
    _require_csrf(csrf_values, authentication, actor)
    try:
        request = InternalTurnInput.model_validate(value)
    except Exception:
        raise InternalHTTPError(422, "invalid_assistant_request") from None
    if not model_enabled():
        raise InternalHTTPError(503, "assistant_disabled")
    binding = gateway.Binding(settings.public_assistant_model, settings.public_assistant_gateway_key,
        True, True, frozenset(value.strip() for value in settings.public_assistant_verified_models.split(",") if value.strip()))
    try:
        output = run_internal_turn(request.model_dump(), authentication=authentication, binding=binding,
            expected_actor=(actor.identity, actor.role), budget=budget)
        current = _authenticate(authentication, budget)
        if current != actor:
            raise InternalHTTPError(409, "assistant_scope_changed")
        return output
    except readers.InternalReadUnavailable as error:
        budget.checkpoint()
        if str(error) == "invalid_internal_read":
            raise InternalHTTPError(422, "invalid_assistant_request") from None
        # Recover actual401/403 through real fresh auth, never a guessed fallback.
        _authenticate(authentication, budget)
        raise InternalHTTPError(409, "assistant_scope_changed") from None
    except InternalTurnUnavailable as error:
        budget.checkpoint()
        raise InternalHTTPError(409 if str(error) == "internal_scope_changed" else 503,
                                "assistant_scope_changed" if str(error) == "internal_scope_changed" else "assistant_unavailable") from None


def _run_reserved(kind, value, authentication, csrf_values, budget):
    try:
        with budget_scope(budget):
            return _perform(kind, value, authentication, csrf_values, budget)
    finally:
        # Only this actual worker finally releases admission, even after HTTP
        # timeout/disconnect. An executor submission failure is handled below.
        _SLOTS.release()


def submit(kind, value, authentication, csrf_values=()):
    if kind not in {"session", "turn", "action_preview", "action_execute", "action_status"} or not _SLOTS.acquire(blocking=False):
        raise InternalHTTPError(429, "assistant_busy")
    budget = ReadBudget(time.monotonic() + TURN_SECONDS)
    try:
        future = _EXECUTOR.submit(_run_reserved, kind, value, authentication, tuple(csrf_values), budget)
    except Exception:
        _SLOTS.release()
        raise InternalHTTPError(503, "assistant_unavailable") from None
    return Job(future, budget)
