"""SQLAlchemy 2.0 ORM models for the Nexa-AI structured knowledge base.

Portable Constraint Alignment:
- PostgreSQL and SQLite ``CHECK`` constraints enforce scope/owner consistency,
  lifecycle timestamp consistency, structural slug invariants, confidence
  bounds, temporal validity ordering, and mutually exclusive SPO targets.
- Strict ASCII slug regexes, UTF-8 surrogate checks, and bounded cycle checks
  are enforced at the application boundary in ``nexa_ai.knowledge.contracts``
  and ``nexa_ai.knowledge.services``.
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
from sqlalchemy.orm import Mapped, mapped_column, relationship

# Ensure `users` is registered on `Base.metadata` even in isolated metadata tests.
import nexa_ai.security.models  # noqa: F401
from nexa_ai.core.orm import EntityBase, utc_now

_METADATA_JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")


class KnowledgeEntity(EntityBase):
    """Persistent entity or concept node in the structured knowledge base."""

    __tablename__ = "knowledge_entities"
    __table_args__ = (
        CheckConstraint("length(trim(slug)) > 0", name="slug_non_empty"),
        CheckConstraint("length(slug) <= 80", name="slug_max_length"),
        CheckConstraint("slug = lower(slug)", name="slug_lowercase"),
        CheckConstraint(
            "slug = trim(slug) AND slug NOT LIKE '% %' AND slug NOT LIKE '-%' "
            "AND slug NOT LIKE '%-' AND slug NOT LIKE '%--%'",
            name="slug_format_portable",
        ),
        CheckConstraint(
            "length(trim(name)) > 0 AND name = trim(name)",
            name="name_non_empty",
        ),
        CheckConstraint("length(name) <= 160", name="name_max_length"),
        CheckConstraint(
            "length(trim(entity_type)) > 0 AND entity_type = lower(entity_type)",
            name="entity_type_valid",
        ),
        CheckConstraint("length(description) <= 1000", name="description_length"),
        CheckConstraint("scope IN ('system', 'user')", name="scope_valid"),
        CheckConstraint("status IN ('active', 'archived', 'deleted')", name="status_valid"),
        CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name="scope_owner_consistent",
        ),
        CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name="deleted_at_consistent",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(None, "scope", "status"),
        Index(None, "owner_id", "status"),
        Index(None, "entity_type", "status"),
        Index(
            "uq_knowledge_entities_system_slug",
            "slug",
            unique=True,
            postgresql_where=text("scope = 'system' AND status != 'deleted'"),
            sqlite_where=text("scope = 'system' AND status != 'deleted'"),
        ),
        Index(
            "uq_knowledge_entities_owner_slug",
            "owner_id",
            "slug",
            unique=True,
            postgresql_where=text("scope = 'user' AND status != 'deleted'"),
            sqlite_where=text("scope = 'user' AND status != 'deleted'"),
        ),
    )

    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(
        String(1000),
        nullable=False,
        default="",
        server_default="",
    )
    aliases_json: Mapped[list[str]] = mapped_column(
        "aliases",
        _METADATA_JSON_TYPE,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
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


class KnowledgeRelation(EntityBase):
    """Persistent semantic relation / predicate definition."""

    __tablename__ = "knowledge_relations"
    __table_args__ = (
        CheckConstraint("length(trim(slug)) > 0", name="slug_non_empty"),
        CheckConstraint("length(slug) <= 80", name="slug_max_length"),
        CheckConstraint("slug = lower(slug)", name="slug_lowercase"),
        CheckConstraint(
            "slug = trim(slug) AND slug NOT LIKE '% %' AND slug NOT LIKE '-%' "
            "AND slug NOT LIKE '%-' AND slug NOT LIKE '%--%'",
            name="slug_format_portable",
        ),
        CheckConstraint(
            "length(trim(name)) > 0 AND name = trim(name)",
            name="name_non_empty",
        ),
        CheckConstraint("length(name) <= 120", name="name_max_length"),
        CheckConstraint("length(description) <= 1000", name="description_length"),
        CheckConstraint("scope IN ('system', 'user')", name="scope_valid"),
        CheckConstraint("status IN ('active', 'archived', 'deleted')", name="status_valid"),
        CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name="scope_owner_consistent",
        ),
        CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name="deleted_at_consistent",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(None, "scope", "status"),
        Index(None, "owner_id", "status"),
        Index(
            "uq_knowledge_relations_system_slug",
            "slug",
            unique=True,
            postgresql_where=text("scope = 'system' AND status != 'deleted'"),
            sqlite_where=text("scope = 'system' AND status != 'deleted'"),
        ),
        Index(
            "uq_knowledge_relations_owner_slug",
            "owner_id",
            "slug",
            unique=True,
            postgresql_where=text("scope = 'user' AND status != 'deleted'"),
            sqlite_where=text("scope = 'user' AND status != 'deleted'"),
        ),
    )

    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(
        String(1000),
        nullable=False,
        default="",
        server_default="",
    )
    is_symmetric: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    is_transitive: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    is_functional: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    allows_cycles: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    allows_self_loop: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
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


class KnowledgeSource(EntityBase):
    """Originating source record supporting knowledge fact provenance."""

    __tablename__ = "knowledge_sources"
    __table_args__ = (
        CheckConstraint(
            "source_type IN ('manual', 'document', 'system_seed', 'import', 'rule_derived')",
            name="source_type_valid",
        ),
        CheckConstraint(
            "length(trim(title)) > 0 AND title = trim(title)",
            name="title_non_empty",
        ),
        CheckConstraint("length(title) <= 200", name="title_max_length"),
        CheckConstraint("uri IS NULL OR length(uri) <= 500", name="uri_max_length"),
        CheckConstraint(
            "content_hash IS NULL OR length(content_hash) = 64",
            name="content_hash_length",
        ),
        CheckConstraint(
            "raw_content IS NULL OR length(raw_content) <= 1048576",
            name="raw_content_max_length",
        ),
        CheckConstraint(
            "content_format IS NULL OR content_format IN "
            "('plain_text', 'markdown', 'json_bundle', 'csv_triples')",
            name="content_format_valid",
        ),
        CheckConstraint("scope IN ('system', 'user')", name="scope_valid"),
        CheckConstraint("status IN ('active', 'archived', 'deleted')", name="status_valid"),
        CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name="scope_owner_consistent",
        ),
        CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name="deleted_at_consistent",
        ),
        Index(None, "scope", "status"),
        Index(None, "owner_id", "status"),
        Index(None, "content_hash"),
        Index(
            "uq_knowledge_sources_system_content_hash",
            "content_hash",
            unique=True,
            postgresql_where=text(
                "scope = 'system' AND status = 'active' AND content_hash IS NOT NULL"
            ),
            sqlite_where=text(
                "scope = 'system' AND status = 'active' AND content_hash IS NOT NULL"
            ),
        ),
        Index(
            "uq_knowledge_sources_owner_content_hash",
            "owner_id",
            "content_hash",
            unique=True,
            postgresql_where=text(
                "scope = 'user' AND status = 'active' AND content_hash IS NOT NULL"
            ),
            sqlite_where=text(
                "scope = 'user' AND status = 'active' AND content_hash IS NOT NULL"
            ),
        ),
    )

    source_type: Mapped[str] = mapped_column(String(24), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    uri: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raw_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_format: Mapped[str | None] = mapped_column(String(32), nullable=True)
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
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="active",
        server_default="active",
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

    segments: Mapped[list[KnowledgeDocumentSegment]] = relationship(
        "KnowledgeDocumentSegment",
        back_populates="source",
        cascade="all, delete-orphan",
        order_by="KnowledgeDocumentSegment.segment_index",
    )


class KnowledgeDocumentSegment(EntityBase):
    """Deterministic segmented chunk of a persisted KnowledgeSource document."""

    __tablename__ = "knowledge_document_segments"
    __table_args__ = (
        CheckConstraint("segment_index >= 0", name="segment_index_non_negative"),
        CheckConstraint(
            "length(trim(locator)) > 0 AND length(locator) <= 200",
            name="locator_valid",
        ),
        CheckConstraint(
            "length(trim(content)) > 0 AND length(content) <= 4000",
            name="content_valid",
        ),
        CheckConstraint("length(content_hash) = 64", name="content_hash_length"),
        CheckConstraint("scope IN ('system', 'user')", name="scope_valid"),
        CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name="scope_owner_consistent",
        ),
        Index(
            "uq_knowledge_document_segments_source_index",
            "source_id",
            "segment_index",
            unique=True,
        ),
        Index(None, "source_id", "locator"),
        Index(None, "scope", "owner_id"),
    )

    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_sources.id", ondelete="CASCADE"),
        nullable=False,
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
    segment_index: Mapped[int] = mapped_column(Integer, nullable=False)
    locator: Mapped[str] = mapped_column(String(200), nullable=False)
    heading_path: Mapped[list[str]] = mapped_column(
        _METADATA_JSON_TYPE,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        _METADATA_JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )

    source: Mapped[KnowledgeSource] = relationship(
        "KnowledgeSource",
        back_populates="segments",
    )


class KnowledgeFact(EntityBase):
    """Reified subject-predicate-object fact assertion with temporal and provenance state."""

    __tablename__ = "knowledge_facts"
    __table_args__ = (
        CheckConstraint("scope IN ('system', 'user')", name="scope_valid"),
        CheckConstraint("status IN ('active', 'archived', 'deleted')", name="status_valid"),
        CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name="scope_owner_consistent",
        ),
        CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name="deleted_at_consistent",
        ),
        CheckConstraint("polarity IN ('affirmed', 'negated')", name="polarity_valid"),
        CheckConstraint(
            "verification_status IN ('unverified', 'verified', 'disputed', 'deprecated')",
            name="verification_status_valid",
        ),
        CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name="confidence_range",
        ),
        CheckConstraint(
            "(object_entity_id IS NOT NULL AND object_value IS NULL AND object_datatype IS NULL) "
            "OR (object_entity_id IS NULL AND object_value IS NOT NULL "
            "AND length(trim(object_value)) > 0 AND length(object_value) <= 8192 "
            "AND object_datatype IN ('string', 'number', 'boolean', 'datetime', 'json'))",
            name="object_target_consistent",
        ),
        CheckConstraint(
            "valid_from IS NULL OR valid_until IS NULL OR valid_from <= valid_until",
            name="valid_bounds_consistent",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(None, "scope", "status"),
        Index(None, "owner_id", "status"),
        Index(None, "subject_entity_id", "relation_id", "status"),
        Index(None, "object_entity_id", "relation_id", "status"),
        Index(None, "verification_status", "status"),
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
    subject_entity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_entities.id", ondelete="RESTRICT"),
        nullable=False,
    )
    relation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_relations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    object_entity_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("knowledge_entities.id", ondelete="RESTRICT"),
        nullable=True,
    )
    object_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    object_datatype: Mapped[str | None] = mapped_column(String(24), nullable=True)
    polarity: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="affirmed",
        server_default="affirmed",
    )
    confidence: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=1.0,
        server_default="1.0",
    )
    verification_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="unverified",
        server_default="unverified",
    )
    valid_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    valid_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    superseded_by_fact_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("knowledge_facts.id", ondelete="SET NULL"),
        nullable=True,
    )
    verified_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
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

    evidence_links: Mapped[list[KnowledgeFactEvidence]] = relationship(
        "KnowledgeFactEvidence",
        back_populates="fact",
        cascade="all, delete-orphan",
        order_by="KnowledgeFactEvidence.created_at",
    )


class KnowledgeFactEvidence(EntityBase):
    """Provenance link associating a knowledge fact with a supporting source."""

    __tablename__ = "knowledge_fact_evidence"
    __table_args__ = (
        CheckConstraint(
            "source_confidence >= 0.0 AND source_confidence <= 1.0",
            name="source_confidence_range",
        ),
        CheckConstraint("length(excerpt) <= 2000", name="excerpt_length"),
        CheckConstraint("length(locator) <= 200", name="locator_length"),
        Index(None, "fact_id"),
        Index(None, "source_id"),
        Index(
            "uq_knowledge_fact_evidence_fact_source_locator",
            "fact_id",
            "source_id",
            "locator",
            unique=True,
        ),
    )

    fact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_facts.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_sources.id", ondelete="RESTRICT"),
        nullable=False,
    )
    excerpt: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        server_default="",
    )
    locator: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        default="",
        server_default="",
    )
    source_confidence: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=1.0,
        server_default="1.0",
    )
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )

    fact: Mapped[KnowledgeFact] = relationship(
        "KnowledgeFact",
        back_populates="evidence_links",
    )


class KnowledgeSemanticOutbox(EntityBase):
    """Durable transactional outbox job for secondary Qdrant semantic indexing.

    ``source_id`` intentionally omits a cascading foreign key so pending/retryable
    ``delete`` cleanup jobs retain ``source_id`` and ``point_ids`` even if the
    underlying source or segments are hard-deleted before the worker runs.
    """

    __tablename__ = "knowledge_semantic_outbox"
    __table_args__ = (
        CheckConstraint("operation IN ('upsert', 'delete')", name="operation_valid"),
        CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'dead_letter')",
            name="status_valid",
        ),
        CheckConstraint("scope IN ('system', 'user')", name="scope_valid"),
        CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name="scope_owner_consistent",
        ),
        CheckConstraint(
            "length(trim(embedding_model)) > 0 AND length(embedding_model) <= 128",
            name="embedding_model_valid",
        ),
        CheckConstraint(
            "embedding_dimensions >= 16 AND embedding_dimensions <= 4096",
            name="embedding_dimensions_valid",
        ),
        CheckConstraint(
            "length(trim(collection_name)) > 0 AND length(collection_name) <= 128",
            name="collection_name_valid",
        ),
        CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        CheckConstraint(
            "attempt_count >= 0 AND attempt_count <= max_attempts",
            name="attempt_count_bounds",
        ),
        Index(None, "status", "next_attempt_at"),
        Index(None, "status", "lease_expires_at"),
        Index(None, "source_id", "status"),
        Index(
            "uq_knowledge_semantic_outbox_pending_target",
            "source_id",
            "collection_name",
            "operation",
            unique=True,
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
    )

    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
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
    embedding_model: Mapped[str] = mapped_column(String(128), nullable=False)
    embedding_dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    collection_name: Mapped[str] = mapped_column(String(128), nullable=False)
    point_ids_json: Mapped[list[str]] = mapped_column(
        "point_ids",
        _METADATA_JSON_TYPE,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default="pending",
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=5,
        server_default="5",
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
    lease_owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class KnowledgeRule(EntityBase):
    """Persistent declarative rule AST with ownership, priority, and optional provenance."""

    __tablename__ = "knowledge_rules"
    __table_args__ = (
        CheckConstraint("length(trim(slug)) > 0", name="slug_non_empty"),
        CheckConstraint("length(slug) <= 80", name="slug_max_length"),
        CheckConstraint("slug = lower(slug)", name="slug_lowercase"),
        CheckConstraint(
            "slug = trim(slug) AND slug NOT LIKE '% %' AND slug NOT LIKE '-%' "
            "AND slug NOT LIKE '%-' AND slug NOT LIKE '%--%'",
            name="slug_format_portable",
        ),
        CheckConstraint(
            "length(trim(name)) > 0 AND name = trim(name)",
            name="name_non_empty",
        ),
        CheckConstraint("length(name) <= 160", name="name_max_length"),
        CheckConstraint("length(description) <= 1000", name="description_length"),
        CheckConstraint("scope IN ('system', 'user')", name="scope_valid"),
        CheckConstraint("status IN ('active', 'archived', 'deleted')", name="status_valid"),
        CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name="scope_owner_consistent",
        ),
        CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name="deleted_at_consistent",
        ),
        CheckConstraint(
            "NOT is_enabled OR status = 'active'",
            name="enabled_requires_active",
        ),
        CheckConstraint(
            "priority >= -1000 AND priority <= 1000",
            name="priority_range",
        ),
        CheckConstraint(
            "specificity >= 0 AND specificity <= 10000",
            name="specificity_range",
        ),
        CheckConstraint("ast_schema_version >= 1", name="ast_schema_version_positive"),
        CheckConstraint(
            "length(source_locator) <= 200 AND (source_id IS NOT NULL OR source_locator = '')",
            name="source_locator_consistent",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(None, "scope", "status", "is_enabled"),
        Index(None, "owner_id", "status", "is_enabled"),
        Index(None, "priority", "specificity"),
        Index(None, "source_id"),
        Index(
            "uq_knowledge_rules_system_slug",
            "slug",
            unique=True,
            postgresql_where=text("scope = 'system' AND status != 'deleted'"),
            sqlite_where=text("scope = 'system' AND status != 'deleted'"),
        ),
        Index(
            "uq_knowledge_rules_owner_slug",
            "owner_id",
            "slug",
            unique=True,
            postgresql_where=text("scope = 'user' AND status != 'deleted'"),
            sqlite_where=text("scope = 'user' AND status != 'deleted'"),
        ),
    )

    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(
        String(1000),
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
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="active",
        server_default="active",
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    priority: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    specificity: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    ast_schema_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )
    condition_ast: Mapped[dict[str, Any]] = mapped_column(
        _METADATA_JSON_TYPE,
        nullable=False,
    )
    conclusions_ast: Mapped[list[dict[str, Any]]] = mapped_column(
        _METADATA_JSON_TYPE,
        nullable=False,
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("knowledge_sources.id", ondelete="RESTRICT"),
        nullable=True,
    )
    source_locator: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        default="",
        server_default="",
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


class KnowledgeAcquisitionProposal(EntityBase):
    """Durable lifecycle and confirmation staging record for autonomous acquisition."""

    __tablename__ = "knowledge_acquisition_proposals"
    __table_args__ = (
        CheckConstraint("scope IN ('system', 'user')", name="scope_valid"),
        CheckConstraint(
            "(scope = 'system' AND owner_id IS NULL) OR (scope = 'user' AND owner_id IS NOT NULL)",
            name="scope_owner_consistent",
        ),
        CheckConstraint(
            "lifecycle_stage IN ("
            "'received', 'extracting', 'candidates_identified', 'validated', "
            "'awaiting_confirmation', 'conflict_detected', 'persisted', "
            "'partially_persisted', 'rejected', 'cancelled', 'failed'"
            ")",
            name="lifecycle_stage_valid",
        ),
        CheckConstraint(
            "length(trim(title)) > 0 AND length(title) <= 200",
            name="title_valid",
        ),
        CheckConstraint(
            "content_hash IS NULL OR length(content_hash) = 64",
            name="content_hash_length",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(None, "owner_id", "lifecycle_stage"),
        Index(None, "conversation_id", "created_at"),
        Index(None, "source_id"),
        Index(
            "uq_knowledge_acq_proposals_owner_active_hash",
            "owner_id",
            "content_hash",
            unique=True,
            postgresql_where=text(
                "scope = 'user' AND owner_id IS NOT NULL AND content_hash IS NOT NULL "
                "AND deleted_at IS NULL "
                "AND lifecycle_stage NOT IN ('rejected', 'cancelled', 'failed')"
            ),
            sqlite_where=text(
                "scope = 'user' AND owner_id IS NOT NULL AND content_hash IS NOT NULL "
                "AND deleted_at IS NULL "
                "AND lifecycle_stage NOT IN ('rejected', 'cancelled', 'failed')"
            ),
        ),
    )

    scope: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="user",
        server_default="user",
    )
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("knowledge_sources.id", ondelete="SET NULL"),
        nullable=True,
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_message_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    input_mode: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="document",
        server_default="document",
    )
    original_filename: Mapped[str | None] = mapped_column(String(200), nullable=True)
    original_format: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="plain_text",
        server_default="plain_text",
    )
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raw_excerpt: Mapped[str] = mapped_column(
        String(2000),
        nullable=False,
        default="",
        server_default="",
    )
    lifecycle_stage: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="received",
        server_default="received",
    )
    candidates_json: Mapped[dict[str, Any]] = mapped_column(
        "candidates",
        _METADATA_JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    epistemic_summary_json: Mapped[dict[str, Any]] = mapped_column(
        "epistemic_summary",
        _METADATA_JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    persisted_fact_ids_json: Mapped[list[str]] = mapped_column(
        "persisted_fact_ids",
        _METADATA_JSON_TYPE,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    persisted_rule_ids_json: Mapped[list[str]] = mapped_column(
        "persisted_rule_ids",
        _METADATA_JSON_TYPE,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    error_detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
