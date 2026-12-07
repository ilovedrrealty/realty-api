"""Durable, confirmed first-stage property actions. No model/provider calls.

Preview is not authorization to execute. Only a separate authenticated HTTP
confirmation can execute; no execute tool is registered with the model. Every
attempt rechecks the actual token/account and locks its current Admin role.
"""
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
import json
from uuid import UUID, uuid4

from sqlalchemy import func, select, text

from config import settings
from models.activity_log import ActivityLog
from models.internal_assistant_action import InternalAssistantAction as Journal
from models.listing import Listing
from models.listing_edit import ListingEdit
from models.listing_event import ListingEvent
from models.listing_location_review import ListingLocationReview
from models.user import User
from schemas.internal_assistant_actions import DraftFields, PatchFields, PreviewInput, ExecuteInput, StatusInput
from schemas.listing import ListingCreate, ListingUpdate
from services import listing_writes
from services.assistant_read_budget import require_budget_scope
from utils.auth import get_current_user

TTL = timedelta(minutes=10)
ABSENT = hashlib.sha256(b"ildr-assistant-absent-listing-v1").hexdigest()
KINDS = {"action_preview", "action_execute", "action_status"}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("ascii")).hexdigest()


def scalar(value):
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, list):
        return [scalar(item) for item in value]
    if isinstance(value, dict):
        return {key: scalar(item) for key, item in value.items()}
    return value


def payload_for(action, value):
    if action == "listing.archive":
        if value != {}:
            raise ValueError("empty_archive_required")
        return {}
    schema = DraftFields if action == "listing.create_draft" else PatchFields
    validated = schema.model_validate(value)
    payload = validated.model_dump(mode="json", exclude_unset=action == "listing.edit", exclude_none=True)
    if not payload:
        raise ValueError("empty_edit")
    if len(canonical(payload).encode("ascii")) > 16000:
        raise ValueError("bounded_payload_required")
    return payload


def confirmation(action, target):
    return {"listing.create_draft": "CREATE DRAFT ", "listing.edit": "EDIT LISTING ",
            "listing.archive": "ARCHIVE LISTING "}[action] + str(target)


def _new_session():
    from database import SessionLocal
    return SessionLocal()


def _clock(db):
    return db.scalar(select(func.clock_timestamp()))


def _unavailable(code="assistant_unavailable", status=503):
    from services.internal_assistant_http import InternalHTTPError
    return InternalHTTPError(status, code)


def _enabled():
    if settings.internal_assistant_enabled is not True or settings.internal_assistant_actions_enabled is not True:
        raise _unavailable("assistant_disabled")


def _session_sha(authentication):
    token = (authentication.credentials.credentials if authentication.credentials is not None
             else authentication.request.cookies.get("ildr_token"))
    if type(token) is not str or not 1 <= len(token.encode("utf8")) <= 8192:
        raise _unavailable("not_authenticated", 401)
    # This is a binding to the already verified real session, not a new auth
    # mechanism. JWT/CSRF secrets and raw tokens are never stored in the journal.
    return hashlib.sha256(token.encode("utf8")).hexdigest()


def _actor(db, authentication, expected_actor, csrf_values, budget):
    from services.internal_assistant_http import Actor, _require_csrf
    budget.checkpoint()
    actual = asyncio.run(get_current_user(authentication.request, credentials=authentication.credentials, db=db))
    # FOR SHARE holds current role/status until commit and is compatible with
    # existing listing-event FK KEY SHARE checks. No role/permission is changed.
    user = db.query(User).filter(User.id == actual.id).populate_existing().with_for_update(read=True).first()
    if (user is None or user.role != "admin" or user.status != "active" or user.email_verified is not True
            or (user.id, user.role) != (expected_actor.identity, expected_actor.role)):
        raise _unavailable("assistant_scope_changed", 409)
    _require_csrf(csrf_values, authentication, Actor(user.id, user.role))
    return user


def _serialize_request(db, actor, request_id):
    # Request deduplication survives reauthentication. The immutable session
    # fingerprint separately restricts confirmation of the issued preview.
    key = int.from_bytes(hashlib.sha256((str(actor.id) + "/" + str(request_id)).encode()).digest()[:8], "big", signed=True)
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    return db.query(Journal).filter(Journal.actor_id == actor.id,
        Journal.request_id == request_id).populate_existing().with_for_update().first()


def _target(db, identity):
    return db.query(Listing).filter(Listing.id == identity).populate_existing().with_for_update().first()


def _columns(row, excluded=()):
    return {column.name: scalar(getattr(row, column.name)) for column in row.__table__.columns
            if column.name not in excluded}


