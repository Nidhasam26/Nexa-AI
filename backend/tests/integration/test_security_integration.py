"""Phase 1.7 integration tests for middleware, correlation, redaction, and production config."""

from __future__ import annotations

import logging
import secrets
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import BaseModel, Field, SecretStr

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ConfigurationError
from nexa_ai.main import create_app

pytestmark = pytest.mark.integration

_EXPECTED_BASE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cache-Control": "no-store",
}


class _EchoBody(BaseModel):
    message: str = Field(min_length=1)


async def test_middleware_execution_order_across_success_rejections_and_errors(
    open_integration_app: Callable[..., Any],
) -> None:
    def _configure(app: FastAPI) -> None:
        @app.post("/api/v1/_it-sec-echo")
        async def _echo(payload: _EchoBody) -> dict[str, int]:
            return {"length": len(payload.message)}

        @app.get("/api/v1/_it-sec-boom")
        async def _boom() -> None:
            raise RuntimeError("Unexpected error with Bearer TOP_SECRET_500_TOKEN")

    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Sec-IT",
        env="testing",
        debug=False,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        max_request_body_bytes=1024,
    )

    async with open_integration_app(
        settings=settings,
        raise_app_exceptions=False,
        configure_app=_configure,
    ) as (_, client):
        # 1. Normal 200 response with CORS origin receives all security headers + X-Request-ID.
        ok = await client.post(
            "/api/v1/_it-sec-echo",
            json={"message": "hello"},
            headers={"Origin": "http://localhost:3000", "X-Request-ID": "req-mw-200"},
        )
        assert ok.status_code == 200
        assert ok.headers["X-Request-ID"] == "req-mw-200"
        assert ok.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"
        for header, expected in _EXPECTED_BASE_HEADERS.items():
            assert ok.headers[header] == expected

        # 2. TrustedHost rejects disallowed Host before routing, wrapped by SecurityHeaders.
        bad_host = await client.get(
            "/api/v1/health",
            headers={"Host": "untrusted.attacker.test", "X-Request-ID": "req-mw-host"},
        )
        assert bad_host.status_code == 400
        assert bad_host.headers["X-Request-ID"] == "req-mw-host"
        for header, expected in _EXPECTED_BASE_HEADERS.items():
            assert bad_host.headers[header] == expected

        # 3. RequestSizeLimit rejects oversized Content-Length and chunked stream with 413.
        big = await client.post(
            "/api/v1/_it-sec-echo",
            json={"message": "x" * 2048},
            headers={"Origin": "http://localhost:3000", "X-Request-ID": "req-mw-413"},
        )
        assert big.status_code == 413
        assert big.headers["X-Request-ID"] == "req-mw-413"
        assert big.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"
        assert big.json()["error"]["code"] == "payload_too_large"
        for header, expected in _EXPECTED_BASE_HEADERS.items():
            assert big.headers[header] == expected

        async def _chunked_oversized() -> AsyncIterator[bytes]:
            yield b'{"message":"'
            for _ in range(10):
                yield b"z" * 180
            yield b'"}'

        stream_413 = await client.post(
            "/api/v1/_it-sec-echo",
            content=_chunked_oversized(),
            headers={"Content-Type": "application/json", "X-Request-ID": "req-mw-stream"},
        )
        assert stream_413.status_code == 413
        assert stream_413.headers["X-Request-ID"] == "req-mw-stream"
        assert stream_413.json()["error"]["code"] == "payload_too_large"

        # 4. UnhandledExceptionMiddleware catches 500 inside CORS/SecurityHeaders/RequestContext.
        boom = await client.get(
            "/api/v1/_it-sec-boom",
            headers={"Origin": "http://localhost:3000", "X-Request-ID": "req-mw-500"},
        )
        assert boom.status_code == 500
        assert boom.headers["X-Request-ID"] == "req-mw-500"
        assert boom.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"
        assert boom.json()["error"]["code"] == "internal_server_error"
        assert boom.json()["request_id"] == "req-mw-500"
        assert "TOP_SECRET_500_TOKEN" not in boom.text
        for header, expected in _EXPECTED_BASE_HEADERS.items():
            assert boom.headers[header] == expected


