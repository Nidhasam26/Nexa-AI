"""Unit tests for TurnOrchestrator, ActiveTurnGuard, history policy, and failure handling."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event

from nexa_ai.communication.domain_events import MessageCreatedEvent
from nexa_ai.communication.events import EventDispatcher
from nexa_ai.communication.services import MAX_MESSAGE_CONTENT_LENGTH, ConversationService
from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from nexa_ai.core.orm import Base
from nexa_ai.inference import (
    InferenceRateLimitError,
    InferenceRequest,
    InferenceResponseError,
    InferenceTimeoutError,
    MockInferenceProvider,
)
from nexa_ai.intelligence import ActiveTurnGuard, TurnOrchestrator
from nexa_ai.security import UserService

pytestmark = pytest.mark.unit


def _make_sqlite_db(tmp_path: Path) -> DatabaseManager:
    db_file = tmp_path / "phase22_turns_unit.db"
    manager = DatabaseManager(f"sqlite+pysqlite:///{db_file.as_posix()}")
    engine = manager.get_engine()

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return manager


async def test_turn_orchestrator_history_window_system_tool_policy_and_events(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db(tmp_path)
    dispatcher = EventDispatcher()
    events: list[MessageCreatedEvent] = []

    async def _on_msg(evt: MessageCreatedEvent) -> None:
        events.append(evt)

    dispatcher.subscribe(MessageCreatedEvent, _on_msg)
    user_service = UserService(db_manager=db_manager, event_publisher=dispatcher)
    convo_service = ConversationService(db_manager=db_manager, event_publisher=dispatcher)
    provider = MockInferenceProvider(default_model="nexa-mock-v1")

    orchestrator = TurnOrchestrator(
        conversation_service=convo_service,
        inference_provider=provider,
        max_history_messages=4,
        max_output_tokens=512,
        default_system_prompt="You are Nexa.",
    )

    try:
        user = await user_service.create_user(email="orch@example.com", display_name="Orch")
        convo = await convo_service.create_conversation(owner_id=user.id, title="History Test")

        # Seed historical system, user, tool, and assistant messages.
        await convo_service.append_generated_message(
            conversation_id=convo.id,
            owner_id=user.id,
            role="system",
            content="Conversation system context.",
        )
        await convo_service.append_user_message(
            conversation_id=convo.id,
            owner_id=user.id,
            content="Old user message",
        )
        await convo_service.append_generated_message(
            conversation_id=convo.id,
            owner_id=user.id,
            role="tool",
            content='{"tool_output": "ignored_in_phase_2_2"}',
        )
        await convo_service.append_generated_message(
            conversation_id=convo.id,
            owner_id=user.id,
            role="assistant",
            content="Old assistant reply",
        )
        events.clear()

        result = await orchestrator.execute_turn(
            conversation_id=convo.id,
            owner_id=user.id,
            content="Latest question",
            temperature=0.4,
            max_output_tokens=200,
        )

        assert result.user_message.sequence_number == 5
        assert result.user_message.role == "user"
        assert result.user_message.sender_user_id == user.id

        assert result.assistant_message.sequence_number == 6
        assert result.assistant_message.role == "assistant"
        assert result.assistant_message.sender_user_id is None
        assert result.assistant_message.metadata_json["provider"] == "mock"
        assert result.assistant_message.metadata_json["model"] == "nexa-mock-v1"
        assert result.assistant_message.metadata_json["in_reply_to_message_id"] == str(
            result.user_message.id
        )

        # History window of 4 up to seq 5 loaded seq 2, 3 (tool -> skipped), 4, 5.
        sent = provider.calls[-1]
        assert sent.config.system_instruction == "You are Nexa."
        assert sent.config.model == "nexa-mock-v1"
        assert [(m.role, m.content) for m in sent.messages] == [
            ("user", "Old user message"),
            ("assistant", "Old assistant reply"),
            ("user", "Latest question"),
        ]
        assert all(m.role != "tool" for m in sent.messages)

        # Verify historical system message is preserved when within history window.
        orchestrator_wide = TurnOrchestrator(
            conversation_service=convo_service,
            inference_provider=provider,
            max_history_messages=10,
        )
        await orchestrator_wide.execute_turn(
            conversation_id=convo.id,
            owner_id=user.id,
            content="Check system history",
        )
        wide_sent = provider.calls[-1]
        assert wide_sent.messages[0].role == "system"
        assert wide_sent.messages[0].content == "Conversation system context."
        assert all(m.role != "tool" for m in wide_sent.messages)

        # Both user and assistant MessageCreatedEvents emitted.
        assert [(e.role, e.sequence_number) for e in events[:2]] == [
            ("user", 5),
            ("assistant", 6),
        ]

        # Rejects max_output_tokens above server cap.
        with pytest.raises(ValidationError):
            await orchestrator.execute_turn(
                conversation_id=convo.id,
                owner_id=user.id,
                content="Too many tokens",
                max_output_tokens=9999,
            )
    finally:
        db_manager.dispose()


async def test_turn_orchestrator_preserves_user_message_on_provider_failures_and_oversized_output(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db(tmp_path)
    user_service = UserService(db_manager=db_manager)
    convo_service = ConversationService(db_manager=db_manager)
    provider = MockInferenceProvider()
    orchestrator = TurnOrchestrator(
        conversation_service=convo_service,
        inference_provider=provider,
    )

    try:
        user = await user_service.create_user(email="fail@example.com", display_name="Fail")
        convo = await convo_service.create_conversation(owner_id=user.id, title="Failure Test")

        # 1. Timeout preserves user message (seq 1) and persists no assistant row.
        provider.set_failure_mode("timeout")
        with pytest.raises(InferenceTimeoutError) as err:
            await orchestrator.execute_turn(
                conversation_id=convo.id,
                owner_id=user.id,
                content="Will time out",
            )
        assert "user_message_id" in err.value.details
        msgs = convo_service.list_messages(conversation_id=convo.id, owner_id=user.id)
        assert msgs.total == 1
        assert msgs.items[0].role == "user"
        assert msgs.items[0].content == "Will time out"

        # 2. Upstream rate limit preserves user message (seq 2).
        provider.set_failure_mode("rate_limit")
        with pytest.raises(InferenceRateLimitError) as rl_err:
            await orchestrator.execute_turn(
                conversation_id=convo.id,
                owner_id=user.id,
                content="Will hit upstream 429",
            )
        assert rl_err.value.status_code == 503
        assert rl_err.value.details["upstream_throttled"] is True
        msgs = convo_service.list_messages(conversation_id=convo.id, owner_id=user.id)
        assert msgs.total == 2

        # 3. Oversized assistant reply rejected without persisting invalid assistant row.
        oversized_provider = MockInferenceProvider(
            fixed_response="x" * (MAX_MESSAGE_CONTENT_LENGTH + 1)
        )
        oversized_orch = TurnOrchestrator(
            conversation_service=convo_service,
            inference_provider=oversized_provider,
        )
        with pytest.raises(InferenceResponseError) as size_err:
            await oversized_orch.execute_turn(
                conversation_id=convo.id,
                owner_id=user.id,
                content="Trigger huge reply",
            )
        assert size_err.value.reason == "output_too_large"
        msgs = convo_service.list_messages(conversation_id=convo.id, owner_id=user.id)
        assert msgs.total == 3
        assert all(m.role == "user" for m in msgs.items)
    finally:
        db_manager.dispose()


async def test_turn_orchestrator_revalidates_state_mid_inference_and_enforces_active_guard(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db(tmp_path)
    user_service = UserService(db_manager=db_manager)
    convo_service = ConversationService(db_manager=db_manager)

    try:
        user = await user_service.create_user(email="state@example.com", display_name="State")
        c1 = await convo_service.create_conversation(owner_id=user.id, title="Archive Mid Turn")
        c2 = await convo_service.create_conversation(owner_id=user.id, title="Delete Mid Turn")
        c3 = await convo_service.create_conversation(owner_id=user.id, title="Suspend Mid Turn")
        c4 = await convo_service.create_conversation(owner_id=user.id, title="Concurrent Guard")

        # 1. Archiving conversation during inference blocks assistant persistence (409).
        entered = asyncio.Event()
        proceed = asyncio.Event()

        class _GateProvider(MockInferenceProvider):
            async def generate(self, request: InferenceRequest) -> Any:
                entered.set()
                await proceed.wait()
                return await super().generate(request)

        gate_provider = _GateProvider()
        orch = TurnOrchestrator(
            conversation_service=convo_service,
            inference_provider=gate_provider,
        )

        turn_task = asyncio.create_task(
            orch.execute_turn(conversation_id=c1.id, owner_id=user.id, content="Before archive")
        )
        await entered.wait()
        await convo_service.archive_conversation(conversation_id=c1.id, owner_id=user.id)
        proceed.set()
        with pytest.raises(ConflictError):
            await turn_task
        c1_msgs = convo_service.list_messages(conversation_id=c1.id, owner_id=user.id)
        assert c1_msgs.total == 1 and c1_msgs.items[0].role == "user"

        # 2. Soft-deleting conversation during inference blocks assistant persistence (404).
        entered.clear()
        proceed.clear()
        turn_task = asyncio.create_task(
            orch.execute_turn(conversation_id=c2.id, owner_id=user.id, content="Before delete")
        )
        await entered.wait()
        await convo_service.soft_delete_conversation(conversation_id=c2.id, owner_id=user.id)
        proceed.set()
        with pytest.raises(NotFoundError):
            await turn_task

        # 3. Concurrent in-process turn on same conversation rejected with 409; released after.
        guard = ActiveTurnGuard()
        entered.clear()
        proceed.clear()
        guarded_orch = TurnOrchestrator(
            conversation_service=convo_service,
            inference_provider=gate_provider,
            active_turn_guard=guard,
        )
        first_task = asyncio.create_task(
            guarded_orch.execute_turn(
                conversation_id=c4.id,
                owner_id=user.id,
                content="First in-flight",
            )
        )
        await entered.wait()
        assert guard.is_active(c4.id) is True

        with pytest.raises(ConflictError):
            await guarded_orch.execute_turn(
                conversation_id=c4.id,
                owner_id=user.id,
                content="Overlapping second turn",
            )

        proceed.set()
        completed = await first_task
        assert completed.assistant_message.sequence_number == 2
        assert guard.is_active(c4.id) is False

        # 4. Suspending user during inference blocks assistant persistence (403).
        entered.clear()
        proceed.clear()
        turn_task = asyncio.create_task(
            orch.execute_turn(conversation_id=c3.id, owner_id=user.id, content="Before suspend")
        )
        await entered.wait()
        await user_service.suspend_user(user.id)
        proceed.set()
        with pytest.raises(PermissionDeniedError):
            await turn_task
    finally:
        db_manager.dispose()
