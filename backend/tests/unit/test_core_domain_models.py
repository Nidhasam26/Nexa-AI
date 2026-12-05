"""Unit tests for Phase 2.0a ORM models (User, Conversation, Message) on SQLite."""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nexa_ai.communication.models import Conversation, Message
from nexa_ai.core.orm import Base
from nexa_ai.security.models import User

pytestmark = pytest.mark.unit


def _create_sqlite_engine() -> Any:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)

    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return engine


def test_security_module_has_no_imports_from_communication() -> None:
    security_dir = Path(__file__).resolve().parents[2] / "src" / "nexa_ai" / "security"
    for py_file in security_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("nexa_ai.communication")
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("nexa_ai.communication")


def test_user_conversation_message_persistence_safe_repr_and_partial_unique_email() -> None:
    engine = _create_sqlite_engine()
    try:
        with Session(engine) as session:
            # 1. Create active user and verify SafeReprMixin does not expose email.
            user = User(email="alice@example.com", display_name="Alice")
            session.add(user)
            session.commit()
            session.refresh(user)

            assert user.id.version == 4
            assert user.status == "active"
            assert user.deleted_at is None
            assert "alice@example.com" not in repr(user)
            assert str(user.id) in repr(user)

            # 2. Duplicate active email must fail via partial unique index.
            session.add(User(email="alice@example.com", display_name="Alice Clone"))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # 3. Soft-deleted user's email can be registered again with a new UUID.
            user.status = "deleted"
            user.deleted_at = datetime.now(tz=UTC)
            session.commit()

            re_registered = User(email="alice@example.com", display_name="Alice Reborn")
            session.add(re_registered)
            session.commit()
            session.refresh(re_registered)
            assert re_registered.id != user.id
            assert re_registered.status == "active"

            # 4. Create conversation and ordered messages (user + assistant).
            conversation = Conversation(
                owner_id=re_registered.id,
                title="Architecture Discussion",
                metadata_json={"topic": "core-domain"},
            )
            session.add(conversation)
            session.commit()
            session.refresh(conversation)
            assert conversation.status == "active"
            assert conversation.metadata_json == {"topic": "core-domain"}

            msg_1 = Message(
                conversation_id=conversation.id,
                sender_user_id=re_registered.id,
                role="user",
                content="Hello Nexa!",
                sequence_number=1,
                metadata_json={"client": "web"},
            )
            msg_2 = Message(
                conversation_id=conversation.id,
                sender_user_id=None,
                role="assistant",
                content="Hello Alice!",
                sequence_number=2,
            )
            session.add_all([msg_2, msg_1])
            session.commit()
            session.refresh(conversation)

            assert [m.sequence_number for m in conversation.messages] == [1, 2]
            assert "Hello Nexa!" not in repr(msg_1)
    finally:
        engine.dispose()


def test_core_domain_check_and_uniqueness_constraints_on_sqlite() -> None:
    engine = _create_sqlite_engine()
    try:
        with Session(engine) as session:
            # Uppercase email rejected by ck_users_email_lowercase.
            session.add(User(email="UPPER@example.com", display_name="Upper"))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Deleted status without deleted_at rejected by ck_users_deleted_at_consistent.
            session.add(User(email="bad@example.com", display_name="Bad", status="deleted"))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            owner = User(email="bob@example.com", display_name="Bob")
            session.add(owner)
            session.commit()

            # Archived conversation without archived_at rejected.
            session.add(
                Conversation(owner_id=owner.id, title="Bad Archive", status="archived")
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            convo = Conversation(owner_id=owner.id, title="Valid Chat")
            session.add(convo)
            session.commit()

            # Role='user' without sender_user_id rejected.
            session.add(
                Message(
                    conversation_id=convo.id,
                    sender_user_id=None,
                    role="user",
                    content="Missing sender",
                    sequence_number=1,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Role='assistant' with sender_user_id rejected.
            session.add(
                Message(
                    conversation_id=convo.id,
                    sender_user_id=owner.id,
                    role="assistant",
                    content="Unexpected sender",
                    sequence_number=1,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Duplicate (conversation_id, sequence_number) rejected.
            session.add(
                Message(
                    conversation_id=convo.id,
                    sender_user_id=owner.id,
                    role="user",
                    content="First",
                    sequence_number=1,
                )
            )
            session.commit()

            session.add(
                Message(
                    conversation_id=convo.id,
                    sender_user_id=None,
                    role="assistant",
                    content="Duplicate seq",
                    sequence_number=1,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
    finally:
        engine.dispose()
