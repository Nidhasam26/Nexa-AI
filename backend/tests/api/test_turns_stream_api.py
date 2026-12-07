"""API tests for Phase 2.3 SSE streaming turns, cancellation, shutdown, and privacy."""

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
    InferenceStreamDelta,
    MockInferenceProvider,
)
from nexa_ai.main import create_app
from nexa_ai.security import SecretRedactionFilter

pytestmark = pytest.mark.api

_TEST_PW = "Stream-API-Strong-Pass-2026!"


def _parse_sse_frames(raw_text: str) -> tuple[list[tuple[str, dict[str, Any]]], int]:
    """Parse SSE text into ordered (event_name, json_data) frames plus heartbeat count."""
    events: list[tuple[str, dict[str, Any]]] = []
    heartbeats = 0
    for block in raw_text.split("\n\n"):
        stripped = block.strip()
        if not stripped:
            continue
        if stripped.startswith(":"):
            heartbeats += 1
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in stripped.splitlines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip(" "))
        if data_lines:
            events.append((event_name, json.loads("\n".join(data_lines))))
    return events, heartbeats


@asynccontextmanager
async def _open_stream_app(
    tmp_path: Path,
    *,
    inference_provider_setting: str = "mock",
    heartbeat_seconds: float = 15.0,
    **settings_overrides: Any,
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    db_file = tmp_path / f"phase23_stream_api_{uuid.uuid4().hex[:8]}.db"
    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Stream-API-Test",
        env="testing",
        debug=False,
        database_url=SecretStr(f"sqlite+pysqlite:///{db_file.as_posix()}"),
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        inference_provider=inference_provider_setting,  # type: ignore[arg-type]
        inference_stream_heartbeat_seconds=heartbeat_seconds,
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


async def test_turns_stream_happy_path_headers_ordered_events_and_heartbeats(
    tmp_path: Path,
) -> None:
    async with _open_stream_app(tmp_path, heartbeat_seconds=0.05) as (app, client):
        alice_id, headers = await _register(
            client,
            email="sse-happy@example.com",
            display_name="SSE Happy",
        )
        cid = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "SSE Happy Thread"},
                headers=headers,
            )
        ).json()["id"]

        provider: MockInferenceProvider = app.state.inference_provider
        provider.set_delay(0.12, chunk_delay_seconds=0.0)

        resp = await client.post(
            f"/api/v1/conversations/{cid}/turns/stream",
            json={"content": "Stream hello world"},
            headers={**headers, "X-Request-ID": "req-sse-001"},
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert "no-cache" in resp.headers["cache-control"]
        assert "no-store" in resp.headers["cache-control"]
        assert resp.headers["x-accel-buffering"] == "no"
        assert resp.headers["x-request-id"] == "req-sse-001"

        events, heartbeats = _parse_sse_frames(resp.text)
        assert heartbeats >= 1
        assert events[0][0] == "turn.started"
        assert events[0][1]["request_id"] == "req-sse-001"
        assert events[0][1]["user_message"]["sequence_number"] == 1
        assert events[0][1]["user_message"]["sender_user_id"] == alice_id

        delta_events = [data for name, data in events if name == "message.delta"]
        assert len(delta_events) >= 2
        assert [d["index"] for d in delta_events] == list(range(len(delta_events)))

        assert events[-1][0] == "turn.completed"
        completed = events[-1][1]
        assert completed["assistant_message"]["sequence_number"] == 2
        assert completed["assistant_message"]["sender_user_id"] is None
        assert completed["assistant_message"]["metadata"]["streamed"] is True
        assert (
            "".join(d["delta"] for d in delta_events)
            == completed["assistant_message"]["content"]
        )

        # Existing non-streaming endpoint remains 100% intact.
        provider.set_delay(0.0)
        non_stream = await client.post(
            f"/api/v1/conversations/{cid}/turns",
            json={"content": "Follow up non-streaming"},
            headers=headers,
        )
        assert non_stream.status_code == 201
        assert non_stream.json()["assistant_message"]["sequence_number"] == 4


async def test_turns_stream_pre_stream_errors_and_cross_user_anti_enumeration(
    tmp_path: Path,
) -> None:
    # Unconfigured provider returns 503 JSON before writing user message.
    async with _open_stream_app(tmp_path, inference_provider_setting="none") as (_, client):
        _, headers = await _register(
            client,
            email="sse-none@example.com",
            display_name="None",
        )
        cid = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "Unconfigured SSE"},
                headers=headers,
            )
        ).json()["id"]
        resp = await client.post(
            f"/api/v1/conversations/{cid}/turns/stream",
            json={"content": "Should fail 503"},
            headers=headers,
        )
        assert resp.status_code == 503
        assert (
            await client.get(f"/api/v1/conversations/{cid}/messages", headers=headers)
        ).json()["total"] == 0

    async with _open_stream_app(tmp_path, inference_provider_setting="mock") as (app, client):
        # Unauthenticated -> 401.
        assert (
            await client.post(
                f"/api/v1/conversations/{uuid.uuid4()}/turns/stream",
                json={"content": "Unauth"},
            )
        ).status_code == 401

        _, alice_headers = await _register(
            client,
            email="sse-alice@example.com",
            display_name="Alice",
        )
        _, bob_headers = await _register(
            client,
            email="sse-bob@example.com",
            display_name="Bob",
        )
        cid = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "Ownership SSE"},
                headers=alice_headers,
            )
        ).json()["id"]

        # Disallowed client model override -> 422 before stream starts.
        assert (
            await client.post(
                f"/api/v1/conversations/{cid}/turns/stream",
                json={"content": "Bad model", "model": "gemini-2.5-pro"},
                headers=alice_headers,
            )
        ).status_code == 422

        # While Alice has an active stream on `cid`:
        # - Alice's overlapping turn gets 409 Conflict.
        # - Bob's probe on `cid` STILL gets 404 Not Found (zero anti-enumeration leak!).
        entered = asyncio.Event()
        release = asyncio.Event()

        class _GatedProvider(MockInferenceProvider):
            async def stream(
                self,
                request: InferenceRequest,
            ) -> AsyncIterator[InferenceStreamDelta]:
                yield InferenceStreamDelta(text="hi ")
                entered.set()
                await release.wait()
                yield InferenceStreamDelta(text="there", finish_reason="stop")

        app.state.inference_provider = _GatedProvider()

        async def _consume_alice() -> httpx.Response:
            return await client.post(
                f"/api/v1/conversations/{cid}/turns/stream",
                json={"content": "Active Alice turn"},
                headers=alice_headers,
            )

        alice_task = asyncio.create_task(_consume_alice())
        await entered.wait()

        alice_overlap = await client.post(
            f"/api/v1/conversations/{cid}/turns/stream",
            json={"content": "Alice overlap"},
            headers=alice_headers,
        )
        assert alice_overlap.status_code == 409

        bob_probe = await client.post(
            f"/api/v1/conversations/{cid}/turns/stream",
            json={"content": "Bob probe"},
            headers=bob_headers,
        )
        assert bob_probe.status_code == 404

        release.set()
        done_resp = await alice_task
        assert done_resp.status_code == 200


