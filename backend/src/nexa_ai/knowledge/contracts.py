"""Domain contracts, immutable specifications, and validation for the knowledge module.

This module is strictly independent of LLM inference providers, agents, and
conversational transport. It defines the canonical subject-predicate-object
knowledge representation, provenance structures, and deterministic validation
boundaries used by persistence and future rule-based reasoning.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Final, Literal

from nexa_ai.core.exceptions import ValidationError
from nexa_ai.core.orm import utc_now

KnowledgeScope = Literal["system", "user"]
KNOWLEDGE_SCOPE_VALUES: Final[tuple[KnowledgeScope, ...]] = ("system", "user")

KnowledgeStatus = Literal["active", "archived", "deleted"]
KNOWLEDGE_STATUS_VALUES: Final[tuple[KnowledgeStatus, ...]] = (
    "active",
    "archived",
    "deleted",
)

VerificationStatus = Literal["unverified", "verified", "disputed", "deprecated"]
VERIFICATION_STATUS_VALUES: Final[tuple[VerificationStatus, ...]] = (
    "unverified",
    "verified",
    "disputed",
    "deprecated",
)

FactPolarity = Literal["affirmed", "negated"]
FACT_POLARITY_VALUES: Final[tuple[FactPolarity, ...]] = ("affirmed", "negated")

ObjectDatatype = Literal["string", "number", "boolean", "datetime", "json"]
OBJECT_DATATYPE_VALUES: Final[tuple[ObjectDatatype, ...]] = (
    "string",
    "number",
    "boolean",
    "datetime",
    "json",
)

SourceType = Literal["manual", "document", "system_seed", "import", "rule_derived"]
SOURCE_TYPE_VALUES: Final[tuple[SourceType, ...]] = (
    "manual",
    "document",
    "system_seed",
    "import",
    "rule_derived",
)

EpistemicItemStatus = Literal[
    "extracted",
    "user_confirmed",
    "verified",
    "derived",
    "unverified",
    "conflicting",
    "rejected",
]
EPISTEMIC_ITEM_STATUS_VALUES: Final[tuple[EpistemicItemStatus, ...]] = (
    "extracted",
    "user_confirmed",
    "verified",
    "derived",
    "unverified",
    "conflicting",
    "rejected",
)

AcquisitionLifecycleStage = Literal[
    "received",
    "extracting",
    "candidates_identified",
    "validated",
    "awaiting_confirmation",
    "conflict_detected",
    "persisted",
    "partially_persisted",
    "rejected",
    "cancelled",
    "failed",
]
ACQUISITION_LIFECYCLE_STAGE_VALUES: Final[tuple[AcquisitionLifecycleStage, ...]] = (
    "received",
    "extracting",
    "candidates_identified",
    "validated",
    "awaiting_confirmation",
    "conflict_detected",
    "persisted",
    "partially_persisted",
    "rejected",
    "cancelled",
    "failed",
)


def resolve_fact_epistemic_status(
    *,
    verification_status: VerificationStatus,
    metadata: Mapping[str, Any] | None = None,
    source_type: SourceType | None = None,
) -> EpistemicItemStatus:
    """Resolve canonical 7-state epistemic classification for stored or acquired facts."""
    if verification_status == "disputed":
        return "conflicting"
    if verification_status == "deprecated":
        return "rejected"
    if source_type == "rule_derived":
        return "derived"
    if verification_status == "verified":
        if isinstance(metadata, Mapping) and metadata.get("epistemic_origin") == "user_confirmed":
            return "user_confirmed"
        return "verified"
    if isinstance(metadata, Mapping):
        origin = metadata.get("epistemic_origin")
        if origin == "user_confirmed":
            return "user_confirmed"
        if origin == "extracted":
            return "extracted"
        if origin == "rejected":
            return "rejected"
    return "unverified"

MAX_SLUG_LENGTH: Final[int] = 80
MAX_NAME_LENGTH: Final[int] = 160
MAX_RELATION_NAME_LENGTH: Final[int] = 120
MAX_ENTITY_TYPE_LENGTH: Final[int] = 64
MAX_DESCRIPTION_LENGTH: Final[int] = 1000
MAX_ALIASES: Final[int] = 32
MAX_ALIAS_LENGTH: Final[int] = 120
MAX_OBJECT_VALUE_LENGTH: Final[int] = 8192
MAX_EXCERPT_LENGTH: Final[int] = 2000
MAX_LOCATOR_LENGTH: Final[int] = 200
MAX_URI_LENGTH: Final[int] = 500
MAX_TITLE_LENGTH: Final[int] = 200
MAX_CYCLE_CHECK_DEPTH: Final[int] = 32
MAX_METADATA_BYTES: Final[int] = 16_384
MAX_METADATA_DEPTH: Final[int] = 4
MAX_METADATA_KEYS: Final[int] = 64

_SLUG_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_ENTITY_TYPE_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_-]*$")
_SHA256_HEX_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")


def _has_ascii_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _require_valid_utf8(value: str, *, field: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValidationError(
            f"{field} contains invalid UTF-8 characters.",
            details={"field": field},
        ) from exc


def freeze_json_value(value: Any) -> Any:
    """Recursively convert JSON containers into immutable read-only structures."""
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): freeze_json_value(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze_json_value(item) for item in value)
    return value


def thaw_json_value(value: Any) -> Any:
    """Convert frozen metadata containers back into standard JSON-serializable dicts/lists."""
    if isinstance(value, Mapping):
        return {str(k): thaw_json_value(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [thaw_json_value(item) for item in value]
    return value


def freeze_metadata(metadata: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """Return a deep-frozen read-only view of validated metadata."""
    if not metadata:
        return MappingProxyType({})
    return MappingProxyType({str(k): freeze_json_value(v) for k, v in metadata.items()})


def _check_metadata_structure(value: Any, *, depth: int, counter: list[int]) -> None:
    if depth > MAX_METADATA_DEPTH:
        raise ValidationError(
            f"Metadata nesting cannot exceed {MAX_METADATA_DEPTH} levels.",
            details={"field": "metadata"},
        )
    if value is None or isinstance(value, (bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValidationError(
                "Metadata floats must be finite.",
                details={"field": "metadata"},
            )
        return
    if isinstance(value, str):
        _require_valid_utf8(value, field="metadata")
        if "\x00" in value:
            raise ValidationError(
                "Metadata strings cannot contain NUL bytes.",
                details={"field": "metadata"},
            )
        return
    if isinstance(value, list):
        for item in value:
            _check_metadata_structure(item, depth=depth + 1, counter=counter)
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str) or not key.strip():
                raise ValidationError(
                    "Metadata keys must be non-empty strings.",
                    details={"field": "metadata"},
                )
            _require_valid_utf8(key, field="metadata")
            if "\x00" in key:
                raise ValidationError(
                    "Metadata keys cannot contain NUL bytes.",
                    details={"field": "metadata"},
                )
            counter[0] += 1
            if counter[0] > MAX_METADATA_KEYS:
                raise ValidationError(
                    f"Metadata cannot contain more than {MAX_METADATA_KEYS} keys.",
                    details={"field": "metadata"},
                )
            _check_metadata_structure(item, depth=depth + 1, counter=counter)
        return
    raise ValidationError(
        "Metadata contains an unsupported value type.",
        details={"field": "metadata"},
    )


def validate_knowledge_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate and copy a JSON-safe metadata mapping."""
    if metadata is None:
        return {}
    if not isinstance(metadata, Mapping):
        raise ValidationError(
            "Metadata must be a JSON object.",
            details={"field": "metadata"},
        )
    _check_metadata_structure(metadata, depth=0, counter=[0])
    plain = thaw_json_value(metadata)
    try:
        encoded = json.dumps(plain, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ValidationError(
            "Metadata must be valid UTF-8 JSON without NaN or Infinity.",
            details={"field": "metadata"},
        ) from exc
    if len(encoded) > MAX_METADATA_BYTES:
        raise ValidationError(
            f"Metadata exceeds maximum serialized size of {MAX_METADATA_BYTES} bytes.",
            details={"field": "metadata"},
        )
    return dict(plain)


def normalize_knowledge_slug(raw_slug: str, *, field: str = "slug") -> str:
    """Normalize and validate a lowercase hyphenated slug."""
    if not isinstance(raw_slug, str):
        raise ValidationError(f"{field} must be a string.", details={"field": field})
    _require_valid_utf8(raw_slug, field=field)
    if _has_ascii_control_chars(raw_slug):
        raise ValidationError(
            f"{field} cannot contain control characters.",
            details={"field": field},
        )
    slug = raw_slug.strip().lower()
    if not slug or len(slug) > MAX_SLUG_LENGTH or not _SLUG_RE.match(slug):
        raise ValidationError(
            f"{field} must be 1-{MAX_SLUG_LENGTH} lowercase ASCII alphanumeric characters "
            "with single hyphens between segments.",
            details={"field": field},
        )
    return slug


def normalize_knowledge_name(
    raw_name: str,
    *,
    field: str = "name",
    max_length: int = MAX_NAME_LENGTH,
) -> str:
    """Normalize and validate a non-empty display name or title."""
    if not isinstance(raw_name, str):
        raise ValidationError(f"{field} must be a string.", details={"field": field})
    _require_valid_utf8(raw_name, field=field)
    if _has_ascii_control_chars(raw_name):
        raise ValidationError(
            f"{field} cannot contain control characters.",
            details={"field": field},
        )
    name = raw_name.strip()
    if not name or len(name) > max_length:
        raise ValidationError(
            f"{field} must be between 1 and {max_length} characters.",
            details={"field": field},
        )
    return name


def normalize_entity_type(raw_entity_type: str) -> str:
    """Normalize and validate an entity type identifier."""
    if not isinstance(raw_entity_type, str):
        raise ValidationError(
            "entity_type must be a string.",
            details={"field": "entity_type"},
        )
    _require_valid_utf8(raw_entity_type, field="entity_type")
    if _has_ascii_control_chars(raw_entity_type):
        raise ValidationError(
            "entity_type cannot contain control characters.",
            details={"field": "entity_type"},
        )
    normalized = raw_entity_type.strip().lower()
    if (
        not normalized
        or len(normalized) > MAX_ENTITY_TYPE_LENGTH
        or not _ENTITY_TYPE_RE.match(normalized)
    ):
        raise ValidationError(
            f"entity_type must be 1-{MAX_ENTITY_TYPE_LENGTH} lowercase identifier characters.",
            details={"field": "entity_type"},
        )
    return normalized


def normalize_knowledge_description(
    raw_description: str | None,
    *,
    max_length: int = MAX_DESCRIPTION_LENGTH,
    field: str = "description",
) -> str:
    """Normalize and validate an optional text description."""
    if raw_description is None:
        return ""
    if not isinstance(raw_description, str):
        raise ValidationError(f"{field} must be a string.", details={"field": field})
    _require_valid_utf8(raw_description, field=field)
    if "\x00" in raw_description:
        raise ValidationError(
            f"{field} cannot contain NUL bytes.",
            details={"field": field},
        )
    normalized = raw_description.strip()
    if len(normalized) > max_length:
        raise ValidationError(
            f"{field} cannot exceed {max_length} characters.",
            details={"field": field},
        )
    return normalized


def normalize_aliases(aliases: Sequence[str] | None) -> tuple[str, ...]:
    """Validate and deduplicate entity aliases while preserving order."""
    if aliases is None:
        return ()
    if isinstance(aliases, (str, bytes)) or not isinstance(aliases, Sequence):
        raise ValidationError(
            "aliases must be a sequence of strings.",
            details={"field": "aliases"},
        )
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in aliases:
        alias = normalize_knowledge_name(raw, field="aliases", max_length=MAX_ALIAS_LENGTH)
        key = alias.casefold()
        if key not in seen:
            seen.add(key)
            cleaned.append(alias)
    if len(cleaned) > MAX_ALIASES:
        raise ValidationError(
            f"aliases cannot exceed {MAX_ALIASES} entries.",
            details={"field": "aliases"},
        )
    return tuple(cleaned)


def validate_confidence(value: float, *, field: str = "confidence") -> float:
    """Validate a finite confidence score in [0.0, 1.0]."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{field} must be a number.", details={"field": field})
    numeric = float(value)
    if not math.isfinite(numeric) or not (0.0 <= numeric <= 1.0):
        raise ValidationError(
            f"{field} must be between 0.0 and 1.0.",
            details={"field": field},
        )
    return numeric


def normalize_utc_datetime(value: datetime | None, *, field: str) -> datetime | None:
    """Require a timezone-aware datetime and normalize it to UTC."""
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise ValidationError(f"{field} must be a datetime.", details={"field": field})
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValidationError(
            f"{field} must be timezone-aware.",
            details={"field": field},
        )
    return value.astimezone(UTC)


def validate_temporal_bounds(
    valid_from: datetime | None,
    valid_until: datetime | None,
) -> tuple[datetime | None, datetime | None]:
    """Validate optional UTC temporal validity bounds."""
    norm_from = normalize_utc_datetime(valid_from, field="valid_from")
    norm_until = normalize_utc_datetime(valid_until, field="valid_until")
    if norm_from is not None and norm_until is not None and norm_from > norm_until:
        raise ValidationError(
            "valid_from cannot be later than valid_until.",
            details={"field": "valid_until"},
        )
    return norm_from, norm_until


def validate_object_target(
    *,
    object_entity_id: uuid.UUID | None,
    object_value: str | None,
    object_datatype: ObjectDatatype | None,
) -> tuple[uuid.UUID | None, str | None, ObjectDatatype | None]:
    """Validate mutually exclusive entity vs. typed-literal SPO fact targets."""
    if object_entity_id is not None:
        if object_value is not None or object_datatype is not None:
            raise ValidationError(
                "Fact cannot specify both object_entity_id and object_value/object_datatype.",
                details={"field": "object_entity_id"},
            )
        return object_entity_id, None, None

    if object_value is None or object_datatype is None:
        raise ValidationError(
            "Fact must specify either object_entity_id or both object_value and object_datatype.",
            details={"field": "object_value"},
        )
    if object_datatype not in OBJECT_DATATYPE_VALUES:
        raise ValidationError(
            "Unsupported object_datatype.",
            details={"field": "object_datatype"},
        )
    if not isinstance(object_value, str):
        raise ValidationError(
            "object_value must be a string.",
            details={"field": "object_value"},
        )
    _require_valid_utf8(object_value, field="object_value")
    if "\x00" in object_value:
        raise ValidationError(
            "object_value cannot contain NUL bytes.",
            details={"field": "object_value"},
        )
    trimmed = object_value.strip()
    if not trimmed or len(trimmed) > MAX_OBJECT_VALUE_LENGTH:
        raise ValidationError(
            f"object_value must be 1-{MAX_OBJECT_VALUE_LENGTH} characters.",
            details={"field": "object_value"},
        )

    if object_datatype == "number":
        try:
            parsed = float(trimmed)
        except ValueError as exc:
            raise ValidationError(
                "object_value must be a valid finite number for datatype 'number'.",
                details={"field": "object_value"},
            ) from exc
        if not math.isfinite(parsed):
            raise ValidationError(
                "object_value must be finite for datatype 'number'.",
                details={"field": "object_value"},
            )
    elif object_datatype == "boolean":
        if trimmed.lower() not in ("true", "false"):
            raise ValidationError(
                "object_value must be 'true' or 'false' for datatype 'boolean'.",
                details={"field": "object_value"},
            )
        trimmed = trimmed.lower()
    elif object_datatype == "datetime":
        try:
            dt = datetime.fromisoformat(trimmed.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationError(
                "object_value must be an ISO-8601 datetime for datatype 'datetime'.",
                details={"field": "object_value"},
            ) from exc
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValidationError(
                "object_value datetime must include a timezone offset.",
                details={"field": "object_value"},
            )
    elif object_datatype == "json":
        try:
            json.loads(trimmed)
        except ValueError as exc:
            raise ValidationError(
                "object_value must be valid JSON for datatype 'json'.",
                details={"field": "object_value"},
            ) from exc

    return None, trimmed, object_datatype


def validate_source_uri(uri: str | None) -> str | None:
    """Validate an optional source URI without allowing script/data schemes."""
    if uri is None:
        return None
    if not isinstance(uri, str):
        raise ValidationError("uri must be a string.", details={"field": "uri"})
    _require_valid_utf8(uri, field="uri")
    if _has_ascii_control_chars(uri):
        raise ValidationError("uri cannot contain control characters.", details={"field": "uri"})
    trimmed = uri.strip()
    if not trimmed:
        return None
    if len(trimmed) > MAX_URI_LENGTH:
        raise ValidationError(
            f"uri cannot exceed {MAX_URI_LENGTH} characters.",
            details={"field": "uri"},
        )
    lowered = trimmed.lower()
    if lowered.startswith(("javascript:", "data:", "vbscript:")):
        raise ValidationError(
            "uri scheme is not allowed.",
            details={"field": "uri"},
        )
    return trimmed


def validate_content_hash(content_hash: str | None) -> str | None:
    """Validate an optional SHA-256 hex digest."""
    if content_hash is None:
        return None
    if not isinstance(content_hash, str):
        raise ValidationError(
            "content_hash must be a string.",
            details={"field": "content_hash"},
        )
    _require_valid_utf8(content_hash, field="content_hash")
    normalized = content_hash.strip().lower()
    if not normalized:
        return None
    if not _SHA256_HEX_RE.match(normalized):
        raise ValidationError(
            "content_hash must be a 64-character lowercase SHA-256 hex digest.",
            details={"field": "content_hash"},
        )
    return normalized


@dataclass(frozen=True, slots=True)
class EvidenceInput:
    """Validated provenance input linking a fact assertion to a knowledge source."""

    source_id: uuid.UUID
    excerpt: str = ""
    locator: str = ""
    source_confidence: float = 1.0
    observed_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        clean_excerpt = normalize_knowledge_description(
            self.excerpt,
            max_length=MAX_EXCERPT_LENGTH,
            field="excerpt",
        )
        clean_locator = normalize_knowledge_description(
            self.locator,
            max_length=MAX_LOCATOR_LENGTH,
            field="locator",
        )
        if _has_ascii_control_chars(clean_locator):
            raise ValidationError(
                "locator cannot contain control characters.",
                details={"field": "locator"},
            )
        conf = validate_confidence(self.source_confidence, field="source_confidence")
        obs = normalize_utc_datetime(self.observed_at, field="observed_at")
        assert obs is not None
        object.__setattr__(self, "excerpt", clean_excerpt)
        object.__setattr__(self, "locator", clean_locator)
        object.__setattr__(self, "source_confidence", conf)
        object.__setattr__(self, "observed_at", obs)


@dataclass(frozen=True, slots=True)
class KnowledgeEntitySpec:
    """Immutable domain representation of a persistent knowledge entity."""

    id: uuid.UUID
    scope: KnowledgeScope
    owner_id: uuid.UUID | None
    slug: str
    name: str
    entity_type: str
    description: str
    aliases: tuple[str, ...]
    metadata: Mapping[str, Any]
    status: KnowledgeStatus
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        if self.scope not in KNOWLEDGE_SCOPE_VALUES:
            raise ValidationError("Unsupported knowledge scope.", details={"field": "scope"})
        if self.status not in KNOWLEDGE_STATUS_VALUES:
            raise ValidationError("Unsupported knowledge status.", details={"field": "status"})
        if self.scope == "system" and self.owner_id is not None:
            raise ValidationError(
                "System knowledge entity cannot have owner_id.",
                details={"field": "owner_id"},
            )
        if self.scope == "user" and self.owner_id is None:
            raise ValidationError(
                "User knowledge entity must have owner_id.",
                details={"field": "owner_id"},
            )
        object.__setattr__(self, "metadata", freeze_metadata(self.metadata))

    @classmethod
    def from_orm_model(cls, model: Any) -> KnowledgeEntitySpec:
        """Build an immutable spec from a ``KnowledgeEntity`` ORM instance."""
        return cls(
            id=model.id,
            scope=model.scope,
            owner_id=model.owner_id,
            slug=model.slug,
            name=model.name,
            entity_type=model.entity_type,
            description=model.description,
            aliases=tuple(model.aliases_json or ()),
            metadata=freeze_metadata(model.metadata_json),
            status=model.status,
            version=model.version,
            deleted_at=model.deleted_at,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )


@dataclass(frozen=True, slots=True)
class KnowledgeRelationSpec:
    """Immutable domain representation of a semantic relation definition."""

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
    metadata: Mapping[str, Any]
    status: KnowledgeStatus
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        if self.scope not in KNOWLEDGE_SCOPE_VALUES:
            raise ValidationError("Unsupported knowledge scope.", details={"field": "scope"})
        if self.status not in KNOWLEDGE_STATUS_VALUES:
            raise ValidationError("Unsupported knowledge status.", details={"field": "status"})
        if self.scope == "system" and self.owner_id is not None:
            raise ValidationError(
                "System knowledge relation cannot have owner_id.",
                details={"field": "owner_id"},
            )
        if self.scope == "user" and self.owner_id is None:
            raise ValidationError(
                "User knowledge relation must have owner_id.",
                details={"field": "owner_id"},
            )
        object.__setattr__(self, "metadata", freeze_metadata(self.metadata))

    @classmethod
    def from_orm_model(cls, model: Any) -> KnowledgeRelationSpec:
        """Build an immutable spec from a ``KnowledgeRelation`` ORM instance."""
        return cls(
            id=model.id,
            scope=model.scope,
            owner_id=model.owner_id,
            slug=model.slug,
            name=model.name,
            description=model.description,
            is_symmetric=bool(model.is_symmetric),
            is_transitive=bool(model.is_transitive),
            is_functional=bool(model.is_functional),
            allows_cycles=bool(model.allows_cycles),
            allows_self_loop=bool(model.allows_self_loop),
            metadata=freeze_metadata(model.metadata_json),
            status=model.status,
            version=model.version,
            deleted_at=model.deleted_at,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )


@dataclass(frozen=True, slots=True)
class KnowledgeSourceSpec:
    """Immutable domain representation of an evidence source."""

    id: uuid.UUID
    scope: KnowledgeScope
    owner_id: uuid.UUID | None
    source_type: SourceType
    title: str
    uri: str | None
    content_hash: str | None
    metadata: Mapping[str, Any]
    status: KnowledgeStatus
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        if self.scope not in KNOWLEDGE_SCOPE_VALUES:
            raise ValidationError("Unsupported knowledge scope.", details={"field": "scope"})
        if self.source_type not in SOURCE_TYPE_VALUES:
            raise ValidationError(
                "Unsupported source_type.",
                details={"field": "source_type"},
            )
        if self.status not in KNOWLEDGE_STATUS_VALUES:
            raise ValidationError("Unsupported knowledge status.", details={"field": "status"})
        object.__setattr__(self, "metadata", freeze_metadata(self.metadata))

    @classmethod
    def from_orm_model(cls, model: Any) -> KnowledgeSourceSpec:
        """Build an immutable spec from a ``KnowledgeSource`` ORM instance."""
        return cls(
            id=model.id,
            scope=model.scope,
            owner_id=model.owner_id,
            source_type=model.source_type,
            title=model.title,
            uri=model.uri,
            content_hash=model.content_hash,
            metadata=freeze_metadata(model.metadata_json),
            status=model.status,
            deleted_at=model.deleted_at,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )


@dataclass(frozen=True, slots=True)
class KnowledgeFactEvidenceSpec:
    """Immutable provenance record linking a fact to a supporting source."""

    id: uuid.UUID
    fact_id: uuid.UUID
    source_id: uuid.UUID
    excerpt: str
    locator: str
    source_confidence: float
    observed_at: datetime
    created_at: datetime

    @classmethod
    def from_orm_model(cls, model: Any) -> KnowledgeFactEvidenceSpec:
        """Build an immutable spec from a ``KnowledgeFactEvidence`` ORM instance."""
        return cls(
            id=model.id,
            fact_id=model.fact_id,
            source_id=model.source_id,
            excerpt=model.excerpt,
            locator=model.locator,
            source_confidence=float(model.source_confidence),
            observed_at=model.observed_at,
            created_at=model.created_at,
        )


@dataclass(frozen=True, slots=True)
class KnowledgeFactSpec:
    """Immutable domain representation of a reified SPO knowledge assertion."""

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
    metadata: Mapping[str, Any]
    status: KnowledgeStatus
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    evidence: tuple[KnowledgeFactEvidenceSpec, ...] = ()

    def __post_init__(self) -> None:
        if self.scope not in KNOWLEDGE_SCOPE_VALUES:
            raise ValidationError("Unsupported knowledge scope.", details={"field": "scope"})
        if self.polarity not in FACT_POLARITY_VALUES:
            raise ValidationError("Unsupported fact polarity.", details={"field": "polarity"})
        if self.verification_status not in VERIFICATION_STATUS_VALUES:
            raise ValidationError(
                "Unsupported verification_status.",
                details={"field": "verification_status"},
            )
        if self.status not in KNOWLEDGE_STATUS_VALUES:
            raise ValidationError("Unsupported knowledge status.", details={"field": "status"})
        object.__setattr__(self, "metadata", freeze_metadata(self.metadata))

    @classmethod
    def from_orm_model(
        cls,
        model: Any,
        *,
        evidence: Sequence[Any] | None = None,
    ) -> KnowledgeFactSpec:
        """Build an immutable spec from a ``KnowledgeFact`` ORM instance."""
        ev_source = evidence if evidence is not None else getattr(model, "evidence_links", ())
        return cls(
            id=model.id,
            scope=model.scope,
            owner_id=model.owner_id,
            subject_entity_id=model.subject_entity_id,
            relation_id=model.relation_id,
            object_entity_id=model.object_entity_id,
            object_value=model.object_value,
            object_datatype=model.object_datatype,
            polarity=model.polarity,
            confidence=float(model.confidence),
            verification_status=model.verification_status,
            valid_from=model.valid_from,
            valid_until=model.valid_until,
            superseded_by_fact_id=model.superseded_by_fact_id,
            verified_by_user_id=model.verified_by_user_id,
            verified_at=model.verified_at,
            metadata=freeze_metadata(model.metadata_json),
            status=model.status,
            version=model.version,
            deleted_at=model.deleted_at,
            created_at=model.created_at,
            updated_at=model.updated_at,
            evidence=tuple(
                KnowledgeFactEvidenceSpec.from_orm_model(item) for item in ev_source
            ),
        )
