"""Strict Pydantic v2 request/response DTOs for API v1 Knowledge Management endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    field_validator,
)

from nexa_ai.knowledge import (
    MAX_ALIASES,
    MAX_DESCRIPTION_LENGTH,
    MAX_DOCUMENT_BYTES,
    MAX_ENTITY_TYPE_LENGTH,
    MAX_EXCERPT_LENGTH,
    MAX_GRAPH_DEPTH,
    MAX_GRAPH_EDGES,
    MAX_GRAPH_NODES,
    MAX_LOCATOR_LENGTH,
    MAX_NAME_LENGTH,
    MAX_OBJECT_VALUE_LENGTH,
    MAX_RELATION_NAME_LENGTH,
    MAX_SEGMENT_CHARS,
    MAX_SLUG_LENGTH,
    MAX_TITLE_LENGTH,
    MAX_URI_LENGTH,
    AcquisitionResult,
    DegradedReason,
    EvidenceInput,
    FactPolarity,
    GraphDirection,
    GraphPathResult,
    GraphSubgraph,
    HistoricalCleanupSummary,
    KnowledgeDocumentSegmentSpec,
    KnowledgeEntitySpec,
    KnowledgeFactEvidenceSpec,
    KnowledgeFactSpec,
    KnowledgeRelationSpec,
    KnowledgeScope,
    KnowledgeSourceSpec,
    KnowledgeStatus,
    ObjectDatatype,
    ReindexSummary,
    SemanticHit,
    SemanticSearchResult,
    SourceType,
    VerificationStatus,
    thaw_json_value,
)

ListableKnowledgeStatus = Literal["active", "archived"]


def _validate_utf8_byte_limit(value: str) -> str:
    try:
        encoded_len = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError("Payload contains invalid UTF-8 characters.") from exc
    if encoded_len > MAX_DOCUMENT_BYTES:
        raise ValueError(f"Payload exceeds maximum size of {MAX_DOCUMENT_BYTES} UTF-8 bytes.")
    return value


# ------------------------------------------------------------------------------
# Knowledge Entities
# ------------------------------------------------------------------------------


class KnowledgeEntityResponse(BaseModel):
    """Serialized persistent knowledge entity DTO."""

    id: uuid.UUID
    scope: KnowledgeScope
    owner_id: uuid.UUID | None
    slug: str
    name: str
    entity_type: str
    description: str
    aliases: list[str]
    metadata: dict[str, Any]
    status: KnowledgeStatus
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_spec(cls, spec: KnowledgeEntitySpec) -> KnowledgeEntityResponse:
        """Build a response DTO from an immutable ``KnowledgeEntitySpec``."""
        return cls(
            id=spec.id,
            scope=spec.scope,
            owner_id=spec.owner_id,
            slug=spec.slug,
            name=spec.name,
            entity_type=spec.entity_type,
            description=spec.description,
            aliases=list(spec.aliases),
            metadata=dict(thaw_json_value(spec.metadata)),
            status=spec.status,
            version=spec.version,
            deleted_at=spec.deleted_at,
            created_at=spec.created_at,
            updated_at=spec.updated_at,
        )


class CreateKnowledgeEntityRequest(BaseModel):
    """Request payload for creating a user- or system-scoped knowledge entity."""

    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=MAX_SLUG_LENGTH)
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    entity_type: str = Field(min_length=1, max_length=MAX_ENTITY_TYPE_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)
    aliases: list[str] | None = Field(default=None, max_length=MAX_ALIASES)
    metadata: dict[str, Any] | None = None


class UpdateKnowledgeEntityRequest(BaseModel):
    """Optimistic-concurrency PATCH payload for updating a knowledge entity."""

    model_config = ConfigDict(extra="forbid")

    expected_version: StrictInt = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=MAX_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)
    aliases: list[str] | None = Field(default=None, max_length=MAX_ALIASES)
    metadata: dict[str, Any] | None = None


# ------------------------------------------------------------------------------
# Knowledge Relations
# ------------------------------------------------------------------------------


class KnowledgeRelationResponse(BaseModel):
    """Serialized knowledge relation definition DTO."""

    id: uuid.UUID
    scope: KnowledgeScope
    owner_id: uuid.UUID | None
    slug: str
    name: str
    description: str
    is_symmetric: bool
    is_transitive: bool
    is_functional: bool
    allows_cycles: bool
    allows_self_loop: bool
    metadata: dict[str, Any]
    status: KnowledgeStatus
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_spec(cls, spec: KnowledgeRelationSpec) -> KnowledgeRelationResponse:
        """Build a response DTO from an immutable ``KnowledgeRelationSpec``."""
        return cls(
            id=spec.id,
            scope=spec.scope,
            owner_id=spec.owner_id,
            slug=spec.slug,
            name=spec.name,
            description=spec.description,
            is_symmetric=spec.is_symmetric,
            is_transitive=spec.is_transitive,
            is_functional=spec.is_functional,
            allows_cycles=spec.allows_cycles,
            allows_self_loop=spec.allows_self_loop,
            metadata=dict(thaw_json_value(spec.metadata)),
            status=spec.status,
            version=spec.version,
            deleted_at=spec.deleted_at,
            created_at=spec.created_at,
            updated_at=spec.updated_at,
        )


class CreateKnowledgeRelationRequest(BaseModel):
    """Request payload for creating a semantic relation definition."""

    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=MAX_SLUG_LENGTH)
    name: str = Field(min_length=1, max_length=MAX_RELATION_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)
    is_symmetric: StrictBool = False
    is_transitive: StrictBool = False
    is_functional: StrictBool = False
    allows_cycles: StrictBool = True
    allows_self_loop: StrictBool = False
    metadata: dict[str, Any] | None = None


class UpdateKnowledgeRelationRequest(BaseModel):
    """Optimistic-concurrency PATCH payload for mutable descriptive relation fields."""

    model_config = ConfigDict(extra="forbid")

    expected_version: StrictInt = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=MAX_RELATION_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)
    metadata: dict[str, Any] | None = None


# ------------------------------------------------------------------------------
# Knowledge Sources & Document Segments
# ------------------------------------------------------------------------------


class KnowledgeSourceResponse(BaseModel):
    """Serialized knowledge source provenance DTO."""

    id: uuid.UUID
    scope: KnowledgeScope
    owner_id: uuid.UUID | None
    source_type: SourceType
    title: str
    uri: str | None
    content_hash: str | None
    metadata: dict[str, Any]
    status: KnowledgeStatus
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_spec(cls, spec: KnowledgeSourceSpec) -> KnowledgeSourceResponse:
        """Build a response DTO from an immutable ``KnowledgeSourceSpec``."""
        return cls(
            id=spec.id,
            scope=spec.scope,
            owner_id=spec.owner_id,
            source_type=spec.source_type,
            title=spec.title,
            uri=spec.uri,
            content_hash=spec.content_hash,
            metadata=dict(thaw_json_value(spec.metadata)),
            status=spec.status,
            deleted_at=spec.deleted_at,
            created_at=spec.created_at,
            updated_at=spec.updated_at,
        )


class CreateKnowledgeSourceRequest(BaseModel):
    """Request payload for registering a knowledge provenance source."""

    model_config = ConfigDict(extra="forbid")

    source_type: SourceType
    title: str = Field(min_length=1, max_length=MAX_TITLE_LENGTH)
    uri: str | None = Field(default=None, max_length=MAX_URI_LENGTH)
    content_hash: str | None = Field(default=None, min_length=64, max_length=64)
    metadata: dict[str, Any] | None = None


class KnowledgeDocumentSegmentResponse(BaseModel):
    """Serialized deterministic document segment DTO."""

    id: uuid.UUID
    source_id: uuid.UUID
    scope: KnowledgeScope
    owner_id: uuid.UUID | None
    segment_index: int
    locator: str
    heading_path: list[str]
    content: str
    content_hash: str
    char_count: int
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_spec(cls, spec: KnowledgeDocumentSegmentSpec) -> KnowledgeDocumentSegmentResponse:
        """Build a response DTO from an immutable ``KnowledgeDocumentSegmentSpec``."""
        return cls(
            id=spec.id,
            source_id=spec.source_id,
            scope=spec.scope,
            owner_id=spec.owner_id,
            segment_index=spec.segment_index,
            locator=spec.locator,
            heading_path=list(spec.heading_path),
            content=spec.content,
            content_hash=spec.content_hash,
            char_count=len(spec.content),
            metadata=dict(thaw_json_value(spec.metadata)),
            created_at=spec.created_at,
            updated_at=spec.updated_at,
        )


# ------------------------------------------------------------------------------
# Knowledge Facts & Evidence
# ------------------------------------------------------------------------------


class KnowledgeFactEvidenceResponse(BaseModel):
    """Serialized fact provenance evidence link DTO."""

    id: uuid.UUID
    fact_id: uuid.UUID
    source_id: uuid.UUID
    excerpt: str
    locator: str
    source_confidence: float
    observed_at: datetime
    created_at: datetime

    @classmethod
    def from_spec(cls, spec: KnowledgeFactEvidenceSpec) -> KnowledgeFactEvidenceResponse:
        """Build a response DTO from an immutable ``KnowledgeFactEvidenceSpec``."""
        return cls(
            id=spec.id,
            fact_id=spec.fact_id,
            source_id=spec.source_id,
            excerpt=spec.excerpt,
            locator=spec.locator,
            source_confidence=spec.source_confidence,
            observed_at=spec.observed_at,
            created_at=spec.created_at,
        )


class KnowledgeFactResponse(BaseModel):
    """Serialized reified SPO knowledge fact with attached provenance."""

    id: uuid.UUID
    scope: KnowledgeScope
    owner_id: uuid.UUID | None
    subject_entity_id: uuid.UUID
    relation_id: uuid.UUID
    object_entity_id: uuid.UUID | None
    object_value: str | None
    object_datatype: ObjectDatatype | None
    polarity: FactPolarity
    confidence: float
    verification_status: VerificationStatus
    valid_from: datetime | None
    valid_until: datetime | None
    superseded_by_fact_id: uuid.UUID | None
    verified_by_user_id: uuid.UUID | None
    verified_at: datetime | None
    metadata: dict[str, Any]
    status: KnowledgeStatus
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    evidence: list[KnowledgeFactEvidenceResponse]

    @classmethod
    def from_spec(cls, spec: KnowledgeFactSpec) -> KnowledgeFactResponse:
        """Build a response DTO from an immutable ``KnowledgeFactSpec``."""
        return cls(
            id=spec.id,
            scope=spec.scope,
            owner_id=spec.owner_id,
            subject_entity_id=spec.subject_entity_id,
            relation_id=spec.relation_id,
            object_entity_id=spec.object_entity_id,
            object_value=spec.object_value,
            object_datatype=spec.object_datatype,
            polarity=spec.polarity,
            confidence=spec.confidence,
            verification_status=spec.verification_status,
            valid_from=spec.valid_from,
            valid_until=spec.valid_until,
            superseded_by_fact_id=spec.superseded_by_fact_id,
            verified_by_user_id=spec.verified_by_user_id,
            verified_at=spec.verified_at,
            metadata=dict(thaw_json_value(spec.metadata)),
            status=spec.status,
            version=spec.version,
            deleted_at=spec.deleted_at,
            created_at=spec.created_at,
            updated_at=spec.updated_at,
            evidence=[KnowledgeFactEvidenceResponse.from_spec(ev) for ev in spec.evidence],
        )


class EvidenceCreateRequest(BaseModel):
    """Validated provenance link attachment payload."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    source_id: uuid.UUID
    excerpt: str = Field(default="", max_length=MAX_EXCERPT_LENGTH)
    locator: str = Field(default="", max_length=MAX_LOCATOR_LENGTH)
    source_confidence: StrictFloat | StrictInt = Field(default=1.0, ge=0.0, le=1.0)
    observed_at: datetime | None = None

    def to_domain(self) -> EvidenceInput:
        """Convert validated DTO to immutable domain ``EvidenceInput``."""
        kwargs: dict[str, Any] = {
            "source_id": self.source_id,
            "excerpt": self.excerpt,
            "locator": self.locator,
            "source_confidence": float(self.source_confidence),
        }
        if self.observed_at is not None:
            kwargs["observed_at"] = self.observed_at
        return EvidenceInput(**kwargs)


