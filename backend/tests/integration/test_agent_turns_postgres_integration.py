"""Live PostgreSQL integration tests for Phase 3.0b agent execution integration."""

from __future__ import annotations

import asyncio
import json
import secrets
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.orm import Session

from nexa_ai.agents import (
    DEFAULT_GENERAL_ASSISTANT_ID,
    Agent,
    AgentRepository,
)
from nexa_ai.api.v1 import conversations as conversations_api
from nexa_ai.communication.models import Conversation, Message
from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.inference import InferenceRequest, InferenceStreamDelta, MockInferenceProvider
from nexa_ai.intelligence import MessageDeltaEvent
from nexa_ai.main import create_app

pytestmark = pytest.mark.integration

_PG_PW = "PG-Agent-Turns-IT-Pass-2026!"


def _parse_sse_events(raw_sse: str) -> list[tuple[str, dict[str, Any]]]:
    """Parse SSE frames into (event_name, json_payload) pairs."""
    parsed: list[tuple[str, dict[str, Any]]] = []
    for raw_block in raw_sse.strip().split("\n\n"):
        if not raw_block or raw_block.startswith(":"):
            continue
        event_name: str | None = None
        data_lines: list[str] = []
        for line in raw_block.splitlines():
            if line.startswith("event: "):
                event_name = line[len("event: ") :].strip()
            elif line.startswith("data: "):
                data_lines.append(line[len("data: ") :])
        if event_name is not None and data_lines:
            parsed.append((event_name, json.loads("\n".join(data_lines))))
    return parsed


def _cleanup_postgres_records(
    settings: Settings,
    *,
    user_ids: list[uuid.UUID],
    agent_ids: list[uuid.UUID],
) -> None:
    if not user_ids and not agent_ids:
        return
    mgr = create_database_manager(settings)
    try:
        with mgr.get_engine().begin() as conn:
            if user_ids:
                conn.execute(
                    text("DELETE FROM conversations WHERE owner_id = ANY(:uids)"),
                    {"uids": user_ids},
                )
            if agent_ids:
                conn.execute(
                    text("UPDATE conversations SET agent_id = NULL WHERE agent_id = ANY(:aids)"),
                    {"aids": agent_ids},
                )
                conn.execute(
                    text("DELETE FROM agents WHERE id = ANY(:aids)"),
                    {"aids": agent_ids},
                )
            if user_ids:
                conn.execute(
                    text("DELETE FROM users WHERE id = ANY(:uids)"),
                    {"uids": user_ids},
                )
    finally:
        mgr.dispose()


