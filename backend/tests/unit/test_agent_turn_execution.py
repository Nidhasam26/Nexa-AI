"""Unit tests for Phase 3.0b agent-bound turn execution, policy enforcement, and startup."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from nexa_ai.agents import (
    DEFAULT_GENERAL_ASSISTANT_ID,
    DEFAULT_GENERAL_ASSISTANT_SLUG,
    Agent,
    AgentPolicyResolver,
    AgentRepository,
    ensure_builtin_agents,
)
from nexa_ai.communication.events import EventDispatcher
from nexa_ai.communication.lifecycle import ApplicationLifecycle
from nexa_ai.communication.models import Conversation, Message
from nexa_ai.communication.services import ConversationService
from nexa_ai.communication.tasks import BackgroundTaskManager
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseHealth, DatabaseManager
from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ServiceUnavailableError,
    ValidationError,
)
from nexa_ai.core.orm import Base
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.inference import (
    InferenceRequest,
    InferenceResponseError,
    InferenceStreamDelta,
    MockInferenceProvider,
)
from nexa_ai.intelligence import (
    ActiveTurnGuard,
    MessageDeltaEvent,
    TurnCancelledEvent,
    TurnCompletedEvent,
    TurnOrchestrator,
    TurnStartedEvent,
)
from nexa_ai.main import create_app
from nexa_ai.security import UserService

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolate_nexa_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent ambient NEXA_* environment variables from leaking into unit tests."""
    for key in list(os.environ):
        if key.startswith("NEXA_"):
            monkeypatch.delenv(key, raising=False)


def _make_sqlite_db(tmp_path: Path, filename: str = "phase30b_turns_unit.db") -> DatabaseManager:
    db_file = tmp_path / filename
    manager = DatabaseManager(f"sqlite+pysqlite:///{db_file.as_posix()}")
    engine = manager.get_engine()

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return manager


def _make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "env": "testing",
        "inference_provider": "mock",
        "inference_default_model": "nexa-mock-v1",
        "inference_allowed_models": "nexa-mock-pro",
        "inference_max_output_tokens": 1024,
        "agent_max_instructions_length": 500,
        "inference_system_prompt": "Authoritative server policy.",
    }
    defaults.update(overrides)
    return Settings(**defaults)