class CreateKnowledgeFactRequest(BaseModel):
    """Request payload for creating an SPO knowledge fact with >=1 evidence link."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    subject_entity_id: uuid.UUID
    relation_id: uuid.UUID
    object_entity_id: uuid.UUID | None = None
    object_value: str | None = Field(default=None, max_length=MAX_OBJECT_VALUE_LENGTH)
    object_datatype: ObjectDatatype | None = None
    polarity: FactPolarity = "affirmed"
    confidence: StrictFloat | StrictInt = Field(default=1.0, ge=0.0, le=1.0)
    verification_status: VerificationStatus = "unverified"
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    metadata: dict[str, Any] | None = None
    evidence: list[EvidenceCreateRequest] = Field(min_length=1, max_length=50)


class UpdateKnowledgeFactRequest(BaseModel):
    """Optimistic-concurrency PATCH payload for updating fact metadata/verification/bounds."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    expected_version: StrictInt = Field(ge=1)
    confidence: StrictFloat | StrictInt | None = Field(default=None, ge=0.0, le=1.0)
    verification_status: VerificationStatus | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    metadata: dict[str, Any] | None = None


# ------------------------------------------------------------------------------
# Knowledge Acquisition
# ------------------------------------------------------------------------------


class IngestJsonBundleRequest(BaseModel):
    """Request payload for atomic JSON structured-bundle ingestion."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=MAX_TITLE_LENGTH)
    raw_json: str = Field(min_length=1, max_length=MAX_DOCUMENT_BYTES)
    uri: str | None = Field(default=None, max_length=MAX_URI_LENGTH)
    metadata: dict[str, Any] | None = None

    @field_validator("raw_json")
    @classmethod
    def _check_raw_json_bytes(cls, value: str) -> str:
        return _validate_utf8_byte_limit(value)


class IngestCsvTriplesRequest(BaseModel):
    """Request payload for atomic strict CSV SPO triple ingestion."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=MAX_TITLE_LENGTH)
    raw_csv: str = Field(min_length=1, max_length=MAX_DOCUMENT_BYTES)
    uri: str | None = Field(default=None, max_length=MAX_URI_LENGTH)
    metadata: dict[str, Any] | None = None

    @field_validator("raw_csv")
    @classmethod
    def _check_raw_csv_bytes(cls, value: str) -> str:
        return _validate_utf8_byte_limit(value)


