"""Unit tests for TurnOrchestrator, ActiveTurnGuard, history policy, and failure handling."""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections.abc import AsyncIterator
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
    RateLimitError,
    ServiceUnavailableError,
    ValidationError,
)
from nexa_ai.core.orm import Base
from nexa_ai.inference import (
    InferenceRateLimitError,
    InferenceRequest,
    InferenceResponse,
    InferenceResponseError,
    InferenceStreamDelta,
    InferenceTimeoutError,
    InferenceUnavailableError,
    MockInferenceProvider,
)
from nexa_ai.intelligence import (
    ActiveTurnGuard,
    ActiveTurnHandle,
    MessageDeltaEvent,
    TurnCancelledEvent,
    TurnCompletedEvent,
    TurnErrorEvent,
    TurnOrchestrator,
    TurnStartedEvent,
)
from nexa_ai.monitoring import OperationalMetrics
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


async def test_streaming_turn_happy_path_empty_oversized_and_mid_stream_failure(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db(tmp_path)
    user_service = UserService(db_manager=db_manager)
    convo_service = ConversationService(db_manager=db_manager)

    try:
        user = await user_service.create_user(email="stream-unit@example.com", display_name="SU")
        convo = await convo_service.create_conversation(owner_id=user.id, title="Stream Unit")

        # 1. Happy path: turn.started -> message.delta* -> turn.completed + DB persistence.
        provider = MockInferenceProvider(fixed_response="one two three")
        orch = TurnOrchestrator(
            conversation_service=convo_service,
            inference_provider=provider,
        )
        prepared = await orch.prepare_streaming_turn(
            conversation_id=convo.id,
            owner_id=user.id,
            content="Count to three",
        )
        events = [evt async for evt in orch.stream_prepared_turn(prepared)]
        assert isinstance(events[0], TurnStartedEvent)
        deltas = [e for e in events if isinstance(e, MessageDeltaEvent)]
        assert "".join(d.delta for d in deltas) == "one two three"
        assert [d.index for d in deltas] == [0, 1, 2]
        assert isinstance(events[-1], TurnCompletedEvent)
        assert events[-1].result.assistant_message.sequence_number == 2
        assert events[-1].result.assistant_message.metadata_json["streamed"] is True

        # 2. Mid-stream provider error emits partial deltas then TurnErrorEvent; zero assistant row.
        provider.set_failure_mode("unavailable", fail_after_chunks=1)
        prep_fail = await orch.prepare_streaming_turn(
            conversation_id=convo.id,
            owner_id=user.id,
            content="Fail mid-stream",
        )
        fail_events = [evt async for evt in orch.stream_prepared_turn(prep_fail)]
        assert any(isinstance(e, MessageDeltaEvent) for e in fail_events)
        assert isinstance(fail_events[-1], TurnErrorEvent)
        assert fail_events[-1].code == "inference_unavailable"
        msgs = convo_service.list_messages(conversation_id=convo.id, owner_id=user.id)
        assert msgs.total == 3 and msgs.items[-1].role == "user"

        # 3. Empty streamed response emits TurnErrorEvent; nothing persisted.
        empty_provider = MockInferenceProvider(fixed_response="   ")
        empty_orch = TurnOrchestrator(
            conversation_service=convo_service,
            inference_provider=empty_provider,
        )
        prep_empty = await empty_orch.prepare_streaming_turn(
            conversation_id=convo.id,
            owner_id=user.id,
            content="Trigger empty stream",
        )
        empty_events = [evt async for evt in empty_orch.stream_prepared_turn(prep_empty)]
        assert isinstance(empty_events[-1], TurnErrorEvent)
        assert empty_events[-1].code == "inference_invalid_response"
        assert convo_service.list_messages(conversation_id=convo.id, owner_id=user.id).total == 4

        # 4. Oversized streamed output aborts immediately mid-stream without persisting.
        big_provider = MockInferenceProvider(
            fixed_response="x" * (MAX_MESSAGE_CONTENT_LENGTH + 10)
        )
        big_orch = TurnOrchestrator(
            conversation_service=convo_service,
            inference_provider=big_provider,
        )
        prep_big = await big_orch.prepare_streaming_turn(
            conversation_id=convo.id,
            owner_id=user.id,
            content="Trigger oversized stream",
        )
        big_events = [evt async for evt in big_orch.stream_prepared_turn(prep_big)]
        assert isinstance(big_events[-1], TurnErrorEvent)
        assert big_events[-1].details["reason"] == "output_too_large"
        assert convo_service.list_messages(conversation_id=convo.id, owner_id=user.id).total == 5
    finally:
        db_manager.dispose()


async def test_streaming_turn_cancellation_disconnect_shutdown_and_tx_b_revalidation(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db(tmp_path)
    user_service = UserService(db_manager=db_manager)
    convo_service = ConversationService(db_manager=db_manager)

    try:
        user = await user_service.create_user(email="cancel-unit@example.com", display_name="CU")
        other = await user_service.create_user(email="other-unit@example.com", display_name="OU")
        c1 = await convo_service.create_conversation(owner_id=user.id, title="Cancel Stream")
        c2 = await convo_service.create_conversation(owner_id=user.id, title="Shutdown Stream")
        c3 = await convo_service.create_conversation(owner_id=user.id, title="Archive Stream")
        c4 = await convo_service.create_conversation(owner_id=user.id, title="Disconnect Stream")

        guard = ActiveTurnGuard()

        class _GatedStreamProvider(MockInferenceProvider):
            def __init__(self) -> None:
                super().__init__(fixed_response="chunk1 chunk2")
                self.chunk1_emitted = asyncio.Event()
                self.release = asyncio.Event()

            async def stream(self, request: InferenceRequest) -> Any:
                try:
                    yield InferenceStreamDelta(text="chunk1 ")
                    self.chunk1_emitted.set()
                    await self.release.wait()
                    yield InferenceStreamDelta(text="chunk2", finish_reason="stop")
                except asyncio.CancelledError:
                    self._cancelled_streams += 1
                    raise

        # 1. Explicit user cancellation emits TurnCancelledEvent, cancels provider, discards draft.
        provider = _GatedStreamProvider()
        orch = TurnOrchestrator(
            conversation_service=convo_service,
            inference_provider=provider,
            active_turn_guard=guard,
        )
        prep = await orch.prepare_streaming_turn(
            conversation_id=c1.id,
            owner_id=user.id,
            content="Cancel me mid-stream",
        )
        # Other user cannot cancel owner's turn.
        assert guard.request_cancel(other.id, c1.id) is None

        collected: list[Any] = []

        async def _run_stream() -> None:
            async for evt in orch.stream_prepared_turn(prep):
                collected.append(evt)

        stream_task = asyncio.create_task(_run_stream())
        await provider.chunk1_emitted.wait()
        cancelled_handle = guard.request_cancel(user.id, c1.id, reason="user_cancelled")
        assert cancelled_handle is not None
        await stream_task

        assert isinstance(collected[-1], TurnCancelledEvent)
        assert collected[-1].reason == "user_cancelled"
        assert provider.cancelled_streams == 1
        assert guard.is_active(c1.id, owner_id=user.id) is False
        c1_msgs = convo_service.list_messages(conversation_id=c1.id, owner_id=user.id)
        assert c1_msgs.total == 1 and c1_msgs.items[0].role == "user"

        # 2. Shutdown cancels active stream with reason='server_shutdown' and waits cleanup.
        provider2 = _GatedStreamProvider()
        orch2 = TurnOrchestrator(
            conversation_service=convo_service,
            inference_provider=provider2,
            active_turn_guard=guard,
        )
        prep2 = await orch2.prepare_streaming_turn(
            conversation_id=c2.id,
            owner_id=user.id,
            content="Shutdown mid-stream",
        )
        collected2: list[Any] = []

        async def _run_stream2() -> None:
            async for evt in orch2.stream_prepared_turn(prep2):
                collected2.append(evt)

        stream_task2 = asyncio.create_task(_run_stream2())
        await provider2.chunk1_emitted.wait()
        cancelled_count = await guard.cancel_all_for_shutdown(timeout_seconds=2.0)
        assert cancelled_count == 1
        await stream_task2
        assert isinstance(collected2[-1], TurnCancelledEvent)
        assert collected2[-1].reason == "server_shutdown"
        assert guard.active_count == 0
        assert convo_service.list_messages(conversation_id=c2.id, owner_id=user.id).total == 1
        guard.allow_turns()

        # 3. Client disconnect (CancelledError) cancels upstream and releases guard cleanly.
        provider4 = _GatedStreamProvider()
        orch4 = TurnOrchestrator(
            conversation_service=convo_service,
            inference_provider=provider4,
            active_turn_guard=guard,
        )
        prep4 = await orch4.prepare_streaming_turn(
            conversation_id=c4.id,
            owner_id=user.id,
            content="Disconnect mid-stream",
        )

        async def _run_stream4() -> None:
            async for _ in orch4.stream_prepared_turn(prep4):
                pass

        stream_task4 = asyncio.create_task(_run_stream4())
        await provider4.chunk1_emitted.wait()
        stream_task4.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stream_task4
        assert provider4.cancelled_streams == 1
        assert guard.is_active(c4.id, owner_id=user.id) is False
        assert convo_service.list_messages(conversation_id=c4.id, owner_id=user.id).total == 1

        # 4. Archiving conversation mid-stream causes Tx B to fail safely with TurnErrorEvent.
        provider3 = _GatedStreamProvider()
        orch3 = TurnOrchestrator(
            conversation_service=convo_service,
            inference_provider=provider3,
            active_turn_guard=guard,
        )
        prep3 = await orch3.prepare_streaming_turn(
            conversation_id=c3.id,
            owner_id=user.id,
            content="Archive mid-stream",
        )
        collected3: list[Any] = []

        async def _run_stream3() -> None:
            async for evt in orch3.stream_prepared_turn(prep3):
                collected3.append(evt)

        stream_task3 = asyncio.create_task(_run_stream3())
        await provider3.chunk1_emitted.wait()
        await convo_service.archive_conversation(conversation_id=c3.id, owner_id=user.id)
        provider3.release.set()
        await stream_task3
        assert isinstance(collected3[-1], TurnErrorEvent)
        assert collected3[-1].code == "conflict"
        assert convo_service.list_messages(conversation_id=c3.id, owner_id=user.id).total == 1

        # 5. Cancellation/completion race: once mark_persisting() is set, cancel returns None.
        h = guard.acquire(user.id, c1.id)
        h.mark_persisting()
        assert guard.request_cancel(user.id, c1.id) is None
        guard.release(user.id, c1.id, turn_id=h.turn_id)
    finally:
        db_manager.dispose()


async def test_active_turn_guard_enforces_per_user_and_global_caps_without_leaks(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db(tmp_path)
    user_service = UserService(db_manager=db_manager)
    convo_service = ConversationService(db_manager=db_manager)

    try:
        u1 = await user_service.create_user(email="cap1@example.com", display_name="Cap 1")
        u2 = await user_service.create_user(email="cap2@example.com", display_name="Cap 2")
        c1 = await convo_service.create_conversation(owner_id=u1.id, title="U1 C1")
        c2 = await convo_service.create_conversation(owner_id=u1.id, title="U1 C2")
        c3 = await convo_service.create_conversation(owner_id=u1.id, title="U1 C3")
        c4 = await convo_service.create_conversation(owner_id=u2.id, title="U2 C1")
        c5 = await convo_service.create_conversation(owner_id=u2.id, title="U2 C2")

        guard = ActiveTurnGuard(
            max_concurrent_turns_per_user=2,
            max_concurrent_turns_global=3,
        )

        # User 1 can acquire 2 distinct conversations.
        h1 = guard.acquire(u1.id, c1.id)
        h2 = guard.acquire(u1.id, c2.id)
        assert guard.active_count == 2
        assert guard.active_count_for_user(u1.id) == 2

        # Same conversation overlap still raises 409 ConflictError (NOT 429).
        with pytest.raises(ConflictError):
            guard.acquire(u1.id, c1.id)

        # 3rd concurrent conversation for user 1 hits per-user cap -> 429 RateLimitError.
        with pytest.raises(RateLimitError) as user_cap_err:
            guard.acquire(u1.id, c3.id)
        assert user_cap_err.value.status_code == 429
        assert user_cap_err.value.retry_after_seconds == 5

        # User 2 acquires 1st slot -> hits global cap of 3.
        h3 = guard.acquire(u2.id, c4.id)
        assert guard.active_count == 3

        # User 2's 2nd slot hits global cap -> 429 RateLimitError.
        with pytest.raises(RateLimitError) as global_cap_err:
            guard.acquire(u2.id, c5.id)
        assert global_cap_err.value.status_code == 429
        assert global_cap_err.value.retry_after_seconds == 5

        # Releasing permits frees both per-user and global slots cleanly.
        guard.release(u1.id, c1.id, turn_id=h1.turn_id)
        assert guard.active_count == 2
        assert guard.active_count_for_user(u1.id) == 1

        h4 = guard.acquire(u2.id, c5.id)
        assert guard.active_count == 3
        guard.release(u1.id, c2.id, turn_id=h2.turn_id)
        guard.release(u2.id, c4.id, turn_id=h3.turn_id)
        guard.release(u2.id, c5.id, turn_id=h4.turn_id)
        assert guard.active_count == 0
        assert guard.active_count_for_user(u1.id) == 0
        assert guard.active_count_for_user(u2.id) == 0

        # Provider error inside TurnOrchestrator releases per-user & global slots cleanly.
        failing_provider = MockInferenceProvider()
        failing_provider.set_failure_mode("unavailable")
        orch = TurnOrchestrator(
            conversation_service=convo_service,
            inference_provider=failing_provider,
            active_turn_guard=guard,
        )
        with pytest.raises(InferenceUnavailableError):
            await orch.execute_turn(
                conversation_id=c1.id,
                owner_id=u1.id,
                content="Should fail and release guard",
            )
        assert guard.active_count == 0
        assert guard.active_count_for_user(u1.id) == 0
    finally:
        db_manager.dispose()


async def test_execute_turn_shutdown_cancellation_preserves_user_msg_and_skips_assistant(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db(tmp_path)
    user_service = UserService(db_manager=db_manager)
    convo_service = ConversationService(db_manager=db_manager)
    started = asyncio.Event()

    class _SlowProvider:
        provider_name = "slow-test"
        default_model = "slow-v1"

        async def generate(self, request: InferenceRequest) -> InferenceResponse:
            _ = request
            started.set()
            await asyncio.sleep(10.0)
            return InferenceResponse(
                content="Should never persist",
                provider=self.provider_name,
                model=self.default_model,
            )

        async def aclose(self) -> None:
            return None

    guard = ActiveTurnGuard()
    metrics = OperationalMetrics()
    orch = TurnOrchestrator(
        conversation_service=convo_service,
        inference_provider=_SlowProvider(),  # type: ignore[arg-type]
        active_turn_guard=guard,
        on_turn_outcome=lambda kind, outcome: metrics.record_turn_outcome(
            kind=kind, outcome=outcome
        ),
    )

    try:
        user = await user_service.create_user(
            email="nonstream-cancel@example.com",
            display_name="NonStream Cancel",
        )
        conv = await convo_service.create_conversation(owner_id=user.id, title="Cancel Turn")

        turn_task = asyncio.create_task(
            orch.execute_turn(
                conversation_id=conv.id,
                owner_id=user.id,
                content="User question preserved",
            )
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)

        cancelled = await guard.cancel_all_for_shutdown(timeout_seconds=2.0)
        assert cancelled == 1

        with pytest.raises(ServiceUnavailableError) as exc_info:
            await turn_task
        assert exc_info.value.status_code == 503
        assert "user_message_id" in exc_info.value.details
        assert exc_info.value.details["reason"] == "server_shutdown"

        messages = convo_service.list_messages(conversation_id=conv.id, owner_id=user.id).items
        assert len(messages) == 1
        assert messages[0].role == "user"
        assert messages[0].content == "User question preserved"

        snap = metrics.snapshot()
        assert snap.turns_completed == 0
        assert snap.turns_failed == 0
        assert snap.turns_cancelled == 1
        assert guard.active_count == 0

        # New turns are rejected once guard entered shutdown.
        with pytest.raises(ServiceUnavailableError, match="shutting down"):
            guard.acquire(user.id, conv.id)
    finally:
        db_manager.dispose()


async def test_execute_turn_late_response_cannot_persist_and_outer_cancelled_propagates(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db(tmp_path)
    user_service = UserService(db_manager=db_manager)
    convo_service = ConversationService(db_manager=db_manager)

    class _SuppressingProvider:
        provider_name = "suppress-test"
        default_model = "suppress-v1"

        def __init__(self) -> None:
            self.entered = asyncio.Event()
            self.mode = "suppress"

        async def generate(self, request: InferenceRequest) -> InferenceResponse:
            _ = request
            self.entered.set()
            if self.mode == "suppress":
                try:
                    await asyncio.sleep(10.0)
                except asyncio.CancelledError:
                    # Deliberately suppress cancellation and return a late draft.
                    return InferenceResponse(
                        content="Late draft must never persist",
                        provider=self.provider_name,
                        model=self.default_model,
                    )
            await asyncio.sleep(10.0)
            return InferenceResponse(
                content="Never reached",
                provider=self.provider_name,
                model=self.default_model,
            )

        async def aclose(self) -> None:
            return None

    provider = _SuppressingProvider()
    guard = ActiveTurnGuard()
    metrics = OperationalMetrics()
    orch = TurnOrchestrator(
        conversation_service=convo_service,
        inference_provider=provider,  # type: ignore[arg-type]
        active_turn_guard=guard,
        on_turn_outcome=lambda kind, outcome: metrics.record_turn_outcome(
            kind=kind, outcome=outcome
        ),
    )

    try:
        user = await user_service.create_user(
            email="late-draft@example.com",
            display_name="Late Draft",
        )
        conv = await convo_service.create_conversation(owner_id=user.id, title="Late Draft")

        # 1. Cancellation-suppressing provider returns late response -> try_begin_persisting
        #    blocks Tx B so zero assistant message is persisted.
        t1 = asyncio.create_task(
            orch.execute_turn(conversation_id=conv.id, owner_id=user.id, content="msg1")
        )
        await asyncio.wait_for(provider.entered.wait(), timeout=2.0)
        assert guard.request_cancel(user.id, conv.id, reason="user_cancelled") is not None
        with pytest.raises(ServiceUnavailableError):
            await t1

        msgs = convo_service.list_messages(conversation_id=conv.id, owner_id=user.id).items
        assert [m.role for m in msgs] == ["user"]
        assert metrics.snapshot().turns_cancelled == 1
        assert metrics.snapshot().turns_completed == 0

        # 2. Outer asyncio.CancelledError injected into execute_turn propagates untouched.
        provider.mode = "normal"
        provider.entered.clear()
        t2 = asyncio.create_task(
            orch.execute_turn(conversation_id=conv.id, owner_id=user.id, content="msg2")
        )
        await asyncio.wait_for(provider.entered.wait(), timeout=2.0)
        t2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t2
        assert metrics.snapshot().turns_cancelled == 2
        assert guard.active_count == 0
    finally:
        db_manager.dispose()


async def test_stream_race_cancel_during_disconnect_check_and_persistence_wins(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db(tmp_path)
    user_service = UserService(db_manager=db_manager)
    convo_service = ConversationService(db_manager=db_manager)

    class _FastStreamProvider:
        provider_name = "fast-stream"
        default_model = "fast-stream-v1"

        async def generate(self, request: InferenceRequest) -> InferenceResponse:
            _ = request
            return InferenceResponse(
                content="unused",
                provider=self.provider_name,
                model=self.default_model,
            )

        async def aclose(self) -> None:
            return None

        async def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamDelta]:
            _ = request
            yield InferenceStreamDelta(text="streamed reply", finish_reason="stop")

    guard = ActiveTurnGuard()
    metrics = OperationalMetrics()
    orch = TurnOrchestrator(
        conversation_service=convo_service,
        inference_provider=_FastStreamProvider(),  # type: ignore[arg-type]
        active_turn_guard=guard,
        on_turn_outcome=lambda kind, outcome: metrics.record_turn_outcome(
            kind=kind, outcome=outcome
        ),
    )

    try:
        user = await user_service.create_user(
            email="stream-race@example.com",
            display_name="Stream Race",
        )
        conv = await convo_service.create_conversation(owner_id=user.id, title="Stream Race")

        # 1. Cancellation arrives DURING `await _check_disconnected()` (which returns False):
        #    atomic try_begin_persisting() must block Tx B so zero assistant message persists.
        prepared = await orch.prepare_streaming_turn(
            conversation_id=conv.id,
            owner_id=user.id,
            content="race disconnect",
        )
        check_calls = 0

        async def _cancel_during_disconnect_check() -> bool:
            nonlocal check_calls
            check_calls += 1
            if check_calls == 1:
                prepared.handle.request_cancel("server_shutdown")
            return False

        events = [
            ev
            async for ev in orch.stream_prepared_turn(
                prepared,
                is_disconnected=_cancel_during_disconnect_check,
            )
        ]
        assert any(isinstance(ev, TurnCancelledEvent) for ev in events)
        assert not any(isinstance(ev, TurnCompletedEvent) for ev in events)
        msgs = convo_service.list_messages(conversation_id=conv.id, owner_id=user.id).items
        assert [m.role for m in msgs] == ["user"]
        assert metrics.snapshot().streams_cancelled == 1
        assert metrics.snapshot().streams_completed == 0

        # 2. Persistence wins before request_cancel -> request_cancel returns False and
        #    assistant reply commits cleanly.
        orig_append = convo_service.append_generated_message
        cancel_results: list[bool] = []

        async def _append_with_late_cancel(*args: Any, **kwargs: Any) -> Any:
            cancel_results.append(
                guard.request_cancel(user.id, conv.id, reason="server_shutdown") is not None
            )
            return await orig_append(*args, **kwargs)

        convo_service.append_generated_message = _append_with_late_cancel  # type: ignore[method-assign]
        try:
            prepared2 = await orch.prepare_streaming_turn(
                conversation_id=conv.id,
                owner_id=user.id,
                content="persistence wins",
            )
            events2 = [ev async for ev in orch.stream_prepared_turn(prepared2)]
        finally:
            convo_service.append_generated_message = orig_append  # type: ignore[method-assign]

        assert cancel_results == [False]
        assert any(isinstance(ev, TurnCompletedEvent) for ev in events2)
        msgs2 = convo_service.list_messages(conversation_id=conv.id, owner_id=user.id).items
        assert any(m.role == "assistant" and m.content == "streamed reply" for m in msgs2)
        assert metrics.snapshot().streams_completed == 1
        assert metrics.snapshot().streams_cancelled == 1
    finally:
        db_manager.dispose()


async def test_active_turn_handle_cross_thread_cancel_late_attach_closed_loop_and_xor() -> None:
    owner_id = uuid.uuid4()
    conv_id = uuid.uuid4()

    # 1. Foreign-thread request_cancel dispatches cancel_event.set() & task.cancel() on owning loop.
    handle = ActiveTurnHandle(owner_id=owner_id, conversation_id=conv_id)
    running_started = asyncio.Event()

    async def _worker() -> None:
        running_started.set()
        await asyncio.sleep(10.0)

    worker_task = asyncio.create_task(_worker())
    await running_started.wait()
    handle.attach_provider_task(worker_task)

    cancel_return: list[bool] = []
    foreign = threading.Thread(
        target=lambda: cancel_return.append(handle.request_cancel("user_cancelled"))
    )
    foreign.start()
    foreign.join(timeout=5.0)
    assert cancel_return == [True]
    assert handle.is_cancelled is True
    await asyncio.wait_for(handle.cancel_event.wait(), timeout=2.0)
    with pytest.raises(asyncio.CancelledError):
        await worker_task

    # 2. attach_provider_task() called AFTER foreign-thread cancellation immediately cancels task.
    handle2 = ActiveTurnHandle(owner_id=owner_id, conversation_id=conv_id)
    foreign2 = threading.Thread(target=lambda: handle2.request_cancel("server_shutdown"))
    foreign2.start()
    foreign2.join(timeout=5.0)
    late_task = asyncio.create_task(asyncio.sleep(10.0))
    handle2.attach_provider_task(late_task)
    with pytest.raises(asyncio.CancelledError):
        await late_task

    # 3. Closed event loop: request_cancel (foreign + same thread) and attach_provider_task
    #    must never raise RuntimeError("Event loop is closed").
    created_holder: list[tuple[ActiveTurnHandle, asyncio.Task[Any]]] = []

    def _build_and_close_loop() -> None:
        temp_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(temp_loop)

        async def _create_on_temp_loop() -> None:
            h = ActiveTurnHandle(owner_id=owner_id, conversation_id=conv_id)
            t = asyncio.create_task(asyncio.sleep(10.0))
            created_holder.append((h, t))

        try:
            temp_loop.run_until_complete(_create_on_temp_loop())
            _h, orphan = created_holder[0]
            orphan.cancel()
            with pytest.raises(asyncio.CancelledError):
                temp_loop.run_until_complete(orphan)
        finally:
            temp_loop.close()
            asyncio.set_event_loop(None)

    builder_thread = threading.Thread(target=_build_and_close_loop)
    builder_thread.start()
    builder_thread.join(timeout=5.0)
    closed_handle, orphan_task = created_holder[0]

    closed_res: list[bool] = []
    foreign3 = threading.Thread(
        target=lambda: closed_res.append(closed_handle.request_cancel("server_shutdown"))
    )
    foreign3.start()
    foreign3.join(timeout=5.0)
    assert closed_res == [True]
    assert closed_handle.is_cancelled is True
    assert closed_handle.try_begin_persisting() is False
    with pytest.raises(RuntimeError, match="cancelled"):
        closed_handle.mark_persisting()
    assert closed_handle.is_persisting is False
    closed_handle.attach_provider_task(orphan_task)

    # 4. Cross-thread mutual-exclusion stress test: request_cancel vs try_begin_persisting (XOR).
    for _ in range(150):
        race_handle = ActiveTurnHandle(owner_id=owner_id, conversation_id=conv_id)
        barrier = threading.Barrier(2)
        outcomes: dict[str, bool] = {}

        def _do_cancel(
            h: ActiveTurnHandle = race_handle,
            b: threading.Barrier = barrier,
            out: dict[str, bool] = outcomes,
        ) -> None:
            b.wait(timeout=5.0)
            out["cancel"] = h.request_cancel("server_shutdown")

        def _do_persist(
            h: ActiveTurnHandle = race_handle,
            b: threading.Barrier = barrier,
            out: dict[str, bool] = outcomes,
        ) -> None:
            b.wait(timeout=5.0)
            out["persist"] = h.try_begin_persisting()

        t_a = threading.Thread(target=_do_cancel)
        t_b = threading.Thread(target=_do_persist)
        t_a.start()
        t_b.start()
        t_a.join(timeout=5.0)
        t_b.join(timeout=5.0)
        assert outcomes["cancel"] ^ outcomes["persist"] is True


async def test_execute_turn_bounds_stubborn_provider_cleanup_and_preserves_outer_cancelled(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db(tmp_path)
    user_service = UserService(db_manager=db_manager)
    convo_service = ConversationService(db_manager=db_manager)
    entered = asyncio.Event()
    release_stubborn = asyncio.Event()

    class _StubbornHangProvider:
        provider_name = "stubborn-hang"
        default_model = "stubborn-v1"

        async def generate(self, request: InferenceRequest) -> InferenceResponse:
            _ = request
            entered.set()
            try:
                await release_stubborn.wait()
            except asyncio.CancelledError:
                # Deliberately suppress cancellation and hang until released.
                await release_stubborn.wait()
            raise RuntimeError("late abandoned provider failure")

        async def aclose(self) -> None:
            return None

    guard = ActiveTurnGuard()
    metrics = OperationalMetrics()
    orch = TurnOrchestrator(
        conversation_service=convo_service,
        inference_provider=_StubbornHangProvider(),  # type: ignore[arg-type]
        active_turn_guard=guard,
        provider_cancel_grace_seconds=0.1,
        on_turn_outcome=lambda kind, outcome: metrics.record_turn_outcome(
            kind=kind, outcome=outcome
        ),
    )

    try:
        user = await user_service.create_user(
            email="stubborn-cleanup@example.com",
            display_name="Stubborn Cleanup",
        )
        conv = await convo_service.create_conversation(owner_id=user.id, title="Stubborn")

        turn_task = asyncio.create_task(
            orch.execute_turn(
                conversation_id=conv.id,
                owner_id=user.id,
                content="Should unwind within grace",
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=2.0)

        turn_task.cancel()
        # Must finish within bounded grace (<< 1.5s) and re-raise outer CancelledError.
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(turn_task, timeout=1.5)

        assert guard.active_count == 0
        assert metrics.snapshot().turns_cancelled == 1
        assert metrics.snapshot().turns_completed == 0
        assert convo_service.list_messages(conversation_id=conv.id, owner_id=user.id).total == 1

        # Release the abandoned provider task so it raises and verify done callback retrieves it.
        release_stubborn.set()
        await asyncio.sleep(0.05)
    finally:
        release_stubborn.set()
        db_manager.dispose()
