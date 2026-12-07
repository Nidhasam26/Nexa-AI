"""Pure ASGI HTTP security headers and request payload size protection middleware."""

import contextlib
import json
import logging
import re
from collections.abc import Callable
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("nexa_ai.security.middleware")

_UUID_SEGMENT_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)


def normalize_logged_path(raw_path: str) -> str:
    """Replace raw UUID segments with ``:uuid`` so logs do not expose entity IDs."""
    return _UUID_SEGMENT_RE.sub(":uuid", raw_path)


class _PayloadTooLargeError(Exception):
    """Internal control-flow error raised when a streamed body exceeds the configured cap."""


def _build_json_error_bytes(
    *,
    code: str,
    message: str,
    request_id: str | None,
    details: dict[str, Any] | None = None,
) -> bytes:
    payload = {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
        },
        "request_id": request_id,
    }
    return json.dumps(payload).encode("utf-8")


async def _send_json_error(
    send: Send,
    *,
    status_code: int,
    code: str,
    message: str,
    request_id: str | None,
    details: dict[str, Any] | None = None,
) -> None:
    body = _build_json_error_bytes(
        code=code,
        message=message,
        request_id=request_id,
        details=details,
    )
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


class SecurityHeadersMiddleware:
    """Attaches baseline HTTP security headers and conditional HTTPS-only HSTS."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        hsts_enabled: bool = False,
        hsts_max_age: int = 31536000,
        trust_proxy_proto: bool = False,
    ) -> None:
        self.app = app
        self._hsts_enabled = hsts_enabled
        self._hsts_value = f"max-age={hsts_max_age}; includeSubDomains"
        self._trust_proxy_proto = trust_proxy_proto

    def _is_https_request(self, scope: Scope) -> bool:
        if scope.get("scheme") == "https":
            return True
        if self._trust_proxy_proto:
            forwarded_proto = Headers(scope=scope).get("x-forwarded-proto", "")
            first_hop = forwarded_proto.split(",")[0].strip().lower()
            return first_hop == "https"
        return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        send_hsts = self._hsts_enabled and self._is_https_request(scope)

        async def send_with_security_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
                headers.setdefault(
                    "Permissions-Policy",
                    "camera=(), microphone=(), geolocation=()",
                )
                if path.startswith("/api/"):
                    headers.setdefault("Cache-Control", "no-store")
                if send_hsts:
                    headers.setdefault("Strict-Transport-Security", self._hsts_value)
            await send(message)

        await self.app(scope, receive, send_with_security_headers)


class RequestSizeLimitMiddleware:
    """Rejects oversized or malformed-length HTTP request bodies with HTTP 413/400."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int,
        on_payload_too_large: Callable[[], None] | None = None,
        on_invalid_content_length: Callable[[], None] | None = None,
    ) -> None:
        self.app = app
        self._max_body_bytes = max_body_bytes
        self._on_payload_too_large = on_payload_too_large
        self._on_invalid_content_length = on_invalid_content_length

    def _record_payload_too_large(self, *, method: str, path: str) -> None:
        logger.warning(
            "Request body rejected: payload too large",
            extra={
                "method": method,
                "path": normalize_logged_path(path),
                "max_body_bytes": self._max_body_bytes,
            },
        )
        if self._on_payload_too_large is not None:
            with contextlib.suppress(Exception):
                self._on_payload_too_large()

    def _record_invalid_content_length(self, *, method: str, path: str) -> None:
        logger.warning(
            "Request rejected: invalid Content-Length header",
            extra={"method": method, "path": normalize_logged_path(path)},
        )
        if self._on_invalid_content_length is not None:
            with contextlib.suppress(Exception):
                self._on_invalid_content_length()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id: str | None = scope.get("state", {}).get("request_id")
        method = str(scope.get("method", ""))
        path = str(scope.get("path", ""))
        headers = Headers(scope=scope)
        raw_content_length = headers.get("content-length")

        if raw_content_length is not None:
            try:
                content_length = int(raw_content_length)
            except ValueError:
                self._record_invalid_content_length(method=method, path=path)
                await _send_json_error(
                    send,
                    status_code=400,
                    code="invalid_content_length",
                    message="Malformed Content-Length header.",
                    request_id=request_id,
                )
                return

            if content_length < 0:
                self._record_invalid_content_length(method=method, path=path)
                await _send_json_error(
                    send,
                    status_code=400,
                    code="invalid_content_length",
                    message="Content-Length must be non-negative.",
                    request_id=request_id,
                )
                return

            if content_length > self._max_body_bytes:
                self._record_payload_too_large(method=method, path=path)
                await _send_json_error(
                    send,
                    status_code=413,
                    code="payload_too_large",
                    message="Request body exceeds maximum allowed size.",
                    request_id=request_id,
                    details={"max_body_bytes": self._max_body_bytes},
                )
                return

        bytes_received = 0
        limit_exceeded = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal bytes_received, limit_exceeded
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                bytes_received += len(chunk)
                if bytes_received > self._max_body_bytes:
                    limit_exceeded = True
                    raise _PayloadTooLargeError
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if limit_exceeded:
                # Suppress inner framework 400/500 responses caused by aborting body read;
                # we emit a standardized 413 response immediately after `self.app` returns.
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _PayloadTooLargeError:
            limit_exceeded = True

        if limit_exceeded and not response_started:
            self._record_payload_too_large(method=method, path=path)
            await _send_json_error(
                send,
                status_code=413,
                code="payload_too_large",
                message="Request body exceeds maximum allowed size.",
                request_id=request_id,
                details={"max_body_bytes": self._max_body_bytes},
            )
