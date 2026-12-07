"""API tests for GET /api/v1/system/diagnostics RBAC, sanitization, health details, and 413/422."""

from __future__ import annotations

import io
import json
import logging
import secrets
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from pydantic import BaseModel, SecretStr
from sqlalchemy import event

from nexa_ai.api.error_handlers import register_exception_handlers
from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import NotFoundError
from nexa_ai.core.logging import JsonLogFormatter
from nexa_ai.core.orm import Base
from nexa_ai.main import create_app
from nexa_ai.security import SecretRedactionFilter, UserService

pytestmark = pytest.mark.api


@asynccontextmanager
async def _open_diag_app(
    tmp_path: Path,
    *,
    max_request_body_bytes: int = 1_048_576,
    inference_provider: str = "mock",
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient, str]]:
    db_file = tmp_path / f"phase25b_diag_{uuid.uuid4().hex[:8]}.db"
    secret_sentinel = f"DiagSecret_{secrets.token_urlsafe(32)}"
    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Diag-Test",
        env="testing",
        debug=False,
        secret_key=SecretStr(secret_sentinel),
        database_url=SecretStr(f"sqlite+pysqlite:///{db_file.as_posix()}"),
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        max_request_body_bytes=max_request_body_bytes,
        inference_provider=inference_provider,  # type: ignore[arg-type]
    )
    app = create_app(settings=settings)
    engine = app.state.db_manager.get_engine()

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        yield app, client, secret_sentinel


def _attach_audit_capture() -> tuple[io.StringIO, logging.Handler]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter())
    handler.addFilter(SecretRedactionFilter())
    logging.getLogger("nexa_ai.security.audit").addHandler(handler)
    return stream, handler


def _detach_audit_capture(handler: logging.Handler) -> None:
    logging.getLogger("nexa_ai.security.audit").removeHandler(handler)


def _parse_json_lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().strip().splitlines() if line.strip()]


