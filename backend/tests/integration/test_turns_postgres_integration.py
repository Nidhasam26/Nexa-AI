"""Live PostgreSQL integration tests for Phase 2.2 AI turn orchestration & pool hygiene."""

from __future__ import annotations

import asyncio
import json
import secrets
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import text

from nexa_ai.communication import ConversationService
from nexa_ai.communication.domain_events import MessageCreatedEvent
from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.inference import InferenceStreamDelta, MockInferenceProvider
from nexa_ai.intelligence import TurnCompletedEvent, TurnOrchestrator

pytestmark = pytest.mark.integration

_PG_PW = "PG-Turns-Integration-Pass-2026!"


def _cleanup_postgres_users(settings: Settings, user_ids: list[uuid.UUID]) -> None:
    if not user_ids:
        return
    mgr = create_database_manager(settings)
    try:
        with mgr.get_engine().begin() as conn:
            for uid in user_ids:
                conn.execute(text("DELETE FROM conversations WHERE owner_id = :uid"), {"uid": uid})
                conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
    finally:
        mgr.dispose()


async def test_postgres_multi_turn_orchestration_events_and_failure_recovery(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    created_user_ids: list[uuid.UUID] = []
    observed_events: list[tuple[str, int, str | None]] = []

    async def _on_msg_created(evt: MessageCreatedEvent) -> None:
        observed_events.append((evt.role, evt.sequence_number, evt.correlation_id))

    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Turns-PG-IT",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        inference_provider="mock",
    )
    email = f"p22-turns-{uuid.uuid4().hex[:10]}@example.com"

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            app.state.event_dispatcher.subscribe(MessageCreatedEvent, _on_msg_created)

            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": email, "display_name": "PG Turns User", "password": _PG_PW},
            )
            assert reg.status_code == 201
            uid = uuid.UUID(reg.json()["user"]["id"])
            created_user_ids.append(uid)
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

            cid = (
                await client.post(
                    "/api/v1/conversations",
                    json={"title": "PG Multi-Turn"},
                    headers=headers,
                )
            ).json()["id"]

            # Turn 1 succeeds (seq 1 user, seq 2 assistant).
            t1 = await client.post(
                f"/api/v1/conversations/{cid}/turns",
                json={"content": "First PG prompt"},
                headers={**headers, "X-Request-ID": "req-pg-t1"},
            )
            assert t1.status_code == 201
            assert t1.json()["user_message"]["sequence_number"] == 1
            assert t1.json()["assistant_message"]["sequence_number"] == 2
            assert t1.json()["assistant_message"]["sender_user_id"] is None

            # Turn 2 simulates provider timeout -> preserves user msg (seq 3), no assistant row.
            mock_provider: MockInferenceProvider = app.state.inference_provider
            mock_provider.set_failure_mode("timeout")
            t2 = await client.post(
                f"/api/v1/conversations/{cid}/turns",
                json={"content": "Timed out PG prompt"},
                headers={**headers, "X-Request-ID": "req-pg-t2"},
            )
            assert t2.status_code == 504
            assert t2.json()["error"]["code"] == "inference_timeout"

            # Turn 3 recovers cleanly -> seq 4 user, seq 5 assistant.
            mock_provider.set_failure_mode(None)
            t3 = await client.post(
                f"/api/v1/conversations/{cid}/turns",
                json={"content": "Recovered PG prompt"},
                headers={**headers, "X-Request-ID": "req-pg-t3"},
            )
            assert t3.status_code == 201
            assert t3.json()["user_message"]["sequence_number"] == 4
            assert t3.json()["assistant_message"]["sequence_number"] == 5

            msgs = (
                await client.get(f"/api/v1/conversations/{cid}/messages", headers=headers)
            ).json()
            assert msgs["total"] == 5
            assert [(m["sequence_number"], m["role"]) for m in msgs["items"]] == [
                (1, "user"),
                (2, "assistant"),
                (3, "user"),
                (4, "user"),
                (5, "assistant"),
            ]
            assert observed_events == [
                ("user", 1, "req-pg-t1"),
                ("assistant", 2, "req-pg-t1"),
                ("user", 3, "req-pg-t2"),
                ("user", 4, "req-pg-t3"),
                ("assistant", 5, "req-pg-t3"),
            ]
    finally:
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)


