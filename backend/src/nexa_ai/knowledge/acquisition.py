"""Provider-independent deterministic knowledge acquisition pipeline and adapters.

This module implements:
- Deterministic structured ingestion (JSON bundles and strict CSV triples).
- Deterministic document preservation and segmentation (Markdown and plain text)
  without automatic prose-to-fact extraction or LLM calls.
- All-or-nothing transactional execution via ``UnitOfWork`` using shared
  ``create_fact_in_session`` validation, canonical locking, cycle checks, and
  contradiction preservation.
- SHA-256 content-hash source idempotency with PostgreSQL advisory-lock
  serialization and partial unique indexes.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import struct
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Any, Final, Literal

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ConflictError, NotFoundError, ValidationError
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.contracts import (
    FACT_POLARITY_VALUES,
    MAX_EXCERPT_LENGTH,
    OBJECT_DATATYPE_VALUES,
    SOURCE_TYPE_VALUES,
    VERIFICATION_STATUS_VALUES,
    EvidenceInput,
    FactPolarity,
    KnowledgeFactSpec,
    KnowledgeScope,
    KnowledgeSourceSpec,
    ObjectDatatype,
    SourceType,
    VerificationStatus,
    _has_ascii_control_chars,
    _require_valid_utf8,
    freeze_json_value,
    normalize_aliases,
    normalize_entity_type,
    normalize_knowledge_description,
    normalize_knowledge_name,
    normalize_knowledge_slug,
    validate_confidence,
    validate_content_hash,
    validate_knowledge_metadata,
    validate_source_uri,
    validate_temporal_bounds,
)
from nexa_ai.knowledge.embeddings import (
    DEFAULT_EMBEDDING_DIMENSIONS,
    EmbeddingConfigurationError,
    validate_embedding_dimensions,
    validate_embedding_model_name,
)
from nexa_ai.knowledge.models import (
    KnowledgeDocumentSegment,
    KnowledgeEntity,
    KnowledgeRelation,
    KnowledgeSource,
)
from nexa_ai.knowledge.qdrant import build_qdrant_collection_name
from nexa_ai.knowledge.repositories import (
    KnowledgeDocumentSegmentRepository,
    KnowledgeEntityRepository,
    KnowledgeFactRepository,
    KnowledgeRelationRepository,
    KnowledgeSemanticOutboxRepository,
    KnowledgeSourceRepository,
)
from nexa_ai.knowledge.services import _resolve_actor_scope, create_fact_in_session

AcquisitionFormat = Literal["plain_text", "markdown", "json_bundle", "csv_triples"]
ACQUISITION_FORMAT_VALUES: Final[tuple[AcquisitionFormat, ...]] = (
    "plain_text",
    "markdown",
    "json_bundle",
    "csv_triples",
)

MAX_DOCUMENT_BYTES: Final[int] = 1_048_576
MAX_SEGMENT_CHARS: Final[int] = 4000
DEFAULT_SEGMENT_CHARS: Final[int] = 1500
MAX_SEGMENTS_PER_DOCUMENT: Final[int] = 500
MAX_BATCH_ENTITIES: Final[int] = 500
MAX_BATCH_RELATIONS: Final[int] = 100
MAX_BATCH_FACTS: Final[int] = 1000

_CSV_REQUIRED_COLUMNS: Final[frozenset[str]] = frozenset({"subject_slug", "relation_slug"})
_CSV_ALLOWED_COLUMNS: Final[frozenset[str]] = frozenset(
    {
        "subject_slug",
        "relation_slug",
        "object_slug",
        "object_value",
        "object_datatype",
        "polarity",
        "confidence",
        "verification_status",
        "locator",
        "excerpt",
    }
)
_BUNDLE_ENTITY_KEYS: Final[frozenset[str]] = frozenset(
    {"slug", "name", "entity_type", "description", "aliases", "metadata"}
)
_BUNDLE_RELATION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "slug",
        "name",
        "description",
        "is_symmetric",
        "is_transitive",
        "is_functional",
        "allows_cycles",
        "allows_self_loop",
        "metadata",
    }
)
_BUNDLE_FACT_KEYS: Final[frozenset[str]] = frozenset(
    {
        "subject_slug",
        "relation_slug",
        "object_slug",
        "object_value",
        "object_datatype",
        "polarity",
        "confidence",
        "verification_status",
        "metadata",
        "locator",
        "excerpt",
        "source_confidence",
    }
)
_MD_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE: Final[re.Pattern[str]] = re.compile(r"^\s*(```|~~~)")


def _validate_document_text(raw_content: str, *, field: str = "content") -> str:
    if not isinstance(raw_content, str):
        raise ValidationError(f"{field} must be a string.", details={"field": field})
    _require_valid_utf8(raw_content, field=field)
    if "\x00" in raw_content:
        raise ValidationError(
            f"{field} cannot contain NUL characters.",
            details={"field": field},
        )
    normalized = raw_content.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        raise ValidationError(f"{field} cannot be blank.", details={"field": field})
    encoded_len = len(normalized.encode("utf-8"))
    if encoded_len > MAX_DOCUMENT_BYTES:
        raise ValidationError(
            f"{field} exceeds maximum size of {MAX_DOCUMENT_BYTES} bytes.",
            details={"field": field, "max_bytes": MAX_DOCUMENT_BYTES},
        )
    return normalized


def compute_content_sha256(content: str) -> str:
    """Compute a deterministic lowercase SHA-256 hex digest for normalized text."""
    _require_valid_utf8(content, field="content")
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def derive_source_advisory_lock_key(
    *,
    scope: KnowledgeScope,
    owner_id: uuid.UUID | None,
    content_hash: str,
) -> int:
    """Derive a deterministic signed 64-bit PostgreSQL advisory lock key via SHA-256."""
    owner_part = str(owner_id) if owner_id is not None else "system"
    digest = hashlib.sha256(
        f"nexa_kb_src:{scope}:{owner_part}:{content_hash}".encode()
    ).digest()
    return int(struct.unpack(">q", digest[:8])[0])


def derive_slug_advisory_lock_key(
    *,
    kind: Literal["entity", "relation"],
    scope: KnowledgeScope,
    owner_id: uuid.UUID | None,
    slug: str,
) -> int:
    """Derive a deterministic signed 64-bit PostgreSQL advisory lock key for a scoped slug."""
    owner_part = str(owner_id) if owner_id is not None else "system"
    digest = hashlib.sha256(
        f"nexa_kb_slug:{kind}:{scope}:{owner_part}:{slug}".encode()
    ).digest()
    return int(struct.unpack(">q", digest[:8])[0])


def _acquire_slug_locks_if_postgres(
    session: Session,
    *,
    scope: KnowledgeScope,
    owner_id: uuid.UUID | None,
    entity_slugs: Sequence[str],
    relation_slugs: Sequence[str],
) -> None:
    if session.bind is None or session.bind.dialect.name != "postgresql":
        return
    ordered_targets: list[tuple[int, Literal["entity", "relation"], str]] = []
    for slug in sorted(set(entity_slugs)):
        ordered_targets.append((0, "entity", slug))
    for slug in sorted(set(relation_slugs)):
        ordered_targets.append((1, "relation", slug))
    for _rank, kind, slug in ordered_targets:
        lock_key = derive_slug_advisory_lock_key(
            kind=kind,
            scope=scope,
            owner_id=owner_id,
            slug=slug,
        )
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})


def _normalize_locator(raw: str | None, *, default: str) -> str:
    value = default if raw is None else raw.strip()
    if not value:
        value = default
    _require_valid_utf8(value, field="locator")
    if _has_ascii_control_chars(value):
        raise ValidationError(
            "locator cannot contain control characters.",
            details={"field": "locator"},
        )
    if len(value) > 200:
        raise ValidationError(
            "locator cannot exceed 200 characters.",
            details={"field": "locator"},
        )
    return value


def _normalize_excerpt(raw: str | None) -> str:
    if raw is None:
        return ""
    _require_valid_utf8(raw, field="excerpt")
    if "\x00" in raw:
        raise ValidationError(
            "excerpt cannot contain NUL characters.",
            details={"field": "excerpt"},
        )
    cleaned = raw.strip()
    if len(cleaned) > MAX_EXCERPT_LENGTH:
        raise ValidationError(
            f"excerpt cannot exceed {MAX_EXCERPT_LENGTH} characters.",
            details={"field": "excerpt"},
        )
    return cleaned


@dataclass(frozen=True, slots=True)
class EntityDraft:
    """Validated entity input draft for batch acquisition."""

    slug: str
    name: str
    entity_type: str = "concept"
    description: str | None = None
    aliases: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    allow_system_reuse: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "slug", normalize_knowledge_slug(self.slug))
        object.__setattr__(self, "name", normalize_knowledge_name(self.name))
        object.__setattr__(self, "entity_type", normalize_entity_type(self.entity_type))
        object.__setattr__(
            self,
            "description",
            normalize_knowledge_description(self.description),
        )
        object.__setattr__(self, "aliases", normalize_aliases(self.aliases))
        object.__setattr__(
            self,
            "metadata",
            freeze_json_value(validate_knowledge_metadata(self.metadata)),
        )


@dataclass(frozen=True, slots=True)
class RelationDraft:
    """Validated relation input draft for batch acquisition."""

    slug: str
    name: str
    description: str | None = None
    is_symmetric: bool = False
    is_transitive: bool = False
    is_functional: bool = False
    allows_cycles: bool = True
    allows_self_loop: bool = False
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    allow_system_reuse: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "slug", normalize_knowledge_slug(self.slug))
        object.__setattr__(
            self,
            "name",
            normalize_knowledge_name(self.name, max_length=120),
        )
        object.__setattr__(
            self,
            "description",
            normalize_knowledge_description(self.description),
        )
        if self.allows_self_loop and not self.allows_cycles:
            raise ValidationError(
                "A relation with allows_cycles=False cannot set allows_self_loop=True.",
                details={"field": "allows_self_loop"},
            )
        object.__setattr__(
            self,
            "metadata",
            freeze_json_value(validate_knowledge_metadata(self.metadata)),
        )


@dataclass(frozen=True, slots=True)
class FactDraft:
    """Validated SPO fact assertion draft referencing entities/relations by slug."""

    subject_slug: str
    relation_slug: str
    object_slug: str | None = None
    object_value: str | None = None
    object_datatype: ObjectDatatype | None = None
    polarity: FactPolarity = "affirmed"
    confidence: float = 1.0
    verification_status: VerificationStatus = "unverified"
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    locator: str = "batch"
    excerpt: str = ""
    source_confidence: float = 1.0

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "subject_slug",
            normalize_knowledge_slug(self.subject_slug, field="subject_slug"),
        )
        object.__setattr__(
            self,
            "relation_slug",
            normalize_knowledge_slug(self.relation_slug, field="relation_slug"),
        )
        if self.object_slug is not None:
            object.__setattr__(
                self,
                "object_slug",
                normalize_knowledge_slug(self.object_slug, field="object_slug"),
            )
            if self.object_value is not None or self.object_datatype is not None:
                raise ValidationError(
                    "Fact cannot specify both object_slug and literal object_value.",
                    details={"field": "object_slug"},
                )
        else:
            if self.object_value is None:
                raise ValidationError(
                    "Fact must specify either object_slug or object_value.",
                    details={"field": "object_value"},
                )
            if (
                self.object_datatype is not None
                and self.object_datatype not in OBJECT_DATATYPE_VALUES
            ):
                raise ValidationError(
                    "Unsupported object_datatype.",
                    details={"field": "object_datatype"},
                )
        if self.polarity not in FACT_POLARITY_VALUES:
            raise ValidationError("Unsupported fact polarity.", details={"field": "polarity"})
        if self.verification_status not in VERIFICATION_STATUS_VALUES:
            raise ValidationError(
                "Unsupported verification_status.",
                details={"field": "verification_status"},
            )
        object.__setattr__(self, "confidence", validate_confidence(self.confidence))
        object.__setattr__(
            self,
            "source_confidence",
            validate_confidence(self.source_confidence, field="source_confidence"),
        )
        norm_from, norm_until = validate_temporal_bounds(self.valid_from, self.valid_until)
        object.__setattr__(self, "valid_from", norm_from)
        object.__setattr__(self, "valid_until", norm_until)
        object.__setattr__(
            self,
            "locator",
            _normalize_locator(self.locator, default="batch"),
        )
        object.__setattr__(self, "excerpt", _normalize_excerpt(self.excerpt))
        object.__setattr__(
            self,
            "metadata",
            freeze_json_value(validate_knowledge_metadata(self.metadata)),
        )


@dataclass(frozen=True, slots=True)
class DocumentSegmentDraft:
    """Validated deterministic segment extracted from a document."""

    segment_index: int
    locator: str
    heading_path: tuple[str, ...]
    content: str
    content_hash: str
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if self.segment_index < 0:
            raise ValidationError(
                "segment_index must be >= 0.",
                details={"field": "segment_index"},
            )
        object.__setattr__(
            self,
            "locator",
            _normalize_locator(self.locator, default=f"segment:{self.segment_index}"),
        )
        _require_valid_utf8(self.content, field="content")
        if not self.content.strip() or len(self.content) > MAX_SEGMENT_CHARS:
            raise ValidationError(
                f"Segment content must be between 1 and {MAX_SEGMENT_CHARS} characters.",
                details={"field": "content"},
            )
        validated_hash = validate_content_hash(self.content_hash)
        assert validated_hash is not None
        object.__setattr__(self, "content_hash", validated_hash)
        object.__setattr__(
            self,
            "metadata",
            freeze_json_value(validate_knowledge_metadata(self.metadata)),
        )


@dataclass(frozen=True, slots=True)
class KnowledgeDocumentSegmentSpec:
    """Immutable read representation of a persisted ``KnowledgeDocumentSegment``."""

    id: uuid.UUID
    source_id: uuid.UUID
    scope: KnowledgeScope
    owner_id: uuid.UUID | None
    segment_index: int
    locator: str
    heading_path: tuple[str, ...]
    content: str
    content_hash: str
    metadata: Mapping[str, Any]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm_model(cls, model: KnowledgeDocumentSegment) -> KnowledgeDocumentSegmentSpec:
        """Convert an ORM segment model into an immutable specification."""
        return cls(
            id=model.id,
            source_id=model.source_id,
            scope=model.scope,  # type: ignore[arg-type]
            owner_id=model.owner_id,
            segment_index=model.segment_index,
            locator=model.locator,
            heading_path=tuple(model.heading_path),
            content=model.content,
            content_hash=model.content_hash,
            metadata=freeze_json_value(model.metadata_json),
            created_at=model.created_at,
            updated_at=model.updated_at,
        )


@dataclass(frozen=True, slots=True)
class StructuredBundleInput:
    """Validated structured knowledge ingestion request."""

    title: str
    source_type: SourceType = "import"
    uri: str | None = None
    content_hash: str | None = None
    raw_content: str | None = None
    content_format: AcquisitionFormat | None = None
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    entities: tuple[EntityDraft, ...] = ()
    relations: tuple[RelationDraft, ...] = ()
    facts: tuple[FactDraft, ...] = ()

    def __post_init__(self) -> None:
        if self.source_type not in SOURCE_TYPE_VALUES:
            raise ValidationError(
                "Unsupported source_type.",
                details={"field": "source_type"},
            )
        object.__setattr__(
            self,
            "title",
            normalize_knowledge_name(self.title, field="title", max_length=200),
        )
        object.__setattr__(self, "uri", validate_source_uri(self.uri))
        if self.content_format is not None and self.content_format not in ACQUISITION_FORMAT_VALUES:
            raise ValidationError(
                "Unsupported content_format.",
                details={"field": "content_format"},
            )
        if self.raw_content is not None:
            norm_raw = _validate_document_text(self.raw_content, field="raw_content")
            object.__setattr__(self, "raw_content", norm_raw)
            computed = compute_content_sha256(norm_raw)
            if self.content_hash is not None:
                provided = validate_content_hash(self.content_hash)
                if provided != computed:
                    raise ValidationError(
                        "content_hash does not match raw_content SHA-256.",
                        details={"field": "content_hash"},
                    )
            object.__setattr__(self, "content_hash", computed)
        else:
            object.__setattr__(
                self,
                "content_hash",
                validate_content_hash(self.content_hash),
            )
        if len(self.entities) > MAX_BATCH_ENTITIES:
            raise ValidationError(
                f"Batch cannot exceed {MAX_BATCH_ENTITIES} entities.",
                details={"field": "entities"},
            )
        if len(self.relations) > MAX_BATCH_RELATIONS:
            raise ValidationError(
                f"Batch cannot exceed {MAX_BATCH_RELATIONS} relations.",
                details={"field": "relations"},
            )
        if len(self.facts) > MAX_BATCH_FACTS:
            raise ValidationError(
                f"Batch cannot exceed {MAX_BATCH_FACTS} facts.",
                details={"field": "facts"},
            )
        seen_entity_slugs: set[str] = set()
        for ent in self.entities:
            if ent.slug in seen_entity_slugs:
                raise ValidationError(
                    f"Duplicate entity slug '{ent.slug}' in structured bundle.",
                    details={"field": "entities", "slug": ent.slug},
                )
            seen_entity_slugs.add(ent.slug)
        seen_relation_slugs: set[str] = set()
        for rel in self.relations:
            if rel.slug in seen_relation_slugs:
                raise ValidationError(
                    f"Duplicate relation slug '{rel.slug}' in structured bundle.",
                    details={"field": "relations", "slug": rel.slug},
                )
            seen_relation_slugs.add(rel.slug)
        object.__setattr__(
            self,
            "metadata",
            freeze_json_value(validate_knowledge_metadata(self.metadata)),
        )


@dataclass(frozen=True, slots=True)
class DocumentIngestionInput:
    """Validated deterministic document preservation and segmentation request."""

    title: str
    format: Literal["plain_text", "markdown"]
    content: str
    uri: str | None = None
    source_type: SourceType = "document"
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    max_segment_chars: int = DEFAULT_SEGMENT_CHARS

    def __post_init__(self) -> None:
        if self.format not in ("plain_text", "markdown"):
            raise ValidationError(
                "Document ingestion format must be 'plain_text' or 'markdown'.",
                details={"field": "format"},
            )
        if self.source_type not in SOURCE_TYPE_VALUES:
            raise ValidationError(
                "Unsupported source_type.",
                details={"field": "source_type"},
            )
        object.__setattr__(
            self,
            "title",
            normalize_knowledge_name(self.title, field="title", max_length=200),
        )
        object.__setattr__(self, "uri", validate_source_uri(self.uri))
        norm_content = _validate_document_text(self.content, field="content")
        object.__setattr__(self, "content", norm_content)
        if (
            isinstance(self.max_segment_chars, bool)
            or not isinstance(self.max_segment_chars, int)
            or not (100 <= self.max_segment_chars <= MAX_SEGMENT_CHARS)
        ):
            raise ValidationError(
                f"max_segment_chars must be between 100 and {MAX_SEGMENT_CHARS}.",
                details={"field": "max_segment_chars"},
            )
        object.__setattr__(
            self,
            "metadata",
            freeze_json_value(validate_knowledge_metadata(self.metadata)),
        )


@dataclass(frozen=True, slots=True)
class AcquisitionResult:
    """Summary of an atomic knowledge acquisition operation."""

    source: KnowledgeSourceSpec
    deduplicated: bool
    entities_created: int
    entities_reused: int
    relations_created: int
    relations_reused: int
    facts_created: int
    facts_deduplicated: int
    segments_created: int
    segments: tuple[KnowledgeDocumentSegmentSpec, ...] = ()
    facts: tuple[KnowledgeFactSpec, ...] = ()


def parse_structured_bundle(
    raw_json: str,
    *,
    title: str,
    uri: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> StructuredBundleInput:
    """Deterministically parse and validate a structured JSON knowledge bundle."""
    norm_json = _validate_document_text(raw_json, field="raw_json")
    try:
        parsed = json.loads(norm_json)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValidationError(
            "Invalid JSON knowledge bundle.",
            details={"field": "raw_json"},
        ) from exc

    if not isinstance(parsed, Mapping):
        raise ValidationError(
            "JSON knowledge bundle must be a JSON object.",
            details={"field": "raw_json"},
        )

    allowed_top = {"entities", "relations", "facts"}
    unknown_top = set(parsed.keys()) - allowed_top
    if unknown_top:
        raise ValidationError(
            "JSON knowledge bundle contains unsupported keys.",
            details={"field": "raw_json", "unknown_keys": sorted(unknown_top)},
        )

    raw_entities = parsed.get("entities", [])
    raw_relations = parsed.get("relations", [])
    raw_facts = parsed.get("facts", [])
    if (
        not isinstance(raw_entities, list)
        or not isinstance(raw_relations, list)
        or not isinstance(raw_facts, list)
    ):
        raise ValidationError(
            "Bundle 'entities', 'relations', and 'facts' must be JSON arrays.",
            details={"field": "raw_json"},
        )

    if len(raw_entities) > MAX_BATCH_ENTITIES:
        raise ValidationError(
            f"Batch cannot exceed {MAX_BATCH_ENTITIES} entities.",
            details={"field": "entities"},
        )
    if len(raw_relations) > MAX_BATCH_RELATIONS:
        raise ValidationError(
            f"Batch cannot exceed {MAX_BATCH_RELATIONS} relations.",
            details={"field": "relations"},
        )
    if len(raw_facts) > MAX_BATCH_FACTS:
        raise ValidationError(
            f"Batch cannot exceed {MAX_BATCH_FACTS} facts.",
            details={"field": "facts"},
        )

    entities: list[EntityDraft] = []
    for idx, item in enumerate(raw_entities):
        if not isinstance(item, Mapping):
            raise ValidationError(
                f"Entity entry at index {idx} must be an object.",
                details={"field": "entities", "index": idx},
            )
        unknown_entity_keys = set(item.keys()) - _BUNDLE_ENTITY_KEYS
        if unknown_entity_keys:
            raise ValidationError(
                f"Entity entry at index {idx} contains unsupported keys.",
                details={
                    "field": "entities",
                    "index": idx,
                    "unknown_keys": sorted(unknown_entity_keys),
                },
            )
        slug = item.get("slug")
        name = item.get("name")
        if not isinstance(slug, str) or not isinstance(name, str):
            raise ValidationError(
                f"Entity entry at index {idx} requires string 'slug' and 'name'.",
                details={"field": "entities", "index": idx},
            )
        raw_entity_type = item.get("entity_type", "concept")
        if not isinstance(raw_entity_type, str):
            raise ValidationError(
                f"Entity 'entity_type' at index {idx} must be a string.",
                details={"field": "entities", "index": idx},
            )
        raw_desc = item.get("description")
        if raw_desc is not None and not isinstance(raw_desc, str):
            raise ValidationError(
                f"Entity 'description' at index {idx} must be a string or null.",
                details={"field": "entities", "index": idx},
            )
        raw_aliases = item.get("aliases", [])
        if not isinstance(raw_aliases, list) or not all(isinstance(a, str) for a in raw_aliases):
            raise ValidationError(
                f"Entity 'aliases' at index {idx} must be an array of strings.",
                details={"field": "entities", "index": idx},
            )
        raw_meta = item.get("metadata", {})
        if not isinstance(raw_meta, Mapping):
            raise ValidationError(
                f"Entity 'metadata' at index {idx} must be a JSON object.",
                details={"field": "entities", "index": idx},
            )
        entities.append(
            EntityDraft(
                slug=slug,
                name=name,
                entity_type=raw_entity_type,
                description=raw_desc,
                aliases=tuple(raw_aliases),
                metadata=raw_meta,
            )
        )

    relations: list[RelationDraft] = []
    for idx, item in enumerate(raw_relations):
        if not isinstance(item, Mapping):
            raise ValidationError(
                f"Relation entry at index {idx} must be an object.",
                details={"field": "relations", "index": idx},
            )
        unknown_relation_keys = set(item.keys()) - _BUNDLE_RELATION_KEYS
        if unknown_relation_keys:
            raise ValidationError(
                f"Relation entry at index {idx} contains unsupported keys.",
                details={
                    "field": "relations",
                    "index": idx,
                    "unknown_keys": sorted(unknown_relation_keys),
                },
            )
        slug = item.get("slug")
        name = item.get("name")
        if not isinstance(slug, str) or not isinstance(name, str):
            raise ValidationError(
                f"Relation entry at index {idx} requires string 'slug' and 'name'.",
                details={"field": "relations", "index": idx},
            )
        raw_desc = item.get("description")
        if raw_desc is not None and not isinstance(raw_desc, str):
            raise ValidationError(
                f"Relation 'description' at index {idx} must be a string or null.",
                details={"field": "relations", "index": idx},
            )
        for bool_key in (
            "is_symmetric",
            "is_transitive",
            "is_functional",
            "allows_cycles",
            "allows_self_loop",
        ):
            if bool_key in item and not isinstance(item[bool_key], bool):
                raise ValidationError(
                    f"Relation '{bool_key}' at index {idx} must be a boolean.",
                    details={"field": "relations", "index": idx},
                )
        raw_meta = item.get("metadata", {})
        if not isinstance(raw_meta, Mapping):
            raise ValidationError(
                f"Relation 'metadata' at index {idx} must be a JSON object.",
                details={"field": "relations", "index": idx},
            )
        relations.append(
            RelationDraft(
                slug=slug,
                name=name,
                description=raw_desc,
                is_symmetric=item.get("is_symmetric", False),
                is_transitive=item.get("is_transitive", False),
                is_functional=item.get("is_functional", False),
                allows_cycles=item.get("allows_cycles", True),
                allows_self_loop=item.get("allows_self_loop", False),
                metadata=raw_meta,
            )
        )

    facts: list[FactDraft] = []
    for idx, item in enumerate(raw_facts):
        if not isinstance(item, Mapping):
            raise ValidationError(
                f"Fact entry at index {idx} must be an object.",
                details={"field": "facts", "index": idx},
            )
        unknown_fact_keys = set(item.keys()) - _BUNDLE_FACT_KEYS
        if unknown_fact_keys:
            raise ValidationError(
                f"Fact entry at index {idx} contains unsupported keys.",
                details={
                    "field": "facts",
                    "index": idx,
                    "unknown_keys": sorted(unknown_fact_keys),
                },
            )
        subj = item.get("subject_slug")
        rel = item.get("relation_slug")
        if not isinstance(subj, str) or not isinstance(rel, str):
            raise ValidationError(
                f"Fact entry at index {idx} requires 'subject_slug' and 'relation_slug'.",
                details={"field": "facts", "index": idx},
            )
        raw_obj_slug = item.get("object_slug")
        if raw_obj_slug is not None and not isinstance(raw_obj_slug, str):
            raise ValidationError(
                f"Fact 'object_slug' at index {idx} must be a string or null.",
                details={"field": "facts", "index": idx},
            )
        raw_obj_val = item.get("object_value")
        if raw_obj_val is not None and not isinstance(raw_obj_val, str):
            raise ValidationError(
                f"Fact 'object_value' at index {idx} must be a string or null.",
                details={"field": "facts", "index": idx},
            )
        raw_obj_dt = item.get("object_datatype")
        if raw_obj_dt is not None and not isinstance(raw_obj_dt, str):
            raise ValidationError(
                f"Fact 'object_datatype' at index {idx} must be a string or null.",
                details={"field": "facts", "index": idx},
            )
        raw_polarity = item.get("polarity", "affirmed")
        if not isinstance(raw_polarity, str):
            raise ValidationError(
                f"Fact 'polarity' at index {idx} must be a string.",
                details={"field": "facts", "index": idx},
            )
        raw_ver = item.get("verification_status", "unverified")
        if not isinstance(raw_ver, str):
            raise ValidationError(
                f"Fact 'verification_status' at index {idx} must be a string.",
                details={"field": "facts", "index": idx},
            )
        raw_conf = item.get("confidence", 1.0)
        if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)):
            raise ValidationError(
                f"Fact 'confidence' at index {idx} must be a number.",
                details={"field": "facts", "index": idx},
            )
        raw_src_conf = item.get("source_confidence", 1.0)
        if isinstance(raw_src_conf, bool) or not isinstance(raw_src_conf, (int, float)):
            raise ValidationError(
                f"Fact 'source_confidence' at index {idx} must be a number.",
                details={"field": "facts", "index": idx},
            )
        raw_locator = item.get("locator", f"json:facts[{idx}]")
        if not isinstance(raw_locator, str):
            raise ValidationError(
                f"Fact 'locator' at index {idx} must be a string.",
                details={"field": "facts", "index": idx},
            )
        raw_excerpt = item.get("excerpt", "")
        if not isinstance(raw_excerpt, str):
            raise ValidationError(
                f"Fact 'excerpt' at index {idx} must be a string.",
                details={"field": "facts", "index": idx},
            )
        raw_meta = item.get("metadata", {})
        if not isinstance(raw_meta, Mapping):
            raise ValidationError(
                f"Fact 'metadata' at index {idx} must be a JSON object.",
                details={"field": "facts", "index": idx},
            )
        facts.append(
            FactDraft(
                subject_slug=subj,
                relation_slug=rel,
                object_slug=raw_obj_slug,
                object_value=raw_obj_val,
                object_datatype=raw_obj_dt,  # type: ignore[arg-type]
                polarity=raw_polarity,  # type: ignore[arg-type]
                confidence=float(raw_conf),
                verification_status=raw_ver,  # type: ignore[arg-type]
                metadata=raw_meta,
                locator=raw_locator,
                excerpt=raw_excerpt,
                source_confidence=float(raw_src_conf),
            )
        )

    return StructuredBundleInput(
        title=title,
        source_type="import",
        uri=uri,
        raw_content=norm_json,
        content_format="json_bundle",
        metadata=metadata or {},
        entities=tuple(entities),
        relations=tuple(relations),
        facts=tuple(facts),
    )


def parse_csv_triples(
    raw_csv: str,
    *,
    title: str,
    uri: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> StructuredBundleInput:
    """Deterministically parse and validate a strict CSV SPO triple table."""
    norm_csv = _validate_document_text(raw_csv, field="raw_csv")
    reader = csv.DictReader(io.StringIO(norm_csv))
    if reader.fieldnames is None:
        raise ValidationError("CSV input is missing a header row.", details={"field": "raw_csv"})

    cleaned_headers = [h.strip() for h in reader.fieldnames]
    if len(cleaned_headers) != len(set(cleaned_headers)):
        raise ValidationError(
            "CSV contains duplicate column headers.",
            details={"field": "raw_csv"},
        )
    header_set = set(cleaned_headers)
    if not _CSV_REQUIRED_COLUMNS.issubset(header_set):
        raise ValidationError(
            "CSV must include 'subject_slug' and 'relation_slug' columns.",
            details={"field": "raw_csv"},
        )
    if "object_slug" not in header_set and "object_value" not in header_set:
        raise ValidationError(
            "CSV must include 'object_slug' and/or 'object_value' column.",
            details={"field": "raw_csv"},
        )
    unknown_cols = header_set - _CSV_ALLOWED_COLUMNS
    if unknown_cols:
        raise ValidationError(
            "CSV contains unsupported columns.",
            details={"field": "raw_csv", "unknown_columns": sorted(unknown_cols)},
        )

    reader.fieldnames = cleaned_headers
    facts: list[FactDraft] = []
    entity_stubs: dict[str, EntityDraft] = {}
    relation_stubs: dict[str, RelationDraft] = {}

    for row_num, row in enumerate(reader, start=2):
        if None in row or any(v is None for v in row.values()):
            raise ValidationError(
                f"CSV row {row_num} does not match header column count.",
                details={"field": "raw_csv", "row": row_num},
            )
        if len(facts) >= MAX_BATCH_FACTS:
            raise ValidationError(
                f"CSV cannot exceed {MAX_BATCH_FACTS} fact rows.",
                details={"field": "raw_csv"},
            )
        subj_raw = (row.get("subject_slug") or "").strip()
        rel_raw = (row.get("relation_slug") or "").strip()
        obj_slug_raw = (row.get("object_slug") or "").strip() or None
        obj_val_raw = (row.get("object_value") or "").strip() or None
        obj_dt_raw = (row.get("object_datatype") or "").strip() or None
        polarity_raw = (row.get("polarity") or "affirmed").strip() or "affirmed"
        conf_raw = (row.get("confidence") or "1.0").strip() or "1.0"
        ver_raw = (row.get("verification_status") or "unverified").strip() or "unverified"
        loc_raw = (row.get("locator") or f"csv:row:{row_num}").strip() or f"csv:row:{row_num}"
        excerpt_raw = row.get("excerpt") or ""

        try:
            conf_val = float(conf_raw)
        except ValueError as exc:
            raise ValidationError(
                f"CSV row {row_num} has invalid confidence value.",
                details={"field": "confidence", "row": row_num},
            ) from exc

        fact = FactDraft(
            subject_slug=subj_raw,
            relation_slug=rel_raw,
            object_slug=obj_slug_raw,
            object_value=obj_val_raw,
            object_datatype=obj_dt_raw,  # type: ignore[arg-type]
            polarity=polarity_raw,  # type: ignore[arg-type]
            confidence=conf_val,
            verification_status=ver_raw,  # type: ignore[arg-type]
            locator=loc_raw,
            excerpt=excerpt_raw,
        )
        facts.append(fact)

        if fact.subject_slug not in entity_stubs:
            entity_stubs[fact.subject_slug] = EntityDraft(
                slug=fact.subject_slug,
                name=fact.subject_slug.replace("-", " ").title(),
                allow_system_reuse=True,
            )
        if fact.object_slug is not None and fact.object_slug not in entity_stubs:
            entity_stubs[fact.object_slug] = EntityDraft(
                slug=fact.object_slug,
                name=fact.object_slug.replace("-", " ").title(),
                allow_system_reuse=True,
            )
        if fact.relation_slug not in relation_stubs:
            relation_stubs[fact.relation_slug] = RelationDraft(
                slug=fact.relation_slug,
                name=fact.relation_slug.replace("-", " ").title(),
                allow_system_reuse=True,
            )

    if not facts:
        raise ValidationError(
            "CSV must contain at least one data row.",
            details={"field": "raw_csv"},
        )
    if len(entity_stubs) > MAX_BATCH_ENTITIES:
        raise ValidationError(
            f"CSV references more than {MAX_BATCH_ENTITIES} distinct entities.",
            details={"field": "raw_csv"},
        )
    if len(relation_stubs) > MAX_BATCH_RELATIONS:
        raise ValidationError(
            f"CSV references more than {MAX_BATCH_RELATIONS} distinct relations.",
            details={"field": "raw_csv"},
        )

    return StructuredBundleInput(
        title=title,
        source_type="import",
        uri=uri,
        raw_content=norm_csv,
        content_format="csv_triples",
        metadata=metadata or {},
        entities=tuple(entity_stubs.values()),
        relations=tuple(relation_stubs.values()),
        facts=tuple(facts),
    )


def _flush_chunk_lines(
    lines: Sequence[tuple[int, str]],
    *,
    heading_path: tuple[str, ...],
    max_segment_chars: int,
    segments: list[DocumentSegmentDraft],
) -> None:
    """Emit one or more bounded ``DocumentSegmentDraft`` items from numbered lines."""
    if not lines:
        return
    # Trim leading/trailing blank lines inside a block while keeping original line numbers.
    start_idx = 0
    end_idx = len(lines)
    while start_idx < end_idx and not lines[start_idx][1].strip():
        start_idx += 1
    while end_idx > start_idx and not lines[end_idx - 1][1].strip():
        end_idx -= 1
    if start_idx >= end_idx:
        return

    trimmed = lines[start_idx:end_idx]
    cur_lines: list[tuple[int, str]] = []
    cur_len = 0

    def _emit_cur() -> None:
        nonlocal cur_lines, cur_len
        if not cur_lines:
            return
        text_block = "\n".join(txt for _, txt in cur_lines).strip()
        if not text_block:
            cur_lines = []
            cur_len = 0
            return
        if len(segments) >= MAX_SEGMENTS_PER_DOCUMENT:
            raise ValidationError(
                f"Document exceeds maximum of {MAX_SEGMENTS_PER_DOCUMENT} segments.",
                details={"field": "content"},
            )
        start_line = cur_lines[0][0]
        end_line = cur_lines[-1][0]
        idx = len(segments)
        segments.append(
            DocumentSegmentDraft(
                segment_index=idx,
                locator=f"line:{start_line}-{end_line}",
                heading_path=heading_path,
                content=text_block,
                content_hash=compute_content_sha256(text_block),
            )
        )
        cur_lines = []
        cur_len = 0

    for line_no, line_txt in trimmed:
        if len(line_txt) > max_segment_chars:
            _emit_cur()
            # Split single oversized line into deterministic bounded slices.
            for offset in range(0, len(line_txt), max_segment_chars):
                piece = line_txt[offset : offset + max_segment_chars].strip()
                if not piece:
                    continue
                if len(segments) >= MAX_SEGMENTS_PER_DOCUMENT:
                    raise ValidationError(
                        f"Document exceeds maximum of {MAX_SEGMENTS_PER_DOCUMENT} segments.",
                        details={"field": "content"},
                    )
                idx = len(segments)
                segments.append(
                    DocumentSegmentDraft(
                        segment_index=idx,
                        locator=f"line:{line_no}-{line_no}",
                        heading_path=heading_path,
                        content=piece,
                        content_hash=compute_content_sha256(piece),
                    )
                )
            continue

        added_len = len(line_txt) + (1 if cur_lines else 0)
        if cur_lines and cur_len + added_len > max_segment_chars:
            _emit_cur()
        cur_lines.append((line_no, line_txt))
        cur_len += len(line_txt) + (1 if len(cur_lines) > 1 else 0)

    _emit_cur()


def segment_markdown(
    content: str,
    *,
    max_segment_chars: int = DEFAULT_SEGMENT_CHARS,
) -> tuple[DocumentSegmentDraft, ...]:
    """Deterministically segment Markdown into bounded chunks with heading paths."""
    norm = _validate_document_text(content, field="content")
    if (
        isinstance(max_segment_chars, bool)
        or not isinstance(max_segment_chars, int)
        or not (100 <= max_segment_chars <= MAX_SEGMENT_CHARS)
    ):
        raise ValidationError(
            f"max_segment_chars must be between 100 and {MAX_SEGMENT_CHARS}.",
            details={"field": "max_segment_chars"},
        )

    segments: list[DocumentSegmentDraft] = []
    heading_stack: list[tuple[int, str]] = []
    block_lines: list[tuple[int, str]] = []
    in_fence = False
    fence_marker = ""

    for line_no, line in enumerate(norm.split("\n"), start=1):
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif line.lstrip().startswith(fence_marker):
                in_fence = False
                fence_marker = ""
            block_lines.append((line_no, line))
            continue

        if not in_fence:
            heading_match = _MD_HEADING_RE.match(line)
            if heading_match:
                _flush_chunk_lines(
                    block_lines,
                    heading_path=tuple(h for _, h in heading_stack),
                    max_segment_chars=max_segment_chars,
                    segments=segments,
                )
                block_lines = []
                level = len(heading_match.group(1))
                heading_text = heading_match.group(2).strip()
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, heading_text))
                block_lines.append((line_no, line))
                continue

            if not line.strip() and block_lines:
                _flush_chunk_lines(
                    block_lines,
                    heading_path=tuple(h for _, h in heading_stack),
                    max_segment_chars=max_segment_chars,
                    segments=segments,
                )
                block_lines = []
                continue

        block_lines.append((line_no, line))

    _flush_chunk_lines(
        block_lines,
        heading_path=tuple(h for _, h in heading_stack),
        max_segment_chars=max_segment_chars,
        segments=segments,
    )
    return tuple(segments)


def segment_plain_text(
    content: str,
    *,
    max_segment_chars: int = DEFAULT_SEGMENT_CHARS,
) -> tuple[DocumentSegmentDraft, ...]:
    """Deterministically segment plain text by blank-line paragraphs and size bounds."""
    norm = _validate_document_text(content, field="content")
    if (
        isinstance(max_segment_chars, bool)
        or not isinstance(max_segment_chars, int)
        or not (100 <= max_segment_chars <= MAX_SEGMENT_CHARS)
    ):
        raise ValidationError(
            f"max_segment_chars must be between 100 and {MAX_SEGMENT_CHARS}.",
            details={"field": "max_segment_chars"},
        )

    segments: list[DocumentSegmentDraft] = []
    block_lines: list[tuple[int, str]] = []

    for line_no, line in enumerate(norm.split("\n"), start=1):
        if not line.strip() and block_lines:
            _flush_chunk_lines(
                block_lines,
                heading_path=(),
                max_segment_chars=max_segment_chars,
                segments=segments,
            )
            block_lines = []
            continue
        block_lines.append((line_no, line))

    _flush_chunk_lines(
        block_lines,
        heading_path=(),
        max_segment_chars=max_segment_chars,
        segments=segments,
    )
    return tuple(segments)


def _acquire_source_lock_if_postgres(
    session: Session,
    *,
    scope: KnowledgeScope,
    owner_id: uuid.UUID | None,
    content_hash: str | None,
) -> None:
    if content_hash is None:
        return
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        lock_key = derive_source_advisory_lock_key(
            scope=scope,
            owner_id=owner_id,
            content_hash=content_hash,
        )
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})


@dataclass(frozen=True, slots=True)
class SemanticIndexingPolicy:
    """Explicit validated policy controlling whether document ingestion enqueues outbox jobs."""

    enabled: bool = False
    embedding_model: str | None = None
    embedding_dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS
    collection_prefix: str = "nexa_segments"
    max_attempts: int = 5
    collection_name: str | None = field(init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise ValidationError(
                "enabled must be a boolean.",
                details={"field": "enabled"},
            )
        if (
            isinstance(self.max_attempts, bool)
            or not isinstance(self.max_attempts, int)
            or self.max_attempts < 1
        ):
            raise ValidationError(
                "max_attempts must be >= 1.",
                details={"field": "max_attempts"},
            )
        if not self.enabled:
            object.__setattr__(self, "collection_name", None)
            return
        if self.embedding_model is None or not self.embedding_model.strip():
            raise ValidationError(
                "embedding_model is required when semantic indexing is enabled.",
                details={"field": "embedding_model"},
            )
        clean_model = validate_embedding_model_name(self.embedding_model)
        clean_dims = validate_embedding_dimensions(
            self.embedding_dimensions,
            field="embedding_dimensions",
        )
        col_name = build_qdrant_collection_name(
            prefix=self.collection_prefix,
            model_id=clean_model,
            dimensions=clean_dims,
        )
        object.__setattr__(self, "embedding_model", clean_model)
        object.__setattr__(self, "embedding_dimensions", clean_dims)
        object.__setattr__(self, "collection_name", col_name)

    @classmethod
    def from_settings(cls, settings: Settings) -> SemanticIndexingPolicy:
        """Build an explicit policy from runtime ``Settings``."""
        if not (settings.is_qdrant_configured and settings.is_embedding_configured):
            return cls(enabled=False)
        if settings.embedding_provider == "mock" and settings.env in {"production", "staging"}:
            raise EmbeddingConfigurationError(
                f"Mock embedding provider is forbidden in '{settings.env}'."
            )
        return cls(
            enabled=True,
            embedding_model=settings.resolved_embedding_model,
            embedding_dimensions=settings.embedding_dimensions,
            collection_prefix=settings.qdrant_collection_prefix,
        )


class KnowledgeAcquisitionService:
    """Atomic, deterministic knowledge acquisition pipeline backed by PostgreSQL."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        *,
        indexing_policy: SemanticIndexingPolicy | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._indexing_policy = indexing_policy or SemanticIndexingPolicy(enabled=False)

    def ingest_json_bundle(
        self,
        *,
        title: str,
        raw_json: str,
        uri: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        scope: KnowledgeScope = "user",
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
    ) -> AcquisitionResult:
        """Parse and atomically ingest a structured JSON knowledge bundle."""
        bundle = parse_structured_bundle(raw_json, title=title, uri=uri, metadata=metadata)
        return self.ingest_structured(
            bundle,
            scope=scope,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
        )

    def ingest_csv(
        self,
        *,
        title: str,
        raw_csv: str,
        uri: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        scope: KnowledgeScope = "user",
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
    ) -> AcquisitionResult:
        """Parse and atomically ingest a strict CSV SPO triple table."""
        bundle = parse_csv_triples(raw_csv, title=title, uri=uri, metadata=metadata)
        return self.ingest_structured(
            bundle,
            scope=scope,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
        )

    def ingest_structured(
        self,
        bundle: StructuredBundleInput,
        *,
        scope: KnowledgeScope = "user",
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
    ) -> AcquisitionResult:
        """Atomically ingest entities, relations, and facts with provenance in one UoW."""
        owner_id = _resolve_actor_scope(
            scope=scope,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
        )

        with self._uow_factory() as uow:
            entity_repo = KnowledgeEntityRepository(uow.session)
            relation_repo = KnowledgeRelationRepository(uow.session)
            source_repo = KnowledgeSourceRepository(uow.session)
            fact_repo = KnowledgeFactRepository(uow.session)

            _acquire_source_lock_if_postgres(
                uow.session,
                scope=scope,
                owner_id=owner_id,
                content_hash=bundle.content_hash,
            )

            if bundle.content_hash is not None:
                existing_src = source_repo.get_by_content_hash(
                    content_hash=bundle.content_hash,
                    scope=scope,
                    owner_id=owner_id,
                    for_update=True,
                )
                if existing_src is not None:
                    return AcquisitionResult(
                        source=KnowledgeSourceSpec.from_orm_model(existing_src),
                        deduplicated=True,
                        entities_created=0,
                        entities_reused=0,
                        relations_created=0,
                        relations_reused=0,
                        facts_created=0,
                        facts_deduplicated=0,
                        segments_created=0,
                    )

            source = KnowledgeSource(
                source_type=bundle.source_type,
                title=bundle.title,
                uri=bundle.uri,
                content_hash=bundle.content_hash,
                raw_content=bundle.raw_content,
                content_format=bundle.content_format,
                scope=scope,
                owner_id=owner_id,
                metadata_json=dict(bundle.metadata),
            )
            source_repo.add(source)
            try:
                uow.session.flush()
            except IntegrityError as exc:
                uow.rollback()
                raise ConflictError(
                    "Knowledge source with this content_hash already exists in this scope.",
                    error_code="knowledge_source_conflict",
                ) from exc

            _acquire_slug_locks_if_postgres(
                uow.session,
                scope=scope,
                owner_id=owner_id,
                entity_slugs=[ent.slug for ent in bundle.entities],
                relation_slugs=[rel.slug for rel in bundle.relations],
            )

            entity_map: dict[str, KnowledgeEntity] = {}
            entities_created = 0
            entities_reused = 0
            for ent_draft in bundle.entities:
                existing_ent = entity_repo.get_by_slug(
                    slug=ent_draft.slug,
                    scope=scope,
                    owner_id=owner_id,
                )
                if existing_ent is None and scope == "user" and ent_draft.allow_system_reuse:
                    sys_ent = entity_repo.get_by_slug(
                        slug=ent_draft.slug,
                        scope="system",
                        owner_id=None,
                    )
                    if sys_ent is not None and sys_ent.status == "active":
                        existing_ent = sys_ent
                if existing_ent is not None:
                    entity_map[ent_draft.slug] = existing_ent
                    entities_reused += 1
                else:
                    created_ent = KnowledgeEntity(
                        slug=ent_draft.slug,
                        name=ent_draft.name,
                        entity_type=ent_draft.entity_type,
                        description=ent_draft.description or "",
                        aliases_json=list(ent_draft.aliases),
                        scope=scope,
                        owner_id=owner_id,
                        metadata_json=dict(ent_draft.metadata),
                    )
                    entity_repo.add(created_ent)
                    entity_map[ent_draft.slug] = created_ent
                    entities_created += 1

            relation_map: dict[str, KnowledgeRelation] = {}
            relations_created = 0
            relations_reused = 0
            for rel_draft in bundle.relations:
                existing_rel = relation_repo.get_by_slug(
                    slug=rel_draft.slug,
                    scope=scope,
                    owner_id=owner_id,
                )
                if existing_rel is None and scope == "user" and rel_draft.allow_system_reuse:
                    sys_rel = relation_repo.get_by_slug(
                        slug=rel_draft.slug,
                        scope="system",
                        owner_id=None,
                    )
                    if sys_rel is not None and sys_rel.status == "active":
                        existing_rel = sys_rel
                if existing_rel is not None:
                    relation_map[rel_draft.slug] = existing_rel
                    relations_reused += 1
                else:
                    created_rel = KnowledgeRelation(
                        slug=rel_draft.slug,
                        name=rel_draft.name,
                        description=rel_draft.description or "",
                        is_symmetric=rel_draft.is_symmetric,
                        is_transitive=rel_draft.is_transitive,
                        is_functional=rel_draft.is_functional,
                        allows_cycles=rel_draft.allows_cycles,
                        allows_self_loop=rel_draft.allows_self_loop,
                        scope=scope,
                        owner_id=owner_id,
                        metadata_json=dict(rel_draft.metadata),
                    )
                    relation_repo.add(created_rel)
                    relation_map[rel_draft.slug] = created_rel
                    relations_created += 1

            try:
                uow.session.flush()
            except IntegrityError as exc:
                uow.rollback()
                raise ConflictError(
                    "Knowledge entity or relation slug conflict in this scope.",
                    error_code="knowledge_slug_conflict",
                ) from exc

            # Resolve all entities and relations referenced by facts and lock them in
            # global ascending UUID order (all entities -> all relations) before any
            # per-fact source/fact locks are acquired.
            resolved_facts: list[
                tuple[FactDraft, KnowledgeEntity, KnowledgeEntity | None, KnowledgeRelation]
            ] = []
            batch_entity_ids: list[uuid.UUID] = []
            batch_relation_ids: list[uuid.UUID] = []

            for f_draft in bundle.facts:
                subj = entity_map.get(f_draft.subject_slug) or entity_repo.get_by_slug(
                    slug=f_draft.subject_slug,
                    scope=scope,
                    owner_id=owner_id,
                )
                if subj is None and scope == "user":
                    sys_subj = entity_repo.get_by_slug(
                        slug=f_draft.subject_slug,
                        scope="system",
                        owner_id=None,
                    )
                    if sys_subj is not None and sys_subj.status == "active":
                        subj = sys_subj
                if subj is None:
                    raise NotFoundError(
                        f"Subject entity '{f_draft.subject_slug}' not found in scope."
                    )
                entity_map[f_draft.subject_slug] = subj
                batch_entity_ids.append(subj.id)

                obj_ent: KnowledgeEntity | None = None
                if f_draft.object_slug is not None:
                    obj_ent = entity_map.get(f_draft.object_slug) or entity_repo.get_by_slug(
                        slug=f_draft.object_slug,
                        scope=scope,
                        owner_id=owner_id,
                    )
                    if obj_ent is None and scope == "user":
                        sys_obj = entity_repo.get_by_slug(
                            slug=f_draft.object_slug,
                            scope="system",
                            owner_id=None,
                        )
                        if sys_obj is not None and sys_obj.status == "active":
                            obj_ent = sys_obj
                    if obj_ent is None:
                        raise NotFoundError(
                            f"Object entity '{f_draft.object_slug}' not found in scope."
                        )
                    entity_map[f_draft.object_slug] = obj_ent
                    batch_entity_ids.append(obj_ent.id)

                rel = relation_map.get(f_draft.relation_slug) or relation_repo.get_by_slug(
                    slug=f_draft.relation_slug,
                    scope=scope,
                    owner_id=owner_id,
                )
                if rel is None and scope == "user":
                    sys_rel_ref = relation_repo.get_by_slug(
                        slug=f_draft.relation_slug,
                        scope="system",
                        owner_id=None,
                    )
                    if sys_rel_ref is not None and sys_rel_ref.status == "active":
                        rel = sys_rel_ref
                if rel is None:
                    raise NotFoundError(
                        f"Relation '{f_draft.relation_slug}' not found in scope."
                    )
                relation_map[f_draft.relation_slug] = rel
                batch_relation_ids.append(rel.id)
                resolved_facts.append((f_draft, subj, obj_ent, rel))

            entity_repo.lock_in_order(batch_entity_ids)
            relation_repo.lock_in_order(batch_relation_ids)

            facts_created = 0
            facts_deduplicated = 0
            fact_ids: list[uuid.UUID] = []

            for f_draft, subj, obj_ent, rel in resolved_facts:
                obj_id = obj_ent.id if obj_ent is not None else None

                fact_orm, was_dedup = create_fact_in_session(
                    uow.session,
                    subject_entity_id=subj.id,
                    relation_id=rel.id,
                    evidence=[
                        EvidenceInput(
                            source_id=source.id,
                            excerpt=f_draft.excerpt,
                            locator=f_draft.locator,
                            source_confidence=f_draft.source_confidence,
                        )
                    ],
                    object_entity_id=obj_id,
                    object_value=f_draft.object_value,
                    object_datatype=f_draft.object_datatype,
                    polarity=f_draft.polarity,
                    confidence=f_draft.confidence,
                    verification_status=f_draft.verification_status,
                    valid_from=f_draft.valid_from,
                    valid_until=f_draft.valid_until,
                    metadata=f_draft.metadata,
                    scope=scope,
                    actor_user_id=actor_user_id,
                    is_admin=is_admin,
                    deduplicate=True,
                )
                if was_dedup:
                    facts_deduplicated += 1
                else:
                    facts_created += 1
                if fact_orm.id not in fact_ids:
                    fact_ids.append(fact_orm.id)

            try:
                uow.commit()
            except IntegrityError as exc:
                uow.rollback()
                raise ConflictError(
                    "Knowledge acquisition conflict.",
                    error_code="knowledge_acquisition_conflict",
                ) from exc

            refreshed_src = source_repo.get_visible_by_id(source.id, actor_user_id=actor_user_id)
            assert refreshed_src is not None
            loaded_facts: list[KnowledgeFactSpec] = []
            for fid in fact_ids:
                loaded_f = fact_repo.get_visible_by_id(fid, actor_user_id=actor_user_id)
                if loaded_f is not None:
                    loaded_facts.append(KnowledgeFactSpec.from_orm_model(loaded_f))

            return AcquisitionResult(
                source=KnowledgeSourceSpec.from_orm_model(refreshed_src),
                deduplicated=False,
                entities_created=entities_created,
                entities_reused=entities_reused,
                relations_created=relations_created,
                relations_reused=relations_reused,
                facts_created=facts_created,
                facts_deduplicated=facts_deduplicated,
                segments_created=0,
                facts=tuple(loaded_facts),
            )

    def ingest_document(
        self,
        doc: DocumentIngestionInput,
        *,
        scope: KnowledgeScope = "user",
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        indexing_policy: SemanticIndexingPolicy | None = None,
    ) -> AcquisitionResult:
        """Persist a document source and deterministic segments without fabricating facts."""
        active_policy = indexing_policy if indexing_policy is not None else self._indexing_policy
        owner_id = _resolve_actor_scope(
            scope=scope,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
        )
        content_hash = compute_content_sha256(doc.content)
        if doc.format == "markdown":
            segment_drafts = segment_markdown(
                doc.content,
                max_segment_chars=doc.max_segment_chars,
            )
        else:
            segment_drafts = segment_plain_text(
                doc.content,
                max_segment_chars=doc.max_segment_chars,
            )

        with self._uow_factory() as uow:
            source_repo = KnowledgeSourceRepository(uow.session)
            seg_repo = KnowledgeDocumentSegmentRepository(uow.session)

            _acquire_source_lock_if_postgres(
                uow.session,
                scope=scope,
                owner_id=owner_id,
                content_hash=content_hash,
            )

            existing_src = source_repo.get_by_content_hash(
                content_hash=content_hash,
                scope=scope,
                owner_id=owner_id,
                for_update=True,
            )
            if existing_src is not None:
                existing_segs = seg_repo.list_for_source(
                    existing_src.id,
                    actor_user_id=actor_user_id,
                    active_source_only=True,
                )
                return AcquisitionResult(
                    source=KnowledgeSourceSpec.from_orm_model(existing_src),
                    deduplicated=True,
                    entities_created=0,
                    entities_reused=0,
                    relations_created=0,
                    relations_reused=0,
                    facts_created=0,
                    facts_deduplicated=0,
                    segments_created=0,
                    segments=tuple(
                        KnowledgeDocumentSegmentSpec.from_orm_model(seg) for seg in existing_segs
                    ),
                )

            source = KnowledgeSource(
                source_type=doc.source_type,
                title=doc.title,
                uri=doc.uri,
                content_hash=content_hash,
                raw_content=doc.content,
                content_format=doc.format,
                scope=scope,
                owner_id=owner_id,
                metadata_json=dict(doc.metadata),
            )
            source_repo.add(source)
            try:
                uow.session.flush()
            except IntegrityError as exc:
                uow.rollback()
                raise ConflictError(
                    "Knowledge source with this content_hash already exists in this scope.",
                    error_code="knowledge_source_conflict",
                ) from exc

            seg_orms = [
                KnowledgeDocumentSegment(
                    source_id=source.id,
                    scope=scope,
                    owner_id=owner_id,
                    segment_index=draft.segment_index,
                    locator=draft.locator,
                    heading_path=list(draft.heading_path),
                    content=draft.content,
                    content_hash=draft.content_hash,
                    metadata_json=dict(draft.metadata),
                )
                for draft in segment_drafts
            ]
            seg_repo.add_all(seg_orms)
            uow.session.flush()

            if (
                active_policy.enabled
                and active_policy.collection_name is not None
                and active_policy.embedding_model is not None
                and seg_orms
            ):
                outbox_repo = KnowledgeSemanticOutboxRepository(uow.session)
                outbox_repo.enqueue(
                    operation="upsert",
                    source_id=source.id,
                    scope=scope,
                    owner_id=owner_id,
                    embedding_model=active_policy.embedding_model,
                    embedding_dimensions=active_policy.embedding_dimensions,
                    collection_name=active_policy.collection_name,
                    point_ids=[seg.id for seg in seg_orms],
                    max_attempts=active_policy.max_attempts,
                )

            try:
                uow.commit()
            except IntegrityError as exc:
                uow.rollback()
                raise ConflictError(
                    "Knowledge document acquisition conflict.",
                    error_code="knowledge_acquisition_conflict",
                ) from exc

            refreshed_src = source_repo.get_visible_by_id(source.id, actor_user_id=actor_user_id)
            assert refreshed_src is not None
            saved_segs = seg_repo.list_for_source(
                source.id,
                actor_user_id=actor_user_id,
                active_source_only=True,
            )
            return AcquisitionResult(
                source=KnowledgeSourceSpec.from_orm_model(refreshed_src),
                deduplicated=False,
                entities_created=0,
                entities_reused=0,
                relations_created=0,
                relations_reused=0,
                facts_created=0,
                facts_deduplicated=0,
                segments_created=len(saved_segs),
                segments=tuple(
                    KnowledgeDocumentSegmentSpec.from_orm_model(seg) for seg in saved_segs
                ),
            )

    def list_document_segments(
        self,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None = None,
    ) -> tuple[KnowledgeDocumentSegmentSpec, ...]:
        """Return ordered segments for an active, visible source."""
        with self._uow_factory() as uow:
            source_repo = KnowledgeSourceRepository(uow.session)
            src = source_repo.get_visible_by_id(source_id, actor_user_id=actor_user_id)
            if src is None or src.status != "active":
                raise NotFoundError("Active knowledge source not found.")
            seg_repo = KnowledgeDocumentSegmentRepository(uow.session)
            segs = seg_repo.list_for_source(
                source_id,
                actor_user_id=actor_user_id,
                active_source_only=True,
            )
            return tuple(KnowledgeDocumentSegmentSpec.from_orm_model(seg) for seg in segs)