async def test_admin_diagnostics_rbac_sanitization_and_public_health_cleanup(
    tmp_path: Path,
) -> None:
    async with _open_diag_app(tmp_path) as (app, client, secret_sentinel):
        audit_stream, audit_handler = _attach_audit_capture()
        try:
            # 1. Public /api/v1/health preserves schema without raw env-var names.
            pub_health = await client.get("/api/v1/health")
            assert pub_health.status_code == 200
            assert "NEXA_DATABASE_URL" not in pub_health.text
            assert "NEXA_QDRANT_URL" not in pub_health.text
            assert "pool" not in pub_health.json()
            assert "metrics" not in pub_health.json()

            # 2. Unauthenticated request to /api/v1/system/diagnostics -> 401 + auth audit event.
            unauth = await client.get(
                "/api/v1/system/diagnostics",
                headers={"X-Request-ID": "req-diag-unauth"},
            )
            assert unauth.status_code == 401
            assert unauth.headers["X-Request-ID"] == "req-diag-unauth"

            # Register standard user + promote second user to admin.
            pw = "Diag-Strong-Password-2026!"
            user_email = "standard-diag@example.com"
            admin_email = "admin-diag@example.com"
            std_reg = (
                await client.post(
                    "/api/v1/auth/register",
                    json={"email": user_email, "display_name": "Standard", "password": pw},
                )
            ).json()
            adm_reg = (
                await client.post(
                    "/api/v1/auth/register",
                    json={"email": admin_email, "display_name": "Admin", "password": pw},
                )
            ).json()
            user_id = uuid.UUID(std_reg["user"]["id"])
            admin_id = uuid.UUID(adm_reg["user"]["id"])
            await UserService(db_manager=app.state.db_manager).set_user_role(
                admin_id,
                role="admin",
                actor_user_id=admin_id,
            )

            # 3. Standard user -> 403 + security.rbac denied audit event.
            forbidden = await client.get(
                "/api/v1/system/diagnostics",
                headers={
                    "Authorization": f"Bearer {std_reg['access_token']}",
                    "X-Request-ID": "req-diag-403",
                },
            )
            assert forbidden.status_code == 403

            # 4. Admin user -> 200 with full sanitized diagnostics snapshot.
            diag_resp = await client.get(
                "/api/v1/system/diagnostics",
                headers={
                    "Authorization": f"Bearer {adm_reg['access_token']}",
                    "X-Request-ID": "req-diag-200",
                },
            )
            assert diag_resp.status_code == 200
            assert diag_resp.headers["X-Request-ID"] == "req-diag-200"
            body = diag_resp.json()

            assert body["status"] == "ok"
            assert body["lifecycle_state"] == "running"
            assert body["database"]["state"] == "healthy"
            assert body["database"]["pool"]["is_initialized"] is True
            assert body["background_tasks"]["state"] == "running"
            assert body["active_turns"]["active_count"] == 0
            assert body["active_turns"]["max_concurrent_turns_per_user"] >= 1
            assert body["rate_limiter"]["enabled"] is True
            assert body["rate_limiter"]["max_keys"] >= 100
            assert body["sessions"]["available"] is True
            assert body["sessions"]["active_sessions"] == 2
            assert body["sessions"]["total_sessions"] == 2
            assert body["inference"]["configured"] is True
            assert body["inference"]["provider"] == "mock"
            assert body["inference"]["streaming_supported"] is True
            assert body["metrics"]["http_requests_total"] >= 4
            assert body["metrics"]["audit_events"]["security.authentication:failure"] >= 1
            assert body["metrics"]["audit_events"]["security.rbac:denied"] >= 1

            # Strict privacy/secret absence check on diagnostics JSON.
            raw_diag = diag_resp.text
            for forbidden_str in (
                secret_sentinel,
                user_email,
                admin_email,
                str(user_id),
                str(admin_id),
                "127.0.0.1",
                "NEXA_DATABASE_URL",
                "sqlite",
                pw,
            ):
                assert forbidden_str not in raw_diag

            # Verify audit events emitted for 401 and 403.
            entries = _parse_json_lines(audit_stream)
            auth_fail = [
                e
                for e in entries
                if e.get("request_id") == "req-diag-unauth"
                and e["context"].get("audit_action") == "security.authentication"
            ]
            assert len(auth_fail) == 1
            assert auth_fail[0]["context"]["audit_outcome"] == "failure"
            assert auth_fail[0]["context"]["audit_reason"] == "missing_credentials"

            rbac_denied = [
                e
                for e in entries
                if e.get("request_id") == "req-diag-403"
                and e["context"].get("audit_action") == "security.rbac"
            ]
            assert len(rbac_denied) == 1
            assert rbac_denied[0]["context"]["audit_outcome"] == "denied"
            assert rbac_denied[0]["context"]["audit_reason"] == "admin_required"
            assert rbac_denied[0]["context"]["actor_user_id"] == str(user_id)
        finally:
            _detach_audit_capture(audit_handler)


async def test_middleware_413_400_and_422_rejection_telemetry_and_counters(
    tmp_path: Path,
) -> None:
    async with _open_diag_app(tmp_path, max_request_body_bytes=1024) as (app, client, _):
        class _Input(BaseModel):
            count: int

        @app.post("/api/v1/_diag-validate")
        async def _validate(payload: _Input) -> dict[str, int]:
            return {"count": payload.count}

        # 1. Trigger 413 payload_too_large.
        resp_413 = await client.post(
            "/api/v1/_diag-validate",
            content=b"x" * 2048,
            headers={"Content-Type": "application/json"},
        )
        assert resp_413.status_code == 413

        # 2. Trigger 400 invalid_content_length.
        resp_400 = await client.post(
            "/api/v1/_diag-validate",
            content=b"{}",
            headers={"Content-Type": "application/json", "Content-Length": "bad"},
        )
        assert resp_400.status_code == 400

        # 3. Trigger 422 RequestValidationError.
        resp_422 = await client.post(
            "/api/v1/_diag-validate",
            json={"count": "RAW_VALIDATION_SECRET_MUST_NOT_LEAK"},
        )
        assert resp_422.status_code == 422

        snap = app.state.metrics.snapshot()
        assert snap.payload_too_large_413 == 1
        assert snap.invalid_content_length_400 == 1
        assert snap.validation_errors_422 == 1


