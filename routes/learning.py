"""Private learning progress over the existing verified session."""
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from slowapi.errors import RateLimitExceeded
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from database import get_db
from schemas.learning import LearningProgress, LearningWrite
from services import learning as service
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


class LearningRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request):
            try:
                require_json_mutation(request)
                consumed, receive = 0, request.receive

                async def bounded_receive():
                    nonlocal consumed
                    message = await receive()
                    consumed += len(message.get("body", b""))
                    if consumed > 32 * 1024:
                        raise HTTPException(413, "Learning request exceeds the size limit.")
                    return message

                request = Request(request.scope, receive=bounded_receive)
                raw = await request.body()
                if request.method == "PUT":
                    try:
                        json.loads(raw, object_pairs_hook=_unique_pairs,
                                   parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
                    except (ValueError, UnicodeError, RecursionError):
                        raise HTTPException(422, "Check the learning request fields.")
                if request.query_params:
                    raise HTTPException(422, "Check the learning request fields.")
                response = await original(request)
                response.headers.update(PRIVATE)
                return response
            except RateLimitExceeded:
                return JSONResponse(status_code=429, content={"detail": "Too many learning requests. Please wait."}, headers=PRIVATE)
            except StarletteHTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail},
                                    headers={**(exc.headers or {}), **PRIVATE})
            except RequestValidationError:
                return JSONResponse(status_code=422, content={"detail": "Check the learning request fields."}, headers=PRIVATE)
            except Exception:
                logger.error("learning_progress_unavailable")
                return JSONResponse(status_code=503, content={"detail": "Learning progress is temporarily unavailable. Your saved progress has not been reset."}, headers=PRIVATE)

        return handler


router = APIRouter(prefix="/learning", tags=["private learning progress"], route_class=LearningRoute)


@router.get("/progress", response_model=LearningProgress)
@limiter.limit("60/minute")
def read_progress(request: Request, response: Response, user=Depends(get_current_user), db: Session = Depends(get_db)):
    return service.read_progress(db, user)


@router.put("/progress", response_model=LearningProgress)
@limiter.limit("30/minute")
def save_progress(request: Request, response: Response, body: LearningWrite,
                  user=Depends(get_current_user), db: Session = Depends(get_db)):
    return service.save_progress(db, user, body)
