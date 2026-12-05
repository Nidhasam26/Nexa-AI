"""Pure ASGI middleware for request ID correlation and structured access logging."""

import logging
import re
import time
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nexa_ai.core.logging import request_id_var

logger = logging.getLogger("nexa_ai.api.access")

_VALID_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _resolve_request_id(raw_value: str | None) -> str:
    """Return a validated correlation ID or generate a fresh UUID4."""
    if raw_value and _VALID_REQUEST_ID_RE.fullmatch(raw_value):
        return raw_value
    return str(uuid4())


class RequestContextMiddleware:
    """Attaches a correlation ID to each HTTP request and logs structured access telemetry."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        request_id = _resolve_request_id(headers.get("x-request-id"))
        token = request_id_var.set(request_id)

        state = scope.setdefault("state", {})
        state["request_id"] = request_id

        status_code = 500
        start_time = time.perf_counter()

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                response_headers = MutableHeaders(scope=message)
                response_headers["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            duration_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
            logger.info(
                "HTTP request completed",
                extra={
                    "method": scope.get("method", ""),
                    "path": scope.get("path", ""),
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                },
            )
            request_id_var.reset(token)
