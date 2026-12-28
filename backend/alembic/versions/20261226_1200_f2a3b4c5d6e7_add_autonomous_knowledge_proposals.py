"""add autonomous knowledge proposals table

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-26 12:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "f2a3b4c5d6e7"
down_revision: str | Sequence[str] | None = "e1f2a3b4c5d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create knowledge_acquisition_proposals table, constraints, and indexes."""
    json_type = sa.JSON().with_variant(
        postgresql.JSONB(astext_type=sa.Text()),
        "postgresql",
    )

    op.create_table(
        "knowledge_acquisition_proposals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("source_id", sa.Uuid(), nullable=True),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("source_message_id", sa.Uuid(), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("input_mode", sa.String(length=32), server_default="document", nullable=False),
        sa.Column("original_filename", sa.String(length=200), nullable=True),
        sa.Column(
            "original_format",
            sa.String(length=32),
            server_default="plain_text",
            nullable=False,
        ),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("raw_excerpt", sa.String(length=2000), server_default="", nullable=False),
        sa.Column(
            "lifecycle_stage",
            sa.String(length=32),
            server_default="received",
            nullable=False,
        ),
        sa.Column(
            "candidates",
            json_type,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "epistemic_summary",
            json_type,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "persisted_fact_ids",
            json_type,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column(
            "persisted_rule_ids",
            json_type,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("error_detail", sa.String(length=500), nullable=True),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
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
            "scope IN ('system', 'user')",
            name=op.f("ck_knowledge_acquisition_proposals_scope_valid"),
        ),
        sa.CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name=op.f("ck_knowledge_acquisition_proposals_scope_owner_consistent"),
        ),
        sa.CheckConstraint(
            "lifecycle_stage IN ("
            "'received', 'extracting', 'candidates_identified', 'validated', "
            "'awaiting_confirmation', 'conflict_detected', 'persisted', "
            "'partially_persisted', 'rejected', 'cancelled', 'failed'"
            ")",
            name=op.f("ck_knowledge_acquisition_proposals_lifecycle_stage_valid"),
        ),
        sa.CheckConstraint(
            "length(trim(title)) > 0 AND length(title) <= 200",
            name=op.f("ck_knowledge_acquisition_proposals_title_valid"),
        ),
        sa.CheckConstraint(
            "content_hash IS NULL OR length(content_hash) = 64",
            name=op.f("ck_knowledge_acquisition_proposals_content_hash_length"),
        ),
        sa.CheckConstraint(
            "version >= 1",
            name=op.f("ck_knowledge_acquisition_proposals_version_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_knowledge_acquisition_proposals_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["knowledge_sources.id"],
            name=op.f("fk_knowledge_acquisition_proposals_source_id_knowledge_sources"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name=op.f("fk_knowledge_acquisition_proposals_conversation_id_conversations"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_acquisition_proposals")),
    )
    op.create_index(
        op.f("ix_knowledge_acquisition_proposals_owner_id_lifecycle_stage"),
        "knowledge_acquisition_proposals",
        ["owner_id", "lifecycle_stage"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_acquisition_proposals_conversation_id_created_at"),
        "knowledge_acquisition_proposals",
        ["conversation_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_acquisition_proposals_source_id"),
        "knowledge_acquisition_proposals",
        ["source_id"],
        unique=False,
    )
    op.create_index(
        "uq_knowledge_acq_proposals_owner_active_hash",
        "knowledge_acquisition_proposals",
        ["owner_id", "content_hash"],
        unique=True,
        postgresql_where=sa.text(
            "scope = 'user' AND owner_id IS NOT NULL AND content_hash IS NOT NULL "
            "AND deleted_at IS NULL "
            "AND lifecycle_stage NOT IN ('rejected', 'cancelled', 'failed')"
        ),
        sqlite_where=sa.text(
            "scope = 'user' AND owner_id IS NOT NULL AND content_hash IS NOT NULL "
            "AND deleted_at IS NULL "
            "AND lifecycle_stage NOT IN ('rejected', 'cancelled', 'failed')"
        ),
    )


def downgrade() -> None:
    """Drop knowledge_acquisition_proposals table and indexes."""
    op.drop_index(
        "uq_knowledge_acq_proposals_owner_active_hash",
        table_name="knowledge_acquisition_proposals",
    )
    op.drop_index(
        op.f("ix_knowledge_acquisition_proposals_source_id"),
        table_name="knowledge_acquisition_proposals",
    )
    op.drop_index(
        op.f("ix_knowledge_acquisition_proposals_conversation_id_created_at"),
        table_name="knowledge_acquisition_proposals",
    )
    op.drop_index(
        op.f("ix_knowledge_acquisition_proposals_owner_id_lifecycle_stage"),
        table_name="knowledge_acquisition_proposals",
    )
    op.drop_table("knowledge_acquisition_proposals")