def target_digest(db, listing):
    # Include every business column and the associated evidence affected by the
    # shared domain stage. Public view-counter increments do not change a plan.
    review = db.query(ListingLocationReview).filter(ListingLocationReview.listing_id == listing.id).populate_existing().with_for_update().first()
    edits = db.query(ListingEdit).filter(ListingEdit.listing_id == listing.id, ListingEdit.status == "pending").order_by(
        ListingEdit.id).populate_existing().with_for_update().all()
    return digest({"listing": _columns(listing, {"view_count"}),
        "location_review": _columns(review) if review is not None else None,
        "pending_edits": [_columns(row) for row in edits]})


def display_preview(action, listing, payload, target):
    before = {} if listing is None else {"status": listing.status}
    if action == "listing.edit":
        before.update({key: scalar(getattr(listing, key)) for key in payload})
    after = dict(payload)
    effects = []
    if action == "listing.create_draft":
        after["status"] = "draft"
        effects.append("private_draft_not_published")
    elif action == "listing.archive":
        after = {"status": "archived"}
        effects.extend(["soft_archive_not_physical_delete", "room_tour_and_staged_tour_bindings_invalidated"])
    else:
        after["status"] = "pending_approval" if listing.status == "rejected" else listing.status
        effects.append("share_image_cleared_no_external_generation")
        if "location" in payload:
            effects.append("changed_location_clears_public_coordinates_until_existing_location_review")
        if listing.status == "rejected":
            effects.append("rejection_reason_cleared")
    return {"action": action, "target_id": str(target), "before": before, "after": after,
            "effects": effects, "confirmation": confirmation(action, target)}


def binding(row):
    return {"version": 1, "id": str(row.id), "actor": str(row.actor_id), "role": row.actor_role,
        "session_sha256": row.session_sha256, "request": str(row.request_id), "intent": row.intent_sha256,
        "action": row.action, "target": str(row.target_id), "target_sha256": row.target_sha256,
        "payload_sha256": row.payload_sha256, "preview": row.preview,
        "created_at": row.created_at.astimezone(timezone.utc).isoformat(),
        "expires_at": row.expires_at.astimezone(timezone.utc).isoformat()}


def _check_binding(row):
    if (row.actor_role != "admin" or row.payload_sha256 != digest(row.payload)
            or not hmac.compare_digest(row.preview_sha256, digest(binding(row)))):
        raise _unavailable()


def projection(row):
    _check_binding(row)
    return {"request_id": str(row.request_id), "preview_id": str(row.id), "preview_sha256": row.preview_sha256,
        "state": row.state, "expires_at": row.expires_at.isoformat(), "preview": row.preview,
        "result": row.result, "executed_at": row.executed_at.isoformat() if row.executed_at else None,
        "model_executed": False}


def _finish(row, state, reason):
    row.state, row.result = state, {"code": reason}
    return projection(row)


def _preview(db, request, actor, session_sha, prior, now):
    payload = payload_for(request.action, request.payload)
    intent = digest({"action": request.action, "target_id": request.target_id, "payload": payload})
    if prior is not None:
        if prior.session_sha256 != session_sha or prior.intent_sha256 != intent:
            raise _unavailable("assistant_scope_changed", 409)
        return projection(prior)
    target = uuid4() if request.action == "listing.create_draft" else UUID(request.target_id)
    listing = None if request.action == "listing.create_draft" else _target(db, target)
    if request.action != "listing.create_draft" and listing is None:
        raise _unavailable("assistant_scope_changed", 409)
    row = Journal(id=uuid4(), actor_id=actor.id, actor_role=actor.role, session_sha256=session_sha,
        request_id=UUID(request.request_id), intent_sha256=intent, action=request.action, target_id=target,
        target_sha256=ABSENT if listing is None else target_digest(db, listing), payload=payload,
        payload_sha256=digest(payload), preview=display_preview(request.action, listing, payload, target),
        state="pending", created_at=now, expires_at=now + TTL)
    row.preview_sha256 = digest(binding(row))
    if len(canonical(row.preview).encode("ascii")) > 32000:
        raise ValueError("bounded_preview_required")
    db.add(row)
    return projection(row)


