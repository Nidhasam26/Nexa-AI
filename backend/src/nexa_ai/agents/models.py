"""SQLAlchemy 2.0 ORM model for Nexa-AI specialized AI agents.

Slug Constraint Alignment Note:
- PostgreSQL and SQLite ``CHECK`` constraints enforce the portable structural
  portion of the slug invariant: non-empty trimmed length, maximum 80 chars,
  lowercase (``slug = lower(slug)``), trimmed (``slug = trim(slug)``), no
  internal spaces, and no leading, trailing, or consecutive hyphens, alongside
  partial unique indexes scoped to active/disabled system agents and per-owner
  user agents.
- The strict ASCII alphanumeric allowlist (``^[a-z0-9]+(?:-[a-z0-9]+)*$``) and
  ASCII control-character exclusions (``\\t``, ``\\n``, ``\\r``, ``\\x00`` in
  ``slug``, ``name``, ``model_override``, and metadata) are enforced at the
  application boundary in ``nexa_ai.agents.contracts`` because SQLite ``trim()``
  and ``LIKE`` syntax do not share PostgreSQL's POSIX regex operator (``~``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nexa_ai.core.orm import EntityBase

_METADATA_JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")


class Agent(EntityBase):
    """Persistent definition and lifecycle record for a system or user-owned AI agent."""

    __tablename__ = "agents"
    __table_args__ = (
        CheckConstraint("length(trim(slug)) > 0", name="slug_non_empty"),
        CheckConstraint("length(slug) <= 80", name="slug_max_length"),
        CheckConstraint("slug = lower(slug)", name="slug_lowercase"),
        CheckConstraint(
            "slug = trim(slug) AND slug NOT LIKE '% %' AND slug NOT LIKE '-%' "
            "AND slug NOT LIKE '%-' AND slug NOT LIKE '%--%'",
            name="slug_format_portable",
        ),
        CheckConstraint("length(trim(name)) > 0 AND name = trim(name)", name="name_non_empty"),
        CheckConstraint("scope IN ('system', 'user')", name="scope_valid"),
        CheckConstraint("status IN ('active', 'disabled', 'deleted')", name="status_valid"),
        CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name="scope_owner_consistent",
        ),
        CheckConstraint(
            "(NOT is_default) OR (scope = 'system' AND status = 'active')",
            name="default_system_active",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "length(system_instructions) <= 8192",
            name="instructions_length",
        ),
        CheckConstraint(
            "scope = 'system' OR model_override IS NULL",
            name="user_no_model_override",
        ),
        CheckConstraint(
            "model_override IS NULL OR (length(trim(model_override)) > 0 AND "
            "model_override = trim(model_override))",
            name="model_override_non_empty",
        ),
        CheckConstraint(
            "temperature IS NULL OR (temperature >= 0.0 AND temperature <= 2.0)",
            name="temperature_range",
        ),
        CheckConstraint(
            "max_output_tokens IS NULL OR (max_output_tokens >= 1 AND max_output_tokens <= 8192)",
            name="max_output_tokens_range",
        ),
        CheckConstraint(
            "top_p IS NULL OR (top_p > 0.0 AND top_p <= 1.0)",
            name="top_p_range",
        ),
        CheckConstraint(
            "(status = 'disabled' AND disabled_at IS NOT NULL) "
            "OR (status != 'disabled' AND disabled_at IS NULL)",
            name="disabled_at_consistent",
        ),
        CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name="deleted_at_consistent",
        ),
        Index(None, "scope", "status"),
        Index(None, "owner_id", "status"),
        Index(None, "owner_id", "updated_at"),
        Index(
            "uq_agents_system_active_slug",
            "slug",
            unique=True,
            postgresql_where=text("scope = 'system' AND status != 'deleted'"),
            sqlite_where=text("scope = 'system' AND status != 'deleted'"),
        ),
        Index(
            "uq_agents_owner_active_slug",
            "owner_id",
            "slug",
            unique=True,
            postgresql_where=text("scope = 'user' AND status != 'deleted'"),
            sqlite_where=text("scope = 'user' AND status != 'deleted'"),
        ),
        Index(
            "uq_agents_single_default",
            "is_default",
            unique=True,
            postgresql_where=text("is_default = true AND status != 'deleted'"),
            sqlite_where=text("is_default = 1 AND status != 'deleted'"),
        ),
    )

    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(
        String(500),
        nullable=False,
        default="",
        server_default="",
    )
    scope: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="user",
        server_default="user",
    )
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="active",
        server_default="active",
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )
    system_instructions: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        server_default="",
    )
    model_override: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
    )
    temperature: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
    )
    max_output_tokens: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )
    top_p: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        _METADATA_JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    disabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


__all__ = ["Agent"]
