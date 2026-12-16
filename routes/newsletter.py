"""Explicit newsletter actions and small actual-Admin suppression operations."""
import json
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, field_validator
from slowapi.errors import RateLimitExceeded
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from database import get_db
from services import newsletter
from utils.limiter import limiter
from utils.permission import require_admin
from utils.request_security import require_json_mutation

NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff", "Vary": "Cookie, Authorization"}


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate request field")
        result[key] = value
    return result


class NewsletterRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handle(request):
            try:
                require_json_mutation(request)
                allowed = {"limit", "offset"} if request.method == "GET" else set()
                if set(request.query_params) - allowed or any(len(request.query_params.getlist(k)) != 1 for k in request.query_params):
                    raise HTTPException(400, "Check your newsletter request")
                if request.method not in {"GET", "HEAD", "OPTIONS"}:
                    receive, size = request.receive, 0

                    async def bounded_receive():
                        nonlocal size
                        item = await receive()
                        size += len(item.get("body", b""))
                        if size > 2048:
                            raise HTTPException(413, "Newsletter request is too large")
                        return item

                    request = Request(request.scope, receive=bounded_receive)
                    raw = await request.body()
                    try:
                        json.loads(raw, object_pairs_hook=_unique_pairs,
                                   parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
                    except (ValueError, UnicodeError, RecursionError):
                        raise HTTPException(400, "Check your newsletter request")
                response = await original(request)
            except RateLimitExceeded:
                response = JSONResponse({"detail": "Too many newsletter requests. Please wait."}, 429)
            except RequestValidationError:
                response = JSONResponse({"detail": "Check your newsletter request"}, 400)
            except StarletteHTTPException as error:
                response = JSONResponse({"detail": error.detail}, error.status_code, headers=error.headers)
            except Exception:
                response = JSONResponse({"detail": "Newsletter request is temporarily unavailable"}, 503)
            response.headers.update(NO_STORE)
            return response

        return handle


class SubscribeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    email: EmailStr
    language: Literal["en", "es"]
    consent: Literal[True]
    consent_version: Literal[newsletter.CONSENT_VERSION]

    @field_validator("consent", mode="before")
    @classmethod
    def explicit_consent(cls, value):
        if value is not True:
            raise ValueError("Explicit consent is required")
        return value


class ActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: Annotated[str, StringConstraints(min_length=101, max_length=101,
        pattern=r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.[0-9a-f]{64}$")]


class SuppressRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(strict=True, ge=0, le=2147483647)
    reason: Literal["manual", "hard_bounce", "complaint", "provider_suppressed"]


router = APIRouter(prefix="/newsletter", tags=["newsletter"], route_class=NewsletterRoute)
Database = Annotated[Session, Depends(get_db)]


@router.post("/subscribe", status_code=202)
@limiter.limit("8/minute")
def subscribe(request: Request, body: SubscribeRequest, db: Database):
    try:
        newsletter.subscribe(db, email=str(body.email), language=body.language, consent_version=body.consent_version)
    except newsletter.ConfirmationUnavailable:
        raise HTTPException(503, "Newsletter confirmation is temporarily unavailable") from None
    return {"status": "accepted"}


def finish(db, action, token):
    status = newsletter.finish(db, action=action, token=token)
    if status is None:
        raise HTTPException(400, "The newsletter link is invalid or has expired")
    return {"status": status}


@router.post("/confirm")
@limiter.limit("12/minute")
def confirm(request: Request, body: ActionRequest, db: Database):
    return finish(db, "confirm", body.token)


@router.post("/unsubscribe")
@limiter.limit("12/minute")
def unsubscribe(request: Request, body: ActionRequest, db: Database):
    return finish(db, "unsubscribe", body.token)


@router.get("/admin/subscriptions")
@limiter.limit("30/minute")
def subscriptions(request: Request, db: Database, actor=Depends(require_admin),
                  limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=1000000)):
    return newsletter.admin_page(db, actor, limit=limit, offset=offset)


@router.post("/admin/subscriptions/{identifier}/suppress")
@limiter.limit("20/minute")
def suppress(request: Request, identifier: UUID, body: SuppressRequest, db: Database, actor=Depends(require_admin)):
    return newsletter.suppress(db, actor, identifier, expected_version=body.expected_version, reason=body.reason)
