"""Prepared authenticated read adapters; no route, model, writes or activation.

Only a future authenticated server boundary may supply ServerAuthentication.
Model JSON supplies a fixed tool name and strict data arguments, never an actor,
credential, role, route or SQL. Call execute_read in a bounded worker, then call
revalidate_reads before releasing any final answer that used its receipts.
"""
import asyncio
from dataclasses import dataclass, field
from decimal import Decimal
import json
import re
from uuid import UUID

from fastapi import HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError

from schemas.internal_assistant import (
    TOOL_INPUTS, ActorContextFact, LeadWorkFact, LeadWorkPage, ListingWorkFact, ListingWorkPage,
    ProjectProgressFact, ProjectWorkFact, ProjectWorkPage,
)

ROLES = frozenset({"buyer", "owner", "realtor", "admin"})
MAX_INPUT_BYTES = 16 * 1024
MAX_RESULT_BYTES = 32 * 1024
MAX_FINAL_RECEIPTS = 8


class InternalReadUnavailable(ValueError):
    """Finite source-owned code only; never stringify auth/record/SQL errors."""


@dataclass(frozen=True, slots=True)
class ServerAuthentication:
    request: Request = field(repr=False)
    credentials: HTTPAuthorizationCredentials | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ReadReceipt:
    tool: str
    arguments: bytes = field(repr=False)
    actor_id: UUID = field(repr=False)
    actor_role: str = field(repr=False)
    payload: bytes = field(repr=False)

    def model_facts(self):
        # A fresh decoded copy prevents model/consumer mutation of the receipt.
        return json.loads(self.payload)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def _pairs(values):
    result = {}
    for key, value in values:
        if key in result:
            raise ValueError("duplicate")
        result[key] = value
    return result


def _parse(tool, raw):
    try:
        if type(tool) is not str or tool not in TOOL_INPUTS or type(raw) not in (str, bytes):
            raise ValueError("shape")
        data = raw.encode("utf-8") if isinstance(raw, str) else raw
        if len(data) > MAX_INPUT_BYTES:
            raise ValueError("bound")
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs,
                           parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
        if type(value) is not dict:
            raise ValueError("object")
        return TOOL_INPUTS[tool].model_validate(value)
    except (ValueError, TypeError, RecursionError, UnicodeError, ValidationError):
        raise InternalReadUnavailable("invalid_internal_read") from None


def tool_definitions():
    """Pure typed descriptions for a later server-owned internal model loop."""
    descriptions = {
        "internal_actor_context": "Read current server-authenticated role and prepared read capabilities; no action is executed.",
        "internal_feature_help": "Read source-backed role-filtered navigation help; guides do not grant record access or prove publication.",
        "search_public_listings": "Search current public listings, using explicit currency and rental period; no availability promise.",
        "read_public_listing": "Read one currently public listing UUID; withdrawn or unavailable records refuse access.",
        "internal_my_listings": "Read bounded own/assigned listing metadata; Admin mine also means own/assigned, never all listings.",
        "internal_projects": "Read minimal current project scope and progress; permission comes from ownership or active membership.",
        "internal_lead_work": "Read minimal current lead work by role/ownership/assignment; no customer contacts or message bodies.",
    }
    return tuple({"name": name, "description": descriptions[name], "parameters": model.model_json_schema()}
                 for name, model in TOOL_INPUTS.items())


def _new_session():
    from database import SessionLocal
    return SessionLocal()


def _worker_required():
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise InternalReadUnavailable("internal_read_worker_required")


def _current(db, authentication):
    from utils.auth import get_current_user
    if (type(authentication) is not ServerAuthentication or not isinstance(authentication.request, Request)
            or (authentication.credentials is not None and
                (not isinstance(authentication.credentials, HTTPAuthorizationCredentials)
                 or authentication.credentials.scheme.lower() != "bearer"))):
        raise InternalReadUnavailable("internal_auth_unavailable")
    user = asyncio.run(get_current_user(authentication.request, credentials=authentication.credentials, db=db))
    if user.role not in ROLES or user.status != "active" or user.email_verified is not True:
        raise InternalReadUnavailable("internal_auth_unavailable")
    return user


def _bounded_title(value, limit):
    if not isinstance(value, str):
        return "", False
    return value[:limit], len(value) > limit


def _actor_context(db, user, request):
    names = [name for name in TOOL_INPUTS if name != "internal_my_listings" or user.role != "buyer"]
    return ActorContextFact(role=user.role, read_tools=names).model_dump(mode="json")


def _feature_help(db, user, request):
    from services.assistant_feature_help import select_help
    return select_help(request.model_dump_json(), server_actor=user)


def _public_search(db, user, request):
    from services.public_assistant_listing_reads import search_public_listings
    return search_public_listings(request.model_dump_json()).model_dump(mode="json")