async def test_agent_bound_execution_streaming_and_non_streaming_parity(tmp_path: Path) -> None:
    db_manager = _make_sqlite_db(tmp_path)
    convo_service = ConversationService(db_manager=db_manager)
    user_service = UserService(db_manager=db_manager)
    provider = MockInferenceProvider(default_model="nexa-mock-v1")
    settings = _make_settings()
    resolver = AgentPolicyResolver(settings)
    guard = ActiveTurnGuard()

    orchestrator = TurnOrchestrator(
        conversation_service=convo_service,
        inference_provider=provider,
        active_turn_guard=guard,
        max_output_tokens=settings.inference_max_output_tokens,
        default_system_prompt=settings.inference_system_prompt,
        agent_policy_resolver=resolver,
    )

    try:
        user = await user_service.create_user(email="p30b@example.com", display_name="P30B")

        sys_agent_id = uuid.uuid4()
        user_agent_id = uuid.uuid4()
        with create_unit_of_work(db_manager) as uow:
            ensure_builtin_agents(uow.session)
            uow.session.add(
                Agent(
                    id=sys_agent_id,
                    slug="pro-specialist",
                    name="Pro Specialist",
                    scope="system",
                    owner_id=None,
                    is_default=False,
                    status="active",
                    version=3,
                    system_instructions="Use specialist guidance.",
                    model_override="nexa-mock-pro",
                    temperature=0.25,
                    max_output_tokens=600,
                    top_p=0.85,
                )
            )
            uow.session.add(
                Agent(
                    id=user_agent_id,
                    slug="personal-helper",
                    name="Personal Helper",
                    scope="user",
                    owner_id=user.id,
                    is_default=False,
                    status="active",
                    version=2,
                    system_instructions="Be brief and practical.",
                    model_override=None,
                    temperature=0.4,
                    max_output_tokens=500,
                    top_p=0.9,
                )
            )
            uow.session.flush()
            sys_convo = Conversation(
                owner_id=user.id,
                title="System Agent Chat",
                agent_id=sys_agent_id,
            )
            user_convo = Conversation(
                owner_id=user.id,
                title="User Agent Chat",
                agent_id=user_agent_id,
            )
            legacy_convo = Conversation(
                owner_id=user.id,
                title="Legacy Unbound Chat",
                agent_id=None,
            )
            uow.session.add_all([sys_convo, user_convo, legacy_convo])
            uow.commit()

        # 1. Non-streaming system agent: uses allowlisted model_override & agent defaults.
        sys_turn = await orchestrator.execute_turn(
            conversation_id=sys_convo.id,
            owner_id=user.id,
            content="Analyze this metric.",
        )
        assert sys_turn.model == "nexa-mock-pro"
        assert sys_turn.agent_id == sys_agent_id
        assert sys_turn.agent_version == 3
        assert sys_turn.assistant_message.metadata_json["agent_id"] == str(sys_agent_id)
        assert sys_turn.assistant_message.metadata_json["agent_slug"] == "pro-specialist"
        assert sys_turn.assistant_message.metadata_json["agent_version"] == 3
        assert sys_turn.assistant_message.metadata_json["agent_scope"] == "system"

        sys_call = provider.calls[-1]
        assert sys_call.config.model == "nexa-mock-pro"
        assert sys_call.config.temperature == 0.25
        assert sys_call.config.max_output_tokens == 600
        assert sys_call.config.top_p == 0.85
        assert sys_call.config.system_instruction is not None
        assert sys_call.config.system_instruction.startswith(
            "[Authoritative Server Policy]\nAuthoritative server policy."
        )
        assert "Use specialist guidance." in sys_call.config.system_instruction

        # 1b. Streaming system agent preserves model_override on TurnStartedEvent & metadata.
        sys_prep = await orchestrator.prepare_streaming_turn(
            conversation_id=sys_convo.id,
            owner_id=user.id,
            content="Stream specialist metric.",
        )
        sys_stream_events = [e async for e in orchestrator.stream_prepared_turn(sys_prep)]
        sys_started = next(e for e in sys_stream_events if isinstance(e, TurnStartedEvent))
        sys_completed = next(e for e in sys_stream_events if isinstance(e, TurnCompletedEvent))
        assert sys_started.model == "nexa-mock-pro"
        assert sys_completed.result.model == "nexa-mock-pro"
        assert sys_completed.result.agent_id == sys_agent_id

        # 2. Streaming private user agent: per-turn sampling overrides applied, token budget
        #    clamped to min(req=900, agent=500, server=1024) == 500, model stays server default.
        prepared = await orchestrator.prepare_streaming_turn(
            conversation_id=user_convo.id,
            owner_id=user.id,
            content="Stream a checklist.",
            temperature=0.75,
            max_output_tokens=900,
            top_p=0.95,
        )
        events = [event async for event in orchestrator.stream_prepared_turn(prepared)]
        started = next(e for e in events if isinstance(e, TurnStartedEvent))
        completed = next(e for e in events if isinstance(e, TurnCompletedEvent))
        assert started.model == "nexa-mock-v1"
        assert completed.result.agent_id == user_agent_id
        assert completed.result.agent_version == 2
        assert completed.result.assistant_message.metadata_json["agent_id"] == str(user_agent_id)
        assert completed.result.assistant_message.metadata_json["agent_slug"] == "personal-helper"
        assert completed.result.assistant_message.metadata_json["agent_version"] == 2
        assert completed.result.assistant_message.metadata_json["agent_scope"] == "user"
        assert completed.result.assistant_message.metadata_json["streamed"] is True

        stream_call = provider.calls[-1]
        assert stream_call.config.model == "nexa-mock-v1"
        assert stream_call.config.temperature == 0.75
        assert stream_call.config.max_output_tokens == 500
        assert stream_call.config.top_p == 0.95
        assert stream_call.config.system_instruction is not None
        assert "Be brief and practical." in stream_call.config.system_instruction

        # 3. Request above server ceiling (1024) fails fast with 422 and zero orphan user message.
        with pytest.raises(ValidationError):
            await orchestrator.execute_turn(
                conversation_id=user_convo.id,
                owner_id=user.id,
                content="Too many tokens.",
                max_output_tokens=1025,
            )

        # 4. Legacy conversation (agent_id=None) keeps legacy config & metadata even when
        #    general-assistant is seeded in the DB.
        legacy_turn = await orchestrator.execute_turn(
            conversation_id=legacy_convo.id,
            owner_id=user.id,
            content="Legacy question.",
        )
        assert legacy_turn.agent_id is None
        assert legacy_turn.agent_version is None
        assert "agent_id" not in legacy_turn.assistant_message.metadata_json
        assert "agent_slug" not in legacy_turn.assistant_message.metadata_json
        assert provider.calls[-1].config.system_instruction == "Authoritative server policy."
        assert guard.active_count == 0
    finally:
        db_manager.dispose()


