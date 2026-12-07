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
    RateLimitError,
    ValidationError,
)
from nexa_ai.core.orm import Base
from nexa_ai.inference import (
    InferenceRateLimitError,
    InferenceRequest,
    InferenceResponseError,
    InferenceStreamDelta,
    InferenceTimeoutError,
    InferenceUnavailableError,
    MockInferenceProvider,
)
from nexa_ai.intelligence import (
    ActiveTurnGuard,
    MessageDeltaEvent,
    TurnCancelledEvent,
    TurnCompletedEvent,
    TurnErrorEvent,
    TurnOrchestrator,
    TurnStartedEvent,
)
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
