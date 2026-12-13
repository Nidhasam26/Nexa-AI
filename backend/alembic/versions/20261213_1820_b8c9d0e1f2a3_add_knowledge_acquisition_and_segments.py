"""add knowledge acquisition source fields and document segments

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
Create Date: 2026-12-13 18:20:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "b8c9d0e1f2a3"
down_revision: str | Sequence[str] | None = "a7b8c9d0e1f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply schema changes for knowledge acquisition and document segments."""
    json_type = sa.JSON().with_variant(
        postgresql.JSONB(astext_type=sa.Text()),
        "postgresql",
    )

    op.add_column("knowledge_sources", sa.Column("raw_content", sa.Text(), nullable=True))
    op.add_column(
        "knowledge_sources",
        sa.Column("content_format", sa.String(length=32), nullable=True),
    )

    op.create_check_constraint(
        "ck_knowledge_sources_raw_content_max_length",
        "knowledge_sources",
        "raw_content IS NULL OR length(raw_content) <= 1048576",
    )
    op.create_check_constraint(
        "ck_knowledge_sources_content_format_valid",
        "knowledge_sources",
        "content_format IS NULL OR content_format IN "
        "('plain_text', 'markdown', 'json_bundle', 'csv_triples')",
    )

    op.create_index(
        "uq_knowledge_sources_system_content_hash",
        "knowledge_sources",
        ["content_hash"],
        unique=True,
        postgresql_where=sa.text(
            "scope = 'system' AND status = 'active' AND content_hash IS NOT NULL"
        ),
        sqlite_where=sa.text(
            "scope = 'system' AND status = 'active' AND content_hash IS NOT NULL"
        ),
    )
    op.create_index(
        "uq_knowledge_sources_owner_content_hash",
        "knowledge_sources",
        ["owner_id", "content_hash"],
        unique=True,
        postgresql_where=sa.text(
            "scope = 'user' AND status = 'active' AND content_hash IS NOT NULL"
        ),
        sqlite_where=sa.text(
            "scope = 'user' AND status = 'active' AND content_hash IS NOT NULL"
        ),
    )

    op.create_table(
        "knowledge_document_segments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("segment_index", sa.Integer(), nullable=False),
        sa.Column("locator", sa.String(length=200), nullable=False),
        sa.Column(
            "heading_path",
            json_type,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "metadata",
            json_type,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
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
            "segment_index >= 0",
            name=op.f("ck_knowledge_document_segments_segment_index_non_negative"),
        ),
        sa.CheckConstraint(
            "length(trim(locator)) > 0 AND length(locator) <= 200",
            name=op.f("ck_knowledge_document_segments_locator_valid"),
        ),
        sa.CheckConstraint(
            "length(trim(content)) > 0 AND length(content) <= 4000",
            name=op.f("ck_knowledge_document_segments_content_valid"),
        ),
        sa.CheckConstraint(
            "length(content_hash) = 64",
            name=op.f("ck_knowledge_document_segments_content_hash_length"),
        ),
        sa.CheckConstraint(
            "scope IN ('system', 'user')",
            name=op.f("ck_knowledge_document_segments_scope_valid"),
        ),
        sa.CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name=op.f("ck_knowledge_document_segments_scope_owner_consistent"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_knowledge_document_segments_owner_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["knowledge_sources.id"],
            name=op.f("fk_knowledge_document_segments_source_id_knowledge_sources"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_document_segments")),
    )
    op.create_index(
        op.f("ix_knowledge_document_segments_scope_owner_id"),
        "knowledge_document_segments",
        ["scope", "owner_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_document_segments_source_id_locator"),
        "knowledge_document_segments",
        ["source_id", "locator"],
        unique=False,
    )
    op.create_index(
        "uq_knowledge_document_segments_source_index",
        "knowledge_document_segments",
        ["source_id", "segment_index"],
        unique=True,
    )


def downgrade() -> None:
    """Revert schema changes for knowledge acquisition and document segments."""
    op.drop_index(
        "uq_knowledge_document_segments_source_index",
        table_name="knowledge_document_segments",
    )
    op.drop_index(
        op.f("ix_knowledge_document_segments_source_id_locator"),
        table_name="knowledge_document_segments",
    )
    op.drop_index(
        op.f("ix_knowledge_document_segments_scope_owner_id"),
        table_name="knowledge_document_segments",
    )
    op.drop_table("knowledge_document_segments")

    op.drop_index("uq_knowledge_sources_owner_content_hash", table_name="knowledge_sources")
    op.drop_index("uq_knowledge_sources_system_content_hash", table_name="knowledge_sources")
    op.drop_constraint(
        "ck_knowledge_sources_content_format_valid",
        "knowledge_sources",
        type_="check",
    )
    op.drop_constraint(
        "ck_knowledge_sources_raw_content_max_length",
        "knowledge_sources",
        type_="check",
    )
    op.drop_column("knowledge_sources", "content_format")
    op.drop_column("knowledge_sources", "raw_content")