async def test_postgres_single_connection_pool_not_starved_during_slow_inference(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    """Prove ZERO DB connections are held during external inference using a 1-connection pool."""
    created_user_ids: list[uuid.UUID] = []

    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Pool1-PG-IT",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        db_pool_size=1,
        db_max_overflow=0,
        db_pool_timeout=2,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        inference_provider="mock",
    )
    email = f"p22-pool1-{uuid.uuid4().hex[:10]}@example.com"

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": email, "display_name": "Pool1 User", "password": _PG_PW},
            )
            assert reg.status_code == 201
            uid = uuid.UUID(reg.json()["user"]["id"])
            created_user_ids.append(uid)
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

            c1 = (
                await client.post(
                    "/api/v1/conversations",
                    json={"title": "Pool1 Conv A"},
                    headers=headers,
                )
            ).json()["id"]
            c2 = (
                await client.post(
                    "/api/v1/conversations",
                    json={"title": "Pool1 Conv B"},
                    headers=headers,
                )
            ).json()["id"]

            # Inject a gated slow provider so both turns stay inside Phase 2 simultaneously.
            entered_count = 0
            both_in_inference = asyncio.Event()
            release_inference = asyncio.Event()

            class _GatedSlowProvider(MockInferenceProvider):
                async def generate(self, request: Any) -> Any:
                    nonlocal entered_count
                    entered_count += 1
                    if entered_count >= 2:
                        both_in_inference.set()
                    await release_inference.wait()
                    return await super().generate(request)

            app.state.inference_provider = _GatedSlowProvider()

            t1 = asyncio.create_task(
                client.post(
                    f"/api/v1/conversations/{c1}/turns",
                    json={"content": "Slow turn A"},
                    headers=headers,
                )
            )
            t2 = asyncio.create_task(
                client.post(
                    f"/api/v1/conversations/{c2}/turns",
                    json={"content": "Slow turn B"},
                    headers=headers,
                )
            )

            # Both turns reach external inference concurrently using ONLY a 1-connection pool!
            await asyncio.wait_for(both_in_inference.wait(), timeout=5.0)

            # While BOTH turns are mid-inference, the single DB connection must be FREE.
            ready_resp = await client.get("/api/v1/health/ready")
            list_resp = await client.get("/api/v1/conversations", headers=headers)
            assert ready_resp.status_code == 200
            assert list_resp.status_code == 200
            assert list_resp.json()["total"] == 2

            release_inference.set()
            r1, r2 = await asyncio.gather(t1, t2)
            assert r1.status_code == 201 and r2.status_code == 201
            assert r1.json()["assistant_message"]["sequence_number"] == 2
            assert r2.json()["assistant_message"]["sequence_number"] == 2
    finally:
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)


async def test_postgres_multi_worker_concurrent_turns_preserve_sequence_integrity(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    """Verify PostgreSQL FOR UPDATE preserves unique monotonic sequences across workers."""
    created_user_ids: list[uuid.UUID] = []
    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-MultiWorker-PG-IT",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        inference_provider="mock",
    )
    email = f"p22-mw-{uuid.uuid4().hex[:10]}@example.com"

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": email, "display_name": "MultiWorker User", "password": _PG_PW},
            )
            assert reg.status_code == 201
            uid = uuid.UUID(reg.json()["user"]["id"])
            created_user_ids.append(uid)
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

            cid = uuid.UUID(
                (
                    await client.post(
                        "/api/v1/conversations",
                        json={"title": "MultiWorker Sequence Test"},
                        headers=headers,
                    )
                ).json()["id"]
            )

            # Simulate 3 independent worker processes (each with its own ActiveTurnGuard)
            # executing turns concurrently on the same conversation against PostgreSQL.
            convo_service = ConversationService(db_manager=app.state.db_manager)
            workers = [
                TurnOrchestrator(
                    conversation_service=convo_service,
                    inference_provider=MockInferenceProvider(delay_seconds=0.05),
                )
                for _ in range(3)
            ]

            results = await asyncio.gather(
                *(
                    w.execute_turn(
                        conversation_id=cid,
                        owner_id=uid,
                        content=f"Worker {idx} message",
                    )
                    for idx, w in enumerate(workers)
                )
            )
            assert len(results) == 3

            msgs = convo_service.list_messages(conversation_id=cid, owner_id=uid)
            assert msgs.total == 6
            assert [m.sequence_number for m in msgs.items] == [1, 2, 3, 4, 5, 6]
            assert sum(1 for m in msgs.items if m.role == "user") == 3
            assert sum(1 for m in msgs.items if m.role == "assistant") == 3
    finally:
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)


def _parse_pg_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.split("\n\n"):
        stripped = block.strip()
        if not stripped or stripped.startswith(":"):
            continue
        name = "message"
        data_lines: list[str] = []
        for line in stripped.splitlines():
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip(" "))
        if data_lines:
            events.append((name, json.loads("\n".join(data_lines))))
    return events