class IngestDocumentRequest(BaseModel):
    """Request payload for deterministic document segmentation and preservation."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=MAX_TITLE_LENGTH)
    format: Literal["plain_text", "markdown"]
    content: str = Field(min_length=1, max_length=MAX_DOCUMENT_BYTES)
    uri: str | None = Field(default=None, max_length=MAX_URI_LENGTH)
    source_type: SourceType = "document"
    metadata: dict[str, Any] | None = None
    max_segment_chars: StrictInt = Field(default=1500, ge=100, le=MAX_SEGMENT_CHARS)

    @field_validator("content")
    @classmethod
    def _check_content_bytes(cls, value: str) -> str:
        return _validate_utf8_byte_limit(value)


class AcquisitionResponse(BaseModel):
    """Serialized summary of an atomic knowledge acquisition operation."""

    source: KnowledgeSourceResponse
    deduplicated: bool
    entities_created: int
    entities_reused: int
    relations_created: int
    relations_reused: int
    facts_created: int
    facts_deduplicated: int
    segments_created: int
    segments: list[KnowledgeDocumentSegmentResponse]
    facts: list[KnowledgeFactResponse]

    @classmethod
    def from_result(cls, result: AcquisitionResult) -> AcquisitionResponse:
        """Build a response DTO from an immutable ``AcquisitionResult``."""
        return cls(
            source=KnowledgeSourceResponse.from_spec(result.source),
            deduplicated=result.deduplicated,
            entities_created=result.entities_created,
            entities_reused=result.entities_reused,
            relations_created=result.relations_created,
            relations_reused=result.relations_reused,
            facts_created=result.facts_created,
            facts_deduplicated=result.facts_deduplicated,
            segments_created=result.segments_created,
            segments=[
                KnowledgeDocumentSegmentResponse.from_spec(seg) for seg in result.segments
            ],
            facts=[KnowledgeFactResponse.from_spec(fact) for fact in result.facts],
        )


# ------------------------------------------------------------------------------
# Bounded Graph Queries & Optional Semantic Search
# ------------------------------------------------------------------------------


class GraphTraverseRequest(BaseModel):
    """Validated bounded subgraph traversal query payload."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    root_entity_id: uuid.UUID
    max_depth: StrictInt = Field(default=2, ge=1, le=MAX_GRAPH_DEPTH)
    max_nodes: StrictInt = Field(default=100, ge=1, le=MAX_GRAPH_NODES)
    max_edges: StrictInt = Field(default=200, ge=1, le=MAX_GRAPH_EDGES)
    direction: GraphDirection = "both"
    relation_ids: list[uuid.UUID] | None = Field(default=None, max_length=100)
    polarity: FactPolarity | None = None
    verification_statuses: list[VerificationStatus] | None = Field(default=None, max_length=10)
    min_confidence: StrictFloat | StrictInt | None = Field(default=None, ge=0.0, le=1.0)
    as_of: datetime | None = None
    include_literals: StrictBool = True