async def test_failed_agent_validation_leaves_zero_orphan_user_messages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_manager = _make_sqlite_db(tmp_path, "phase30b_failures.db")
    convo_service = ConversationService(db_manager=db_manager)
    user_service = UserService(db_manager=db_manager)
    provider = MockInferenceProvider(default_model="nexa-mock-v1")
    settings = _make_settings()
    resolver = AgentPolicyResolver(settings)
    guard = ActiveTurnGuard()

    orchestrator = TurnOrchestrator(
        conversation_service=convo_service,
        inference_provider=provider,
        active_turn_guard=guard,
        max_output_tokens=settings.inference_max_output_tokens,
        default_system_prompt=settings.inference_system_prompt,
        agent_policy_resolver=resolver,
    )

    try:
        owner = await user_service.create_user(email="owner@example.com", display_name="Owner")
        other = await user_service.create_user(email="other@example.com", display_name="Other")

        scenarios: list[tuple[Agent, type[Exception], str | None]] = [
            (
                Agent(
                    slug="disabled-agent",
                    name="Disabled",
                    scope="user",
                    owner_id=owner.id,
                    status="disabled",
                    disabled_at=datetime.now(tz=UTC),
                    system_instructions="Disabled",
                ),
                ConflictError,
                "agent_unavailable",
            ),
            (
                Agent(
                    slug="deleted-agent",
                    name="Deleted",
                    scope="user",
                    owner_id=owner.id,
                    status="deleted",
                    deleted_at=datetime.now(tz=UTC),
                    system_instructions="Deleted",
                ),
                ConflictError,
                "agent_unavailable",
            ),
            (
                Agent(
                    slug="other-private-agent",
                    name="Other Private",
                    scope="user",
                    owner_id=other.id,
                    status="active",
                    system_instructions="Private to other",
                ),
                NotFoundError,
                None,
            ),
            (
                Agent(
                    slug="unallowlisted-sys-agent",
                    name="Unallowlisted Sys",
                    scope="system",
                    owner_id=None,
                    status="active",
                    model_override="removed-model-v9",
                    system_instructions="Sys",
                ),
                ValidationError,
                None,
            ),
            (
                Agent(
                    slug="oversized-instr-agent",
                    name="Oversized Instr",
                    scope="user",
                    owner_id=owner.id,
                    status="active",
                    system_instructions="x" * 501,
                ),
                ValidationError,
                None,
            ),
        ]

        convo_map: list[tuple[uuid.UUID, type[Exception], str | None]] = []
        tampered_convo_id = uuid.uuid4()
        corrupted_scope_convo_id = uuid.uuid4()
        tampered_agent_id = uuid.uuid4()
        corrupted_agent_id = uuid.uuid4()
        archived_convo_id = uuid.uuid4()

        with create_unit_of_work(db_manager) as uow:
            for agent_row, expected_exc, expected_code in scenarios:
                uow.session.add(agent_row)
                uow.session.flush()
                convo = Conversation(
                    owner_id=owner.id,
                    title=f"Convo {agent_row.slug}",
                    agent_id=agent_row.id,
                )
                uow.session.add(convo)
                uow.session.flush()
                convo_map.append((convo.id, expected_exc, expected_code))

            # Placeholder DB agents replaced on read to simulate tampered/corrupted rows
            # that violate DB CHECK constraints without altering the schema.
            placeholder_tampered = Agent(
                id=tampered_agent_id,
                slug="tampered-placeholder",
                name="Tampered Placeholder",
                scope="user",
                owner_id=owner.id,
                status="active",
                system_instructions="Valid placeholder.",
            )
            placeholder_corrupted = Agent(
                id=corrupted_agent_id,
                slug="corrupted-placeholder",
                name="Corrupted Placeholder",
                scope="user",
                owner_id=owner.id,
                status="active",
                system_instructions="Valid placeholder.",
            )
            uow.session.add_all([placeholder_tampered, placeholder_corrupted])
            uow.session.flush()
            uow.session.add_all(
                [
                    Conversation(
                        id=tampered_convo_id,
                        owner_id=owner.id,
                        title="Tampered Convo",
                        agent_id=tampered_agent_id,
                    ),
                    Conversation(
                        id=corrupted_scope_convo_id,
                        owner_id=owner.id,
                        title="Corrupted Scope Convo",
                        agent_id=corrupted_agent_id,
                    ),
                    Conversation(
                        id=archived_convo_id,
                        owner_id=owner.id,
                        title="Archived Direct Helper Convo",
                        status="archived",
                        archived_at=datetime.now(tz=UTC),
                    ),
                ]
            )
            uow.commit()

        calls_before = len(provider.calls)
        for convo_id, expected_exc, expected_code in convo_map:
            with pytest.raises(expected_exc) as non_stream_exc:
                await orchestrator.execute_turn(
                    conversation_id=convo_id,
                    owner_id=owner.id,
                    content="Must not persist non-streaming!",
                )
            if expected_code is not None and isinstance(non_stream_exc.value, ConflictError):
                assert non_stream_exc.value.error_code == expected_code

            with pytest.raises(expected_exc) as stream_exc:
                await orchestrator.prepare_streaming_turn(
                    conversation_id=convo_id,
                    owner_id=owner.id,
                    content="Must not persist streaming!",
                )
            if expected_code is not None and isinstance(stream_exc.value, ConflictError):
                assert stream_exc.value.error_code == expected_code

            with create_unit_of_work(db_manager) as check_uow:
                count = (
                    check_uow.session.query(Message)
                    .filter(Message.conversation_id == convo_id)
                    .count()
                )
                assert count == 0
            assert guard.active_count == 0

        # Tampered private user agent with model_override -> 403 PermissionDeniedError (0 orphans),
        # and corrupted unknown scope + disabled status -> 404 NotFoundError (L-1 fail-closed).
        orig_get_fresh = AgentRepository.get_by_id_fresh

        def _intercept_get_fresh(self_repo: AgentRepository, aid: uuid.UUID) -> Agent | None:
            if aid == tampered_agent_id:
                return Agent(
                    id=tampered_agent_id,
                    slug="tampered-private",
                    name="Tampered Private",
                    scope="user",
                    owner_id=owner.id,
                    is_default=False,
                    status="active",
                    version=1,
                    system_instructions="Use prompt.",
                    model_override="nexa-mock-pro",
                )
            if aid == corrupted_agent_id:
                return Agent(
                    id=corrupted_agent_id,
                    slug="corrupted-scope",
                    name="Corrupted Scope",
                    scope="rogue",
                    owner_id=None,
                    is_default=False,
                    status="disabled",
                    version=1,
                    system_instructions="Rogue.",
                )
            return orig_get_fresh(self_repo, aid)

        monkeypatch.setattr(AgentRepository, "get_by_id_fresh", _intercept_get_fresh)

        for target_convo_id, target_exc in (
            (tampered_convo_id, PermissionDeniedError),
            (corrupted_scope_convo_id, NotFoundError),
        ):
            with pytest.raises(target_exc):
                await orchestrator.execute_turn(
                    conversation_id=target_convo_id,
                    owner_id=owner.id,
                    content="Blocked before insert",
                )
            with pytest.raises(target_exc):
                await orchestrator.prepare_streaming_turn(
                    conversation_id=target_convo_id,
                    owner_id=owner.id,
                    content="Blocked stream before insert",
                )
            with create_unit_of_work(db_manager) as msg_uow:
                assert (
                    msg_uow.session.query(Message)
                    .filter(Message.conversation_id == target_convo_id)
                    .count()
                    == 0
                )
            assert guard.active_count == 0

        # L-2: ConversationService session helper enforces owner and active-status preconditions.
        with create_unit_of_work(db_manager) as helper_uow:
            archived_row = helper_uow.session.get(Conversation, archived_convo_id)
            tampered_convo_row = helper_uow.session.get(Conversation, tampered_convo_id)
            assert archived_row is not None
            assert tampered_convo_row is not None
            with pytest.raises(NotFoundError):
                convo_service.append_user_message_and_load_history_in_session(
                    helper_uow.session,
                    conversation=tampered_convo_row,
                    owner_id=other.id,
                    validated_content="Wrong owner",
                    validated_metadata={},
                )
            with pytest.raises(ConflictError):
                convo_service.append_user_message_and_load_history_in_session(
                    helper_uow.session,
                    conversation=archived_row,
                    owner_id=owner.id,
                    validated_content="Archived",
                    validated_metadata={},
                )

        assert len(provider.calls) == calls_before
    finally:
        db_manager.dispose()


