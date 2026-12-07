"""API security tests for headers, HSTS, trusted hosts, CORS, payload caps, and redaction."""

import secrets
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel, Field, SecretStr

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import RateLimitError
from nexa_ai.main import create_app

pytestmark = pytest.mark.api


async def test_security_headers_present_and_hsts_absent_over_plain_http(
    async_client: httpx.AsyncClient,
) -> None:
    response = await async_client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert (
        response.headers["Permissions-Policy"]
        == "camera=(), microphone=(), geolocation=()"
    )
    assert response.headers["Cache-Control"] == "no-store"
    assert "Strict-Transport-Security" not in response.headers


async def test_hsts_only_sent_on_https_or_trusted_proxy() -> None:
    hsts_settings = Settings(
        _env_file=None,
        env="testing",
        security_hsts_enabled=True,
        security_hsts_max_age=31536000,
        security_trust_proxy_proto=False,
    )
    app = create_app(settings=hsts_settings)

    # Plain HTTP (even with spoofed X-Forwarded-Proto) must NOT emit HSTS.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as http_client:
        plain_resp = await http_client.get(
            "/api/v1/health",
            headers={"X-Forwarded-Proto": "https"},
        )
        assert plain_resp.status_code == 200
        assert "Strict-Transport-Security" not in plain_resp.headers

    # Native HTTPS scheme emits HSTS.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://testserver",
    ) as https_client:
        https_resp = await https_client.get("/api/v1/health")
        assert https_resp.status_code == 200
        assert (
            https_resp.headers["Strict-Transport-Security"]
            == "max-age=31536000; includeSubDomains"
        )

    # Opt-in trusted proxy mode honors X-Forwarded-Proto: https.
    proxy_app = create_app(
        settings=Settings(
            _env_file=None,
            env="testing",
            security_hsts_enabled=True,
            security_trust_proxy_proto=True,
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=proxy_app),
        base_url="http://testserver",
    ) as proxy_client:
        proxied_resp = await proxy_client.get(
            "/api/v1/health",
            headers={"X-Forwarded-Proto": "https"},
        )
        assert proxied_resp.status_code == 200
        assert "max-age=31536000" in proxied_resp.headers["Strict-Transport-Security"]


async def test_trusted_host_rejects_disallowed_host_headers(
    async_client: httpx.AsyncClient,
) -> None:
    allowed = await async_client.get("/api/v1/health", headers={"Host": "testserver"})
    assert allowed.status_code == 200

    blocked = await async_client.get(
        "/api/v1/health",
        headers={"Host": "evil.attacker.example", "X-Request-ID": "trace-bad-host"},
    )
    assert blocked.status_code == 400
    assert blocked.headers["X-Request-ID"] == "trace-bad-host"
    assert blocked.headers["X-Content-Type-Options"] == "nosniff"


