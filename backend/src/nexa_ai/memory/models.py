"""SQLAlchemy 2.0 ORM models for the Nexa-AI owner-isolated persistent memory store."""

import uuid
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

import nexa_ai.communication.models  # noqa: F401
import nexa_ai.security.models  # noqa: F401
from nexa_ai.core.orm import EntityBase

MemoryCategory = Literal["preference", "fact", "project_context", "goal", "constraint"]
MEMORY_CATEGORY_VALUES: tuple[MemoryCategory, ...] = (
    "preference",
    "fact",
    "project_context",
    "goal",
    "constraint",
)

MemoryStatus = Literal["active", "superseded", "deleted"]
MEMORY_STATUS_VALUES: tuple[MemoryStatus, ...] = ("active", "superseded", "deleted")

MemoryProvenance = Literal["user_explicit", "assistant_proposed_approved"]
MEMORY_PROVENANCE_VALUES: tuple[MemoryProvenance, ...] = (
    "user_explicit",
    "assistant_proposed_approved",
)

_METADATA_JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")


class UserMemoryItem(EntityBase):
    """Owner-isolated persistent memory entry explicitly approved by its owning user."""

    __tablename__ = "user_memory_items"
    __table_args__ = (
        CheckConstraint(
            "category IN ('preference', 'fact', 'project_context', 'goal', 'constraint')",
            name="category_valid",
        ),
        CheckConstraint(
            "length(trim(memory_key)) > 0 AND length(memory_key) <= 80 "
            "AND memory_key = lower(memory_key)",
            name="memory_key_valid",
        ),
        CheckConstraint(
            "length(trim(content)) > 0 AND length(content) <= 1000",
            name="content_valid",
        ),
        CheckConstraint(
            "status IN ('active', 'superseded', 'deleted')",
            name="status_valid",
        ),
        CheckConstraint(
            "provenance IN ('user_explicit', 'assistant_proposed_approved')",
            name="provenance_valid",
        ),
        CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name="confidence_range",
        ),
        CheckConstraint(
            "version >= 1",
            name="version_positive",
        ),
        CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name="deleted_at_consistent",
        ),
        Index(None, "owner_id", "status"),
        Index(None, "owner_id", "category"),
        Index(None, "source_conversation_id"),
        Index(
            "uq_user_memory_items_owner_active_key",
            "owner_id",
            "memory_key",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )

    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    category: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="preference",
        server_default="preference",
    )
    memory_key: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )
    content: Mapped[str] = mapped_column(
        String(1000),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="active",
        server_default="active",
    )
    provenance: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="user_explicit",
        server_default="user_explicit",
    )
    confidence: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=1.0,
        server_default="1.0",
    )
    source_conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        _METADATA_JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


__all__ = [
    "MEMORY_CATEGORY_VALUES",
    "MEMORY_PROVENANCE_VALUES",
    "MEMORY_STATUS_VALUES",
    "MemoryCategory",
    "MemoryProvenance",
    "MemoryStatus",
    "UserMemoryItem",
]