async def test_turns_stream_cancel_endpoint_and_shutdown_hook_order(tmp_path: Path) -> None:
    async with _open_stream_app(tmp_path, inference_provider_setting="mock") as (app, client):
        _, headers = await _register(
            client,
            email="sse-cancel@example.com",
            display_name="Cancel User",
        )
        cid = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "Cancel API"},
                headers=headers,
            )
        ).json()["id"]

        # Cancelling when no active turn exists -> 404.
        assert (
            await client.post(f"/api/v1/conversations/{cid}/turns/cancel", headers=headers)
        ).status_code == 404

        entered = asyncio.Event()

        class _WaitForeverProvider(MockInferenceProvider):
            async def stream(
                self,
                request: InferenceRequest,
            ) -> AsyncIterator[InferenceStreamDelta]:
                try:
                    yield InferenceStreamDelta(text="partial ")
                    entered.set()
                    await asyncio.sleep(30.0)
                except asyncio.CancelledError:
                    self._cancelled_streams += 1
                    raise

        wait_provider = _WaitForeverProvider()
        app.state.inference_provider = wait_provider

        stream_task = asyncio.create_task(
            client.post(
                f"/api/v1/conversations/{cid}/turns/stream",
                json={"content": "Will be cancelled via API"},
                headers={**headers, "X-Request-ID": "req-cancel-001"},
            )
        )
        await entered.wait()

        cancel_resp = await client.post(
            f"/api/v1/conversations/{cid}/turns/cancel",
            headers=headers,
        )
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["status"] == "cancellation_requested"

        sse_resp = await stream_task
        assert sse_resp.status_code == 200
        events, _ = _parse_sse_frames(sse_resp.text)
        assert events[-1][0] == "turn.cancelled"
        assert events[-1][1]["reason"] == "user_cancelled"
        assert wait_provider.cancelled_streams == 1
        assert app.state.active_turn_guard.active_count == 0

        # User message preserved; zero assistant rows persisted.
        msgs = (
            await client.get(f"/api/v1/conversations/{cid}/messages", headers=headers)
        ).json()
        assert msgs["total"] == 1 and msgs["items"][0]["role"] == "user"

        # Verify shutdown hook order: active_turns runs BEFORE inference_provider.aclose.
        shutdown_order: list[str] = []
        orig_cancel = app.state.active_turn_guard.cancel_all_for_shutdown

        async def _spy_cancel() -> int:
            shutdown_order.append("active_turns")
            return await orig_cancel()

        orig_close = app.state.inference_provider.aclose

        async def _spy_close() -> None:
            shutdown_order.append("inference_provider")
            await orig_close()

        app.state.lifecycle._shutdown_hooks = (
            ("active_turns", _spy_cancel),
            ("inference_provider", _spy_close),
        )

    assert shutdown_order == ["active_turns", "inference_provider"]


