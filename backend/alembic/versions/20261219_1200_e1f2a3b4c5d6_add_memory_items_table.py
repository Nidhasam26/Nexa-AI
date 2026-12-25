"""add memory items table

Revision ID: e1f2a3b4c5d6
Revises: d0e1f2a3b4c5
Create Date: 2026-12-19 12:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "e1f2a3b4c5d6"
down_revision: str | Sequence[str] | None = "d0e1f2a3b4c5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create user_memory_items table, constraints, and indexes."""
    json_type = sa.JSON().with_variant(
        postgresql.JSONB(astext_type=sa.Text()),
        "postgresql",
    )

    op.create_table(
        "user_memory_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("category", sa.String(length=32), server_default="preference", nullable=False),
        sa.Column("memory_key", sa.String(length=80), nullable=False),
        sa.Column("content", sa.String(length=1000), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column(
            "provenance",
            sa.String(length=32),
            server_default="user_explicit",
            nullable=False,
        ),
        sa.Column("confidence", sa.Float(), server_default="1.0", nullable=False),
        sa.Column("source_conversation_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "metadata",
            json_type,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "category IN ('preference', 'fact', 'project_context', 'goal', 'constraint')",
            name=op.f("ck_user_memory_items_category_valid"),
        ),
        sa.CheckConstraint(
            "length(trim(memory_key)) > 0 AND length(memory_key) <= 80 "
            "AND memory_key = lower(memory_key)",
            name=op.f("ck_user_memory_items_memory_key_valid"),
        ),
        sa.CheckConstraint(
            "length(trim(content)) > 0 AND length(content) <= 1000",
            name=op.f("ck_user_memory_items_content_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'superseded', 'deleted')",
            name=op.f("ck_user_memory_items_status_valid"),
        ),
        sa.CheckConstraint(
            "provenance IN ('user_explicit', 'assistant_proposed_approved')",
            name=op.f("ck_user_memory_items_provenance_valid"),
        ),
        sa.CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name=op.f("ck_user_memory_items_confidence_range"),
        ),
        sa.CheckConstraint(
            "version >= 1",
            name=op.f("ck_user_memory_items_version_positive"),
        ),
        sa.CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name=op.f("ck_user_memory_items_deleted_at_consistent"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_user_memory_items_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_conversation_id"],
            ["conversations.id"],
            name=op.f("fk_user_memory_items_source_conversation_id_conversations"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_memory_items")),
    )
    op.create_index(
        op.f("ix_user_memory_items_owner_id_status"),
        "user_memory_items",
        ["owner_id", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_user_memory_items_owner_id_category"),
        "user_memory_items",
        ["owner_id", "category"],
        unique=False,
    )
    op.create_index(
        op.f("ix_user_memory_items_source_conversation_id"),
        "user_memory_items",
        ["source_conversation_id"],
        unique=False,
    )
    op.create_index(
        "uq_user_memory_items_owner_active_key",
        "user_memory_items",
        ["owner_id", "memory_key"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        sqlite_where=sa.text("status = 'active'"),
    )


def downgrade() -> None:
    """Drop user_memory_items table, constraints, and indexes."""
    op.drop_index("uq_user_memory_items_owner_active_key", table_name="user_memory_items")
    op.drop_index(
        op.f("ix_user_memory_items_source_conversation_id"),
        table_name="user_memory_items",
    )
    op.drop_index(op.f("ix_user_memory_items_owner_id_category"), table_name="user_memory_items")
    op.drop_index(op.f("ix_user_memory_items_owner_id_status"), table_name="user_memory_items")
    op.drop_table("user_memory_items")