async def test_request_id_correlates_response_json_logs_and_redacts_secrets(
    open_integration_app: Callable[..., Any],
    capture_logs: Callable[[], Any],
) -> None:
    route_logger = logging.getLogger("nexa_ai.integration.security_probe")
    bearer_secret = "LIVE_INTEGRATION_BEARER_SECRET_999"
    db_secret = "LIVE_INTEGRATION_DB_PASS_888"

    def _configure(app: FastAPI) -> None:
        @app.get("/api/v1/_it-log-probe")
        async def _log_probe() -> None:
            route_logger.info(
                "Calling downstream %s with Authorization: Bearer %s",
                f"postgresql+psycopg://nexa:{db_secret}@db.internal:5432/nexa",
                bearer_secret,
            )
            raise RuntimeError(f"Downstream rejected Bearer {bearer_secret}")

    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Log-IT",
        env="testing",
        log_level="INFO",
        log_format="json",
    )

    async with open_integration_app(
        settings=settings,
        raise_app_exceptions=False,
        configure_app=_configure,
    ) as (_, client):
        with capture_logs() as captured:
            resp = await client.get(
                "/api/v1/_it-log-probe",
                headers={"X-Request-ID": "req-log-corr-777"},
            )

    assert resp.status_code == 500
    assert resp.headers["X-Request-ID"] == "req-log-corr-777"
    assert resp.json()["request_id"] == "req-log-corr-777"
    assert bearer_secret not in resp.text
    assert db_secret not in resp.text

    # Every raw log line (including formatted exception traceback) must scrub secrets.
    assert len(captured.lines) >= 2
    for line in captured.lines:
        assert bearer_secret not in line
        assert db_secret not in line

    parsed = captured.json_entries()
    correlated = [entry for entry in parsed if entry.get("request_id") == "req-log-corr-777"]
    assert any(entry.get("logger") == "nexa_ai.api.access" for entry in correlated)
    assert any(entry.get("logger") == "nexa_ai.integration.security_probe" for entry in correlated)
    assert any("[REDACTED]" in str(entry.get("message", "")) for entry in correlated)


async def test_production_configuration_validation_and_runtime_hardening(
    open_integration_app: Callable[..., Any],
    live_postgres_settings: Settings,
) -> None:
    strong_secret = SecretStr(secrets.token_urlsafe(48))

    # 1. Invalid production settings fail fast before app creation completes.
    invalid_cases = [
        Settings(
            _env_file=None,
            env="production",
            secret_key=None,
            cors_origins="https://app.nexa.example",
            allowed_hosts="api.nexa.example",
        ),
        Settings(
            _env_file=None,
            env="production",
            secret_key=SecretStr("a" * 40),
            cors_origins="https://app.nexa.example",
            allowed_hosts="api.nexa.example",
        ),
        Settings(
            _env_file=None,
            env="production",
            secret_key=strong_secret,
            debug=True,
            cors_origins="https://app.nexa.example",
            allowed_hosts="api.nexa.example",
        ),
        Settings(
            _env_file=None,
            env="production",
            secret_key=strong_secret,
            db_echo=True,
            cors_origins="https://app.nexa.example",
            allowed_hosts="api.nexa.example",
        ),
        Settings(
            _env_file=None,
            env="production",
            secret_key=strong_secret,
            cors_origins="*",
            allowed_hosts="api.nexa.example",
        ),
        Settings(
            _env_file=None,
            env="production",
            secret_key=strong_secret,
            cors_origins="https://app.nexa.example",
            allowed_hosts="*",
        ),
    ]
    for bad_settings in invalid_cases:
        with pytest.raises(ConfigurationError):
            create_app(settings=bad_settings)

    # 2. Valid production app boots lifespan, hides docs, enforces hosts, and sends HSTS on HTTPS.
    prod_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Prod-IT",
        env="production",
        debug=False,
        db_echo=False,
        secret_key=strong_secret,
        database_url=live_postgres_settings.database_url,
        cors_origins="https://app.nexa.example",
        allowed_hosts="api.nexa.example",
        security_hsts_enabled=True,
        security_trust_proxy_proto=False,
    )

    async with open_integration_app(
        settings=prod_settings,
        base_url="https://api.nexa.example",
    ) as (prod_app, https_client):
        assert prod_app.state.lifecycle.state == "running"
        assert (await https_client.get("/docs")).status_code == 404
        assert (await https_client.get("/redoc")).status_code == 404
        assert (await https_client.get("/openapi.json")).status_code == 404

        https_health = await https_client.get("/api/v1/health")
        assert https_health.status_code == 200
        assert (
            https_health.headers["Strict-Transport-Security"]
            == "max-age=31536000; includeSubDomains"
        )

    async with open_integration_app(
        settings=prod_settings,
        base_url="http://api.nexa.example",
    ) as (_, http_client):
        spoofed = await http_client.get(
            "/api/v1/health",
            headers={"X-Forwarded-Proto": "https"},
        )
        assert spoofed.status_code == 200
        assert "Strict-Transport-Security" not in spoofed.headers
