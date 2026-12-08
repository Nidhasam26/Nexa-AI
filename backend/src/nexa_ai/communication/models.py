"""SQLAlchemy 2.0 ORM models for the Nexa-AI conversation and messaging aggregate."""

import uuid
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

# Ensure the referenced `agents` table is registered on `Base.metadata` whenever
# `Conversation` (`conversations.agent_id -> agents.id`) is imported directly, e.g.
# in isolated `Base.metadata.create_all()` test runs without `discover_models()`.
import nexa_ai.agents.models  # noqa: F401
from nexa_ai.core.orm import EntityBase

ConversationStatus = Literal["active", "archived", "deleted"]
CONVERSATION_STATUS_VALUES: tuple[ConversationStatus, ...] = (
    "active",
    "archived",
    "deleted",
)

MessageRole = Literal["user", "assistant", "system", "tool"]
MESSAGE_ROLE_VALUES: tuple[MessageRole, ...] = ("user", "assistant", "system", "tool")

_METADATA_JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")


class Conversation(EntityBase):
    """Owner-scoped conversational session aggregate root."""

    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint("length(title) > 0", name="title_non_empty"),
        CheckConstraint(
            "status IN ('active', 'archived', 'deleted')",
            name="status_valid",
        ),
        CheckConstraint(
            "(status = 'archived' AND archived_at IS NOT NULL) "
            "OR (status != 'archived' AND archived_at IS NULL)",
            name="archived_at_consistent",
        ),
        CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name="deleted_at_consistent",
        ),
        Index(None, "owner_id"),
        Index(None, "owner_id", "status"),
        Index(None, "owner_id", "last_message_at"),
        Index(None, "agent_id"),
    )

    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        default="New conversation",
        server_default="New conversation",
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="active",
        server_default="active",
    )
    last_message_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        _METADATA_JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    messages: Mapped[list["Message"]] = relationship(
        "Message",
        back_populates="conversation",
        order_by="Message.sequence_number",
        passive_deletes=True,
    )


class Message(EntityBase):
    """Ordered message record belonging to a single ``Conversation``."""

    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "sequence_number"),
        CheckConstraint(
            "role IN ('user', 'assistant', 'system', 'tool')",
            name="role_valid",
        ),
        CheckConstraint("length(content) > 0", name="content_non_empty"),
        CheckConstraint("sequence_number >= 1", name="sequence_positive"),
        CheckConstraint(
            "(role = 'user' AND sender_user_id IS NOT NULL) "
            "OR (role IN ('assistant', 'system', 'tool') AND sender_user_id IS NULL)",
            name="sender_role_consistent",
        ),
        Index(None, "conversation_id", "created_at"),
    )

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    sender_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        _METADATA_JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )

    conversation: Mapped[Conversation] = relationship(
        "Conversation",
        back_populates="messages",
    )


__all__ = [
    "CONVERSATION_STATUS_VALUES",
    "MESSAGE_ROLE_VALUES",
    "Conversation",
    "ConversationStatus",
    "Message",
    "MessageRole",
]