async def test_turns_stream_gemini_mock_transport_and_log_privacy(tmp_path: Path) -> None:
    secret_key = "AIzaSyStreamPrivacyKey_999"
    secret_prompt = "PRIVATE_SSE_PROMPT_DO_NOT_LOG"
    secret_delta = "PRIVATE_SSE_DELTA_DO_NOT_LOG"

    async with _open_stream_app(tmp_path, inference_provider_setting="mock") as (app, client):
        _, headers = await _register(
            client,
            email="sse-privacy@example.com",
            display_name="Privacy User",
        )
        cid = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "SSE Privacy"},
                headers=headers,
            )
        ).json()["id"]

        log_stream = io.StringIO()
        handler = logging.StreamHandler(log_stream)
        handler.setFormatter(JsonLogFormatter())
        handler.addFilter(SecretRedactionFilter())
        root_logger = logging.getLogger()
        root_logger.addHandler(handler)

        sse_body = (
            f'data: {{"candidates":[{{"finishReason":"STOP","content":{{"role":"model",'
            f'"parts":[{{"text":"{secret_delta}"}}]}}}}],"usageMetadata":'
            f'{{"promptTokenCount":5,"candidatesTokenCount":3,"totalTokenCount":8}}}}\n\n'
        ).encode()

        def _gemini_sse(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=sse_body,
            )

        try:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(_gemini_sse)
            ) as mock_http:
                app.state.inference_provider = GeminiInferenceProvider(
                    api_key=secret_key,
                    http_client=mock_http,
                )
                resp = await client.post(
                    f"/api/v1/conversations/{cid}/turns/stream",
                    json={"content": secret_prompt},
                    headers=headers,
                )
                assert resp.status_code == 200
                events, _ = _parse_sse_frames(resp.text)
                assert events[-1][0] == "turn.completed"
                assert events[-1][1]["assistant_message"]["content"] == secret_delta
        finally:
            root_logger.removeHandler(handler)

        raw_logs = log_stream.getvalue()
        assert secret_key not in raw_logs
        assert secret_prompt not in raw_logs
        assert secret_delta not in raw_logs


