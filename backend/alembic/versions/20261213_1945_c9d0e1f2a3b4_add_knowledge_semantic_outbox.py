"""add knowledge semantic outbox table

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-13 19:45:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "c9d0e1f2a3b4"
down_revision: str | Sequence[str] | None = "b8c9d0e1f2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create knowledge_semantic_outbox table, constraints, and indexes."""
    json_type = sa.JSON().with_variant(
        postgresql.JSONB(astext_type=sa.Text()),
        "postgresql",
    )

    op.create_table(
        "knowledge_semantic_outbox",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(length=16), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("embedding_model", sa.String(length=128), nullable=False),
        sa.Column("embedding_dimensions", sa.Integer(), nullable=False),
        sa.Column("collection_name", sa.String(length=128), nullable=False),
        sa.Column(
            "point_ids",
            json_type,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="5", nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_owner", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_error_detail", sa.String(length=500), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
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
            "operation IN ('upsert', 'delete')",
            name=op.f("ck_knowledge_semantic_outbox_operation_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'dead_letter')",
            name=op.f("ck_knowledge_semantic_outbox_status_valid"),
        ),
        sa.CheckConstraint(
            "scope IN ('system', 'user')",
            name=op.f("ck_knowledge_semantic_outbox_scope_valid"),
        ),
        sa.CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name=op.f("ck_knowledge_semantic_outbox_scope_owner_consistent"),
        ),
        sa.CheckConstraint(
            "length(trim(embedding_model)) > 0 AND length(embedding_model) <= 128",
            name=op.f("ck_knowledge_semantic_outbox_embedding_model_valid"),
        ),
        sa.CheckConstraint(
            "embedding_dimensions >= 16 AND embedding_dimensions <= 4096",
            name=op.f("ck_knowledge_semantic_outbox_embedding_dimensions_valid"),
        ),
        sa.CheckConstraint(
            "length(trim(collection_name)) > 0 AND length(collection_name) <= 128",
            name=op.f("ck_knowledge_semantic_outbox_collection_name_valid"),
        ),
        sa.CheckConstraint(
            "max_attempts >= 1",
            name=op.f("ck_knowledge_semantic_outbox_max_attempts_positive"),
        ),
        sa.CheckConstraint(
            "attempt_count >= 0 AND attempt_count <= max_attempts",
            name=op.f("ck_knowledge_semantic_outbox_attempt_count_bounds"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_knowledge_semantic_outbox_owner_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_semantic_outbox")),
    )
    op.create_index(
        op.f("ix_knowledge_semantic_outbox_source_id_status"),
        "knowledge_semantic_outbox",
        ["source_id", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_semantic_outbox_status_lease_expires_at"),
        "knowledge_semantic_outbox",
        ["status", "lease_expires_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_semantic_outbox_status_next_attempt_at"),
        "knowledge_semantic_outbox",
        ["status", "next_attempt_at"],
        unique=False,
    )
    op.create_index(
        "uq_knowledge_semantic_outbox_pending_target",
        "knowledge_semantic_outbox",
        ["source_id", "collection_name", "operation"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
        sqlite_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    """Drop knowledge_semantic_outbox table and indexes."""
    op.drop_index(
        "uq_knowledge_semantic_outbox_pending_target",
        table_name="knowledge_semantic_outbox",
    )
    op.drop_index(
        op.f("ix_knowledge_semantic_outbox_status_next_attempt_at"),
        table_name="knowledge_semantic_outbox",
    )
    op.drop_index(
        op.f("ix_knowledge_semantic_outbox_status_lease_expires_at"),
        table_name="knowledge_semantic_outbox",
    )
    op.drop_index(
        op.f("ix_knowledge_semantic_outbox_source_id_status"),
        table_name="knowledge_semantic_outbox",
    )
    op.drop_table("knowledge_semantic_outbox")
