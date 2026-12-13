"""add knowledge base tables

Revision ID: a7b8c9d0e1f2
Revises: 4903dcfd6486
Create Date: 2026-12-13 16:55:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "a7b8c9d0e1f2"
down_revision: str | Sequence[str] | None = "4903dcfd6486"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply schema changes for this revision."""
    json_type = sa.JSON().with_variant(
        postgresql.JSONB(astext_type=sa.Text()),
        "postgresql",
    )

    op.create_table(
        "knowledge_sources",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source_type", sa.String(length=24), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("uri", sa.String(length=500), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("scope", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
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
            "source_type IN ('manual', 'document', 'system_seed', 'import', 'rule_derived')",
            name=op.f("ck_knowledge_sources_source_type_valid"),
        ),
        sa.CheckConstraint(
            "length(trim(title)) > 0 AND title = trim(title)",
            name=op.f("ck_knowledge_sources_title_non_empty"),
        ),
        sa.CheckConstraint(
            "length(title) <= 200",
            name=op.f("ck_knowledge_sources_title_max_length"),
        ),
        sa.CheckConstraint(
            "uri IS NULL OR length(uri) <= 500",
            name=op.f("ck_knowledge_sources_uri_max_length"),
        ),
        sa.CheckConstraint(
            "content_hash IS NULL OR length(content_hash) = 64",
            name=op.f("ck_knowledge_sources_content_hash_length"),
        ),
        sa.CheckConstraint(
            "scope IN ('system', 'user')",
            name=op.f("ck_knowledge_sources_scope_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'archived', 'deleted')",
            name=op.f("ck_knowledge_sources_status_valid"),
        ),
        sa.CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name=op.f("ck_knowledge_sources_scope_owner_consistent"),
        ),
        sa.CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name=op.f("ck_knowledge_sources_deleted_at_consistent"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_knowledge_sources_owner_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_sources")),
    )
    op.create_index(
        op.f("ix_knowledge_sources_content_hash"),
        "knowledge_sources",
        ["content_hash"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_sources_owner_id_status"),
        "knowledge_sources",
        ["owner_id", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_sources_scope_status"),
        "knowledge_sources",
        ["scope", "status"],
        unique=False,
    )

    op.create_table(
        "knowledge_entities",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=1000), server_default="", nullable=False),
        sa.Column(
            "aliases",
            json_type,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("scope", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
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
            name=op.f("ck_knowledge_entities_slug_non_empty"),
        ),
        sa.CheckConstraint(
            "length(slug) <= 80",
            name=op.f("ck_knowledge_entities_slug_max_length"),
        ),
        sa.CheckConstraint(
            "slug = lower(slug)",
            name=op.f("ck_knowledge_entities_slug_lowercase"),
        ),
        sa.CheckConstraint(
            "slug = trim(slug) AND slug NOT LIKE '% %' AND slug NOT LIKE '-%' "
            "AND slug NOT LIKE '%-' AND slug NOT LIKE '%--%'",
            name=op.f("ck_knowledge_entities_slug_format_portable"),
        ),
        sa.CheckConstraint(
            "length(trim(name)) > 0 AND name = trim(name)",
            name=op.f("ck_knowledge_entities_name_non_empty"),
        ),
        sa.CheckConstraint(
            "length(name) <= 160",
            name=op.f("ck_knowledge_entities_name_max_length"),
        ),
        sa.CheckConstraint(
            "length(trim(entity_type)) > 0 AND entity_type = lower(entity_type)",
            name=op.f("ck_knowledge_entities_entity_type_valid"),
        ),
        sa.CheckConstraint(
            "length(description) <= 1000",
            name=op.f("ck_knowledge_entities_description_length"),
        ),
        sa.CheckConstraint(
            "scope IN ('system', 'user')",
            name=op.f("ck_knowledge_entities_scope_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'archived', 'deleted')",
            name=op.f("ck_knowledge_entities_status_valid"),
        ),
        sa.CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name=op.f("ck_knowledge_entities_scope_owner_consistent"),
        ),
        sa.CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name=op.f("ck_knowledge_entities_deleted_at_consistent"),
        ),
        sa.CheckConstraint(
            "version >= 1",
            name=op.f("ck_knowledge_entities_version_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_knowledge_entities_owner_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_entities")),
    )
    op.create_index(
        op.f("ix_knowledge_entities_entity_type_status"),
        "knowledge_entities",
        ["entity_type", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_entities_owner_id_status"),
        "knowledge_entities",
        ["owner_id", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_entities_scope_status"),
        "knowledge_entities",
        ["scope", "status"],
        unique=False,
    )
    op.create_index(
        "uq_knowledge_entities_owner_slug",
        "knowledge_entities",
        ["owner_id", "slug"],
        unique=True,
        postgresql_where=sa.text("scope = 'user' AND status != 'deleted'"),
        sqlite_where=sa.text("scope = 'user' AND status != 'deleted'"),
    )
    op.create_index(
        "uq_knowledge_entities_system_slug",
        "knowledge_entities",
        ["slug"],
        unique=True,
        postgresql_where=sa.text("scope = 'system' AND status != 'deleted'"),
        sqlite_where=sa.text("scope = 'system' AND status != 'deleted'"),
    )

    op.create_table(
        "knowledge_relations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=1000), server_default="", nullable=False),
        sa.Column(
            "is_symmetric",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "is_transitive",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "is_functional",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "allows_cycles",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "allows_self_loop",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("scope", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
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
            name=op.f("ck_knowledge_relations_slug_non_empty"),
        ),
        sa.CheckConstraint(
            "length(slug) <= 80",
            name=op.f("ck_knowledge_relations_slug_max_length"),
        ),
        sa.CheckConstraint(
            "slug = lower(slug)",
            name=op.f("ck_knowledge_relations_slug_lowercase"),
        ),
        sa.CheckConstraint(
            "slug = trim(slug) AND slug NOT LIKE '% %' AND slug NOT LIKE '-%' "
            "AND slug NOT LIKE '%-' AND slug NOT LIKE '%--%'",
            name=op.f("ck_knowledge_relations_slug_format_portable"),
        ),
        sa.CheckConstraint(
            "length(trim(name)) > 0 AND name = trim(name)",
            name=op.f("ck_knowledge_relations_name_non_empty"),
        ),
        sa.CheckConstraint(
            "length(name) <= 120",
            name=op.f("ck_knowledge_relations_name_max_length"),
        ),
        sa.CheckConstraint(
            "length(description) <= 1000",
            name=op.f("ck_knowledge_relations_description_length"),
        ),
        sa.CheckConstraint(
            "scope IN ('system', 'user')",
            name=op.f("ck_knowledge_relations_scope_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'archived', 'deleted')",
            name=op.f("ck_knowledge_relations_status_valid"),
        ),
        sa.CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name=op.f("ck_knowledge_relations_scope_owner_consistent"),
        ),
        sa.CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name=op.f("ck_knowledge_relations_deleted_at_consistent"),
        ),
        sa.CheckConstraint(
            "version >= 1",
            name=op.f("ck_knowledge_relations_version_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_knowledge_relations_owner_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_relations")),
    )
    op.create_index(
        op.f("ix_knowledge_relations_owner_id_status"),
        "knowledge_relations",
        ["owner_id", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_relations_scope_status"),
        "knowledge_relations",
        ["scope", "status"],
        unique=False,
    )
    op.create_index(
        "uq_knowledge_relations_owner_slug",
        "knowledge_relations",
        ["owner_id", "slug"],
        unique=True,
        postgresql_where=sa.text("scope = 'user' AND status != 'deleted'"),
        sqlite_where=sa.text("scope = 'user' AND status != 'deleted'"),
    )
    op.create_index(
        "uq_knowledge_relations_system_slug",
        "knowledge_relations",
        ["slug"],
        unique=True,
        postgresql_where=sa.text("scope = 'system' AND status != 'deleted'"),
        sqlite_where=sa.text("scope = 'system' AND status != 'deleted'"),
    )

    op.create_table(
        "knowledge_facts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("subject_entity_id", sa.Uuid(), nullable=False),
        sa.Column("relation_id", sa.Uuid(), nullable=False),
        sa.Column("object_entity_id", sa.Uuid(), nullable=True),
        sa.Column("object_value", sa.Text(), nullable=True),
        sa.Column("object_datatype", sa.String(length=24), nullable=True),
        sa.Column("polarity", sa.String(length=16), server_default="affirmed", nullable=False),
        sa.Column("confidence", sa.Float(), server_default="1.0", nullable=False),
        sa.Column(
            "verification_status",
            sa.String(length=24),
            server_default="unverified",
            nullable=False,
        ),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_by_fact_id", sa.Uuid(), nullable=True),
        sa.Column("verified_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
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
            "scope IN ('system', 'user')",
            name=op.f("ck_knowledge_facts_scope_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'archived', 'deleted')",
            name=op.f("ck_knowledge_facts_status_valid"),
        ),
        sa.CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name=op.f("ck_knowledge_facts_scope_owner_consistent"),
        ),
        sa.CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name=op.f("ck_knowledge_facts_deleted_at_consistent"),
        ),
        sa.CheckConstraint(
            "polarity IN ('affirmed', 'negated')",
            name=op.f("ck_knowledge_facts_polarity_valid"),
        ),
        sa.CheckConstraint(
            "verification_status IN ('unverified', 'verified', 'disputed', 'deprecated')",
            name=op.f("ck_knowledge_facts_verification_status_valid"),
        ),
        sa.CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name=op.f("ck_knowledge_facts_confidence_range"),
        ),
        sa.CheckConstraint(
            "(object_entity_id IS NOT NULL AND object_value IS NULL AND object_datatype IS NULL) "
            "OR (object_entity_id IS NULL AND object_value IS NOT NULL "
            "AND length(trim(object_value)) > 0 AND length(object_value) <= 8192 "
            "AND object_datatype IN ('string', 'number', 'boolean', 'datetime', 'json'))",
            name=op.f("ck_knowledge_facts_object_target_consistent"),
        ),
        sa.CheckConstraint(
            "valid_from IS NULL OR valid_until IS NULL OR valid_from <= valid_until",
            name=op.f("ck_knowledge_facts_valid_bounds_consistent"),
        ),
        sa.CheckConstraint(
            "version >= 1",
            name=op.f("ck_knowledge_facts_version_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["object_entity_id"],
            ["knowledge_entities.id"],
            name=op.f("fk_knowledge_facts_object_entity_id_knowledge_entities"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_knowledge_facts_owner_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["relation_id"],
            ["knowledge_relations.id"],
            name=op.f("fk_knowledge_facts_relation_id_knowledge_relations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["subject_entity_id"],
            ["knowledge_entities.id"],
            name=op.f("fk_knowledge_facts_subject_entity_id_knowledge_entities"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by_fact_id"],
            ["knowledge_facts.id"],
            name=op.f("fk_knowledge_facts_superseded_by_fact_id_knowledge_facts"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["verified_by_user_id"],
            ["users.id"],
            name=op.f("fk_knowledge_facts_verified_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_facts")),
    )
    op.create_index(
        op.f("ix_knowledge_facts_object_entity_id_relation_id_status"),
        "knowledge_facts",
        ["object_entity_id", "relation_id", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_facts_owner_id_status"),
        "knowledge_facts",
        ["owner_id", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_facts_scope_status"),
        "knowledge_facts",
        ["scope", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_facts_subject_entity_id_relation_id_status"),
        "knowledge_facts",
        ["subject_entity_id", "relation_id", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_facts_verification_status_status"),
        "knowledge_facts",
        ["verification_status", "status"],
        unique=False,
    )

    op.create_table(
        "knowledge_fact_evidence",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("fact_id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("excerpt", sa.Text(), server_default="", nullable=False),
        sa.Column("locator", sa.String(length=200), server_default="", nullable=False),
        sa.Column("source_confidence", sa.Float(), server_default="1.0", nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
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
            "source_confidence >= 0.0 AND source_confidence <= 1.0",
            name=op.f("ck_knowledge_fact_evidence_source_confidence_range"),
        ),
        sa.CheckConstraint(
            "length(excerpt) <= 2000",
            name=op.f("ck_knowledge_fact_evidence_excerpt_length"),
        ),
        sa.CheckConstraint(
            "length(locator) <= 200",
            name=op.f("ck_knowledge_fact_evidence_locator_length"),
        ),
        sa.ForeignKeyConstraint(
            ["fact_id"],
            ["knowledge_facts.id"],
            name=op.f("fk_knowledge_fact_evidence_fact_id_knowledge_facts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["knowledge_sources.id"],
            name=op.f("fk_knowledge_fact_evidence_source_id_knowledge_sources"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_fact_evidence")),
    )
    op.create_index(
        op.f("ix_knowledge_fact_evidence_fact_id"),
        "knowledge_fact_evidence",
        ["fact_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_fact_evidence_source_id"),
        "knowledge_fact_evidence",
        ["source_id"],
        unique=False,
    )
    op.create_index(
        "uq_knowledge_fact_evidence_fact_source_locator",
        "knowledge_fact_evidence",
        ["fact_id", "source_id", "locator"],
        unique=True,
    )


def downgrade() -> None:
    """Revert schema changes for this revision."""
    op.drop_index(
        "uq_knowledge_fact_evidence_fact_source_locator",
        table_name="knowledge_fact_evidence",
    )
    op.drop_index(
        op.f("ix_knowledge_fact_evidence_source_id"),
        table_name="knowledge_fact_evidence",
    )
    op.drop_index(
        op.f("ix_knowledge_fact_evidence_fact_id"),
        table_name="knowledge_fact_evidence",
    )
    op.drop_table("knowledge_fact_evidence")

    op.drop_index(
        op.f("ix_knowledge_facts_verification_status_status"),
        table_name="knowledge_facts",
    )
    op.drop_index(
        op.f("ix_knowledge_facts_subject_entity_id_relation_id_status"),
        table_name="knowledge_facts",
    )
    op.drop_index(
        op.f("ix_knowledge_facts_scope_status"),
        table_name="knowledge_facts",
    )
    op.drop_index(
        op.f("ix_knowledge_facts_owner_id_status"),
        table_name="knowledge_facts",
    )
    op.drop_index(
        op.f("ix_knowledge_facts_object_entity_id_relation_id_status"),
        table_name="knowledge_facts",
    )
    op.drop_table("knowledge_facts")

    op.drop_index(
        "uq_knowledge_relations_system_slug",
        table_name="knowledge_relations",
        postgresql_where=sa.text("scope = 'system' AND status != 'deleted'"),
        sqlite_where=sa.text("scope = 'system' AND status != 'deleted'"),
    )
    op.drop_index(
        "uq_knowledge_relations_owner_slug",
        table_name="knowledge_relations",
        postgresql_where=sa.text("scope = 'user' AND status != 'deleted'"),
        sqlite_where=sa.text("scope = 'user' AND status != 'deleted'"),
    )
    op.drop_index(
        op.f("ix_knowledge_relations_scope_status"),
        table_name="knowledge_relations",
    )
    op.drop_index(
        op.f("ix_knowledge_relations_owner_id_status"),
        table_name="knowledge_relations",
    )
    op.drop_table("knowledge_relations")

    op.drop_index(
        "uq_knowledge_entities_system_slug",
        table_name="knowledge_entities",
        postgresql_where=sa.text("scope = 'system' AND status != 'deleted'"),
        sqlite_where=sa.text("scope = 'system' AND status != 'deleted'"),
    )
    op.drop_index(
        "uq_knowledge_entities_owner_slug",
        table_name="knowledge_entities",
        postgresql_where=sa.text("scope = 'user' AND status != 'deleted'"),
        sqlite_where=sa.text("scope = 'user' AND status != 'deleted'"),
    )
    op.drop_index(
        op.f("ix_knowledge_entities_scope_status"),
        table_name="knowledge_entities",
    )
    op.drop_index(
        op.f("ix_knowledge_entities_owner_id_status"),
        table_name="knowledge_entities",
    )
    op.drop_index(
        op.f("ix_knowledge_entities_entity_type_status"),
        table_name="knowledge_entities",
    )
    op.drop_table("knowledge_entities")

    op.drop_index(
        op.f("ix_knowledge_sources_scope_status"),
        table_name="knowledge_sources",
    )
    op.drop_index(
        op.f("ix_knowledge_sources_owner_id_status"),
        table_name="knowledge_sources",
    )
    op.drop_index(
        op.f("ix_knowledge_sources_content_hash"),
        table_name="knowledge_sources",
    )
    op.drop_table("knowledge_sources")