async def test_turns_stream_rate_limit_and_concurrency_caps_release_on_cancel(
    tmp_path: Path,
) -> None:
    # 1. Per-user turn rate limit returns JSON 429 before opening SSE stream.
    async with _open_stream_app(
        tmp_path,
        rate_limit_turns_requests=1,
        rate_limit_turns_window_seconds=60,
    ) as (_, client):
        _, headers = await _register(
            client,
            email="sse-rl@example.com",
            display_name="SSE RL",
        )
        cid = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "SSE RL Thread"},
                headers=headers,
            )
        ).json()["id"]

        ok = await client.post(
            f"/api/v1/conversations/{cid}/turns/stream",
            json={"content": "First stream"},
            headers=headers,
        )
        assert ok.status_code == 200

        blocked = await client.post(
            f"/api/v1/conversations/{cid}/turns/stream",
            json={"content": "Second stream blocked"},
            headers=headers,
        )
        assert blocked.status_code == 429
        assert int(blocked.headers["Retry-After"]) >= 1
        assert blocked.json()["error"]["code"] == "rate_limited"
        assert (
            await client.get(f"/api/v1/conversations/{cid}/messages", headers=headers)
        ).json()["total"] == 2

    # 2. Per-user concurrent stream cap rejects 2nd convo with 429; cancel releases slot cleanly.
    async with _open_stream_app(
        tmp_path,
        inference_max_concurrent_turns_per_user=1,
        inference_max_concurrent_turns_global=2,
        rate_limit_turns_requests=50,
    ) as (app, client):
        _, headers = await _register(
            client,
            email="sse-cap@example.com",
            display_name="SSE Cap",
        )
        c1 = (
            await client.post("/api/v1/conversations", json={"title": "C1"}, headers=headers)
        ).json()["id"]
        c2 = (
            await client.post("/api/v1/conversations", json={"title": "C2"}, headers=headers)
        ).json()["id"]

        entered = asyncio.Event()

        class _HoldStreamProvider(MockInferenceProvider):
            async def stream(
                self,
                request: InferenceRequest,
            ) -> AsyncIterator[InferenceStreamDelta]:
                yield InferenceStreamDelta(text="holding ")
                entered.set()
                await asyncio.sleep(30.0)

        app.state.inference_provider = _HoldStreamProvider()

        stream_task = asyncio.create_task(
            client.post(
                f"/api/v1/conversations/{c1}/turns/stream",
                json={"content": "Hold c1"},
                headers=headers,
            )
        )
        await entered.wait()

        second_convo = await client.post(
            f"/api/v1/conversations/{c2}/turns/stream",
            json={"content": "Blocked by per-user cap"},
            headers=headers,
        )
        assert second_convo.status_code == 429
        assert second_convo.headers["Retry-After"] == "5"
        assert second_convo.json()["error"]["code"] == "concurrent_turn_limit_exceeded"

        cancel = await client.post(
            f"/api/v1/conversations/{c1}/turns/cancel",
            headers=headers,
        )
        assert cancel.status_code == 200
        finished = await stream_task
        assert finished.status_code == 200
        assert app.state.active_turn_guard.active_count == 0

        # Slot is freed after cancellation.
        app.state.inference_provider = MockInferenceProvider()
        after_cancel = await client.post(
            f"/api/v1/conversations/{c2}/turns/stream",
            json={"content": "Now succeeds"},
            headers=headers,
        )
        assert after_cancel.status_code == 200
