"""Unit tests for Phase 2.0b repositories, domain events, and services on SQLite."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event

from nexa_ai.communication.domain_events import (
    ConversationArchivedEvent,
    ConversationCreatedEvent,
    ConversationDeletedEvent,
    ConversationUnarchivedEvent,
    MessageCreatedEvent,
)
from nexa_ai.communication.events import EventDispatcher
from nexa_ai.communication.models import Conversation, Message
from nexa_ai.communication.repositories import ConversationRepository, MessageRepository
from nexa_ai.communication.services import ConversationService
from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.events import BaseEvent
from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from nexa_ai.core.orm import Base
from nexa_ai.core.repository import PageRequest
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.security.events import UserCreatedEvent, UserStatusChangedEvent
from nexa_ai.security.models import User
from nexa_ai.security.repositories import UserRepository
from nexa_ai.security.services import UserService

pytestmark = pytest.mark.unit


def _make_sqlite_db_manager(tmp_path: Path) -> DatabaseManager:
    db_file = tmp_path / "phase20b_unit.db"
    manager = DatabaseManager(f"sqlite+pysqlite:///{db_file.as_posix()}")
    engine = manager.get_engine()

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return manager


def test_repositories_never_commit_transactions(tmp_path: Path) -> None:
    db_manager = _make_sqlite_db_manager(tmp_path)
    try:
        with create_unit_of_work(db_manager) as uow:
            user = UserRepository(uow.session).add(
                User(email="uncommitted@example.com", display_name="Temp"),
                flush=True,
            )
            convo = ConversationRepository(uow.session).add(
                Conversation(owner_id=user.id, title="Temp Chat"),
                flush=True,
            )
            MessageRepository(uow.session).add(
                Message(
                    conversation_id=convo.id,
                    sender_user_id=user.id,
                    role="user",
                    content="Should roll back",
                    sequence_number=1,
                ),
                flush=True,
            )
            # Intentionally exit without uow.commit().

        with create_unit_of_work(db_manager) as uow:
            assert UserRepository(uow.session).count() == 0
            assert ConversationRepository(uow.session).count() == 0
            assert MessageRepository(uow.session).count() == 0
    finally:
        db_manager.dispose()


async def test_user_service_lifecycle_normalization_re_registration_and_events(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db_manager(tmp_path)
    dispatcher = EventDispatcher()
    recorded: list[BaseEvent] = []

    async def _capture(evt: BaseEvent) -> None:
        recorded.append(evt)

    dispatcher.subscribe(UserCreatedEvent, _capture)
    dispatcher.subscribe(UserStatusChangedEvent, _capture)
    user_service = UserService(db_manager=db_manager, event_publisher=dispatcher)

    try:
        # 1. Invalid inputs fail validation before DB mutation or event emission.
        with pytest.raises(ValidationError):
            await user_service.create_user(email="not-an-email", display_name="Alice")
        with pytest.raises(ValidationError):
            await user_service.create_user(email="alice@example.com", display_name="   ")
        assert recorded == []

        # 2. Email is normalized to lowercase/trimmed; event carries no raw email PII.
        alice = await user_service.create_user(
            email="  Alice@Example.COM  ",
            display_name="  Alice Smith  ",
        )
        assert alice.email == "alice@example.com"
        assert alice.display_name == "Alice Smith"
        assert alice.status == "active"
        assert len(recorded) == 1
        assert isinstance(recorded[0], UserCreatedEvent)
        assert recorded[0].user_id == alice.id
        assert "alice@example.com" not in repr(recorded[0])

        # 3. Duplicate active email raises ConflictError without emitting another event.
        with pytest.raises(ConflictError):
            await user_service.create_user(email="ALICE@example.com", display_name="Dup")
        assert len(recorded) == 1

        # 4. Suspend blocks active-only operations and display-name edits.
        suspended = await user_service.suspend_user(alice.id)
        assert suspended.status == "suspended"
        with pytest.raises(ConflictError):
            await user_service.suspend_user(alice.id)
        with pytest.raises(PermissionDeniedError):
            user_service.get_active_user(alice.id)
        with pytest.raises(PermissionDeniedError):
            await user_service.update_display_name(alice.id, display_name="Blocked")

        # 5. Reactivate restores active edits.
        reactivated = await user_service.reactivate_user(alice.id)
        assert reactivated.status == "active"
        updated = await user_service.update_display_name(alice.id, display_name="Alice Updated")
        assert updated.display_name == "Alice Updated"

        # 6. Soft delete hides user, blocks further transitions, and allows email re-registration.
        deleted = await user_service.soft_delete_user(alice.id)
        assert deleted.status == "deleted"
        assert deleted.deleted_at is not None

        with pytest.raises(NotFoundError):
            user_service.get_user(alice.id)
        assert user_service.get_user(alice.id, include_deleted=True).status == "deleted"
        with pytest.raises(ConflictError):
            await user_service.suspend_user(alice.id)
        with pytest.raises(ConflictError):
            await user_service.reactivate_user(alice.id)
        with pytest.raises(ConflictError):
            await user_service.soft_delete_user(alice.id)

        reborn = await user_service.create_user(email="alice@example.com", display_name="Alice 2")
        assert reborn.id != alice.id
        assert reborn.status == "active"
        assert user_service.get_user_by_active_email("ALICE@EXAMPLE.COM") is not None
    finally:
        db_manager.dispose()


async def test_conversation_and_message_service_ownership_lifecycle_and_pagination(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db_manager(tmp_path)
    dispatcher = EventDispatcher()
    recorded: list[BaseEvent] = []

    async def _capture(evt: BaseEvent) -> None:
        recorded.append(evt)

    for event_cls in (
        ConversationCreatedEvent,
        ConversationArchivedEvent,
        ConversationUnarchivedEvent,
        ConversationDeletedEvent,
        MessageCreatedEvent,
    ):
        dispatcher.subscribe(event_cls, _capture)

    user_service = UserService(db_manager=db_manager, event_publisher=dispatcher)
    convo_service = ConversationService(db_manager=db_manager, event_publisher=dispatcher)

    try:
        alice = await user_service.create_user(email="alice@example.com", display_name="Alice")
        bob = await user_service.create_user(email="bob@example.com", display_name="Bob")

        # 1. Create conversations and verify metadata bounds.
        with pytest.raises(ValidationError):
            await convo_service.create_conversation(
                owner_id=alice.id,
                title="Too Deep",
                metadata={"a": {"b": {"c": {"d": {"e": 1}}}}},
            )

        c1 = await convo_service.create_conversation(
            owner_id=alice.id,
            title="  First Chat  ",
            metadata={"channel": "cli"},
        )
        c2 = await convo_service.create_conversation(owner_id=alice.id, title="Second Chat")
        assert c1.title == "First Chat"
        assert c1.metadata_json == {"channel": "cli"}

        # 2. Cross-user ownership enforcement returns NotFoundError (anti-enumeration).
        with pytest.raises(NotFoundError):
            convo_service.get_conversation(conversation_id=c1.id, owner_id=bob.id)
        with pytest.raises(NotFoundError):
            await convo_service.update_conversation_title(
                conversation_id=c1.id,
                owner_id=bob.id,
                title="Hijacked",
            )
        with pytest.raises(NotFoundError):
            await convo_service.append_user_message(
                conversation_id=c1.id,
                owner_id=bob.id,
                content="Unauthorized message",
            )
        assert convo_service.list_conversations(owner_id=bob.id).total == 0

        # 3. Append user and internal generated messages with deterministic sequence ordering.
        m1 = await convo_service.append_user_message(
            conversation_id=c1.id,
            owner_id=alice.id,
            content="Hello assistant",
        )
        m2 = await convo_service.append_generated_message(
            conversation_id=c1.id,
            owner_id=alice.id,
            role="assistant",
            content="Hello Alice",
            metadata={"tokens": 3},
        )
        assert m1.role == "user" and m1.sender_user_id == alice.id and m1.sequence_number == 1
        assert m2.role == "assistant" and m2.sender_user_id is None and m2.sequence_number == 2

        with pytest.raises(ValidationError):
            await convo_service.append_generated_message(
                conversation_id=c1.id,
                owner_id=alice.id,
                role="user",  # type: ignore[arg-type]
                content="Invalid generated role",
            )

        refreshed_c1 = convo_service.get_conversation(conversation_id=c1.id, owner_id=alice.id)
        assert refreshed_c1.last_message_at is not None

        # Paginated messages return strictly ascending sequence order.
        p1 = convo_service.list_messages(
            conversation_id=c1.id,
            owner_id=alice.id,
            page=PageRequest(limit=1, offset=0),
        )
        p2 = convo_service.list_messages(
            conversation_id=c1.id,
            owner_id=alice.id,
            page=PageRequest(limit=1, offset=1),
        )
        assert p1.total == 2 and p1.has_more is True and p1.items[0].sequence_number == 1
        assert p2.total == 2 and p2.has_more is False and p2.items[0].sequence_number == 2

        # 4. Update title, archive/unarchive, reject writes to archived conversation.
        renamed = await convo_service.update_conversation_title(
            conversation_id=c1.id,
            owner_id=alice.id,
            title="Renamed Chat",
        )
        assert renamed.title == "Renamed Chat"

        archived = await convo_service.archive_conversation(
            conversation_id=c1.id,
            owner_id=alice.id,
        )
        assert archived.status == "archived" and archived.archived_at is not None

        with pytest.raises(ConflictError):
            await convo_service.append_user_message(
                conversation_id=c1.id,
                owner_id=alice.id,
                content="Cannot write to archived",
            )
        # Reading messages from an archived owned conversation remains allowed.
        assert convo_service.list_messages(conversation_id=c1.id, owner_id=alice.id).total == 2

        active_only = convo_service.list_conversations(owner_id=alice.id, status="active")
        assert active_only.total == 1 and active_only.items[0].id == c2.id

        with pytest.raises(ValidationError):
            convo_service.list_conversations(owner_id=alice.id, status="deleted")

        unarchived = await convo_service.unarchive_conversation(
            conversation_id=c1.id,
            owner_id=alice.id,
        )
        assert unarchived.status == "active" and unarchived.archived_at is None

        # 5. Soft-delete conversation hides it from reads and writes.
        deleted = await convo_service.soft_delete_conversation(
            conversation_id=c2.id,
            owner_id=alice.id,
        )
        assert deleted.status == "deleted" and deleted.deleted_at is not None
        with pytest.raises(NotFoundError):
            convo_service.get_conversation(conversation_id=c2.id, owner_id=alice.id)
        assert convo_service.list_conversations(owner_id=alice.id).total == 1

        # 6. Suspending Alice immediately blocks conversation/message access.
        await user_service.suspend_user(alice.id)
        with pytest.raises(PermissionDeniedError):
            convo_service.list_conversations(owner_id=alice.id)
        with pytest.raises(PermissionDeniedError):
            await convo_service.append_user_message(
                conversation_id=c1.id,
                owner_id=alice.id,
                content="Blocked while suspended",
            )

        # Verify no message content leaked into MessageCreatedEvent repr.
        msg_events = [e for e in recorded if isinstance(e, MessageCreatedEvent)]
        assert len(msg_events) == 2
        assert all("Hello" not in repr(e) for e in msg_events)
    finally:
        db_manager.dispose()


async def test_event_handler_failure_does_not_undo_committed_write(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db_manager = _make_sqlite_db_manager(tmp_path)
    dispatcher = EventDispatcher()

    async def _broken_handler(event: BaseEvent) -> None:
        del event
        raise RuntimeError("downstream observer failed")

    dispatcher.subscribe(UserCreatedEvent, _broken_handler)
    dispatcher.subscribe(MessageCreatedEvent, _broken_handler)

    user_service = UserService(db_manager=db_manager, event_publisher=dispatcher)
    convo_service = ConversationService(db_manager=db_manager, event_publisher=dispatcher)

    try:
        with caplog.at_level(logging.WARNING, logger="nexa_ai"):
            user = await user_service.create_user(
                email="resilient@example.com",
                display_name="Resilient",
            )
            convo = await convo_service.create_conversation(owner_id=user.id)
            msg = await convo_service.append_user_message(
                conversation_id=convo.id,
                owner_id=user.id,
                content="Persisted despite handler error",
            )

        # Both committed rows remain persisted despite failing event handlers.
        assert user_service.get_user(user.id).email == "resilient@example.com"
        listed = convo_service.list_messages(conversation_id=convo.id, owner_id=user.id)
        assert listed.total == 1 and listed.items[0].id == msg.id
        assert "downstream observer failed" in caplog.text
    finally:
        db_manager.dispose()