def _public_detail(db, user, request):
    from services.public_assistant_listing_reads import read_public_listing
    return read_public_listing(request.model_dump_json()).model_dump(mode="json")


def _my_listings(db, user, request):
    from sqlalchemy import exists, func, or_
    from models.deal_request import DealRequest
    from models.listing import Listing
    from models.listing_edit import ListingEdit
    from services.listing_scope import my_listing_scope
    if user.role == "buyer":
        raise InternalReadUnavailable("internal_scope_unavailable")
    pending_deal = exists().where(DealRequest.listing_id == Listing.id,
                                  DealRequest.requested_by == user.id, DealRequest.status == "pending")
    pending_edit = exists().where(ListingEdit.listing_id == Listing.id,
                                  ListingEdit.submitted_by == user.id, ListingEdit.status == "pending")
    query = db.query(Listing.id, Listing.title, Listing.status, Listing.price, Listing.currency,
                     Listing.construction_status, Listing.updated_at, pending_deal.label("pending_deal"),
                     pending_edit.label("pending_edit")).filter(my_listing_scope(user))
    if request.status is not None:
        query = query.filter(Listing.status == request.status)
    if request.q:
        literal = request.q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.filter(or_(Listing.title.ilike("%" + literal + "%", escape="\\"),
                                 Listing.location.ilike("%" + literal + "%", escape="\\")))
    total = query.with_entities(func.count(Listing.id)).scalar() or 0
    rows = query.order_by(Listing.updated_at.desc(), Listing.id.desc()).offset((request.page - 1) * request.page_size).limit(request.page_size).all()
    items = []
    for row in rows:
        title, truncated = _bounded_title(row.title, 200)
        currency = row.currency.upper() if isinstance(row.currency, str) else "unknown"
        currency = currency if currency in {"USD", "DOP"} else "unknown"
        construction = re.sub(r"[\s-]+", "_", (row.construction_status or "").strip().lower())
        price = row.price if currency != "unknown" and row.price is not None and Decimal(0) < row.price <= Decimal("1000000000000") else None
        if construction in {"pre_construction", "under_construction"}:
            price = None
        items.append(ListingWorkFact(listing_id=str(row.id), title=title, title_truncated=truncated,
            status=row.status, declared_price=price, currency=currency, pending_deal_review=row.pending_deal,
            pending_edit_review=row.pending_edit, updated_at=row.updated_at))
    return ListingWorkPage(items=items, total=total, page=request.page, page_size=request.page_size).model_dump(mode="json")


def _projects(db, user, request):
    from sqlalchemy import func
    from models.property_network import NetworkProject as Project, NetworkMilestone as Milestone
    from services.property_network import accessible_projects, project_for
    query = accessible_projects(db, user)
    if request.project_id is not None:
        query = query.filter(Project.id == UUID(request.project_id))
    total = query.with_entities(func.count(Project.id)).scalar() or 0
    identities = query.with_entities(Project.id).order_by(Project.updated_at.desc(), Project.id).offset((request.page - 1) * 20).limit(20).all()
    if request.operation == "read" and not identities:
        raise InternalReadUnavailable("internal_scope_unavailable")
    items = []
    for identity, in identities:
        row, role = project_for(db, user, identity, permission="read")
        counts = db.query(func.count(Milestone.id).filter(Milestone.status != "cancelled"),
                          func.count(Milestone.id).filter(Milestone.status == "completed")).filter(Milestone.project_id == identity).one()
        title, truncated = _bounded_title(row.title, 180)
        items.append(ProjectWorkFact(project_id=str(row.id), title=title, title_truncated=truncated,
            status=row.status, version=row.version, my_role=role, updated_at=row.updated_at,
            progress=ProjectProgressFact(total=counts[0], completed=counts[1],
                percent=round(100 * counts[1] / counts[0], 1) if counts[0] else None)))
    return ProjectWorkPage(items=items, total=total, page=request.page).model_dump(mode="json")