class GraphSubgraphResponse(BaseModel):
    """Serialized bounded subgraph result with full fact provenance."""

    root_entity_id: uuid.UUID
    nodes: list[KnowledgeEntityResponse]
    edges: list[KnowledgeFactResponse]
    literal_facts: list[KnowledgeFactResponse]
    depth_reached: int
    truncated: bool

    @classmethod
    def from_subgraph(cls, subgraph: GraphSubgraph) -> GraphSubgraphResponse:
        """Build a response DTO from an immutable ``GraphSubgraph``."""
        return cls(
            root_entity_id=subgraph.root_entity_id,
            nodes=[KnowledgeEntityResponse.from_spec(n) for n in subgraph.nodes],
            edges=[KnowledgeFactResponse.from_spec(e) for e in subgraph.edges],
            literal_facts=[
                KnowledgeFactResponse.from_spec(f) for f in subgraph.literal_facts
            ],
            depth_reached=subgraph.depth_reached,
            truncated=subgraph.truncated,
        )


class GraphShortestPathRequest(BaseModel):
    """Validated bounded shortest-path query payload."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    source_entity_id: uuid.UUID
    target_entity_id: uuid.UUID
    max_depth: StrictInt = Field(default=4, ge=1, le=MAX_GRAPH_DEPTH)
    max_nodes: StrictInt = Field(default=100, ge=1, le=MAX_GRAPH_NODES)
    max_edges: StrictInt = Field(default=200, ge=1, le=MAX_GRAPH_EDGES)
    direction: GraphDirection = "outgoing"
    relation_ids: list[uuid.UUID] | None = Field(default=None, max_length=100)
    polarity: FactPolarity | None = "affirmed"
    verification_statuses: list[VerificationStatus] | None = Field(default=None, max_length=10)
    min_confidence: StrictFloat | StrictInt | None = Field(default=None, ge=0.0, le=1.0)
    as_of: datetime | None = None


class GraphPathResponse(BaseModel):
    """Serialized shortest-path query response."""

    source_entity_id: uuid.UUID
    target_entity_id: uuid.UUID
    found: bool
    path: list[KnowledgeFactResponse]
    nodes: list[KnowledgeEntityResponse]
    truncated: bool

    @classmethod
    def from_result(cls, result: GraphPathResult) -> GraphPathResponse:
        """Build a response DTO from an immutable ``GraphPathResult``."""
        return cls(
            source_entity_id=result.source_entity_id,
            target_entity_id=result.target_entity_id,
            found=result.found,
            path=[KnowledgeFactResponse.from_spec(f) for f in result.path],
            nodes=[KnowledgeEntityResponse.from_spec(n) for n in result.nodes],
            truncated=result.truncated,
        )


class SemanticSearchRequest(BaseModel):
    """Validated optional semantic segment search request payload."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    query: str = Field(min_length=1, max_length=2000)
    include_system: StrictBool = True
    source_id: uuid.UUID | None = None
    limit: StrictInt = Field(default=10, ge=1, le=50)
    score_threshold: StrictFloat | StrictInt | None = None