async def test_postgres_streaming_turns_lifecycle_cancel_failure_and_recovery(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    created_user_ids: list[uuid.UUID] = []
    observed_events: list[tuple[str, int, str | None]] = []

    async def _on_msg_created(evt: MessageCreatedEvent) -> None:
        observed_events.append((evt.role, evt.sequence_number, evt.correlation_id))

    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Stream-PG-IT",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        inference_provider="mock",
    )
    email = f"p23-sse-{uuid.uuid4().hex[:10]}@example.com"

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            app.state.event_dispatcher.subscribe(MessageCreatedEvent, _on_msg_created)

            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": email, "display_name": "PG SSE User", "password": _PG_PW},
            )
            assert reg.status_code == 201
            uid = uuid.UUID(reg.json()["user"]["id"])
            created_user_ids.append(uid)
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

            cid = (
                await client.post(
                    "/api/v1/conversations",
                    json={"title": "PG SSE Thread"},
                    headers=headers,
                )
            ).json()["id"]

            # 1. Successful SSE turn (seq 1 user, seq 2 assistant).
            r1 = await client.post(
                f"/api/v1/conversations/{cid}/turns/stream",
                json={"content": "First PG stream"},
                headers={**headers, "X-Request-ID": "req-pg-s1"},
            )
            assert r1.status_code == 200
            ev1 = _parse_pg_sse(r1.text)
            assert ev1[0][0] == "turn.started"
            assert ev1[-1][0] == "turn.completed"
            assert ev1[-1][1]["assistant_message"]["sequence_number"] == 2
            assert ev1[-1][1]["assistant_message"]["sender_user_id"] is None
            assert ev1[-1][1]["assistant_message"]["metadata"]["streamed"] is True

            # 2. Mid-stream provider error preserves user msg (seq 3), zero assistant row.
            mock_provider: MockInferenceProvider = app.state.inference_provider
            mock_provider.set_failure_mode("unavailable", fail_after_chunks=1)
            r2 = await client.post(
                f"/api/v1/conversations/{cid}/turns/stream",
                json={"content": "Mid-stream fail PG"},
                headers={**headers, "X-Request-ID": "req-pg-s2"},
            )
            assert r2.status_code == 200
            ev2 = _parse_pg_sse(r2.text)
            assert ev2[-1][0] == "turn.error"
            assert ev2[-1][1]["code"] == "inference_unavailable"

            # 3. Explicit cancellation mid-stream preserves user msg (seq 4), zero assistant row.
            entered = asyncio.Event()

            class _SlowCancelProvider(MockInferenceProvider):
                async def stream(self, request: Any) -> AsyncIterator[InferenceStreamDelta]:
                    yield InferenceStreamDelta(text="draft ")
                    entered.set()
                    await asyncio.sleep(30.0)

            app.state.inference_provider = _SlowCancelProvider()
            s3_task = asyncio.create_task(
                client.post(
                    f"/api/v1/conversations/{cid}/turns/stream",
                    json={"content": "Cancel mid-stream PG"},
                    headers={**headers, "X-Request-ID": "req-pg-s3"},
                )
            )
            await entered.wait()
            cancel_resp = await client.post(
                f"/api/v1/conversations/{cid}/turns/cancel",
                headers=headers,
            )
            assert cancel_resp.status_code == 200
            r3 = await s3_task
            ev3 = _parse_pg_sse(r3.text)
            assert ev3[-1][0] == "turn.cancelled"
            assert ev3[-1][1]["reason"] == "user_cancelled"

            # 4. Recovery SSE turn succeeds cleanly (seq 5 user, seq 6 assistant).
            app.state.inference_provider = MockInferenceProvider()
            r4 = await client.post(
                f"/api/v1/conversations/{cid}/turns/stream",
                json={"content": "Recovered PG stream"},
                headers={**headers, "X-Request-ID": "req-pg-s4"},
            )
            assert r4.status_code == 200
            ev4 = _parse_pg_sse(r4.text)
            assert ev4[-1][0] == "turn.completed"
            assert ev4[-1][1]["assistant_message"]["sequence_number"] == 6

            msgs = (
                await client.get(f"/api/v1/conversations/{cid}/messages", headers=headers)
            ).json()
            assert [(m["sequence_number"], m["role"]) for m in msgs["items"]] == [
                (1, "user"),
                (2, "assistant"),
                (3, "user"),
                (4, "user"),
                (5, "user"),
                (6, "assistant"),
            ]
            assert observed_events == [
                ("user", 1, "req-pg-s1"),
                ("assistant", 2, "req-pg-s1"),
                ("user", 3, "req-pg-s2"),
                ("user", 4, "req-pg-s3"),
                ("user", 5, "req-pg-s4"),
                ("assistant", 6, "req-pg-s4"),
            ]
    finally:
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)


