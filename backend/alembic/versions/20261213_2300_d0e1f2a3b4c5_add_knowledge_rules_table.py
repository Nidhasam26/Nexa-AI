"""add knowledge rules table

Revision ID: d0e1f2a3b4c5
Revises: c9d0e1f2a3b4
Create Date: 2026-12-13 23:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "d0e1f2a3b4c5"
down_revision: str | Sequence[str] | None = "c9d0e1f2a3b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create knowledge_rules table, constraints, and indexes."""
    json_type = sa.JSON().with_variant(
        postgresql.JSONB(astext_type=sa.Text()),
        "postgresql",
    )

    op.create_table(
        "knowledge_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.String(length=1000), server_default="", nullable=False),
        sa.Column("scope", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column("is_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("priority", sa.Integer(), server_default="0", nullable=False),
        sa.Column("specificity", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ast_schema_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("condition_ast", json_type, nullable=False),
        sa.Column("conclusions_ast", json_type, nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=True),
        sa.Column("source_locator", sa.String(length=200), server_default="", nullable=False),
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
            "length(trim(slug)) > 0",
            name=op.f("ck_knowledge_rules_slug_non_empty"),
        ),
        sa.CheckConstraint(
            "length(slug) <= 80",
            name=op.f("ck_knowledge_rules_slug_max_length"),
        ),
        sa.CheckConstraint(
            "slug = lower(slug)",
            name=op.f("ck_knowledge_rules_slug_lowercase"),
        ),
        sa.CheckConstraint(
            "slug = trim(slug) AND slug NOT LIKE '% %' AND slug NOT LIKE '-%' "
            "AND slug NOT LIKE '%-' AND slug NOT LIKE '%--%'",
            name=op.f("ck_knowledge_rules_slug_format_portable"),
        ),
        sa.CheckConstraint(
            "length(trim(name)) > 0 AND name = trim(name)",
            name=op.f("ck_knowledge_rules_name_non_empty"),
        ),
        sa.CheckConstraint(
            "length(name) <= 160",
            name=op.f("ck_knowledge_rules_name_max_length"),
        ),
        sa.CheckConstraint(
            "length(description) <= 1000",
            name=op.f("ck_knowledge_rules_description_length"),
        ),
        sa.CheckConstraint(
            "scope IN ('system', 'user')",
            name=op.f("ck_knowledge_rules_scope_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'archived', 'deleted')",
            name=op.f("ck_knowledge_rules_status_valid"),
        ),
        sa.CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name=op.f("ck_knowledge_rules_scope_owner_consistent"),
        ),
        sa.CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name=op.f("ck_knowledge_rules_deleted_at_consistent"),
        ),
        sa.CheckConstraint(
            "NOT is_enabled OR status = 'active'",
            name=op.f("ck_knowledge_rules_enabled_requires_active"),
        ),
        sa.CheckConstraint(
            "priority >= -1000 AND priority <= 1000",
            name=op.f("ck_knowledge_rules_priority_range"),
        ),
        sa.CheckConstraint(
            "specificity >= 0 AND specificity <= 10000",
            name=op.f("ck_knowledge_rules_specificity_range"),
        ),
        sa.CheckConstraint(
            "ast_schema_version >= 1",
            name=op.f("ck_knowledge_rules_ast_schema_version_positive"),
        ),
        sa.CheckConstraint(
            "length(source_locator) <= 200 AND (source_id IS NOT NULL OR source_locator = '')",
            name=op.f("ck_knowledge_rules_source_locator_consistent"),
        ),
        sa.CheckConstraint(
            "version >= 1",
            name=op.f("ck_knowledge_rules_version_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_knowledge_rules_owner_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["knowledge_sources.id"],
            name=op.f("fk_knowledge_rules_source_id_knowledge_sources"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_rules")),
    )
    op.create_index(
        op.f("ix_knowledge_rules_owner_id_status_is_enabled"),
        "knowledge_rules",
        ["owner_id", "status", "is_enabled"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_rules_priority_specificity"),
        "knowledge_rules",
        ["priority", "specificity"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_rules_scope_status_is_enabled"),
        "knowledge_rules",
        ["scope", "status", "is_enabled"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_rules_source_id"),
        "knowledge_rules",
        ["source_id"],
        unique=False,
    )
    op.create_index(
        "uq_knowledge_rules_owner_slug",
        "knowledge_rules",
        ["owner_id", "slug"],
        unique=True,
        postgresql_where=sa.text("scope = 'user' AND status != 'deleted'"),
        sqlite_where=sa.text("scope = 'user' AND status != 'deleted'"),
    )
    op.create_index(
        "uq_knowledge_rules_system_slug",
        "knowledge_rules",
        ["slug"],
        unique=True,
        postgresql_where=sa.text("scope = 'system' AND status != 'deleted'"),
        sqlite_where=sa.text("scope = 'system' AND status != 'deleted'"),
    )


def downgrade() -> None:
    """Drop knowledge_rules table and indexes."""
    op.drop_index("uq_knowledge_rules_system_slug", table_name="knowledge_rules")
    op.drop_index("uq_knowledge_rules_owner_slug", table_name="knowledge_rules")
    op.drop_index(op.f("ix_knowledge_rules_source_id"), table_name="knowledge_rules")
    op.drop_index(op.f("ix_knowledge_rules_scope_status_is_enabled"), table_name="knowledge_rules")
    op.drop_index(op.f("ix_knowledge_rules_priority_specificity"), table_name="knowledge_rules")
    op.drop_index(
        op.f("ix_knowledge_rules_owner_id_status_is_enabled"),
        table_name="knowledge_rules",
    )
    op.drop_table("knowledge_rules")