async def test_cors_allows_configured_origin_and_blocks_unknown_origin(
    async_client: httpx.AsyncClient,
) -> None:
    allowed = await async_client.options(
        "/api/v1/health",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "X-Request-ID",
        },
    )
    assert allowed.status_code == 200
    assert allowed.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"

    disallowed = await async_client.options(
        "/api/v1/health",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert disallowed.status_code == 400
    assert "Access-Control-Allow-Origin" not in disallowed.headers


async def test_request_size_limit_enforces_content_length_and_streaming() -> None:
    app = create_app(
        settings=Settings(
            _env_file=None,
            env="testing",
            max_request_body_bytes=1024,
        )
    )

    class _EchoPayload(BaseModel):
        text: str = Field(min_length=1)

    @app.post("/api/v1/_test-echo")
    async def _echo(payload: _EchoPayload) -> dict[str, int]:
        return {"length": len(payload.text)}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        # Small payload succeeds.
        ok_resp = await client.post("/api/v1/_test-echo", json={"text": "hello"})
        assert ok_resp.status_code == 200
        assert ok_resp.json() == {"length": 5}

        # Oversized payload rejected with 413 + structured envelope + security headers.
        big_resp = await client.post(
            "/api/v1/_test-echo",
            json={"text": "x" * 2048},
            headers={"X-Request-ID": "trace-too-big"},
        )
        assert big_resp.status_code == 413
        assert big_resp.headers["X-Request-ID"] == "trace-too-big"
        assert big_resp.headers["X-Content-Type-Options"] == "nosniff"
        body = big_resp.json()
        assert body["error"]["code"] == "payload_too_large"
        assert body["error"]["details"]["max_body_bytes"] == 1024
        assert body["request_id"] == "trace-too-big"

        # Malformed Content-Length header rejected with 400.
        bad_len = await client.post(
            "/api/v1/_test-echo",
            content=b"{}",
            headers={"Content-Type": "application/json", "Content-Length": "not-a-number"},
        )
        assert bad_len.status_code == 400
        assert bad_len.json()["error"]["code"] == "invalid_content_length"

        # Streamed payload without Content-Length exceeding limit rejected with 413.
        async def _oversized_stream() -> AsyncIterator[bytes]:
            yield b'{"text":"'
            for _ in range(10):
                yield b"a" * 200
            yield b'"}'

        stream_resp = await client.post(
            "/api/v1/_test-echo",
            content=_oversized_stream(),
            headers={"Content-Type": "application/json"},
        )
        assert stream_resp.status_code == 413
        assert stream_resp.json()["error"]["code"] == "payload_too_large"


async def test_validation_error_does_not_echo_raw_secret_input(
    app: FastAPI,
    async_client: httpx.AsyncClient,
) -> None:
    class _SecretInput(BaseModel):
        count: int

    @app.post("/api/v1/_test-validate")
    async def _validate(payload: _SecretInput) -> dict[str, int]:
        return {"count": payload.count}

    sentinel = "RAW_SECRET_VALUE_MUST_NOT_BE_ECHOED"
    response = await async_client.post(
        "/api/v1/_test-validate",
        json={"count": sentinel},
    )
    assert response.status_code == 422
    assert sentinel not in response.text
    body = response.json()
    assert body["error"]["code"] == "request_validation_error"
    assert body["error"]["details"][0]["loc"] == ["body", "count"]


async def test_production_app_disables_openapi_docs_by_default() -> None:
    prod_app = create_app(
        settings=Settings(
            _env_file=None,
            env="production",
            debug=False,
            db_echo=False,
            database_url="postgresql+psycopg://nexa:secret@127.0.0.1:5432/nexa_ai",
            security_hsts_enabled=True,
            secret_key=SecretStr(secrets.token_urlsafe(48)),
            cors_origins="https://app.nexa.example",
            allowed_hosts="api.nexa.example",
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=prod_app),
        base_url="https://api.nexa.example",
    ) as client:
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/redoc")).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 404
        health = await client.get("/api/v1/health")
        assert health.status_code == 200
        assert "max-age=31536000" in health.headers["Strict-Transport-Security"]


async def test_rate_limit_error_handler_emits_429_and_retry_after_header() -> None:
    app = create_app(
        settings=Settings(
            _env_file=None,
            env="testing",
            allowed_hosts="testserver",
        )
    )

    @app.get("/api/v1/_test-rate-limit")
    async def _trigger_rate_limit() -> None:
        raise RateLimitError(
            "Too many requests. Please try again later.",
            retry_after_seconds=42,
        )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get(
            "/api/v1/_test-rate-limit",
            headers={"X-Request-ID": "trace-rate-limit"},
        )
        assert resp.status_code == 429
        assert resp.headers["Retry-After"] == "42"
        assert resp.headers["X-Request-ID"] == "trace-rate-limit"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        body = resp.json()
        assert body["error"]["code"] == "rate_limited"
        assert body["request_id"] == "trace-rate-limit"


async def test_error_responses_including_500_receive_security_headers_cors_and_redaction() -> None:
    app = create_app(
        settings=Settings(
            _env_file=None,
            env="testing",
            debug=False,
            cors_origins="http://localhost:3000",
            allowed_hosts="testserver",
        )
    )

    @app.get("/api/v1/_test-unhandled-500")
    async def _raise_unhandled() -> None:
        raise RuntimeError("Upstream failed with Bearer UNHANDLED_500_SECRET")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        # 404 error receives all baseline security headers and X-Request-ID.
        resp_404 = await client.get(
            "/api/v1/nonexistent-security-check",
            headers={"X-Request-ID": "trace-sec-404"},
        )
        assert resp_404.status_code == 404
        assert resp_404.headers["X-Request-ID"] == "trace-sec-404"
        assert resp_404.headers["X-Content-Type-Options"] == "nosniff"
        assert resp_404.headers["X-Frame-Options"] == "DENY"
        assert resp_404.headers["Cache-Control"] == "no-store"

        # 500 unhandled exception also flows through CORS, SecurityHeaders, and RequestContext.
        resp_500 = await client.get(
            "/api/v1/_test-unhandled-500",
            headers={
                "Origin": "http://localhost:3000",
                "X-Request-ID": "trace-sec-500",
            },
        )
        assert resp_500.status_code == 500
        assert resp_500.headers["X-Request-ID"] == "trace-sec-500"
        assert resp_500.headers["X-Content-Type-Options"] == "nosniff"
        assert resp_500.headers["X-Frame-Options"] == "DENY"
        assert resp_500.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert resp_500.headers["Cache-Control"] == "no-store"
        assert resp_500.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"
        assert "UNHANDLED_500_SECRET" not in resp_500.text
        body = resp_500.json()
        assert body["error"]["code"] == "internal_server_error"
        assert body["request_id"] == "trace-sec-500"