async def test_warning_logs_scrub_uuid_path_segments_for_400_413_and_422(
    tmp_path: Path,
) -> None:
    async with _open_diag_app(tmp_path, max_request_body_bytes=1024) as (app, client, _):
        class _Input(BaseModel):
            count: int

        @app.post("/api/v1/_diag-items/{item_id}/action")
        async def _action(item_id: uuid.UUID, payload: _Input) -> dict[str, str | int]:
            return {"item_id": str(item_id), "count": payload.count}

        secret_uuid = str(uuid.uuid4())
        target_url = f"/api/v1/_diag-items/{secret_uuid}/action"

        log_stream = io.StringIO()
        handler = logging.StreamHandler(log_stream)
        handler.setLevel(logging.WARNING)
        handler.setFormatter(JsonLogFormatter())
        handler.addFilter(SecretRedactionFilter())

        mw_logger = logging.getLogger("nexa_ai.security.middleware")
        err_logger = logging.getLogger("nexa_ai.api.errors")
        mw_logger.addHandler(handler)
        err_logger.addHandler(handler)
        try:
            r413 = await client.post(
                target_url,
                content=b"x" * 2048,
                headers={"Content-Type": "application/json"},
            )
            assert r413.status_code == 413

            r400 = await client.post(
                target_url,
                content=b"{}",
                headers={"Content-Type": "application/json", "Content-Length": "not-a-number"},
            )
            assert r400.status_code == 400

            r422 = await client.post(target_url, json={"count": "invalid-int"})
            assert r422.status_code == 422

            raw_logs = log_stream.getvalue()
            assert secret_uuid not in raw_logs
            entries = _parse_json_lines(log_stream)
            logged_paths = [entry["context"].get("path") for entry in entries]
            assert logged_paths.count("/api/v1/_diag-items/:uuid/action") == 3
        finally:
            mw_logger.removeHandler(handler)
            err_logger.removeHandler(handler)


async def test_non_422_error_handler_logs_scrub_uuid_path_segments(tmp_path: Path) -> None:
    secret_uuid = str(uuid.uuid4())
    log_stream = io.StringIO()
    handler = logging.StreamHandler(log_stream)
    handler.setLevel(logging.WARNING)
    handler.setFormatter(JsonLogFormatter())
    handler.addFilter(SecretRedactionFilter())

    err_logger = logging.getLogger("nexa_ai.api.errors")
    err_logger.addHandler(handler)
    try:
        # 1. Exercise handle_nexa_error (404) and UnhandledExceptionMiddleware (500).
        async with _open_diag_app(tmp_path) as (app, client, _):
            @app.get("/api/v1/_diag-errors/{item_id}/not-found")
            async def _not_found(item_id: uuid.UUID) -> None:
                _ = item_id
                raise NotFoundError("Item not found.")

            @app.get("/api/v1/_diag-errors/{item_id}/crash")
            async def _crash(item_id: uuid.UUID) -> None:
                _ = item_id
                raise RuntimeError("unhandled boom")

            r404 = await client.get(f"/api/v1/_diag-errors/{secret_uuid}/not-found")
            assert r404.status_code == 404
            assert r404.json()["error"]["code"] == "not_found"

            r500 = await client.get(f"/api/v1/_diag-errors/{secret_uuid}/crash")
            assert r500.status_code == 500
            assert r500.json()["error"]["code"] == "internal_server_error"

        # 2. Exercise FastAPI handle_unexpected_error directly with a real Request scope.
        direct_app = FastAPI()
        register_exception_handlers(direct_app)
        unexpected_handler = direct_app.exception_handlers[Exception]
        direct_request = Request(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": f"/api/v1/_diag-direct/{secret_uuid}/crash",
                "raw_path": f"/api/v1/_diag-direct/{secret_uuid}/crash".encode("ascii"),
                "query_string": b"",
                "headers": [],
                "client": ("127.0.0.1", 12345),
                "server": ("testserver", 80),
                "state": {},
            }
        )
        direct_resp = await unexpected_handler(
            direct_request,
            RuntimeError("direct unhandled boom"),
        )
        assert direct_resp.status_code == 500
        assert json.loads(direct_resp.body)["error"]["code"] == "internal_server_error"

        raw_logs = log_stream.getvalue()
        assert secret_uuid not in raw_logs
        entries = _parse_json_lines(log_stream)
        logged_paths = [entry["context"].get("path") for entry in entries]
        assert "/api/v1/_diag-errors/:uuid/not-found" in logged_paths
        assert "/api/v1/_diag-errors/:uuid/crash" in logged_paths
        assert "/api/v1/_diag-direct/:uuid/crash" in logged_paths
    finally:
        err_logger.removeHandler(handler)