def _execute(db, request, actor, row, now, budget):
    if row is None or str(row.id) != request.preview_id:
        raise _unavailable("assistant_scope_changed", 409)
    _check_binding(row)
    if (not hmac.compare_digest(row.preview_sha256, request.preview_sha256)
            or request.confirmed is not True or request.confirmation != confirmation(row.action, row.target_id)):
        raise _unavailable("assistant_request_refused", 403)
    if row.state != "pending":
        return projection(row)
    if now >= row.expires_at:
        return _finish(row, "expired", "preview_expired")
    listing = _target(db, row.target_id)
    actual = ABSENT if listing is None else target_digest(db, listing)
    if actual != row.target_sha256:
        return _finish(row, "refused", "target_changed")
    budget.checkpoint()
    fresh_now = _clock(db)
    if not isinstance(fresh_now, datetime) or fresh_now.tzinfo is None:
        raise _unavailable()
    if fresh_now >= row.expires_at:
        return _finish(row, "expired", "preview_expired")
    # No caller/model payload is accepted during execute: only immutable DB
    # preview data validated again through the bounded input and domain schema.
    payload = payload_for(row.action, row.payload)
    if payload != row.payload:
        raise _unavailable()
    if row.action == "listing.create_draft":
        create_data = payload | {"images": [], "features": [], "tags": [], "video_links": [], "included_utilities": []}
        listing, event = listing_writes.stage_create(db, ListingCreate.model_validate(create_data), actor,
            draft=True, listing_id=row.target_id)
    else:
        if listing is None:
            return _finish(row, "refused", "target_changed")
        if row.action == "listing.edit":
            listing_writes.stage_direct_edit(db, listing, ListingUpdate.model_validate(payload), actor)
            listing.share_image_url = None
        else:
            listing_writes.stage_archive(db, listing)
        event = ListingEvent(id=uuid4(), listing_id=listing.id,
            event_type="archived" if row.action == "listing.archive" else "edit_approved", actor_id=actor.id,
            note="Confirmed internal assistant action " + str(row.id),
            snapshot_before=row.preview["before"], snapshot_after=row.preview["after"])
        db.add(event)
    if event.id is None:
        event.id = uuid4()
    db.add(ActivityLog(id=uuid4(), event_type="internal_assistant_property_action", actor_id=actor.id,
        description=row.action + " confirmed; journal " + str(row.id) + "; target " + str(row.target_id)))
    row.state, row.executed_at = "executed", fresh_now
    row.result = {"code": "executed", "listing_id": str(listing.id), "status": listing.status,
                  "event_id": str(event.id), "external_actions": 0}
    return projection(row)


def perform(kind, value, *, authentication, expected_actor, csrf_values, budget):
    """Fresh owned transaction: domain write + history + journal commit together.

Ambiguous disconnect/commit responses never authorize replay with a fresh key.
Read status as the same current Admin; confirm again only in the original
session with the same request. The durable actor/request row serializes
concurrent confirmations and survives reauthentication. No in-memory state
is an idempotency authority.
"""
    require_budget_scope(budget)
    _enabled()
    schema = {"action_preview": PreviewInput, "action_execute": ExecuteInput, "action_status": StatusInput}.get(kind)
    if schema is None:
        raise _unavailable("invalid_assistant_request", 422)
    try:
        request = schema.model_validate(value)
    except Exception:
        raise _unavailable("invalid_assistant_request", 422) from None
    db = _new_session()
    try:
        if db.get_bind().dialect.name != "postgresql" or db.in_transaction() or db.new or db.dirty or db.deleted:
            raise _unavailable()
        db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ WRITE"))
        actor = _actor(db, authentication, expected_actor, csrf_values, budget)
        session_sha = _session_sha(authentication)
        prior = _serialize_request(db, actor, UUID(request.request_id))
        now = _clock(db)
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise _unavailable()
        if kind == "action_preview":
            try:
                output = _preview(db, request, actor, session_sha, prior, now)
            except ValueError as error:
                from services.internal_assistant_http import InternalHTTPError
                if isinstance(error, InternalHTTPError):
                    raise
                raise _unavailable("invalid_assistant_request", 422) from None
        elif kind == "action_execute":
            if prior is not None and prior.session_sha256 != session_sha:
                raise _unavailable("assistant_scope_changed", 409)
            output = _execute(db, request, actor, prior, now, budget)
        else:
            if prior is None:
                raise _unavailable("assistant_scope_changed", 409)
            # Same actor/request lock and actual DB clock also settle overdue
            # status after reauthentication, without confirming a domain write.
            if prior.state == "pending" and now >= prior.expires_at:
                output = _finish(prior, "expired", "preview_expired")
            else:
                output = projection(prior)
        budget.checkpoint()
        _enabled()
        db.commit()
        # Output was materialized before commit; no expired ORM access, lazy
        # load or network happens after durable commit. A late canceled waiter
        # can recover the retained outcome through the same request status.
        return output
    finally:
        try:
            db.rollback()
        finally:
            db.close()
