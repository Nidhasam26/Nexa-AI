"""Pure ASGI middleware for request ID correlation and structured access logging."""

import contextlib
import logging
import re
import time
from collections.abc import Callable
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nexa_ai.core.logging import request_id_var
from nexa_ai.security.middleware import normalize_logged_path

logger = logging.getLogger("nexa_ai.api.access")

_VALID_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def resolve_route_template(scope: Scope) -> str:
    """Return the matched Starlette/FastAPI route template or ``"unmatched"``."""
    route = scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str) and route_path.strip():
        return route_path
    return "unmatched"


def _resolve_request_id(raw_value: str | None) -> str:
    """Return a validated correlation ID or generate a fresh UUID4."""
    if raw_value and _VALID_REQUEST_ID_RE.fullmatch(raw_value):
        return raw_value
    return str(uuid4())


class RequestContextMiddleware:
    """Attaches a correlation ID to each HTTP request and logs structured access telemetry."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        on_request_complete: Callable[[str, str, int, float], None] | None = None,
    ) -> None:
        self.app = app
        self._on_request_complete = on_request_complete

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
            method = str(scope.get("method", ""))
            raw_path = str(scope.get("path", ""))
            route_template = resolve_route_template(scope)
            normalized_path = normalize_logged_path(raw_path)
            logger.info(
                "HTTP request completed",
                extra={
                    "method": method,
                    "route": route_template,
                    "path": normalized_path,
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                },
            )
            if self._on_request_complete is not None:
                with contextlib.suppress(Exception):
                    self._on_request_complete(method, route_template, status_code, duration_ms)
            request_id_var.reset(token)