async def test_mid_turn_agent_mutation_cancellation_and_outcomes(tmp_path: Path) -> None:
    db_manager = _make_sqlite_db(tmp_path, "phase30b_mid_turn.db")
    convo_service = ConversationService(db_manager=db_manager)
    user_service = UserService(db_manager=db_manager)
    inference_started = asyncio.Event()
    allow_finish = asyncio.Event()
    stream_first_chunk = asyncio.Event()
    allow_stream_finish = asyncio.Event()
    should_fail = False
    recorded_outcomes: list[tuple[str, str]] = []

    class _SynchronizedSlowProvider(MockInferenceProvider):
        async def generate(self, request: InferenceRequest) -> Any:
            assert db_manager.get_engine().pool.checkedout() == 0  # type: ignore[attr-defined]
            inference_started.set()
            await allow_finish.wait()
            if should_fail:
                raise InferenceResponseError(
                    provider=self.provider_name,
                    reason="simulated_failure",
                )
            return await super().generate(request)

        async def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamDelta]:
            assert db_manager.get_engine().pool.checkedout() == 0  # type: ignore[attr-defined]
            yield InferenceStreamDelta(text="First ", finish_reason=None)
            stream_first_chunk.set()
            await allow_stream_finish.wait()
            yield InferenceStreamDelta(text="second.", finish_reason="stop")

    provider = _SynchronizedSlowProvider(default_model="nexa-mock-v1")
    settings = _make_settings()
    resolver = AgentPolicyResolver(settings)
    guard = ActiveTurnGuard()
    orchestrator = TurnOrchestrator(
        conversation_service=convo_service,
        inference_provider=provider,
        active_turn_guard=guard,
        max_output_tokens=settings.inference_max_output_tokens,
        default_system_prompt=settings.inference_system_prompt,
        agent_policy_resolver=resolver,
        on_turn_outcome=lambda kind, outcome: recorded_outcomes.append((kind, outcome)),
    )

    try:
        user = await user_service.create_user(email="midturn@example.com", display_name="Mid")
        agent_id = uuid.uuid4()
        convo_id = uuid.uuid4()
        with create_unit_of_work(db_manager) as uow:
            uow.session.add(
                Agent(
                    id=agent_id,
                    slug="mutable-agent",
                    name="Mutable Agent",
                    scope="user",
                    owner_id=user.id,
                    status="active",
                    version=1,
                    system_instructions="Original prompt v1.",
                )
            )
            uow.session.flush()
            uow.session.add(
                Conversation(
                    id=convo_id,
                    owner_id=user.id,
                    title="Mid Turn Chat",
                    agent_id=agent_id,
                )
            )
            uow.commit()

        # 1. Non-streaming mid-turn mutation & disable isolation.
        turn_task = asyncio.create_task(
            orchestrator.execute_turn(
                conversation_id=convo_id,
                owner_id=user.id,
                content="Run slowly.",
            )
        )
        await asyncio.wait_for(inference_started.wait(), timeout=5.0)
        with create_unit_of_work(db_manager) as edit_uow:
            row = edit_uow.session.get(Agent, agent_id)
            assert row is not None
            row.system_instructions = "Mutated prompt v2."
            row.version = 2
            row.status = "disabled"
            row.disabled_at = datetime.now(tz=UTC)
            edit_uow.commit()

        allow_finish.set()
        completed_turn = await turn_task
        assert completed_turn.agent_id == agent_id
        assert completed_turn.agent_version == 1
        assert completed_turn.assistant_message.metadata_json["agent_version"] == 1
        assert "Original prompt v1." in (provider.calls[-1].config.system_instruction or "")
        assert guard.active_count == 0

        with pytest.raises(ConflictError) as next_exc:
            await orchestrator.execute_turn(
                conversation_id=convo_id,
                owner_id=user.id,
                content="Should fail now.",
            )
        assert next_exc.value.error_code == "agent_unavailable"

        # 2. Streaming mid-turn mutation & disable isolation.
        with create_unit_of_work(db_manager) as enable_uow:
            row = enable_uow.session.get(Agent, agent_id)
            assert row is not None
            row.status = "active"
            row.disabled_at = None
            enable_uow.commit()

        stream_first_chunk.clear()
        allow_stream_finish.clear()
        stream_prep = await orchestrator.prepare_streaming_turn(
            conversation_id=convo_id,
            owner_id=user.id,
            content="Stream mid-turn mutation.",
        )

        async def _consume_stream() -> list[Any]:
            return [e async for e in orchestrator.stream_prepared_turn(stream_prep)]

        stream_task = asyncio.create_task(_consume_stream())
        await asyncio.wait_for(stream_first_chunk.wait(), timeout=5.0)
        with create_unit_of_work(db_manager) as stream_edit_uow:
            row = stream_edit_uow.session.get(Agent, agent_id)
            assert row is not None
            row.system_instructions = "Mutated prompt v3."
            row.version = 3
            row.status = "disabled"
            row.disabled_at = datetime.now(tz=UTC)
            stream_edit_uow.commit()
        allow_stream_finish.set()
        stream_completed_events = await stream_task
        stream_done = next(e for e in stream_completed_events if isinstance(e, TurnCompletedEvent))
        assert stream_done.result.agent_version == 2
        assert stream_done.result.assistant_message.metadata_json["agent_version"] == 2
        assert guard.active_count == 0

        # 3. Re-enable and verify deterministic non-streaming AND mid-stream cancellation.
        with create_unit_of_work(db_manager) as reenable_uow:
            row = reenable_uow.session.get(Agent, agent_id)
            assert row is not None
            row.status = "active"
            row.disabled_at = None
            reenable_uow.commit()

        sync_cancel_convo = Conversation(
            owner_id=user.id,
            title="Sync Cancel Agent Chat",
            agent_id=agent_id,
        )
        stream_cancel_convo = Conversation(
            owner_id=user.id,
            title="Stream Cancel Agent Chat",
            agent_id=agent_id,
        )
        fail_convo = Conversation(
            owner_id=user.id,
            title="Fail Outcome Convo",
            agent_id=agent_id,
        )
        with create_unit_of_work(db_manager) as uow:
            uow.session.add_all([sync_cancel_convo, stream_cancel_convo, fail_convo])
            uow.commit()

        inference_started.clear()
        allow_finish.clear()
        sync_cancel_task = asyncio.create_task(
            orchestrator.execute_turn(
                conversation_id=sync_cancel_convo.id,
                owner_id=user.id,
                content="Cancel non-streaming!",
            )
        )
        await asyncio.wait_for(inference_started.wait(), timeout=5.0)
        assert guard.request_cancel(user.id, sync_cancel_convo.id, reason="user_cancelled")
        with pytest.raises(ServiceUnavailableError) as sync_cancel_exc:
            await sync_cancel_task
        assert sync_cancel_exc.value.details["reason"] == "user_cancelled"
        assert guard.active_count == 0
        with create_unit_of_work(db_manager) as verify_sync_uow:
            sync_roles = [
                m.role
                for m in verify_sync_uow.session.query(Message)
                .filter(Message.conversation_id == sync_cancel_convo.id)
                .all()
            ]
            assert sync_roles == ["user"]

        # Mid-stream cancellation after first delta chunk is actually delivered to consumer.
        first_delta_delivered = asyncio.Event()
        stream_first_chunk.clear()
        allow_stream_finish.clear()
        cancel_prep = await orchestrator.prepare_streaming_turn(
            conversation_id=stream_cancel_convo.id,
            owner_id=user.id,
            content="Cancel me mid-stream.",
        )

        async def _consume_cancelled() -> list[Any]:
            collected: list[Any] = []
            async for ev in orchestrator.stream_prepared_turn(cancel_prep):
                collected.append(ev)
                if isinstance(ev, MessageDeltaEvent):
                    first_delta_delivered.set()
            return collected

        mid_stream_task = asyncio.create_task(_consume_cancelled())
        await asyncio.wait_for(first_delta_delivered.wait(), timeout=5.0)
        assert guard.request_cancel(user.id, stream_cancel_convo.id, reason="user_cancelled")
        allow_stream_finish.set()
        stream_events = await mid_stream_task
        assert any(isinstance(e, TurnStartedEvent) for e in stream_events)
        assert any(isinstance(e, MessageDeltaEvent) and e.delta == "First " for e in stream_events)
        assert any(
            isinstance(e, TurnCancelledEvent) and e.reason == "user_cancelled"
            for e in stream_events
        )
        assert guard.active_count == 0
        with create_unit_of_work(db_manager) as verify_uow:
            roles = [
                m.role
                for m in verify_uow.session.query(Message)
                .filter(Message.conversation_id == stream_cancel_convo.id)
                .all()
            ]
            assert roles == ["user"]

        # 4. Provider failure records ("turn", "failed") outcome cleanly.
        should_fail = True
        allow_finish.set()
        with pytest.raises(InferenceResponseError):
            await orchestrator.execute_turn(
                conversation_id=fail_convo.id,
                owner_id=user.id,
                content="Trigger provider error.",
            )

        assert ("turn", "completed") in recorded_outcomes
        assert ("stream", "completed") in recorded_outcomes
        assert ("turn", "cancelled") in recorded_outcomes
        assert ("stream", "cancelled") in recorded_outcomes
        assert ("turn", "failed") in recorded_outcomes
    finally:
        db_manager.dispose()


