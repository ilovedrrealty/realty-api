"""Guest and profile-based viewing interests reuse durable lead/outbox storage."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from database import get_db
from models.lead import Lead
from models.user import User
from services import assignment_notification
from schemas.viewing_interest import ViewingInterestCreate
from routes.leads import LeadCreate, _receipt, submit_new_lead
from utils.phone import normalize_phone
from utils.auth import get_optional_user
from utils.limiter import limiter
from utils.request_security import require_json_mutation

NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache", "Vary": "Cookie, Authorization"}


class EditableViewingRequest(HTTPException):
    """A validated, locked request failed before any lead/outbox write."""
    def __init__(self, detail):
        super().__init__(422, detail)


def viewing_submission_lock_key(submission_id):
    # Fixed namespace and signed64 key; a hash collision only refuses a retry.
    return int.from_bytes(sha256(b"ildr:viewing-request:v1:" + submission_id.bytes).digest()[:8], "big", signed=True)


class ViewingInterestRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        async def handler(request):
            try:
                require_json_mutation(request)
                receive, consumed = request.receive, 0
                async def bounded_receive():
                    nonlocal consumed
                    message = await receive()
                    consumed += len(message.get("body", b""))
                    if consumed > 8192:
                        raise HTTPException(413, "Viewing request is too large")
                    return message
                request = Request(request.scope, receive=bounded_receive)
                await request.body()
                response = await original(request)
            except RequestValidationError:
                response = JSONResponse({"detail": "Check the viewing request and contact fields", "safe_to_edit": True}, status_code=422)
            except StarletteHTTPException as error:
                payload = {"detail": error.detail}
                if isinstance(error, EditableViewingRequest):
                    payload["safe_to_edit"] = True
                response = JSONResponse(payload, status_code=error.status_code, headers=error.headers)
            except Exception:
                response = JSONResponse({"detail": "Viewing request could not be confirmed; retry the same request"}, status_code=503)
            response.headers.update(NO_STORE)
            return response
        return handler


router = APIRouter(prefix="/leads", tags=["viewing requests"], route_class=ViewingInterestRoute)


@router.post("/viewing-request", status_code=201)
@limiter.shared_limit("3/minute", scope="new-lead-intake")
def request_viewing(request: Request, body: ViewingInterestCreate, db: Session = Depends(get_db),
                    user=Depends(get_optional_user)):
    if body.contact_source == "profile" and user is None:
        raise HTTPException(401, "Sign in again before using your profile contact")
    if user is not None:
        expected_agent = user.assigned_realtor_id if user.role == "buyer" else None
        wanted = {user.id} | ({expected_agent} if expected_agent else set())
        locked = {u.id: u for u in db.query(User).filter(User.id.in_(wanted)).order_by(User.id).populate_existing().with_for_update(read=True).all()}
        actual = locked.get(user.id)
        if actual is None or actual.status != "active" or actual.email_verified is not True:
            raise HTTPException(403, "Your account is unavailable")
        if (actual.assigned_realtor_id if actual.role == "buyer" else None) != expected_agent:
            raise HTTPException(409, "Your account assignment changed; refresh before retrying")
        if expected_agent and not assignment_notification.eligible(locked.get(expected_agent)):
            raise HTTPException(409, "Your assigned agent is unavailable; contact the Admin team")
        user = actual
    if body.contact_source == "profile" and body.profile_user_id != user.id:
        raise HTTPException(409, "Your sign-in changed; refresh before retrying")
    # Never clear an uncertain UUID while an earlier matching request can still
    # commit. This nonblocking transaction lock spans lookup, time/contact checks
    # and the existing atomic lead/outbox commit. Busy callers keep the same UUID.
    acquired = db.execute(text("SELECT pg_try_advisory_xact_lock(:key)"),
                          {"key": viewing_submission_lock_key(body.submission_id)}).scalar()
    if acquired is not True:
        raise HTTPException(409, "This viewing request is still being processed; retry the same request")
    details = body.details()
    note = body.note or ""
    message = "Viewing request" + ("\nMode: " + body.mode if body.mode else "")
    if body.preferred_at is not None:
        message += "\nPreferred time: " + body.preferred_at.isoformat()
    if note:
        message += "\n" + note
    # Retry returns only a minimal receipt after exact business/actor matching.
    # Attribution and locale are not authorization or permission to send again.
    def prior_receipt():
        prior = db.query(Lead).filter(Lead.submission_id == body.submission_id).first()
        if prior is None:
            return None
        contacts_match = (body.contact_source == "profile" or
            (prior.name == body.name and prior.email == (str(body.email) if body.email else None)
             and prior.phone == body.phone))
        if (prior.from_user_id != (user.id if user else None) or prior.type != "property_inquiry"
                or prior.property_id != body.listing_id or prior.viewing_request != details
                or prior.message != message or not contacts_match):
            raise HTTPException(409, "This submission identifier was already used for different request details")
        return _receipt(prior)
    prior = prior_receipt()
    if prior is not None:
        return prior
    profile_phone = None
    if user is not None:
        try:
            profile_phone = normalize_phone(user.phone)
        except ValueError:
            pass
    contact = ({"name": user.display_name, "email": user.email, "phone": profile_phone}
               if body.contact_source == "profile" else {"name": body.name, "email": body.email, "phone": body.phone})
    try:
        lead = LeadCreate(type="property_inquiry", **contact, message=message,
            property_id=body.listing_id, submission_id=body.submission_id,
            tracking=body.tracking, viewing_request=details)
    except ValueError:
        raise EditableViewingRequest("Complete your contact details before requesting a viewing") from None
    if body.preferred_at is not None:
        now = datetime.now(timezone.utc)
        if not now < body.preferred_at <= now + timedelta(days=365):
            raise EditableViewingRequest("Choose a future preferred time within one year")
    try:
        return submit_new_lead(lead, db, user)
    except HTTPException as error:
        if error.status_code == 409:
            # A concurrent matching request may have won the unique index.
            prior = prior_receipt()
            if prior is not None:
                return prior
        raise