async def test_postgres_agent_bound_execution_pool_hygiene_and_failures(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created_user_ids: list[uuid.UUID] = []
    created_agent_ids: list[uuid.UUID] = []
    tag = uuid.uuid4().hex[:10]

    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Agent-Turns-PG-IT",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        inference_provider="mock",
        inference_default_model="nexa-mock-v1",
        inference_allowed_models="nexa-mock-pro",
        inference_max_output_tokens=1024,
        inference_system_prompt="Authoritative PostgreSQL baseline policy.",
    )

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            # 1. Confirm startup hook idempotently seeded general-assistant on PostgreSQL.
            with create_unit_of_work(app.state.db_manager) as check_uow:
                assert (
                    AgentRepository(check_uow.session).get_by_id_fresh(
                        DEFAULT_GENERAL_ASSISTANT_ID
                    )
                    is not None
                )

            reg_1 = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": f"p30b-u1-{tag}@example.com",
                    "display_name": "Agent User One",
                    "password": _PG_PW,
                },
            )
            assert reg_1.status_code == 201
            u1_id = uuid.UUID(reg_1.json()["user"]["id"])
            created_user_ids.append(u1_id)
            u1_headers = {"Authorization": f"Bearer {reg_1.json()['access_token']}"}

            reg_2 = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": f"p30b-u2-{tag}@example.com",
                    "display_name": "Agent User Two",
                    "password": _PG_PW,
                },
            )
            assert reg_2.status_code == 201
            u2_id = uuid.UUID(reg_2.json()["user"]["id"])
            created_user_ids.append(u2_id)

            # Seed system agent, user agent, disabled/deleted/other agents & bound conversations.
            sys_agent_id = uuid.uuid4()
            user_agent_id = uuid.uuid4()
            disabled_agent_id = uuid.uuid4()
            deleted_agent_id = uuid.uuid4()
            other_agent_id = uuid.uuid4()
            created_agent_ids.extend(
                [sys_agent_id, user_agent_id, disabled_agent_id, deleted_agent_id, other_agent_id]
            )

            sys_convo_id = uuid.uuid4()
            user_convo_id = uuid.uuid4()
            disabled_convo_id = uuid.uuid4()
            deleted_convo_id = uuid.uuid4()
            other_convo_id = uuid.uuid4()
            legacy_convo_id = uuid.uuid4()

            with create_unit_of_work(app.state.db_manager) as seed_uow:
                seed_uow.session.add_all(
                    [
                        Agent(
                            id=sys_agent_id,
                            slug=f"pg-sys-pro-{tag}",
                            name="PG Pro System",
                            scope="system",
                            owner_id=None,
                            is_default=False,
                            status="active",
                            version=2,
                            system_instructions="PG system pro instructions.",
                            model_override="nexa-mock-pro",
                            temperature=0.2,
                            max_output_tokens=700,
                            top_p=0.8,
                        ),
                        Agent(
                            id=user_agent_id,
                            slug=f"pg-user-helper-{tag}",
                            name="PG User Helper",
                            scope="user",
                            owner_id=u1_id,
                            is_default=False,
                            status="active",
                            version=1,
                            system_instructions="PG user private instructions.",
                            max_output_tokens=450,
                        ),
                        Agent(
                            id=disabled_agent_id,
                            slug=f"pg-disabled-{tag}",
                            name="PG Disabled",
                            scope="user",
                            owner_id=u1_id,
                            status="disabled",
                            disabled_at=datetime.now(tz=UTC),
                            system_instructions="Disabled",
                        ),
                        Agent(
                            id=deleted_agent_id,
                            slug=f"pg-deleted-{tag}",
                            name="PG Deleted",
                            scope="user",
                            owner_id=u1_id,
                            status="deleted",
                            deleted_at=datetime.now(tz=UTC),
                            system_instructions="Deleted",
                        ),
                        Agent(
                            id=other_agent_id,
                            slug=f"pg-other-{tag}",
                            name="PG Other Private",
                            scope="user",
                            owner_id=u2_id,
                            status="active",
                            system_instructions="Other",
                        ),
                    ]
                )
                seed_uow.session.flush()
                seed_uow.session.add_all(
                    [
                        Conversation(
                            id=sys_convo_id,
                            owner_id=u1_id,
                            title="PG System Convo",
                            agent_id=sys_agent_id,
                        ),
                        Conversation(
                            id=user_convo_id,
                            owner_id=u1_id,
                            title="PG User Convo",
                            agent_id=user_agent_id,
                        ),
                        Conversation(
                            id=disabled_convo_id,
                            owner_id=u1_id,
                            title="PG Disabled Convo",
                            agent_id=disabled_agent_id,
                        ),
                        Conversation(
                            id=deleted_convo_id,
                            owner_id=u1_id,
                            title="PG Deleted Convo",
                            agent_id=deleted_agent_id,
                        ),
                        Conversation(
                            id=other_convo_id,
                            owner_id=u1_id,
                            title="PG Other Convo",
                            agent_id=other_agent_id,
                        ),
                        Conversation(
                            id=legacy_convo_id,
                            owner_id=u1_id,
                            title="PG Legacy Convo",
                            agent_id=None,
                        ),
                    ]
                )
                seed_uow.commit()

            # Observe pool checkedout == 0 during Phase 2 inference for both sync and stream.
            mock_provider: MockInferenceProvider = app.state.inference_provider
            checked_out_during_inference: list[int] = []
            pool = app.state.db_manager.get_engine().pool

            def _capture_pool(req: InferenceRequest) -> str:
                checked_out_during_inference.append(pool.checkedout())
                return f"Echo:{req.config.model}"

            mock_provider._response_factory = _capture_pool  # noqa: SLF001

            # 2. Non-streaming system agent execution over HTTP.
            sync_resp = await client.post(
                f"/api/v1/conversations/{sys_convo_id}/turns",
                json={"content": "Run PG system agent turn"},
                headers=u1_headers,
            )
            assert sync_resp.status_code == 201
            sync_body = sync_resp.json()
            assert sync_body["model"] == "nexa-mock-pro"
            assert sync_body["assistant_message"]["metadata"]["agent_id"] == str(sys_agent_id)
            assert sync_body["assistant_message"]["metadata"]["agent_version"] == 2
            assert checked_out_during_inference[-1] == 0

            # 3. Streaming user agent execution with sampling override & ceiling clamping.
            async with client.stream(
                "POST",
                f"/api/v1/conversations/{user_convo_id}/turns/stream",
                json={
                    "content": "Stream PG user agent turn",
                    "temperature": 0.65,
                    "max_output_tokens": 900,
                },
                headers=u1_headers,
            ) as stream_resp:
                assert stream_resp.status_code == 200
                raw_sse = (await stream_resp.aread()).decode("utf-8")
            parsed_events = _parse_sse_events(raw_sse)
            started_payload = next(p for name, p in parsed_events if name == "turn.started")
            completed_payload = next(p for name, p in parsed_events if name == "turn.completed")
            assert started_payload["model"] == "nexa-mock-v1"
            assert completed_payload["assistant_message"]["metadata"]["agent_id"] == str(
                user_agent_id
            )
            assert completed_payload["assistant_message"]["metadata"]["agent_slug"] == (
                f"pg-user-helper-{tag}"
            )
            assert completed_payload["assistant_message"]["metadata"]["agent_version"] == 1
            assert completed_payload["assistant_message"]["metadata"]["agent_scope"] == "user"
            assert checked_out_during_inference[-1] == 0

            last_req = mock_provider.calls[-1]
            assert last_req.config.model == "nexa-mock-v1"
            assert last_req.config.temperature == 0.65
            assert last_req.config.max_output_tokens == 450
            assert "PG user private instructions." in (last_req.config.system_instruction or "")

            # 4. Over-server-ceiling request returns 422 without leaking user messages.
            over_cap = await client.post(
                f"/api/v1/conversations/{user_convo_id}/turns",
                json={"content": "Exceed cap", "max_output_tokens": 1025},
                headers=u1_headers,
            )
            assert over_cap.status_code == 422

            # 5. Legacy unbound conversation preserves legacy behavior.
            legacy_resp = await client.post(
                f"/api/v1/conversations/{legacy_convo_id}/turns",
                json={"content": "Legacy turn"},
                headers=u1_headers,
            )
            assert legacy_resp.status_code == 201
            assert "agent_id" not in legacy_resp.json()["assistant_message"]["metadata"]

            # 6. Unavailable (disabled & deleted -> 409) and cross-user (404) leave 0 user msgs.
            for convo_id, expected_status, expected_code in (
                (disabled_convo_id, 409, "agent_unavailable"),
                (deleted_convo_id, 409, "agent_unavailable"),
                (other_convo_id, 404, "not_found"),
            ):
                r_sync = await client.post(
                    f"/api/v1/conversations/{convo_id}/turns",
                    json={"content": "Should fail sync"},
                    headers=u1_headers,
                )
                assert r_sync.status_code == expected_status
                assert r_sync.json()["error"]["code"] == expected_code

                r_stream = await client.post(
                    f"/api/v1/conversations/{convo_id}/turns/stream",
                    json={"content": "Should fail stream"},
                    headers=u1_headers,
                )
                assert r_stream.status_code == expected_status
                assert r_stream.json()["error"]["code"] == expected_code

                with create_unit_of_work(app.state.db_manager) as msg_check:
                    cnt = (
                        msg_check.session.query(Message)
                        .filter(Message.conversation_id == convo_id)
                        .count()
                    )
                    assert cnt == 0

            # 7. Deterministic mid-turn mutation & disable isolation + mid-stream cancellation.
            mock_provider._response_factory = None  # noqa: SLF001
            generate_entered = asyncio.Event()
            release_generate = asyncio.Event()
            orig_generate = mock_provider.generate
            orig_stream = mock_provider.stream

            async def _gated_generate(req: InferenceRequest) -> Any:
                assert pool.checkedout() == 0  # type: ignore[attr-defined]
                generate_entered.set()
                await release_generate.wait()
                return await orig_generate(req)

            mock_provider.generate = _gated_generate  # type: ignore[method-assign]
            try:
                in_flight_task = asyncio.create_task(
                    client.post(
                        f"/api/v1/conversations/{user_convo_id}/turns",
                        json={"content": "Slow in-flight turn"},
                        headers=u1_headers,
                    )
                )
                await asyncio.wait_for(generate_entered.wait(), timeout=5.0)
                with create_unit_of_work(app.state.db_manager) as edit_uow:
                    ua = edit_uow.session.get(Agent, user_agent_id)
                    assert ua is not None
                    ua.version = 5
                    ua.system_instructions = "Mutated v5 mid-flight."
                    ua.status = "disabled"
                    ua.disabled_at = datetime.now(tz=UTC)
                    edit_uow.commit()

                release_generate.set()
                in_flight_resp = await in_flight_task
                assert in_flight_resp.status_code == 201
                assert in_flight_resp.json()["assistant_message"]["metadata"]["agent_version"] == 1
            finally:
                mock_provider.generate = orig_generate  # type: ignore[method-assign]

            after_disable = await client.post(
                f"/api/v1/conversations/{user_convo_id}/turns",
                json={"content": "Should be disabled now"},
                headers=u1_headers,
            )
            assert after_disable.status_code == 409
            assert after_disable.json()["error"]["code"] == "agent_unavailable"

            # Re-enable and verify SSE turn.started includes model_override & mid-stream cancel.
            with create_unit_of_work(app.state.db_manager) as reenable_uow:
                ua = reenable_uow.session.get(Agent, user_agent_id)
                assert ua is not None
                ua.status = "active"
                ua.disabled_at = None
                reenable_uow.commit()

            delta_serialized = asyncio.Event()
            release_stream = asyncio.Event()

            async def _gated_stream(req: InferenceRequest) -> AsyncIterator[InferenceStreamDelta]:
                assert pool.checkedout() == 0  # type: ignore[attr-defined]
                yield InferenceStreamDelta(text="First chunk ", finish_reason=None)
                await asyncio.wait_for(release_stream.wait(), timeout=5.0)
                yield InferenceStreamDelta(text="Second chunk", finish_reason="stop")

            orig_serialize = conversations_api.serialize_turn_stream_event

            def _spy_serialize(ev: Any) -> str:
                formatted = orig_serialize(ev)
                if isinstance(ev, MessageDeltaEvent):
                    delta_serialized.set()
                return formatted

            monkeypatch.setattr(conversations_api, "serialize_turn_stream_event", _spy_serialize)
            mock_provider.stream = _gated_stream  # type: ignore[method-assign]
            try:
                stream_task = asyncio.create_task(
                    client.post(
                        f"/api/v1/conversations/{sys_convo_id}/turns/stream",
                        json={"content": "Cancel agent stream"},
                        headers=u1_headers,
                    )
                )
                await asyncio.wait_for(delta_serialized.wait(), timeout=5.0)
                c_resp = await client.post(
                    f"/api/v1/conversations/{sys_convo_id}/turns/cancel",
                    headers=u1_headers,
                )
                assert c_resp.status_code == 200
                release_stream.set()
                cancel_resp = await stream_task
                assert cancel_resp.status_code == 200
                cancelled_sse = cancel_resp.text
            finally:
                release_stream.set()
                mock_provider.stream = orig_stream  # type: ignore[method-assign]

            cancelled_events = _parse_sse_events(cancelled_sse)
            cancel_started = next(
                p for name, p in cancelled_events if name == "turn.started"
            )
            cancel_deltas = [p for name, p in cancelled_events if name == "message.delta"]
            cancel_terminal = next(
                p for name, p in cancelled_events if name == "turn.cancelled"
            )
            assert cancel_started["model"] == "nexa-mock-pro"
            assert len(cancel_deltas) >= 1
            assert cancel_deltas[0]["delta"] == "First chunk "
            assert cancel_terminal["reason"] == "user_cancelled"
            assert app.state.active_turn_guard.active_count == 0
            with create_unit_of_work(app.state.db_manager) as cancel_db_uow:
                latest_msg = (
                    cancel_db_uow.session.query(Message)
                    .filter(Message.conversation_id == sys_convo_id)
                    .order_by(Message.sequence_number.desc())
                    .first()
                )
                assert latest_msg is not None
                assert latest_msg.role == "user"
    finally:
        _cleanup_postgres_records(
            live_postgres_settings,
            user_ids=created_user_ids,
            agent_ids=created_agent_ids,
        )


