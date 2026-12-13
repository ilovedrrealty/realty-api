"""Scoped manual records only: no provider calls, automatic logging or lead edits."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from models.lead import Lead
from models.lead_contact_activity import LeadContactActivity
from models.user import User
from schemas.lead_contact_activity import ContactActivityEvent, ContactActivityPage, ContactActivityResult

CONFLICT = "This contact-history request was already used for a different record."


def _scope(db, actor_id, lead_id, *, write=False):
    # Always lead before actor, matching assignment writes. Locks remain held
    # through read serialization / durable write, including an idempotent replay.
    db.execute(text("SET LOCAL lock_timeout = '2s'"))
    db.execute(text("SET LOCAL statement_timeout = '15s'"))
    lead = (db.query(Lead).filter(Lead.id == lead_id).populate_existing()
            .with_for_update(read=not write).first())
    actor = (db.query(User).filter(User.id == actor_id).populate_existing()
             .with_for_update(read=True).first())
    if actor is None:
        raise HTTPException(401, "Not authenticated")
    if actor.status != "active" or not actor.email_verified or actor.role not in ("admin", "realtor"):
        raise HTTPException(403, "An active verified staff account is required.")
    if lead is None or (actor.role == "realtor" and lead.assigned_realtor_id != actor.id):
        raise HTTPException(404, "Lead contact history unavailable")
    return lead, actor


def _name(value):
    # Legacy names are not contact-address fallbacks. Invalid display names do
    # not make an otherwise valid history page unavailable.
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > 100 or any(ord(c) < 32 or 127 <= ord(c) <= 159
                                          or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        return None
    return value


def _event(row, actor_name):
    return ContactActivityEvent(
        id=row.id, lead_id=row.lead_id, request_id=row.request_id, actor_id=row.actor_id,
        actor_name=_name(actor_name), channel=row.channel, action=row.action, direction=row.direction,
        occurred_at=row.occurred_at, outcome=row.outcome, note=row.note, created_at=row.created_at)


def _intent(lead_id, body):
    normalized = body.model_dump(mode="json", exclude={"request_id"})
    normalized["lead_id"] = str(lead_id)
    return hashlib.sha256(json.dumps(normalized, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True).encode("utf-8")).hexdigest()


def read_history(db, actor, lead_id, *, limit=20, offset=0):
    _, current = _scope(db, actor.id, lead_id)
    query = db.query(LeadContactActivity).filter(LeadContactActivity.lead_id == lead_id)
    total = query.count()
    rows = (query.add_columns(User.display_name).outerjoin(User, User.id == LeadContactActivity.actor_id)
            .order_by(LeadContactActivity.occurred_at.desc(), LeadContactActivity.created_at.desc(),
                      LeadContactActivity.id.asc()).limit(limit).offset(offset).all())
    page = ContactActivityPage(lead_id=lead_id, viewer_id=current.id, items=[_event(row, name) for row, name in rows],
                               total=total, limit=limit, offset=offset)
    db.rollback()  # Release scope locks without creating a record on a read.
    return page


def save_history(db, actor, lead_id, body):
    _, current = _scope(db, actor.id, lead_id, write=True)
    if body.expected_actor_id != current.id:
        raise HTTPException(403, "The signed-in staff account changed. Reload lead contact history before saving.")
    now = datetime.now(timezone.utc)
    if body.occurred_at > now + timedelta(minutes=5):
        raise HTTPException(422, "Contact time cannot be more than five minutes in the future.")
    intent = _intent(lead_id, body)
    # ON CONFLICT serializes concurrent same-actor request IDs even when they
    # target different locked leads. No exception can silently allocate a new ID.
    statement = (insert(LeadContactActivity).values(
        id=uuid4(), lead_id=lead_id, actor_id=current.id, request_id=body.request_id,
        intent_sha256=intent, channel=body.channel, action=body.action, direction=body.direction,
        occurred_at=body.occurred_at, outcome=body.outcome, note=body.note, created_at=now)
        .on_conflict_do_nothing(constraint="uq_lead_contact_activity_request")
        .returning(LeadContactActivity.id))
    inserted = db.execute(statement).scalar()
    row = (db.query(LeadContactActivity).filter(LeadContactActivity.actor_id == current.id,
             LeadContactActivity.request_id == body.request_id).populate_existing().one())
    if row.lead_id != lead_id or row.intent_sha256 != intent:
        db.rollback()
        raise HTTPException(409, CONFLICT)
    result = ContactActivityResult(event=_event(row, current.display_name), replayed=inserted is None)
    db.commit()
    return result
