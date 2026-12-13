"""Private lead-owned staff contact history over the current website session."""
import json
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from slowapi.errors import RateLimitExceeded
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from database import get_db
from schemas.lead_contact_activity import ContactActivityPage, ContactActivityResult, ContactActivityWrite
from services import lead_contact_activity as service
from utils.auth import get_current_user
from utils.limiter import limiter
from utils.request_security import require_json_mutation

logger = logging.getLogger(__name__)
PRIVATE = {"Cache-Control": "no-store", "Pragma": "no-cache", "X-Content-Type-Options": "nosniff",
           "Vary": "Cookie, Authorization"}


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate request field")
        result[key] = value
    return result


class ContactActivityRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request):
            try:
                require_json_mutation(request)
                if set(request.query_params) - {"limit", "offset"} or any(
                    len(request.query_params.getlist(key)) != 1 for key in request.query_params):
                    raise HTTPException(422, "Check the contact-history page filters.")
                if request.method == "POST":
                    if request.query_params:
                        raise HTTPException(422, "Check the contact-history request fields.")
                    consumed, receive = 0, request.receive

                    async def bounded_receive():
                        nonlocal consumed
                        message = await receive()
                        consumed += len(message.get("body", b""))
                        if consumed > 8 * 1024:
                            raise HTTPException(413, "Contact-history request exceeds the size limit.")
                        return message

                    request = Request(request.scope, receive=bounded_receive)
                    raw = await request.body()
                    try:
                        json.loads(raw, object_pairs_hook=_unique_pairs,
                                   parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
                    except (ValueError, UnicodeError, RecursionError):
                        raise HTTPException(422, "Check the contact-history request fields.")
                response = await original(request)
            except RateLimitExceeded:
                response = JSONResponse({"detail": "Too many contact-history requests. Please wait."}, status_code=429)
            except StarletteHTTPException as exc:
                response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
            except RequestValidationError:
                response = JSONResponse({"detail": "Check the contact-history request fields."}, status_code=422)
            except Exception:
                logger.error("lead_contact_history_unavailable")
                response = JSONResponse({"detail": "Lead contact history is temporarily unavailable. Retry the same saved request."}, status_code=503)
            response.headers.update(PRIVATE)
            return response

        return handler


router = APIRouter(prefix="/leads", tags=["private lead contact history"], route_class=ContactActivityRoute)


@router.get("/{lead_id}/contact-history", response_model=ContactActivityPage)
@limiter.limit("60/minute")
def read_history(request: Request, response: Response, lead_id: UUID,
                 limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=1_000_000),
                 actor=Depends(get_current_user), db: Session = Depends(get_db)):
    return service.read_history(db, actor, lead_id, limit=limit, offset=offset)


@router.post("/{lead_id}/contact-history", response_model=ContactActivityResult, status_code=201)
@limiter.limit("30/minute")
def save_history(request: Request, response: Response, lead_id: UUID, body: ContactActivityWrite,
                 actor=Depends(get_current_user), db: Session = Depends(get_db)):
    result = service.save_history(db, actor, lead_id, body)
    response.status_code = 200 if result.replayed else 201
    return result