async def test_postgres_repeated_lifespan_startup_preserves_builtin_customizations(
    live_postgres_settings: Settings,
) -> None:
    mgr = create_database_manager(live_postgres_settings)
    original_description: str | None = None
    try:
        settings = Settings(
            _env_file=None,
            app_name="Nexa-AI-Builtin-Startup-PG",
            env="testing",
            secret_key=SecretStr(secrets.token_urlsafe(48)),
            database_url=live_postgres_settings.database_url,
            cors_origins="http://localhost:3000",
            allowed_hosts="testserver",
        )
        app1 = create_app(settings=settings)
        async with app1.router.lifespan_context(app1):
            with Session(mgr.get_engine()) as session:
                row = session.get(Agent, DEFAULT_GENERAL_ASSISTANT_ID)
                assert row is not None
                original_description = row.description
                row.description = f"Admin PG customization {uuid.uuid4().hex[:6]}"
                session.commit()
                customized_description = row.description

        app2 = create_app(settings=settings)
        async with app2.router.lifespan_context(app2):
            with Session(mgr.get_engine()) as verify_session:
                reloaded = verify_session.get(Agent, DEFAULT_GENERAL_ASSISTANT_ID)
                assert reloaded is not None
                assert reloaded.description == customized_description
    finally:
        if original_description is not None:
            with Session(mgr.get_engine()) as restore:
                row = restore.get(Agent, DEFAULT_GENERAL_ASSISTANT_ID)
                if row is not None:
                    row.description = original_description
                    restore.commit()
        mgr.dispose()