class SemanticHitResponse(BaseModel):
    """PostgreSQL-revalidated semantic segment hit with source provenance."""

    segment: KnowledgeDocumentSegmentResponse
    source: KnowledgeSourceResponse
    score: float

    @classmethod
    def from_hit(cls, hit: SemanticHit) -> SemanticHitResponse:
        """Build a response DTO from an immutable ``SemanticHit``."""
        return cls(
            segment=KnowledgeDocumentSegmentResponse.from_spec(hit.segment),
            source=KnowledgeSourceResponse.from_spec(hit.source),
            score=hit.score,
        )


class SemanticSearchResponse(BaseModel):
    """Bounded semantic search response with explicit availability/degradation status."""

    hits: list[SemanticHitResponse]
    semantic_available: bool
    degraded_reason: DegradedReason | None = None

    @classmethod
    def from_result(cls, result: SemanticSearchResult) -> SemanticSearchResponse:
        """Build a response DTO from an immutable ``SemanticSearchResult``."""
        return cls(
            hits=[SemanticHitResponse.from_hit(hit) for hit in result.hits],
            semantic_available=result.semantic_available,
            degraded_reason=result.degraded_reason,
        )


# ------------------------------------------------------------------------------
# Admin Semantic Reindexing & Historical Cleanup
# ------------------------------------------------------------------------------


