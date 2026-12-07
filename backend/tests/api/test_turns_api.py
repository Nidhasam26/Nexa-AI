"""API tests for Phase 2.2 POST /api/v1/conversations/{id}/turns endpoint."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import event

from nexa_ai.core.config import Settings
from nexa_ai.core.logging import JsonLogFormatter
from nexa_ai.core.orm import Base
from nexa_ai.inference import (
    GeminiInferenceProvider,
    InferenceRequest,
    MockInferenceProvider,
)
from nexa_ai.main import create_app
from nexa_ai.security import SecretRedactionFilter

pytestmark = pytest.mark.api

_TEST_PW = "Turns-API-Strong-Pass-2026!"


@asynccontextmanager
async def _open_turns_app(
    tmp_path: Path,
    *,
    inference_provider_setting: str = "mock",
    max_output_tokens: int = 512,
    system_prompt: str | None = "You are Nexa-AI.",
    **settings_overrides: Any,
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    db_file = tmp_path / f"phase22_turns_api_{uuid.uuid4().hex[:8]}.db"
    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Turns-API-Test",
        env="testing",
        debug=False,
        database_url=SecretStr(f"sqlite+pysqlite:///{db_file.as_posix()}"),
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        inference_provider=inference_provider_setting,  # type: ignore[arg-type]
        inference_max_output_tokens=max_output_tokens,
        inference_system_prompt=system_prompt,
        **settings_overrides,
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
        yield app, client


async def _register(
    client: httpx.AsyncClient,
    *,
    email: str,
    display_name: str,
) -> tuple[str, dict[str, str]]:
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "display_name": display_name, "password": _TEST_PW},
    )
    assert resp.status_code == 201
    body = resp.json()
    return str(body["user"]["id"]), {"Authorization": f"Bearer {body['access_token']}"}


async def test_turns_happy_path_auth_ownership_and_disallowed_model_override(
    tmp_path: Path,
) -> None:
    async with _open_turns_app(tmp_path) as (app, client):
        # 1. Unauthenticated turn rejected with 401.
        unauth = await client.post(
            f"/api/v1/conversations/{uuid.uuid4()}/turns",
            json={"content": "Hello"},
        )
        assert unauth.status_code == 401

        alice_id, alice_headers = await _register(
            client,
            email="alice-turns@example.com",
            display_name="Alice",
        )
        _, bob_headers = await _register(
            client,
            email="bob-turns@example.com",
            display_name="Bob",
        )

        convo = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "AI Turn Thread"},
                headers=alice_headers,
            )
        ).json()
        cid = convo["id"]

        # 2. Client-supplied model or role overrides strictly rejected (422).
        for bad_payload in (
            {"content": "Hello", "model": "gemini-2.5-pro"},
            {"content": "Hello", "role": "assistant"},
            {"content": "Hello", "max_output_tokens": 999},  # > configured cap 512
        ):
            bad = await client.post(
                f"/api/v1/conversations/{cid}/turns",
                json=bad_payload,
                headers=alice_headers,
            )
            assert bad.status_code == 422

        # 3. Cross-user turn attempt returns 404 anti-enumeration.
        cross = await client.post(
            f"/api/v1/conversations/{cid}/turns",
            json={"content": "Sneaky turn"},
            headers=bob_headers,
        )
        assert cross.status_code == 404

        # 4. Valid turn returns 201 with user + assistant messages and token usage.
        turn_resp = await client.post(
            f"/api/v1/conversations/{cid}/turns",
            json={"content": "What is modular architecture?", "temperature": 0.2},
            headers={**alice_headers, "X-Request-ID": "req-turn-001"},
        )
        assert turn_resp.status_code == 201
        assert turn_resp.headers["X-Request-ID"] == "req-turn-001"
        body = turn_resp.json()
        assert body["conversation_id"] == cid
        assert body["provider"] == "mock"
        assert body["model"] == "nexa-mock-v1"
        assert body["finish_reason"] == "stop"
        assert body["usage"]["total_tokens"] > 0
        assert body["user_message"]["role"] == "user"
        assert body["user_message"]["sender_user_id"] == alice_id
        assert body["user_message"]["sequence_number"] == 1
        assert body["assistant_message"]["role"] == "assistant"
        assert body["assistant_message"]["sender_user_id"] is None
        assert body["assistant_message"]["sequence_number"] == 2
        assert body["assistant_message"]["metadata"]["provider"] == "mock"

        # 5. Archived conversation rejects turns with 409.
        assert (
            await client.post(f"/api/v1/conversations/{cid}/archive", headers=alice_headers)
        ).status_code == 200
        archived_turn = await client.post(
            f"/api/v1/conversations/{cid}/turns",
            json={"content": "Cannot turn archived"},
            headers=alice_headers,
        )
        assert archived_turn.status_code == 409

        # Lifespan shutdown will close the inference provider cleanly via generic hooks.
        mock_provider = app.state.inference_provider
        assert isinstance(mock_provider, MockInferenceProvider)
        assert mock_provider.is_closed is False

    assert mock_provider.is_closed is True


async def test_turns_unconfigured_provider_returns_503_without_writing_user_message(
    tmp_path: Path,
) -> None:
    async with _open_turns_app(tmp_path, inference_provider_setting="none") as (_, client):
        _, headers = await _register(
            client,
            email="none-prov@example.com",
            display_name="None Provider",
        )
        cid = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "No Provider Thread"},
                headers=headers,
            )
        ).json()["id"]

        resp = await client.post(
            f"/api/v1/conversations/{cid}/turns",
            json={"content": "Should fail before DB write"},
            headers=headers,
        )
        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "service_unavailable"

        # Confirm zero messages were written before 503.
        msgs = await client.get(f"/api/v1/conversations/{cid}/messages", headers=headers)
        assert msgs.status_code == 200 and msgs.json()["total"] == 0


async def test_turns_error_mapping_concurrency_guard_and_log_privacy(tmp_path: Path) -> None:
    secret_gemini_key = "AIzaSyLogPrivacyTestKey_987654321"
    secret_prompt = "SUPER_PRIVATE_PROMPT_DO_NOT_LOG"
    secret_reply = "SUPER_PRIVATE_COMPLETION_DO_NOT_LOG"

    async with _open_turns_app(tmp_path, inference_provider_setting="mock") as (app, client):
        _, headers = await _register(
            client,
            email="errors-turns@example.com",
            display_name="Errors Tester",
        )
        cid = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "Errors & Privacy"},
                headers=headers,
            )
        ).json()["id"]

        # 1. Provider error status codes & upstream throttling distinction.
        mock_provider: MockInferenceProvider = app.state.inference_provider
        expectations = [
            ("timeout", 504, "inference_timeout"),
            ("auth", 502, "inference_provider_auth_error"),
            ("rate_limit", 503, "inference_provider_rate_limited"),
            ("unavailable", 503, "inference_unavailable"),
            ("malformed", 502, "inference_invalid_response"),
            ("empty", 502, "inference_invalid_response"),
        ]
        for idx, (mode, expected_status, expected_code) in enumerate(expectations, start=1):
            mock_provider.set_failure_mode(mode)  # type: ignore[arg-type]
            resp = await client.post(
                f"/api/v1/conversations/{cid}/turns",
                json={"content": f"Attempt {idx} ({mode})"},
                headers=headers,
            )
            assert resp.status_code == expected_status
            assert resp.json()["error"]["code"] == expected_code
            assert "WWW-Authenticate" not in resp.headers
            if mode == "rate_limit":
                assert resp.json()["error"]["details"]["upstream_throttled"] is True

        # Every failed turn preserved its user message and created zero assistant messages.
        msgs = (
            await client.get(f"/api/v1/conversations/{cid}/messages", headers=headers)
        ).json()
        assert msgs["total"] == len(expectations)
        assert all(m["role"] == "user" for m in msgs["items"])

        # 2. In-process per-conversation active-turn guard rejects overlapping HTTP turn with 409.
        entered = asyncio.Event()
        release = asyncio.Event()

        class _SlowProvider(MockInferenceProvider):
            async def generate(self, request: InferenceRequest) -> Any:
                entered.set()
                await release.wait()
                return await super().generate(request)

        app.state.inference_provider = _SlowProvider()
        t1 = asyncio.create_task(
            client.post(
                f"/api/v1/conversations/{cid}/turns",
                json={"content": "In-flight HTTP turn"},
                headers=headers,
            )
        )
        await entered.wait()
        overlap = await client.post(
            f"/api/v1/conversations/{cid}/turns",
            json={"content": "Overlapping HTTP turn"},
            headers=headers,
        )
        assert overlap.status_code == 409
        assert overlap.json()["error"]["code"] == "conflict"

        release.set()
        r1 = await t1
        assert r1.status_code == 201

        # 3. Gemini MockTransport + captured JSON logs prove zero prompt/completion/key leakage.
        log_stream = io.StringIO()
        capture_handler = logging.StreamHandler(log_stream)
        capture_handler.setFormatter(JsonLogFormatter())
        capture_handler.addFilter(SecretRedactionFilter())
        root_logger = logging.getLogger()
        root_logger.addHandler(capture_handler)

        def _gemini_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                status_code=200,
                json={
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {"role": "model", "parts": [{"text": secret_reply}]},
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 8,
                        "candidatesTokenCount": 4,
                        "totalTokenCount": 12,
                    },
                },
            )

        try:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(_gemini_handler)
            ) as mock_http:
                app.state.inference_provider = GeminiInferenceProvider(
                    api_key=secret_gemini_key,
                    http_client=mock_http,
                )
                ok = await client.post(
                    f"/api/v1/conversations/{cid}/turns",
                    json={"content": secret_prompt},
                    headers=headers,
                )
                assert ok.status_code == 201
                assert ok.json()["assistant_message"]["content"] == secret_reply
        finally:
            root_logger.removeHandler(capture_handler)

        raw_logs = log_stream.getvalue()
        assert secret_gemini_key not in raw_logs
        assert secret_prompt not in raw_logs
        assert secret_reply not in raw_logs
        # Confirm logs are valid JSON lines.
        for line in raw_logs.strip().splitlines():
            assert isinstance(json.loads(line), dict)


def test_communication_module_has_no_dependency_on_inference() -> None:
    """Guardrail verifying `communication` never imports `nexa_ai.inference`."""
    comm_dir = Path(__file__).resolve().parents[2] / "src" / "nexa_ai" / "communication"
    for py_file in comm_dir.glob("*.py"):
        source = py_file.read_text(encoding="utf-8")
        assert "nexa_ai.inference" not in source
        assert "from ..inference" not in source


async def test_turns_rate_limit_and_concurrency_caps_preserve_upstream_503(
    tmp_path: Path,
) -> None:
    # 1. Per-user sliding-window turn rate limit -> 429 + Retry-After before DB writes.
    async with _open_turns_app(
        tmp_path,
        rate_limit_turns_requests=2,
        rate_limit_turns_window_seconds=60,
    ) as (_, client):
        _, headers = await _register(
            client,
            email="turn-rl@example.com",
            display_name="Turn RL",
        )
        cid = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "Turn RL Thread"},
                headers=headers,
            )
        ).json()["id"]

        for i in range(2):
            ok = await client.post(
                f"/api/v1/conversations/{cid}/turns",
                json={"content": f"Turn {i}"},
                headers=headers,
            )
            assert ok.status_code == 201

        throttled = await client.post(
            f"/api/v1/conversations/{cid}/turns",
            json={"content": "Turn 3 should be rate-limited"},
            headers=headers,
        )
        assert throttled.status_code == 429
        assert int(throttled.headers["Retry-After"]) >= 1
        assert throttled.json()["error"]["code"] == "rate_limited"
        # No 3rd user message written when throttled at route boundary.
        msgs = (await client.get(f"/api/v1/conversations/{cid}/messages", headers=headers)).json()
        assert msgs["total"] == 4

    # 2. Per-user and global concurrent turn caps -> 429 + Retry-After: 5; same-convo stays 409.
    async with _open_turns_app(
        tmp_path,
        inference_max_concurrent_turns_per_user=1,
        inference_max_concurrent_turns_global=2,
        rate_limit_turns_requests=50,
    ) as (app, client):
        _, alice_headers = await _register(client, email="cap-a@example.com", display_name="A")
        _, bob_headers = await _register(client, email="cap-b@example.com", display_name="B")
        _, charlie_headers = await _register(client, email="cap-c@example.com", display_name="C")

        a1 = (
            await client.post(
                "/api/v1/conversations", json={"title": "A1"}, headers=alice_headers
            )
        ).json()["id"]
        a2 = (
            await client.post(
                "/api/v1/conversations", json={"title": "A2"}, headers=alice_headers
            )
        ).json()["id"]
        b1 = (
            await client.post(
                "/api/v1/conversations", json={"title": "B1"}, headers=bob_headers
            )
        ).json()["id"]
        c1 = (
            await client.post(
                "/api/v1/conversations", json={"title": "C1"}, headers=charlie_headers
            )
        ).json()["id"]

        entered_count = 0
        two_entered = asyncio.Event()
        first_entered = asyncio.Event()
        release = asyncio.Event()

        class _GatedProvider(MockInferenceProvider):
            async def generate(self, request: InferenceRequest) -> Any:
                nonlocal entered_count
                entered_count += 1
                first_entered.set()
                if entered_count >= 2:
                    two_entered.set()
                await release.wait()
                return await super().generate(request)

        app.state.inference_provider = _GatedProvider()

        t_a1 = asyncio.create_task(
            client.post(
                f"/api/v1/conversations/{a1}/turns",
                json={"content": "Alice 1"},
                headers=alice_headers,
            )
        )
        await first_entered.wait()

        # Alice's 2nd conversation hits per-user cap (1) -> 429 + Retry-After: 5.
        user_cap = await client.post(
            f"/api/v1/conversations/{a2}/turns",
            json={"content": "Alice 2"},
            headers=alice_headers,
        )
        assert user_cap.status_code == 429
        assert user_cap.headers["Retry-After"] == "5"
        assert user_cap.json()["error"]["code"] == "concurrent_turn_limit_exceeded"

        # Bob occupies the 2nd global slot.
        t_b1 = asyncio.create_task(
            client.post(
                f"/api/v1/conversations/{b1}/turns",
                json={"content": "Bob 1"},
                headers=bob_headers,
            )
        )
        await two_entered.wait()

        # Charlie hits global cap (2) -> 429 + Retry-After: 5.
        global_cap = await client.post(
            f"/api/v1/conversations/{c1}/turns",
            json={"content": "Charlie 1"},
            headers=charlie_headers,
        )
        assert global_cap.status_code == 429
        assert global_cap.headers["Retry-After"] == "5"

        release.set()
        assert (await t_a1).status_code == 201
        assert (await t_b1).status_code == 201
        assert app.state.active_turn_guard.active_count == 0

        # Upstream Gemini rate limit still maps to 503 (never confused with local 429).
        upstream_rl = MockInferenceProvider()
        upstream_rl.set_failure_mode("rate_limit")
        app.state.inference_provider = upstream_rl
        resp_503 = await client.post(
            f"/api/v1/conversations/{c1}/turns",
            json={"content": "Upstream 429 check"},
            headers=charlie_headers,
        )
        assert resp_503.status_code == 503
        assert resp_503.json()["error"]["code"] == "inference_provider_rate_limited"

        # Phase 2.5b: verify bounded turn & concurrency throttle metrics recorded cleanly.
        snap = app.state.metrics.snapshot()
        assert snap.turns_completed == 2
        assert snap.turns_failed == 1
        assert snap.throttle_events["concurrent_turn_limit_per_user"] == 1
        assert snap.throttle_events["concurrent_turn_limit_global"] == 1
        assert snap.audit_events["security.concurrency_limit:throttled"] == 2