async def test_postgres_builtin_init_lock_timeout_is_non_fatal_and_shutdown_quiescent(
    live_postgres_settings: Settings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lock_mgr = create_database_manager(live_postgres_settings)
    try:
        lock_settings = Settings(
            _env_file=None,
            app_name="Nexa-AI-Builtin-Lock-Timeout-PG",
            env="testing",
            secret_key=SecretStr(secrets.token_urlsafe(48)),
            database_url=live_postgres_settings.database_url,
            cors_origins="http://localhost:3000",
            allowed_hosts="testserver",
            db_health_check_timeout_seconds=1.5,
            db_statement_timeout_ms=15_000,
            db_lock_timeout_ms=500,
        )
        app = create_app(settings=lock_settings)

        # Hold an ACCESS EXCLUSIVE lock on agents so the startup seed transaction hits
        # SET LOCAL lock_timeout (500ms < 1500ms hook budget), aborts cleanly with
        # OperationalError before the asyncio hook timeout, and shuts down quiescently.
        with lock_mgr.get_engine().connect() as lock_conn, lock_conn.begin():
            lock_conn.execute(text("LOCK TABLE agents IN ACCESS EXCLUSIVE MODE"))
            async with app.router.lifespan_context(app):
                assert app.state.lifecycle.state == "running"
            assert app.state.lifecycle.state == "stopped"

        captured_out = capsys.readouterr().out
        assert "Non-fatal post-DB startup hook failed" in captured_out
        assert '"error_type": "OperationalError"' in captured_out
    finally:
        lock_mgr.dispose()