class AdminSemanticReindexRequest(BaseModel):
    """Admin-only payload to enqueue resumable reindexing into the active collection."""

    model_config = ConfigDict(extra="forbid")

    scope: KnowledgeScope | None = None
    after_id: uuid.UUID | None = None
    batch_size: StrictInt = Field(default=100, ge=1, le=500)
    max_sources: StrictInt = Field(default=500, ge=1, le=5000)


class ReindexSummaryResponse(BaseModel):
    """Summary of enqueued reindex outbox jobs."""

    collection_name: str
    sources_scanned: int
    jobs_enqueued: int
    jobs_deduplicated: int
    last_source_id: uuid.UUID | None
    has_more: bool

    @classmethod
    def from_summary(cls, summary: ReindexSummary) -> ReindexSummaryResponse:
        """Build a response DTO from an immutable ``ReindexSummary``."""
        return cls(
            collection_name=summary.collection_name,
            sources_scanned=summary.sources_scanned,
            jobs_enqueued=summary.jobs_enqueued,
            jobs_deduplicated=summary.jobs_deduplicated,
            last_source_id=summary.last_source_id,
            has_more=summary.has_more,
        )


class AdminHistoricalCleanupRequest(BaseModel):
    """Admin-only payload to enqueue cleanup deletes for a historical Qdrant collection."""

    model_config = ConfigDict(extra="forbid")

    historical_collection_name: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$",
    )
    after_source_id: uuid.UUID | None = None
    batch_size: StrictInt = Field(default=100, ge=1, le=500)
    max_sources: StrictInt = Field(default=500, ge=1, le=5000)


class HistoricalCleanupSummaryResponse(BaseModel):
    """Summary of historical collection delete jobs enqueued after readiness verification."""

    historical_collection_name: str
    replacement_collection_name: str
    sources_scanned: int
    delete_jobs_enqueued: int
    delete_jobs_deduplicated: int
    last_source_id: uuid.UUID | None
    has_more: bool

    @classmethod
    def from_summary(
        cls,
        summary: HistoricalCleanupSummary,
    ) -> HistoricalCleanupSummaryResponse:
        """Build a response DTO from an immutable ``HistoricalCleanupSummary``."""
        return cls(
            historical_collection_name=summary.historical_collection_name,
            replacement_collection_name=summary.replacement_collection_name,
            sources_scanned=summary.sources_scanned,
            delete_jobs_enqueued=summary.delete_jobs_enqueued,
            delete_jobs_deduplicated=summary.delete_jobs_deduplicated,
            last_source_id=summary.last_source_id,
            has_more=summary.has_more,
        )
