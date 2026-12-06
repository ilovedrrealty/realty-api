"""Default-disabled internal assistant; read turns and separately confirmed actions."""
import asyncio
from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse

from schemas.internal_assistant_http import InternalTurnResponse
from services import internal_assistant_http as boundary
from services.assistant_read_budget import BudgetUnavailable
from services.internal_assistant_reads import ServerAuthentication
from utils.auth import _optional_bearer
from utils.limiter import limiter


def response(value, status=200):
    return JSONResponse(value, status_code=status,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache", "Vary": "Cookie, Authorization"})


class InternalAssistantRoute(APIRoute):
    async def handle(self, scope, receive, send):
        async def private_send(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": list(message.get("headers", []))}
                headers = MutableHeaders(raw=message["headers"])
                headers["Cache-Control"] = "no-store"
                headers["Pragma"] = "no-cache"
                headers["Vary"] = "Cookie, Authorization"
            await send(message)
        # Starlette raises 405 into the outer exception middleware when the
        # app scope is present. Emit it here so private headers cover it too.
        if scope["type"] == "http" and self.methods and scope["method"] not in self.methods:
            denied = response({"error": "invalid_assistant_request"}, 405)
            denied.headers["Allow"] = ", ".join(sorted(self.methods))
            await denied(scope, receive, private_send)
            return
        await super().handle(scope, receive, private_send)

    def get_route_handler(self):
        original = super().get_route_handler()
        async def safe(request):
            try:
                return await original(request)
            except boundary.InternalHTTPError as error:
                return response({"error": error.code}, error.status)
            except BudgetUnavailable as error:
                return response({"error": error.code}, 503)
            except HTTPException as error:
                status, code = ((401, "not_authenticated") if error.status_code == 401 else
                                (403, "account_unavailable") if error.status_code == 403 else
                                (429, "assistant_busy") if error.status_code == 429 else (503, "assistant_unavailable"))
                return response({"error": code}, status)
            except RequestValidationError:
                return response({"error": "invalid_assistant_request"}, 422)
            except Exception:
                return response({"error": "assistant_unavailable"}, 503)
        return safe


router = APIRouter(prefix="/internal/assistant", tags=["internal-assistant"], route_class=InternalAssistantRoute)


async def body(request, maximum):
    boundary.require_origin(request.headers.getlist("origin"))
    if request.scope.get("query_string"):
        raise boundary.InternalHTTPError(422, "invalid_assistant_request")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise boundary.InternalHTTPError(415, "invalid_assistant_request")
    async def collect():
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > maximum:
                raise boundary.InternalHTTPError(413, "invalid_assistant_request")
            data.extend(chunk)
        return bytes(data)
    try:
        raw = await asyncio.wait_for(collect(), timeout=3)
    except asyncio.TimeoutError:
        raise boundary.InternalHTTPError(408, "invalid_assistant_request") from None
    return boundary.parse_object(raw, maximum)


def _consume(future):
    if not future.cancelled():
        future.exception()


async def await_job(request, job):
    wrapped = asyncio.wrap_future(job.future)
    wrapped.add_done_callback(_consume)
    try:
        while not wrapped.done():
            job.budget.checkpoint()
            if await request.is_disconnected():
                raise BudgetUnavailable("assistant_canceled")
            # asyncio.wait neither cancels the executor future nor falsely
            # frees admission on timeout; only the actual worker may release it.
            await asyncio.wait({wrapped}, timeout=min(0.1, job.budget.remaining()))
        job.budget.checkpoint()
        if await request.is_disconnected():
            raise BudgetUnavailable("assistant_canceled")
        return wrapped.result()
    except BaseException:
        job.stop()
        raise


@router.post("/session")
@limiter.limit("30/minute")
async def session(request: Request, credentials=Depends(_optional_bearer)):
    value = await body(request, 128)
    job = boundary.submit("session", value, ServerAuthentication(request, credentials))
    return response(await await_job(request, job))


@router.post("/turn")
@limiter.limit("12/minute")
async def turn(request: Request, credentials=Depends(_optional_bearer)):
    value = await body(request, 4096)
    job = boundary.submit("turn", value, ServerAuthentication(request, credentials), request.headers.getlist("x-internal-assistant-csrf"))
    output = await await_job(request, job)
    return response(InternalTurnResponse.model_validate(output).model_dump(mode="json"))


async def action_request(request, credentials, kind, maximum):
    value = await body(request, maximum)
    job = boundary.submit(kind, value, ServerAuthentication(request, credentials),
                          request.headers.getlist("x-internal-assistant-csrf"))
    return response(await await_job(request, job))


@router.post("/actions/preview")
@limiter.limit("12/minute")
async def action_preview(request: Request, credentials=Depends(_optional_bearer)):
    return await action_request(request, credentials, "action_preview", 20000)


@router.post("/actions/execute")
@limiter.limit("8/minute")
async def action_execute(request: Request, credentials=Depends(_optional_bearer)):
    return await action_request(request, credentials, "action_execute", 1024)


@router.post("/actions/status")
@limiter.limit("30/minute")
async def action_status(request: Request, credentials=Depends(_optional_bearer)):
    return await action_request(request, credentials, "action_status", 256)
