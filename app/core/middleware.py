import logging
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import request_id_var

logger = logging.getLogger("app.request")


class RequestIdMiddleware:
    """Assigns (or propagates, if the caller already set one) a request id
    for every request, echoes it back as a response header for client-side
    correlation, and logs one structured line per request. The id is bound
    to a contextvar for the duration of the request so any log line
    emitted while handling it — including from deep inside a service —
    carries the same id without it being passed around explicitly.

    Implemented as pure ASGI middleware (rather than Starlette's
    BaseHTTPMiddleware) so it does not wrap downstream routes in an extra
    task group that can outlive response streaming.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        request_id = headers.get("x-request-id") or str(uuid.uuid4())
        token = request_id_var.set(request_id)
        start = time.monotonic()
        status_code: int | None = None

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                response_headers = MutableHeaders(scope=message)
                response_headers["X-Request-ID"] = request_id
                response_headers.setdefault("X-Content-Type-Options", "nosniff")
                response_headers.setdefault("X-Frame-Options", "DENY")
                response_headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
                if scope.get("scheme") == "https":
                    response_headers.setdefault(
                        "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
                    )
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            if status_code is not None:
                duration_ms = (time.monotonic() - start) * 1000
                logger.info(
                    "request completed",
                    extra={
                        "http_method": scope.get("method", ""),
                        "http_path": scope.get("path", ""),
                        "http_status_code": status_code,
                        "duration_ms": round(duration_ms, 2),
                    },
                )
            request_id_var.reset(token)
