"""Phase 1.7 integration tests for API contracts, health/readiness, CORS, and correlation IDs."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import BaseModel, SecretStr

from nexa_ai.core.config import Settings

pytestmark = pytest.mark.integration


class _StrictPayload(BaseModel):
    count: int


async def test_api_error_envelope_cors_and_request_id_consistency(
    open_integration_app: Callable[..., Any],
) -> None:
    def _configure(app: FastAPI) -> None:
        @app.post("/api/v1/_it-strict")
        async def _strict(payload: _StrictPayload) -> dict[str, int]:
            return {"count": payload.count}

    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Contracts-IT",
        env="testing",
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
    )

    async with open_integration_app(settings=settings, configure_app=_configure) as (_, client):
        # 1. CORS preflight allows configured origin and rejects unknown origin.
        preflight_ok = await client.options(
            "/api/v1/health",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-Request-ID",
            },
        )
        assert preflight_ok.status_code == 200
        assert preflight_ok.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"

        preflight_bad = await client.options(
            "/api/v1/health",
            headers={
                "Origin": "https://untrusted.example",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert preflight_bad.status_code == 400
        assert "Access-Control-Allow-Origin" not in preflight_bad.headers

        # 2. Successful endpoints expose X-Request-ID via CORS and sanitize unsafe request IDs.
        modules = await client.get(
            "/api/v1/system/modules",
            headers={
                "Origin": "http://localhost:3000",
                "X-Request-ID": "unsafe id <script>",
            },
        )
        assert modules.status_code == 200
        assert modules.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"
        assert "X-Request-ID" in modules.headers.get("Access-Control-Expose-Headers", "")
        assert modules.headers["X-Request-ID"] != "unsafe id <script>"
        assert len(modules.headers["X-Request-ID"]) == 36
        assert modules.json()["active_modules"] == 14
        assert modules.json()["total_modules"] == 14

        # 3. Consistent error envelopes across 404, 405, 422, and 503 with CORS + security headers.
        checks = [
            (
                await client.get(
                    "/api/v1/no-such-route",
                    headers={"Origin": "http://localhost:3000", "X-Request-ID": "req-err-404"},
                ),
                404,
                "not_found",
                "req-err-404",
            ),
            (
                await client.post(
                    "/api/v1/health",
                    headers={"Origin": "http://localhost:3000", "X-Request-ID": "req-err-405"},
                ),
                405,
                "method_not_allowed",
                "req-err-405",
            ),
            (
                await client.post(
                    "/api/v1/_it-strict",
                    json={"count": "not-an-int"},
                    headers={"Origin": "http://localhost:3000", "X-Request-ID": "req-err-422"},
                ),
                422,
                "request_validation_error",
                "req-err-422",
            ),
            (
                await client.get(
                    "/api/v1/health/ready",
                    headers={"Origin": "http://localhost:3000", "X-Request-ID": "req-err-503"},
                ),
                503,
                "service_unavailable",
                "req-err-503",
            ),
        ]

        for resp, expected_status, expected_code, expected_req_id in checks:
            assert resp.status_code == expected_status
            assert resp.headers["X-Request-ID"] == expected_req_id
            assert resp.headers["X-Content-Type-Options"] == "nosniff"
            assert resp.headers["X-Frame-Options"] == "DENY"
            assert resp.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"
            body = resp.json()
            assert body["request_id"] == expected_req_id
            assert body["error"]["code"] == expected_code
            assert isinstance(body["error"]["message"], str)
            assert "details" in body["error"]


async def test_health_and_readiness_unconfigured_and_unreachable_database_contracts(
    open_integration_app: Callable[..., Any],
) -> None:
    # 1. Unconfigured DB: health is ok (not_configured), readiness is 503.
    unconfigured = Settings(
        _env_file=None,
        app_name="Nexa-AI-Health-Unconf",
        env="testing",
        database_url=None,
    )
    async with open_integration_app(settings=unconfigured) as (_, client):
        live = await client.get("/api/v1/health/live")
        assert live.status_code == 200
        assert live.json()["status"] == "alive"

        health = await client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        components = {c["name"]: c for c in health.json()["components"]}
        assert components["postgresql"]["state"] == "not_configured"
        assert components["qdrant"]["state"] == "not_configured"

        ready = await client.get("/api/v1/health/ready")
        assert ready.status_code == 503
        assert ready.json()["error"]["details"]["database_state"] == "not_configured"

    # 2. Unreachable PostgreSQL: health is 200 degraded, readiness is 503 unhealthy, zero leaks.
    sentinel = "CONTRACT_UNREACHABLE_SECRET_456"
    unreachable = Settings(
        _env_file=None,
        app_name="Nexa-AI-Health-Down",
        env="testing",
        database_url=SecretStr(
            f"postgresql+psycopg://nexa:{sentinel}@127.0.0.1:59999/nexa_ai"
        ),
        db_connect_timeout=1,
    )
    async with open_integration_app(settings=unreachable) as (_, client):
        health = await client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["status"] == "degraded"
        components = {c["name"]: c for c in health.json()["components"]}
        assert components["postgresql"]["state"] == "unhealthy"
        assert sentinel not in health.text

        ready = await client.get("/api/v1/health/ready")
        assert ready.status_code == 503
        assert ready.json()["error"]["details"]["database_state"] == "unhealthy"
        assert sentinel not in ready.text


async def test_health_and_readiness_healthy_contract_on_live_postgres(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    pg_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Health-LivePG",
        env="testing",
        database_url=live_postgres_settings.database_url,
    )

    async with open_integration_app(settings=pg_settings) as (_, client):
        health = await client.get(
            "/api/v1/health",
            headers={"X-Request-ID": "req-live-health"},
        )
        assert health.status_code == 200
        assert health.headers["X-Request-ID"] == "req-live-health"
        assert health.json()["status"] == "ok"
        components = {c["name"]: c for c in health.json()["components"]}
        assert components["postgresql"]["state"] == "healthy"
        assert components["postgresql"]["latency_ms"] >= 0.0

        ready = await client.get(
            "/api/v1/health/ready",
            headers={"X-Request-ID": "req-live-ready"},
        )
        assert ready.status_code == 200
        assert ready.headers["X-Request-ID"] == "req-live-ready"
        assert ready.json()["status"] == "ready"
        assert ready.json()["database"]["state"] == "healthy"
        assert ready.json()["database"]["latency_ms"] >= 0.0