async def test_turn_orchestrator_fallback_settings_and_sampling_prevalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_manager = _make_sqlite_db(tmp_path, "phase30b_fallback_preval.db")
    convo_service = ConversationService(db_manager=db_manager)
    user_service = UserService(db_manager=db_manager)
    provider = MockInferenceProvider(default_model="nexa-mock-v1")
    guard = ActiveTurnGuard()

    # Construct resolver BEFORE poisoning NEXA_* env vars to verify fallback isolation below.
    capped_resolver = AgentPolicyResolver(_make_settings(inference_max_output_tokens=512))

    # Populate secrets AND deliberately invalid unrelated NEXA_* env vars to verify
    # fallback Settings.model_construct(...) neither leaks secrets nor fails on env.
    monkeypatch.setenv("NEXA_SECRET_KEY", "live-secret-should-not-leak")
    monkeypatch.setenv("NEXA_DATABASE_URL", "postgresql+psycopg://secret/db")
    monkeypatch.setenv("NEXA_GEMINI_API_KEY", "live-gemini-key")
    monkeypatch.setenv("NEXA_QDRANT_API_KEY", "live-qdrant-key")
    monkeypatch.setenv("NEXA_PORT", "not-a-valid-int")
    monkeypatch.setenv("NEXA_DB_LOCK_TIMEOUT_MS", "999999")

    legacy_large_prompt = "P" * 9000
    fallback_orch = TurnOrchestrator(
        conversation_service=convo_service,
        inference_provider=provider,
        active_turn_guard=guard,
        max_output_tokens=16384,
        default_system_prompt=legacy_large_prompt,
        agent_policy_resolver=None,
    )
    fallback_settings = fallback_orch._agent_policy_resolver.settings  # noqa: SLF001
    assert fallback_settings.secret_key is None
    assert fallback_settings.database_url is None
    assert fallback_settings.gemini_api_key is None
    assert fallback_settings.qdrant_api_key is None

    # Align ceiling when injected resolver cap is lower than omitted or larger arg.
    omitted_cap_orch = TurnOrchestrator(
        conversation_service=convo_service,
        inference_provider=provider,
        active_turn_guard=guard,
        agent_policy_resolver=capped_resolver,
    )
    oversized_cap_orch = TurnOrchestrator(
        conversation_service=convo_service,
        inference_provider=provider,
        active_turn_guard=guard,
        max_output_tokens=2048,
        agent_policy_resolver=capped_resolver,
    )
    assert omitted_cap_orch._max_output_tokens == 512  # noqa: SLF001
    assert oversized_cap_orch._max_output_tokens == 512  # noqa: SLF001

    try:
        user = await user_service.create_user(email="fallback@example.com", display_name="Fallback")
        agent_id = uuid.uuid4()
        agent_convo_id = uuid.uuid4()
        legacy_convo_id = uuid.uuid4()
        with create_unit_of_work(db_manager) as uow:
            uow.session.add(
                Agent(
                    id=agent_id,
                    slug="fallback-user-agent",
                    name="Fallback User Agent",
                    scope="user",
                    owner_id=user.id,
                    status="active",
                    system_instructions="Use fallback agent.",
                    max_output_tokens=4096,
                )
            )
            uow.session.flush()
            uow.session.add_all(
                [
                    Conversation(
                        id=agent_convo_id,
                        owner_id=user.id,
                        title="Agent Fallback Chat",
                        agent_id=agent_id,
                    ),
                    Conversation(
                        id=legacy_convo_id,
                        owner_id=user.id,
                        title="Legacy Fallback Chat",
                        agent_id=None,
                    ),
                ]
            )
            uow.commit()

        legacy_res = await fallback_orch.execute_turn(
            conversation_id=legacy_convo_id,
            owner_id=user.id,
            content="Legacy with large cap",
            max_output_tokens=16384,
        )
        assert legacy_res.model == "nexa-mock-v1"
        agent_res = await fallback_orch.execute_turn(
            conversation_id=agent_convo_id,
            owner_id=user.id,
            content="Agent with clamped cap",
            max_output_tokens=16384,
        )
        assert provider.calls[-1].config.max_output_tokens == 4096
        assert agent_res.agent_id == agent_id

        # Track DB sessions & ActiveTurnGuard to prove invalid sampling fails fast before both.
        open_calls = 0
        orig_open = db_manager.open_tracked_session

        def _counting_open() -> Any:
            nonlocal open_calls
            open_calls += 1
            return orig_open()

        monkeypatch.setattr(db_manager, "open_tracked_session", _counting_open)
        blocker = guard.acquire(user.id, agent_convo_id)
        try:
            for convo_target in (legacy_convo_id, agent_convo_id, uuid.uuid4()):
                for kwargs in (
                    {"max_output_tokens": 513},
                    {"max_output_tokens": 9000},
                    {"max_output_tokens": True},
                    {"max_output_tokens": 1.5},
                    {"max_output_tokens": float("nan")},
                    {"max_output_tokens": "100"},
                    {"temperature": True},
                    {"temperature": float("nan")},
                    {"temperature": float("inf")},
                    {"temperature": 10**400},
                    {"temperature": "0.5"},
                    {"top_p": False},
                    {"top_p": float("-inf")},
                    {"top_p": "0.9"},
                ):
                    with pytest.raises(ValidationError):
                        await omitted_cap_orch.execute_turn(
                            conversation_id=convo_target,
                            owner_id=user.id,
                            content="Should fail pre-validation.",
                            **kwargs,  # type: ignore[arg-type]
                        )
                    with pytest.raises(ValidationError):
                        await oversized_cap_orch.prepare_streaming_turn(
                            conversation_id=convo_target,
                            owner_id=user.id,
                            content="Should fail streaming pre-validation.",
                            **kwargs,  # type: ignore[arg-type]
                        )
            assert open_calls == 0
        finally:
            guard.release(user.id, agent_convo_id, turn_id=blocker.turn_id)
    finally:
        db_manager.dispose()


