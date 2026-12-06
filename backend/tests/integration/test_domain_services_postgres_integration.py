"""Authoritative live PostgreSQL integration tests for Phase 2.0b domain services."""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from nexa_ai.communication.domain_events import (
    ConversationCreatedEvent,
    ConversationDeletedEvent,
    MessageCreatedEvent,
)
from nexa_ai.communication.events import EventDispatcher
from nexa_ai.communication.services import ConversationService
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseManager, create_database_manager
from nexa_ai.core.events import BaseEvent
from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from nexa_ai.core.repository import PageRequest
from nexa_ai.security.events import UserCreatedEvent, UserStatusChangedEvent
from nexa_ai.security.services import UserService

pytestmark = pytest.mark.integration


def _cleanup_postgres_users(manager: DatabaseManager, user_ids: list[uuid.UUID]) -> None:
    if not user_ids:
        return
    with manager.get_engine().begin() as conn:
        for uid in user_ids:
            conn.execute(text("DELETE FROM conversations WHERE owner_id = :uid"), {"uid": uid})
            conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})


async def test_postgres_deleted_user_email_reregistration_and_isolation(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    dispatcher = EventDispatcher()
    events: list[BaseEvent] = []
    created_user_ids: list[uuid.UUID] = []

    async def _record(evt: BaseEvent) -> None:
        events.append(evt)

    dispatcher.subscribe(UserCreatedEvent, _record)
    dispatcher.subscribe(UserStatusChangedEvent, _record)
    user_service = UserService(db_manager=manager, event_publisher=dispatcher)
    convo_service = ConversationService(db_manager=manager, event_publisher=dispatcher)

    email = f"p20b-rereg-{uuid.uuid4().hex[:10]}@example.com"
    try:
        u1 = await user_service.create_user(email=f"  {email.upper()} ", display_name="First User")
        created_user_ids.append(u1.id)
        assert u1.email == email

        c1 = await convo_service.create_conversation(owner_id=u1.id, title="Old History")
        await convo_service.append_user_message(
            conversation_id=c1.id,
            owner_id=u1.id,
            content="Old secret message",
        )

        # Duplicate active email fails on PostgreSQL partial unique index.
        with pytest.raises(ConflictError):
            await user_service.create_user(email=email, display_name="Duplicate")

        # Soft-delete u1 -> access immediately revoked while historical rows stay preserved.
        deleted = await user_service.soft_delete_user(u1.id)
        assert deleted.status == "deleted" and deleted.deleted_at is not None

        with pytest.raises(PermissionDeniedError):
            convo_service.list_conversations(owner_id=u1.id)

        # Re-registering the same email succeeds with a brand-new UUID and zero old history.
        u2 = await user_service.create_user(email=email, display_name="Reborn User")
        created_user_ids.append(u2.id)
        assert u2.id != u1.id
        assert convo_service.list_conversations(owner_id=u2.id).total == 0
        with pytest.raises(NotFoundError):
            convo_service.get_conversation(conversation_id=c1.id, owner_id=u2.id)
    finally:
        _cleanup_postgres_users(manager, created_user_ids)
        manager.dispose()


async def test_postgres_ownership_enforcement_and_soft_deletion(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    dispatcher = EventDispatcher()
    deleted_events: list[ConversationDeletedEvent] = []

    async def _on_deleted(evt: ConversationDeletedEvent) -> None:
        deleted_events.append(evt)

    dispatcher.subscribe(ConversationDeletedEvent, _on_deleted)
    user_service = UserService(db_manager=manager, event_publisher=dispatcher)
    convo_service = ConversationService(db_manager=manager, event_publisher=dispatcher)
    created_user_ids: list[uuid.UUID] = []
    suffix = uuid.uuid4().hex[:10]

    try:
        alice = await user_service.create_user(
            email=f"p20b-alice-{suffix}@example.com",
            display_name="Alice",
        )
        bob = await user_service.create_user(
            email=f"p20b-bob-{suffix}@example.com",
            display_name="Bob",
        )
        created_user_ids.extend([alice.id, bob.id])

        alice_convo = await convo_service.create_conversation(
            owner_id=alice.id,
            title="Alice Private Thread",
        )
        await convo_service.append_user_message(
            conversation_id=alice_convo.id,
            owner_id=alice.id,
            content="Alice private message",
        )

        # Cross-owner attempts must all fail with NotFoundError (anti-enumeration).
        with pytest.raises(NotFoundError):
            convo_service.get_conversation(conversation_id=alice_convo.id, owner_id=bob.id)
        with pytest.raises(NotFoundError):
            await convo_service.update_conversation_title(
                conversation_id=alice_convo.id,
                owner_id=bob.id,
                title="Tampered",
            )
        with pytest.raises(NotFoundError):
            await convo_service.archive_conversation(
                conversation_id=alice_convo.id,
                owner_id=bob.id,
            )
        with pytest.raises(NotFoundError):
            await convo_service.soft_delete_conversation(
                conversation_id=alice_convo.id,
                owner_id=bob.id,
            )
        with pytest.raises(NotFoundError):
            await convo_service.append_user_message(
                conversation_id=alice_convo.id,
                owner_id=bob.id,
                content="Injected",
            )
        with pytest.raises(NotFoundError):
            convo_service.list_messages(conversation_id=alice_convo.id, owner_id=bob.id)
        assert convo_service.list_conversations(owner_id=bob.id).total == 0

        # Soft-deleting Alice's conversation hides it while retaining DB rows intact.
        soft_deleted = await convo_service.soft_delete_conversation(
            conversation_id=alice_convo.id,
            owner_id=alice.id,
        )
        assert soft_deleted.status == "deleted" and soft_deleted.deleted_at is not None
        assert len(deleted_events) == 1 and deleted_events[0].conversation_id == alice_convo.id

        with pytest.raises(NotFoundError):
            convo_service.get_conversation(conversation_id=alice_convo.id, owner_id=alice.id)
        with pytest.raises(NotFoundError):
            convo_service.list_messages(conversation_id=alice_convo.id, owner_id=alice.id)
        assert convo_service.list_conversations(owner_id=alice.id).total == 0

        with manager.get_engine().connect() as conn:
            row = conn.execute(
                text("SELECT status, deleted_at FROM conversations WHERE id = :cid"),
                {"cid": alice_convo.id},
            ).one()
            msg_count = int(
                conn.execute(
                    text("SELECT COUNT(*) FROM messages WHERE conversation_id = :cid"),
                    {"cid": alice_convo.id},
                ).scalar_one()
            )
            assert row[0] == "deleted" and row[1] is not None
            assert msg_count == 1
    finally:
        _cleanup_postgres_users(manager, created_user_ids)
        manager.dispose()


async def test_postgres_message_role_sender_consistency_and_timestamps(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    user_service = UserService(db_manager=manager)
    convo_service = ConversationService(db_manager=manager)
    created_user_ids: list[uuid.UUID] = []

    try:
        owner = await user_service.create_user(
            email=f"p20b-roles-{uuid.uuid4().hex[:10]}@example.com",
            display_name="Role Tester",
        )
        created_user_ids.append(owner.id)
        convo = await convo_service.create_conversation(owner_id=owner.id, title="Role Flow")
        assert convo.last_message_at is None

        m_user = await convo_service.append_user_message(
            conversation_id=convo.id,
            owner_id=owner.id,
            content="User asks",
        )
        m_sys = await convo_service.append_generated_message(
            conversation_id=convo.id,
            owner_id=owner.id,
            role="system",
            content="System note",
        )
        m_tool = await convo_service.append_generated_message(
            conversation_id=convo.id,
            owner_id=owner.id,
            role="tool",
            content="Tool output",
            metadata={"tool": "calculator"},
        )
        m_asst = await convo_service.append_generated_message(
            conversation_id=convo.id,
            owner_id=owner.id,
            role="assistant",
            content="Assistant response",
        )

        assert m_user.role == "user" and m_user.sender_user_id == owner.id
        assert m_sys.role == "system" and m_sys.sender_user_id is None
        assert m_tool.role == "tool" and m_tool.sender_user_id is None
        assert m_asst.role == "assistant" and m_asst.sender_user_id is None

        with pytest.raises(ValidationError):
            await convo_service.append_generated_message(
                conversation_id=convo.id,
                owner_id=owner.id,
                role="user",  # type: ignore[arg-type]
                content="Disallowed",
            )

        refreshed = convo_service.get_conversation(conversation_id=convo.id, owner_id=owner.id)
        assert refreshed.last_message_at is not None
        assert refreshed.last_message_at.tzinfo is not None
        assert refreshed.last_message_at >= m_user.created_at

        page = convo_service.list_messages(
            conversation_id=convo.id,
            owner_id=owner.id,
            page=PageRequest(limit=10, offset=0),
        )
        assert [m.sequence_number for m in page.items] == [1, 2, 3, 4]
        assert [m.role for m in page.items] == ["user", "system", "tool", "assistant"]
    finally:
        _cleanup_postgres_users(manager, created_user_ids)
        manager.dispose()


async def test_postgres_concurrent_message_sequencing(
    live_postgres_settings: Settings,
) -> None:
    """Authoritative PostgreSQL concurrency test verifying FOR UPDATE row-lock sequencing."""
    manager = create_database_manager(live_postgres_settings)
    user_service = UserService(db_manager=manager)
    convo_service = ConversationService(db_manager=manager)
    created_user_ids: list[uuid.UUID] = []

    try:
        owner = await user_service.create_user(
            email=f"p20b-conc-{uuid.uuid4().hex[:10]}@example.com",
            display_name="Concurrency Tester",
        )
        created_user_ids.append(owner.id)
        convo = await convo_service.create_conversation(
            owner_id=owner.id,
            title="Concurrent Append Stress",
        )

        worker_count = 8
        barrier = threading.Barrier(worker_count)

        def _append_in_thread(idx: int) -> int:
            thread_service = ConversationService(db_manager=manager)
            barrier.wait(timeout=5.0)
            if idx % 2 == 0:
                msg = asyncio.run(
                    thread_service.append_user_message(
                        conversation_id=convo.id,
                        owner_id=owner.id,
                        content=f"Concurrent user message {idx}",
                    )
                )
            else:
                msg = asyncio.run(
                    thread_service.append_generated_message(
                        conversation_id=convo.id,
                        owner_id=owner.id,
                        role="assistant",
                        content=f"Concurrent assistant message {idx}",
                    )
                )
            return msg.sequence_number

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = [executor.submit(_append_in_thread, i) for i in range(worker_count)]
            assigned_sequences = [f.result(timeout=15.0) for f in futures]

        assert sorted(assigned_sequences) == list(range(1, worker_count + 1))

        page = convo_service.list_messages(
            conversation_id=convo.id,
            owner_id=owner.id,
            page=PageRequest(limit=20, offset=0),
        )
        assert page.total == worker_count
        assert [m.sequence_number for m in page.items] == list(range(1, worker_count + 1))

        refreshed = convo_service.get_conversation(conversation_id=convo.id, owner_id=owner.id)
        assert refreshed.last_message_at is not None
    finally:
        _cleanup_postgres_users(manager, created_user_ids)
        manager.dispose()


async def test_postgres_transaction_rollback_suppresses_events(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    dispatcher = EventDispatcher()
    recorded: list[BaseEvent] = []

    async def _capture(evt: BaseEvent) -> None:
        recorded.append(evt)

    dispatcher.subscribe(UserCreatedEvent, _capture)
    dispatcher.subscribe(ConversationCreatedEvent, _capture)
    dispatcher.subscribe(MessageCreatedEvent, _capture)

    user_service = UserService(db_manager=manager, event_publisher=dispatcher)
    convo_service = ConversationService(db_manager=manager, event_publisher=dispatcher)
    created_user_ids: list[uuid.UUID] = []
    email = f"p20b-rb-{uuid.uuid4().hex[:10]}@example.com"

    try:
        owner = await user_service.create_user(email=email, display_name="Rollback Owner")
        created_user_ids.append(owner.id)
        convo = await convo_service.create_conversation(owner_id=owner.id, title="Rollback Test")
        await convo_service.archive_conversation(conversation_id=convo.id, owner_id=owner.id)
        recorded.clear()

        # 1. Duplicate email rolls back and emits zero UserCreatedEvent.
        with pytest.raises(ConflictError):
            await user_service.create_user(email=email, display_name="Dup")

        # 2. Appending to archived conversation rolls back and emits zero MessageCreatedEvent.
        with pytest.raises(ConflictError):
            await convo_service.append_user_message(
                conversation_id=convo.id,
                owner_id=owner.id,
                content="Should not persist",
            )

        # 3. Unknown conversation ID rolls back and emits zero MessageCreatedEvent.
        with pytest.raises(NotFoundError):
            await convo_service.append_user_message(
                conversation_id=uuid.uuid4(),
                owner_id=owner.id,
                content="Missing conversation",
            )

        assert recorded == []
        assert convo_service.list_messages(conversation_id=convo.id, owner_id=owner.id).total == 0
    finally:
        _cleanup_postgres_users(manager, created_user_ids)
        manager.dispose()


async def test_postgres_post_commit_event_publication_and_handler_failure_isolation(
    live_postgres_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    dispatcher = EventDispatcher()
    verified_visible_in_new_conn: list[str] = []
    created_user_ids: list[uuid.UUID] = []

    async def _verify_user_committed(evt: UserCreatedEvent) -> None:
        # Independent PostgreSQL connection must already see the committed row.
        with manager.get_engine().connect() as conn:
            found = int(
                conn.execute(
                    text("SELECT COUNT(*) FROM users WHERE id = :uid"),
                    {"uid": evt.user_id},
                ).scalar_one()
            )
            assert found == 1
            verified_visible_in_new_conn.append("user_visible")

    async def _verify_message_committed(evt: MessageCreatedEvent) -> None:
        with manager.get_engine().connect() as conn:
            found = int(
                conn.execute(
                    text(
                        """
                        SELECT COUNT(*)
                        FROM messages
                        WHERE id = :mid AND sequence_number = :seq
                        """
                    ),
                    {"mid": evt.message_id, "seq": evt.sequence_number},
                ).scalar_one()
            )
            assert found == 1
            verified_visible_in_new_conn.append("message_visible")

    async def _failing_observer(evt: BaseEvent) -> None:
        del evt
        raise RuntimeError("post-commit PostgreSQL observer crashed")

    dispatcher.subscribe(UserCreatedEvent, _verify_user_committed)
    dispatcher.subscribe(UserCreatedEvent, _failing_observer)
    dispatcher.subscribe(MessageCreatedEvent, _verify_message_committed)
    dispatcher.subscribe(MessageCreatedEvent, _failing_observer)

    user_service = UserService(db_manager=manager, event_publisher=dispatcher)
    convo_service = ConversationService(db_manager=manager, event_publisher=dispatcher)

    try:
        with caplog.at_level(logging.WARNING, logger="nexa_ai"):
            owner = await user_service.create_user(
                email=f"p20b-evt-{uuid.uuid4().hex[:10]}@example.com",
                display_name="Event Tester",
            )
            created_user_ids.append(owner.id)
            convo = await convo_service.create_conversation(
                owner_id=owner.id,
                title="Post-Commit Event Chat",
            )
            msg = await convo_service.append_user_message(
                conversation_id=convo.id,
                owner_id=owner.id,
                content="Committed before event",
            )

        assert verified_visible_in_new_conn == ["user_visible", "message_visible"]
        # Committed rows remain intact despite failing sibling event handler.
        assert user_service.get_user(owner.id).id == owner.id
        listed = convo_service.list_messages(conversation_id=convo.id, owner_id=owner.id)
        assert listed.total == 1 and listed.items[0].id == msg.id
        assert "post-commit PostgreSQL observer crashed" in caplog.text
    finally:
        _cleanup_postgres_users(manager, created_user_ids)
        manager.dispose()