def _lead_work(db, user, request):
    from sqlalchemy import func, true
    from models.lead import Lead
    from models.listing import Listing
    from services.owner_leads import KNOWN_STATUSES, OPEN_STATUSES, owner_inquiry_scope
    query = db.query(Lead.id, Lead.type, Lead.status, Listing.title.label("property_title"), Lead.created_at,
                     Lead.assigned_at, Lead.contacted_at, Lead.closed_at).outerjoin(Listing, Listing.id == Lead.property_id)
    scope = (true() if user.role == "admin" else Lead.from_user_id == user.id if user.role == "buyer"
             else Lead.assigned_realtor_id == user.id if user.role == "realtor" else owner_inquiry_scope(user))
    query = query.filter(scope)
    if request.lead_id is not None:
        query = query.filter(Lead.id == UUID(request.lead_id))
    if request.state == "open":
        query = query.filter(Lead.status.in_(OPEN_STATUSES))
    elif request.state == "closed":
        query = query.filter(Lead.status == "closed")
    total = query.with_entities(func.count(Lead.id)).scalar() or 0
    rows = query.order_by(Lead.created_at.desc(), Lead.id).offset((request.page - 1) * request.page_size).limit(request.page_size).all()
    if request.lead_id is not None and not rows:
        raise InternalReadUnavailable("internal_scope_unavailable")
    kinds = {"property_inquiry", "booking", "buyer_interest", "seller_interest", "rental_interest"}
    items = []
    for row in rows:
        title, truncated = _bounded_title(row.property_title, 200)
        items.append(LeadWorkFact(lead_id=str(row.id), type=row.type if row.type in kinds else "unknown",
            status=row.status if row.status in KNOWN_STATUSES else "unknown", property_title=title if row.property_title is not None else None,
            property_title_truncated=truncated, created_at=row.created_at, assigned_at=row.assigned_at,
            contacted_at=row.contacted_at, closed_at=row.closed_at))
    return LeadWorkPage(items=items, total=total, page=request.page, page_size=request.page_size).model_dump(mode="json")


_READERS = {"internal_actor_context": _actor_context, "internal_feature_help": _feature_help,
            "search_public_listings": _public_search, "read_public_listing": _public_detail,
            "internal_my_listings": _my_listings, "internal_projects": _projects, "internal_lead_work": _lead_work}


def execute_read(tool: str, raw: str | bytes, *, authentication: ServerAuthentication) -> ReadReceipt:
    """Fresh read session and actual existing JWT/cookie authentication per tool."""
    from sqlalchemy import text
    _worker_required()
    request = _parse(tool, raw)
    db = None
    failure = None
    receipt = None
    try:
        db = _new_session()
        if db.get_bind().dialect.name != "postgresql" or db.in_transaction() or db.new or db.dirty or db.deleted:
            raise InternalReadUnavailable("fresh_internal_read_session_required")
        db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY"))
        db.execute(text("SET LOCAL statement_timeout = '3s'"))
        db.execute(text("SET LOCAL lock_timeout = '1s'"))
        with db.no_autoflush:
            user = _current(db, authentication)
            identity, role = user.id, user.role
            payload = _json(_READERS[tool](db, user, request))
            if len(payload) > MAX_RESULT_BYTES:
                raise InternalReadUnavailable("internal_result_limit")
            # Do not let ORM identity caching mask a current role/status change.
            db.expire_all()
            current = _current(db, authentication)
            if (current.id, current.role) != (identity, role):
                raise InternalReadUnavailable("internal_scope_changed")
            receipt = ReadReceipt(tool=tool, arguments=request.model_dump_json().encode("utf-8"),
                                  actor_id=identity, actor_role=role, payload=payload)
    except InternalReadUnavailable as error:
        failure = error
    except HTTPException as error:
        failure = InternalReadUnavailable("internal_auth_unavailable" if error.status_code in {401, 403}
                                          else "internal_scope_unavailable" if error.status_code == 404
                                          else "internal_read_unavailable")
    except Exception:
        failure = InternalReadUnavailable("internal_read_unavailable")
    finally:
        if db is not None:
            for cleanup in (db.rollback, db.close):
                try:
                    cleanup()
                except Exception:
                    failure = InternalReadUnavailable("internal_read_unavailable")
    if failure is not None:
        raise failure from None
    return receipt


def _comparison(payload):
    value = json.loads(payload)
    # Public tools declare a wall-clock projection time, not an underlying fact.
    value.pop("projected_at", None)
    return _json(value)


def revalidate_reads(receipts, *, authentication):
    """Reread each scoped fact before a later orchestrator releases its answer.

    A changed role, ownership, assignment, membership, source fact or withdrawn
    public listing refuses the old answer; it never falls back to anonymous.
    This does not make the subsequent network-delivery instant transactional.
    """
    _worker_required()
    if type(receipts) not in (tuple, list) or not 1 <= len(receipts) <= MAX_FINAL_RECEIPTS:
        raise InternalReadUnavailable("invalid_internal_receipts")
    identity = None
    role = None
    for prior in receipts:
        if type(prior) is not ReadReceipt:
            raise InternalReadUnavailable("invalid_internal_receipts")
        current = execute_read(prior.tool, prior.arguments, authentication=authentication)
        if identity is None:
            identity, role = current.actor_id, current.actor_role
        if ((prior.actor_id, prior.actor_role) != (identity, role)
                or (current.actor_id, current.actor_role) != (identity, role)
                or _comparison(prior.payload) != _comparison(current.payload)):
            raise InternalReadUnavailable("internal_scope_changed")
    return True
