"""Centralized FastAPI exception handlers returning structured JSON errors."""

import contextlib
import json
import logging
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nexa_ai.core.exceptions import NexaError, RateLimitError
from nexa_ai.security.middleware import normalize_logged_path

logger = logging.getLogger("nexa_ai.api.errors")

_HTTP_STATUS_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    429: "rate_limited",
}


def _build_error_payload(
    *,
    code: str,
    message: str,
    request_id: str | None,
    details: dict[str, Any] | list[Any] | None = None,
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details if details is not None else {},
        },
        "request_id": request_id,
    }


def register_exception_handlers(
    app: FastAPI,
    *,
    on_validation_error: Callable[[], None] | None = None,
) -> None:
    """Attach standardized error handlers to the FastAPI application."""

    @app.exception_handler(NexaError)
    async def handle_nexa_error(request: Request, exc: NexaError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        logger.warning(
            "Application error raised",
            extra={
                "error_code": exc.error_code,
                "status_code": exc.status_code,
                "path": normalize_logged_path(request.url.path),
            },
        )
        headers: dict[str, str] | None = None
        if exc.status_code == 401:
            headers = {"WWW-Authenticate": "Bearer"}
        elif isinstance(exc, RateLimitError) and exc.retry_after_seconds is not None:
            headers = {"Retry-After": str(max(1, exc.retry_after_seconds))}
        return JSONResponse(
            status_code=exc.status_code,
            headers=headers,
            content=_build_error_payload(
                code=exc.error_code,
                message=exc.message,
                request_id=request_id,
                details=exc.details,
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        code = _HTTP_STATUS_CODES.get(exc.status_code, f"http_{exc.status_code}")
        message = exc.detail if isinstance(exc.detail, str) else "HTTP error occurred."
        return JSONResponse(
            status_code=exc.status_code,
            headers=exc.headers,
            content=_build_error_payload(
                code=code,
                message=message,
                request_id=request_id,
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        # Strip raw user "input" and "ctx" from validation errors so secrets are never echoed.
        sanitized_errors = [
            {
                "loc": list(err.get("loc", ())),
                "msg": str(err.get("msg", "Invalid value.")),
                "type": str(err.get("type", "value_error")),
            }
            for err in exc.errors()
        ]
        logger.warning(
            "Request validation failed",
            extra={
                "path": normalize_logged_path(request.url.path),
                "error_count": len(sanitized_errors),
                "error_fields": [
                    ".".join(str(part) for part in item["loc"]) for item in sanitized_errors[:10]
                ],
            },
        )
        if on_validation_error is not None:
            with contextlib.suppress(Exception):
                on_validation_error()
        return JSONResponse(
            status_code=422,
            content=_build_error_payload(
                code="request_validation_error",
                message="Request validation failed.",
                request_id=request_id,
                details=sanitized_errors,
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        logger.exception(
            "Unhandled server exception",
            extra={
                "path": normalize_logged_path(request.url.path),
                "exception_type": type(exc).__name__,
            },
        )
        return JSONResponse(
            status_code=500,
            content=_build_error_payload(
                code="internal_server_error",
                message="An unexpected internal error occurred.",
                request_id=request_id,
            ),
        )


class UnhandledExceptionMiddleware:
    """Inner ASGI guard so unhandled 500 responses still pass through security/CORS/request-id.

    Starlette's ServerErrorMiddleware sits outside user middleware; catching unexpected
    exceptions here keeps ``request_id_var`` active for exception logging and ensures
    the standardized 500 JSON response flows back out through CORSMiddleware,
    SecurityHeadersMiddleware, and RequestContextMiddleware.
    """

    def __init__(self, app: ASGIApp, *, debug: bool = False) -> None:
        self.app = app
        self._debug = debug

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception as exc:
            if self._debug or response_started:
                raise
            request_id: str | None = scope.get("state", {}).get("request_id")
            logger.exception(
                "Unhandled server exception",
                extra={
                    "path": normalize_logged_path(str(scope.get("path", ""))),
                    "exception_type": type(exc).__name__,
                },
            )
            body = json.dumps(
                _build_error_payload(
                    code="internal_server_error",
                    message="An unexpected internal error occurred.",
                    request_id=request_id,
                )
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 500,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body, "more_body": False})
