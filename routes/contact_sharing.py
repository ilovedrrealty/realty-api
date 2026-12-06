"""Private read-only contact review for Admin and currently assigned Realtors."""
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException
from database import get_db
from utils.auth import get_current_user
from schemas.contact_sharing import AssignedClientPage, ContactSharePreview
from services.contact_sharing import assigned_clients, contact_preview


NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache", "Vary": "Cookie, Authorization"}


class PrivateContactShareRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        async def handler(request):
            try:
                response = await original(request)
            except RequestValidationError:
                response = JSONResponse({"detail": "Check the contact or client filters"}, status_code=422)
            except HTTPException as exc:
                response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
            except Exception:
                response = JSONResponse({"detail": "Contact review is temporarily unavailable"}, status_code=503)
            response.headers.update(NO_STORE)
            return response
        return handler


router = APIRouter(tags=["private contact sharing"], route_class=PrivateContactShareRoute)


@router.get("/contacts/share-preview/{kind}/{contact_id}", response_model=ContactSharePreview)
def share_preview(kind: Literal["lead", "user", "trade"], contact_id: UUID,
                  actor=Depends(get_current_user), db: Session = Depends(get_db)):
    return contact_preview(db, actor, kind, contact_id)


@router.get("/realtor/clients", response_model=AssignedClientPage)
def realtor_clients(page: int = Query(1, ge=1, le=10000), q: str = Query("", max_length=160),
                    actor=Depends(get_current_user), db: Session = Depends(get_db)):
    return assigned_clients(db, actor, page=page, q=q.strip())