async def test_postgres_streaming_single_connection_pool_not_starved(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    """Prove ZERO DB connections are held during SSE streaming on a 1-connection pool."""
    created_user_ids: list[uuid.UUID] = []

    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-StreamPool1-PG-IT",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        db_pool_size=1,
        db_max_overflow=0,
        db_pool_timeout=2,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        inference_provider="mock",
    )
    email = f"p23-pool1-{uuid.uuid4().hex[:10]}@example.com"

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": email, "display_name": "SSE Pool1 User", "password": _PG_PW},
            )
            assert reg.status_code == 201
            uid = uuid.UUID(reg.json()["user"]["id"])
            created_user_ids.append(uid)
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

            c1 = (
                await client.post(
                    "/api/v1/conversations",
                    json={"title": "SSE Pool1 A"},
                    headers=headers,
                )
            ).json()["id"]
            c2 = (
                await client.post(
                    "/api/v1/conversations",
                    json={"title": "SSE Pool1 B"},
                    headers=headers,
                )
            ).json()["id"]

            in_stream = 0
            both_streaming = asyncio.Event()
            release = asyncio.Event()

            class _GatedPoolProvider(MockInferenceProvider):
                async def stream(self, request: Any) -> AsyncIterator[InferenceStreamDelta]:
                    nonlocal in_stream
                    yield InferenceStreamDelta(text="chunk ")
                    in_stream += 1
                    if in_stream >= 2:
                        both_streaming.set()
                    await release.wait()
                    yield InferenceStreamDelta(text="done", finish_reason="stop")

            app.state.inference_provider = _GatedPoolProvider()

            t1 = asyncio.create_task(
                client.post(
                    f"/api/v1/conversations/{c1}/turns/stream",
                    json={"content": "Slow stream A"},
                    headers=headers,
                )
            )
            t2 = asyncio.create_task(
                client.post(
                    f"/api/v1/conversations/{c2}/turns/stream",
                    json={"content": "Slow stream B"},
                    headers=headers,
                )
            )
            await asyncio.wait_for(both_streaming.wait(), timeout=5.0)

            # Both streams are active simultaneously; single DB connection must be FREE.
            assert (await client.get("/api/v1/health/ready")).status_code == 200
            list_resp = await client.get("/api/v1/conversations", headers=headers)
            assert list_resp.status_code == 200 and list_resp.json()["total"] == 2

            release.set()
            r1, r2 = await asyncio.gather(t1, t2)
            assert r1.status_code == 200 and r2.status_code == 200
            assert _parse_pg_sse(r1.text)[-1][0] == "turn.completed"
            assert _parse_pg_sse(r2.text)[-1][0] == "turn.completed"
    finally:
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)


async def test_postgres_multi_worker_concurrent_streaming_turns_preserve_sequence_integrity(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    """Verify PostgreSQL FOR UPDATE preserves sequences across concurrent stream workers."""
    created_user_ids: list[uuid.UUID] = []
    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-StreamMW-PG-IT",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        inference_provider="mock",
    )
    email = f"p23-mw-{uuid.uuid4().hex[:10]}@example.com"

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": email, "display_name": "SSE MW User", "password": _PG_PW},
            )
            assert reg.status_code == 201
            uid = uuid.UUID(reg.json()["user"]["id"])
            created_user_ids.append(uid)
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

            cid = uuid.UUID(
                (
                    await client.post(
                        "/api/v1/conversations",
                        json={"title": "SSE MultiWorker"},
                        headers=headers,
                    )
                ).json()["id"]
            )

            convo_service = ConversationService(db_manager=app.state.db_manager)
            workers = [
                TurnOrchestrator(
                    conversation_service=convo_service,
                    inference_provider=MockInferenceProvider(chunk_delay_seconds=0.02),
                )
                for _ in range(3)
            ]

            async def _run_worker(orch: TurnOrchestrator, idx: int) -> None:
                prep = await orch.prepare_streaming_turn(
                    conversation_id=cid,
                    owner_id=uid,
                    content=f"Streaming worker {idx}",
                )
                events = [e async for e in orch.stream_prepared_turn(prep)]
                assert isinstance(events[-1], TurnCompletedEvent)

            await asyncio.gather(*(_run_worker(w, i) for i, w in enumerate(workers)))

            msgs = convo_service.list_messages(conversation_id=cid, owner_id=uid)
            assert msgs.total == 6
            assert [m.sequence_number for m in msgs.items] == [1, 2, 3, 4, 5, 6]
            assert sum(1 for m in msgs.items if m.role == "user") == 3
            assert sum(1 for m in msgs.items if m.role == "assistant") == 3
    finally:
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)