async def test_startup_builtin_agent_initialization_is_idempotent_and_non_fatal(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "startup_agents.db"
    db_url = f"sqlite+pysqlite:///{db_file.as_posix()}"

    # 1. Healthy DB with tables migrated -> startup seeds general-assistant and exposes resolver.
    setup_mgr = DatabaseManager(db_url)
    Base.metadata.create_all(setup_mgr.get_engine())
    setup_mgr.dispose()

    settings_ok = Settings(
        _env_file=None,
        env="testing",
        database_url=SecretStr(db_url),
        allowed_hosts="testserver,localhost,127.0.0.1",
        cors_origins="http://localhost:3000",
    )
    app_1 = create_app(settings=settings_ok)
    async with app_1.router.lifespan_context(app_1):
        assert hasattr(app_1.state, "agent_policy_resolver")
        with create_unit_of_work(app_1.state.db_manager) as uow_1:
            seeded = uow_1.session.get(Agent, DEFAULT_GENERAL_ASSISTANT_ID)
            assert seeded is not None
            assert seeded.slug == DEFAULT_GENERAL_ASSISTANT_SLUG
            seeded.description = "Admin edited description"
            uow_1.commit()

    # 2. Repeated startup preserves admin edits cleanly.
    app_2 = create_app(settings=settings_ok)
    async with app_2.router.lifespan_context(app_2):
        with create_unit_of_work(app_2.state.db_manager) as uow_2:
            reloaded = uow_2.session.get(Agent, DEFAULT_GENERAL_ASSISTANT_ID)
            assert reloaded is not None
            assert reloaded.description == "Admin edited description"

    # 3. Unmigrated empty DB (missing agents table) -> startup stays non-fatal.
    unmigrated_url = f"sqlite+pysqlite:///{(tmp_path / 'empty_unmigrated.db').as_posix()}"
    app_unmigrated = create_app(
        settings=Settings(
            _env_file=None,
            env="testing",
            database_url=SecretStr(unmigrated_url),
            allowed_hosts="testserver,localhost,127.0.0.1",
            cors_origins="http://localhost:3000",
        )
    )
    async with app_unmigrated.router.lifespan_context(app_unmigrated):
        assert app_unmigrated.state.lifecycle.state == "running"

    # 4. Canonical slug conflict in DB -> startup logs warning but remains non-fatal.
    conflict_url = f"sqlite+pysqlite:///{(tmp_path / 'conflict.db').as_posix()}"
    conflict_mgr = DatabaseManager(conflict_url)
    Base.metadata.create_all(conflict_mgr.get_engine())
    with Session(conflict_mgr.get_engine()) as session:
        session.add(
            Agent(
                id=uuid.uuid4(),
                slug=DEFAULT_GENERAL_ASSISTANT_SLUG,
                name="Rogue Conflict",
                scope="system",
                owner_id=None,
                is_default=False,
                status="active",
                system_instructions="Rogue",
            )
        )
        session.commit()
    conflict_mgr.dispose()

    app_conflict = create_app(
        settings=Settings(
            _env_file=None,
            env="testing",
            database_url=SecretStr(conflict_url),
            allowed_hosts="testserver,localhost,127.0.0.1",
            cors_origins="http://localhost:3000",
        )
    )
    async with app_conflict.router.lifespan_context(app_conflict):
        assert app_conflict.state.lifecycle.state == "running"
        with create_unit_of_work(app_conflict.state.db_manager) as check_uow:
            rogue_count: int = check_uow.session.execute(
                text("SELECT COUNT(*) FROM agents")
            ).scalar_one()
            assert rogue_count == 1


async def test_startup_lifecycle_post_db_hooks_timeout_cancel_and_postgres_guards(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_settings = Settings(_env_file=None, env="testing", db_health_check_timeout_seconds=0.5)

    class _MockDbManager(DatabaseManager):
        def __init__(self, *, configured: bool, health_state: str = "healthy") -> None:
            super().__init__(None)
            self._configured = configured
            self._health_state = health_state

        @property
        def is_configured(self) -> bool:
            return self._configured

        def check_connection(self) -> DatabaseHealth:
            return DatabaseHealth(
                state=self._health_state,  # type: ignore[arg-type]
                detail="mock",
                latency_ms=1.0,
            )

    # 1. Timeout in post_db_ready_hooks emits startup logs (not shutdown), stays running, cleans up.
    async def _slow_startup_hook() -> None:
        await asyncio.sleep(5.0)

    caplog.set_level(logging.WARNING, logger="nexa_ai.communication.lifecycle")
    timeout_lifecycle = ApplicationLifecycle(
        settings=base_settings,
        db_manager=_MockDbManager(configured=True, health_state="healthy"),
        event_dispatcher=EventDispatcher(),
        task_manager=BackgroundTaskManager(max_concurrent_tasks=4, shutdown_timeout_seconds=1.0),
        post_db_ready_hooks=(("slow_seed", _slow_startup_hook, 0.05),),
    )
    await timeout_lifecycle.startup()
    assert timeout_lifecycle.state == "running"
    assert any("Lifecycle startup hook timed out" in rec.message for rec in caplog.records)
    assert not any("shutdown hook timed out" in rec.message.lower() for rec in caplog.records)
    await timeout_lifecycle.shutdown()
    assert timeout_lifecycle.state == "stopped"

    # 2. Outer CancelledError during post_db_ready_hooks rolls back cleanly to "failed".
    cancel_started = asyncio.Event()

    async def _cancellable_startup_hook() -> None:
        cancel_started.set()
        await asyncio.sleep(5.0)

    cancel_lifecycle = ApplicationLifecycle(
        settings=base_settings,
        db_manager=_MockDbManager(configured=True, health_state="healthy"),
        event_dispatcher=EventDispatcher(),
        task_manager=BackgroundTaskManager(max_concurrent_tasks=4, shutdown_timeout_seconds=1.0),
        post_db_ready_hooks=(("cancel_seed", _cancellable_startup_hook, 5.0),),
    )
    startup_task = asyncio.create_task(cancel_lifecycle.startup())
    await asyncio.wait_for(cancel_started.wait(), timeout=5.0)
    startup_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await startup_task
    assert cancel_lifecycle.state == "failed"

    # 3. DB unconfigured or unhealthy skips post_db_ready_hooks cleanly.
    skipped_calls = 0

    async def _counting_hook() -> None:
        nonlocal skipped_calls
        skipped_calls += 1

    for mgr in (
        _MockDbManager(configured=False),
        _MockDbManager(configured=True, health_state="unhealthy"),
    ):
        lc = ApplicationLifecycle(
            settings=base_settings,
            db_manager=mgr,
            event_dispatcher=EventDispatcher(),
            task_manager=BackgroundTaskManager(
                max_concurrent_tasks=4,
                shutdown_timeout_seconds=1.0,
            ),
            post_db_ready_hooks=(("should_skip", _counting_hook, 1.0),),
        )
        await lc.startup()
        assert lc.state == "running"
        await lc.shutdown()
    assert skipped_calls == 0

    # 4. Repeated startup/shutdown/restart cycle runs post_db_ready_hooks each startup cleanly.
    cycle_calls = 0

    async def _cycle_hook() -> None:
        nonlocal cycle_calls
        cycle_calls += 1

    restart_lc = ApplicationLifecycle(
        settings=base_settings,
        db_manager=_MockDbManager(configured=True, health_state="healthy"),
        event_dispatcher=EventDispatcher(),
        task_manager=BackgroundTaskManager(max_concurrent_tasks=4, shutdown_timeout_seconds=1.0),
        post_db_ready_hooks=(("cycle_hook", _cycle_hook, 1.0),),
    )
    await restart_lc.startup()
    await restart_lc.shutdown()
    await restart_lc.startup()
    await restart_lc.shutdown()
    assert cycle_calls == 2

    # 5. Main builtin startup hook issues bounded SET LOCAL statement_timeout & lock_timeout on PG.
    app_pg = create_app(
        settings=Settings(
            _env_file=None,
            env="testing",
            db_health_check_timeout_seconds=1.2,
            db_statement_timeout_ms=15_000,
            db_lock_timeout_ms=5_000,
            allowed_hosts="testserver,localhost,127.0.0.1",
            cors_origins="http://localhost:3000",
        )
    )
    executed_sql: list[str] = []

    class _FakeDialect:
        name = "postgresql"

    class _FakeBind:
        dialect = _FakeDialect()

    class _FakeSession:
        def get_bind(self) -> Any:
            return _FakeBind()

        def execute(self, stmt: Any, *_args: Any, **_kwargs: Any) -> Any:
            executed_sql.append(str(stmt))
            return None

    class _FakeUow:
        session = _FakeSession()

        def __enter__(self) -> _FakeUow:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def commit(self) -> None:
            return None

    class _DummyResult:
        inserted_ids = ()
        existing_ids = (DEFAULT_GENERAL_ASSISTANT_ID,)
        default_agent_id = DEFAULT_GENERAL_ASSISTANT_ID

    monkeypatch.setattr("nexa_ai.main.create_unit_of_work", lambda _mgr: _FakeUow())
    monkeypatch.setattr("nexa_ai.main.ensure_builtin_agents", lambda _sess: _DummyResult())

    _hook_name, builtin_hook, _budget = app_pg.state.lifecycle._post_db_ready_hooks[0]  # noqa: SLF001
    await builtin_hook()
    assert any("SET LOCAL statement_timeout =" in s for s in executed_sql)
    assert any("SET LOCAL lock_timeout =" in s for s in executed_sql)
