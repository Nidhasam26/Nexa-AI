"""Domain contracts, immutable snapshots, and pure validation helpers for AI agents.

Important boundary documentation:
- Application slug validation enforces the strict ASCII pattern
  ``^[a-z0-9]+(?:-[a-z0-9]+)*$`` (up to 80 characters), lowercase, trimmed,
  with single hyphens between alphanumeric segments. PostgreSQL and SQLite
  ``CHECK`` constraints mirror the portable invariants (non-empty trimmed, <= 80
  chars, lowercase, no spaces, no leading/trailing/consecutive hyphens), while
  the full ASCII character-set restriction is enforced at the application domain
  and repository/service boundaries.
- Agent metadata stored inside ``AgentSpec`` and ``AgentExecutionSnapshot`` is
  recursively deep-frozen via ``MappingProxyType`` and ``tuple`` copies so
  mutating an originating ORM model or dictionary after projection cannot alter
  in-flight execution snapshots.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Any, Literal

from nexa_ai.core.exceptions import PermissionDeniedError, ValidationError
from nexa_ai.inference.contracts import GenerationConfig

AgentScope = Literal["system", "user"]
AGENT_SCOPE_VALUES: tuple[AgentScope, ...] = ("system", "user")

AgentStatus = Literal["active", "disabled", "deleted"]
AGENT_STATUS_VALUES: tuple[AgentStatus, ...] = ("active", "disabled", "deleted")

MAX_AGENT_SLUG_LENGTH = 80
AGENT_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

MAX_AGENT_NAME_LENGTH = 120
MAX_AGENT_DESCRIPTION_LENGTH = 500
MAX_AGENT_INSTRUCTIONS_LENGTH = 8192
MAX_AGENT_MODEL_NAME_LENGTH = 128

MIN_AGENT_TEMPERATURE = 0.0
MAX_AGENT_TEMPERATURE = 2.0
MIN_AGENT_TOP_P = 0.0
MAX_AGENT_TOP_P = 1.0
MIN_AGENT_OUTPUT_TOKENS = 1
MAX_AGENT_OUTPUT_TOKENS = 8192

MAX_AGENT_METADATA_BYTES = 8_192
MAX_AGENT_METADATA_DEPTH = 4
MAX_AGENT_METADATA_KEYS = 50


def _has_ascii_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _require_valid_utf8(value: str, *, field: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValidationError(
            f"Agent {field} contains invalid UTF-8 characters.",
            details={"field": field},
        ) from exc


def freeze_json_value(value: Any) -> Any:
    """Recursively copy and deep-freeze JSON-compatible structures.

    Mappings become ``MappingProxyType`` over fresh dictionaries and lists/tuples
    become immutable ``tuple`` instances, completely severing references to the
    originating mutable containers.
    """
    if isinstance(value, Mapping):
        frozen_dict = {str(key): freeze_json_value(item) for key, item in value.items()}
        return MappingProxyType(frozen_dict)
    if isinstance(value, (list, tuple)):
        return tuple(freeze_json_value(item) for item in value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise ValidationError(
        "Agent metadata contains non-JSON-serializable values.",
        details={"field": "metadata"},
    )


def thaw_json_value(value: Any) -> Any:
    """Recursively convert frozen metadata containers back to plain JSON-safe types."""
    if isinstance(value, Mapping):
        return {str(key): thaw_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [thaw_json_value(item) for item in value]
    return value


def freeze_metadata(metadata: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """Validate and recursively deep-freeze an agent metadata mapping."""
    validated = validate_agent_metadata(metadata)
    frozen = freeze_json_value(validated)
    assert isinstance(frozen, Mapping)
    return frozen


def _check_metadata_depth_and_keys(value: Any, *, depth: int, counter: list[int]) -> None:
    if depth > MAX_AGENT_METADATA_DEPTH:
        raise ValidationError(
            f"Metadata nesting exceeds maximum depth of {MAX_AGENT_METADATA_DEPTH}.",
            details={"field": "metadata"},
        )
    if isinstance(value, Mapping):
        counter[0] += len(value)
        if counter[0] > MAX_AGENT_METADATA_KEYS:
            raise ValidationError(
                f"Metadata exceeds maximum key count of {MAX_AGENT_METADATA_KEYS}.",
                details={"field": "metadata"},
            )
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValidationError(
                    "Metadata keys must be strings.",
                    details={"field": "metadata"},
                )
            if "\x00" in key:
                raise ValidationError(
                    "Agent metadata keys cannot contain NUL characters.",
                    details={"field": "metadata"},
                )
            _check_metadata_depth_and_keys(item, depth=depth + 1, counter=counter)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_metadata_depth_and_keys(item, depth=depth + 1, counter=counter)
    elif isinstance(value, str) and "\x00" in value:
        raise ValidationError(
            "Agent metadata strings cannot contain NUL characters.",
            details={"field": "metadata"},
        )


def validate_agent_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate and return a fresh, bounded JSON-serializable copy of agent metadata."""
    if metadata is None:
        return {}
    if not isinstance(metadata, Mapping):
        raise ValidationError(
            "Agent metadata must be a JSON object.",
            details={"field": "metadata"},
        )

    _check_metadata_depth_and_keys(metadata, depth=1, counter=[0])
    plain = thaw_json_value(metadata)
    try:
        serialized = json.dumps(plain, ensure_ascii=False, allow_nan=False)
        encoded = serialized.encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValidationError(
            "Agent metadata must contain only valid UTF-8 finite JSON-serializable values.",
            details={"field": "metadata"},
        ) from exc

    if len(encoded) > MAX_AGENT_METADATA_BYTES:
        raise ValidationError(
            f"Agent metadata exceeds maximum serialized size of {MAX_AGENT_METADATA_BYTES} bytes.",
            details={"field": "metadata", "max_bytes": MAX_AGENT_METADATA_BYTES},
        )
    # Round-trip through json.loads to sever all references to caller-owned objects,
    # and re-verify depth/key/NUL invariants on the parsed tree (while preserving
    # legitimate literal '\\u0000' escape-sequence text that decodes without NUL bytes).
    parsed: dict[str, Any] = json.loads(serialized)
    _check_metadata_depth_and_keys(parsed, depth=1, counter=[0])
    return parsed


def normalize_agent_slug(raw_slug: str) -> str:
    """Validate and normalize a canonical lowercase ASCII agent slug.

    Note: DB constraints mirror trimmed length (1..80), lowercase, no spaces, and
    no leading/trailing/consecutive hyphens; ASCII alphanumeric enforcement is
    performed here in application validation.
    """
    if not isinstance(raw_slug, str):
        raise ValidationError("Agent slug must be a string.", details={"field": "slug"})
    normalized = raw_slug.strip()
    if not normalized or len(normalized) > MAX_AGENT_SLUG_LENGTH:
        raise ValidationError(
            f"Agent slug must be between 1 and {MAX_AGENT_SLUG_LENGTH} characters.",
            details={"field": "slug"},
        )
    if normalized != normalized.lower() or not AGENT_SLUG_PATTERN.fullmatch(normalized):
        raise ValidationError(
            "Agent slug must contain only lowercase ASCII letters, digits, and single hyphens.",
            details={"field": "slug"},
        )
    return normalized


def normalize_agent_name(raw_name: str) -> str:
    """Validate and trim a single-line display name for an agent."""
    if not isinstance(raw_name, str):
        raise ValidationError("Agent name must be a string.", details={"field": "name"})
    normalized = raw_name.strip()
    if not normalized or len(normalized) > MAX_AGENT_NAME_LENGTH:
        raise ValidationError(
            f"Agent name must be between 1 and {MAX_AGENT_NAME_LENGTH} characters.",
            details={"field": "name"},
        )
    if _has_ascii_control_chars(normalized):
        raise ValidationError(
            "Agent name contains invalid control characters.",
            details={"field": "name"},
        )
    _require_valid_utf8(normalized, field="name")
    return normalized


def normalize_agent_description(raw_description: str | None) -> str:
    """Validate and trim an optional agent description."""
    if raw_description is None:
        return ""
    if not isinstance(raw_description, str):
        raise ValidationError(
            "Agent description must be a string.",
            details={"field": "description"},
        )
    normalized = raw_description.strip()
    if len(normalized) > MAX_AGENT_DESCRIPTION_LENGTH:
        raise ValidationError(
            f"Agent description cannot exceed {MAX_AGENT_DESCRIPTION_LENGTH} characters.",
            details={"field": "description", "max_length": MAX_AGENT_DESCRIPTION_LENGTH},
        )
    if "\x00" in normalized:
        raise ValidationError(
            "Agent description contains invalid control characters.",
            details={"field": "description"},
        )
    _require_valid_utf8(normalized, field="description")
    return normalized


def validate_agent_instructions(
    raw_instructions: str,
    *,
    max_length: int = MAX_AGENT_INSTRUCTIONS_LENGTH,
) -> str:
    """Validate untrusted agent system instructions against size and encoding limits."""
    if not isinstance(raw_instructions, str):
        raise ValidationError(
            "Agent system_instructions must be a string.",
            details={"field": "system_instructions"},
        )
    if "\x00" in raw_instructions:
        raise ValidationError(
            "Agent system_instructions contains invalid NUL bytes.",
            details={"field": "system_instructions"},
        )
    _require_valid_utf8(raw_instructions, field="system_instructions")
    effective_max = min(max_length, MAX_AGENT_INSTRUCTIONS_LENGTH)
    if len(raw_instructions) > effective_max:
        raise ValidationError(
            f"Agent system_instructions exceeds maximum length of {effective_max} characters.",
            details={"field": "system_instructions", "max_length": effective_max},
        )
    return raw_instructions


def validate_agent_model_name(
    raw_model: str,
    *,
    field: str = "model_override",
) -> str:
    """Validate and normalize an inference model identifier without control chars."""
    if not isinstance(raw_model, str):
        raise ValidationError(
            f"Agent {field} must be a string.",
            details={"field": field},
        )
    if _has_ascii_control_chars(raw_model):
        raise ValidationError(
            f"Agent {field} contains invalid control characters.",
            details={"field": field},
        )
    _require_valid_utf8(raw_model, field=field)
    normalized = raw_model.strip()
    if not normalized or len(normalized) > MAX_AGENT_MODEL_NAME_LENGTH:
        raise ValidationError(
            f"Agent {field} must be between 1 and {MAX_AGENT_MODEL_NAME_LENGTH} characters.",
            details={"field": field},
        )
    return normalized


def _to_finite_float(value: Any, *, field: str, prefix: str = "Agent ") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(
            f"{prefix}{field} must be a finite number.",
            details={"field": field},
        )
    try:
        numeric = float(value)
    except OverflowError as exc:
        raise ValidationError(
            f"{prefix}{field} exceeds representable finite float range.",
            details={"field": field},
        ) from exc
    if not math.isfinite(numeric):
        raise ValidationError(
            f"{prefix}{field} must be a finite number.",
            details={"field": field},
        )
    return numeric


def _validate_generation_params(
    *,
    temperature: Any,
    max_output_tokens: Any,
    top_p: Any,
    max_output_tokens_ceiling: int,
    prefix: str,
    include_max_token_details: bool,
) -> tuple[float | None, int | None, float | None]:
    if isinstance(max_output_tokens_ceiling, bool) or not isinstance(
        max_output_tokens_ceiling, int
    ) or max_output_tokens_ceiling < MIN_AGENT_OUTPUT_TOKENS:
        raise ValidationError(
            f"max_output_tokens_ceiling must be an integer >= {MIN_AGENT_OUTPUT_TOKENS}.",
            details={"field": "max_output_tokens_ceiling"},
        )

    normalized_temp: float | None = None
    if temperature is not None:
        normalized_temp = _to_finite_float(temperature, field="temperature", prefix=prefix)
        if not (MIN_AGENT_TEMPERATURE <= normalized_temp <= MAX_AGENT_TEMPERATURE):
            raise ValidationError(
                f"{prefix}temperature must be between {MIN_AGENT_TEMPERATURE} "
                f"and {MAX_AGENT_TEMPERATURE}.",
                details={"field": "temperature"},
            )

    normalized_max_tokens: int | None = None
    if max_output_tokens is not None:
        token_details: dict[str, Any] = {"field": "max_output_tokens"}
        if include_max_token_details:
            token_details["max_output_tokens"] = max_output_tokens_ceiling
        if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int):
            raise ValidationError(
                f"{prefix}max_output_tokens must be an integer.",
                details=token_details,
            )
        if not (MIN_AGENT_OUTPUT_TOKENS <= max_output_tokens <= max_output_tokens_ceiling):
            raise ValidationError(
                f"{prefix}max_output_tokens must be between {MIN_AGENT_OUTPUT_TOKENS} and "
                f"{max_output_tokens_ceiling}.",
                details=token_details,
            )
        normalized_max_tokens = max_output_tokens

    normalized_top_p: float | None = None
    if top_p is not None:
        normalized_top_p = _to_finite_float(top_p, field="top_p", prefix=prefix)
        if not (MIN_AGENT_TOP_P < normalized_top_p <= MAX_AGENT_TOP_P):
            raise ValidationError(
                f"{prefix}top_p must be in the interval ({MIN_AGENT_TOP_P}, {MAX_AGENT_TOP_P}].",
                details={"field": "top_p"},
            )

    return normalized_temp, normalized_max_tokens, normalized_top_p


def validate_agent_generation_params(
    *,
    temperature: float | None,
    max_output_tokens: int | None,
    top_p: float | None,
) -> None:
    """Validate bounded inference sampling and output length parameters."""
    _validate_generation_params(
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        top_p=top_p,
        max_output_tokens_ceiling=MAX_AGENT_OUTPUT_TOKENS,
        prefix="Agent ",
        include_max_token_details=False,
    )


def validate_turn_generation_params(
    *,
    temperature: Any = None,
    max_output_tokens: Any = None,
    top_p: Any = None,
    max_output_tokens_ceiling: int,
) -> tuple[float | None, int | None, float | None]:
    """Validate and normalize per-turn sampling overrides against a server token ceiling."""
    return _validate_generation_params(
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        top_p=top_p,
        max_output_tokens_ceiling=max_output_tokens_ceiling,
        prefix="",
        include_max_token_details=True,
    )


@dataclass(frozen=True, slots=True)
class BuiltinAgentDefinition:
    """Immutable code-defined specification for a built-in system agent."""

    id: uuid.UUID
    slug: str
    name: str
    description: str
    is_default: bool
    system_instructions: str
    temperature: float | None = None
    max_output_tokens: int | None = None
    top_p: float | None = None
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        object.__setattr__(self, "slug", normalize_agent_slug(self.slug))
        object.__setattr__(self, "name", normalize_agent_name(self.name))
        object.__setattr__(self, "description", normalize_agent_description(self.description))
        object.__setattr__(
            self,
            "system_instructions",
            validate_agent_instructions(self.system_instructions),
        )
        validate_agent_generation_params(
            temperature=self.temperature,
            max_output_tokens=self.max_output_tokens,
            top_p=self.top_p,
        )
        object.__setattr__(self, "metadata", freeze_metadata(self.metadata))


@dataclass(frozen=True, slots=True)
class AgentSpec:
    """Immutable domain representation of a persisted ``Agent`` record."""

    id: uuid.UUID
    slug: str
    name: str
    description: str
    scope: AgentScope
    owner_id: uuid.UUID | None
    is_default: bool
    status: AgentStatus
    version: int
    system_instructions: str
    model_override: str | None = None
    temperature: float | None = None
    max_output_tokens: int | None = None
    top_p: float | None = None
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        object.__setattr__(self, "slug", normalize_agent_slug(self.slug))
        object.__setattr__(self, "name", normalize_agent_name(self.name))
        object.__setattr__(self, "description", normalize_agent_description(self.description))
        if self.scope not in AGENT_SCOPE_VALUES:
            raise ValidationError(
                "Unsupported agent scope.",
                details={"field": "scope"},
            )
        if self.status not in AGENT_STATUS_VALUES:
            raise ValidationError(
                "Unsupported agent status.",
                details={"field": "status"},
            )
        if self.scope == "system" and self.owner_id is not None:
            raise ValidationError(
                "System agents cannot belong to a user owner.",
                details={"field": "owner_id"},
            )
        if self.scope == "user" and self.owner_id is None:
            raise ValidationError(
                "User agents must specify an owner_id.",
                details={"field": "owner_id"},
            )
        if self.is_default and (self.scope != "system" or self.status != "active"):
            raise ValidationError(
                "Only an active system agent may be marked as default.",
                details={"field": "is_default"},
            )
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise ValidationError(
                "Agent version must be an integer >= 1.",
                details={"field": "version"},
            )
        object.__setattr__(
            self,
            "system_instructions",
            validate_agent_instructions(self.system_instructions),
        )
        if self.model_override is not None:
            normalized_model = validate_agent_model_name(
                self.model_override,
                field="model_override",
            )
            if self.scope != "system":
                raise PermissionDeniedError(
                    "User agents cannot specify an inference model override.",
                    details={"field": "model_override"},
                )
            object.__setattr__(self, "model_override", normalized_model)

        validate_agent_generation_params(
            temperature=self.temperature,
            max_output_tokens=self.max_output_tokens,
            top_p=self.top_p,
        )
        object.__setattr__(self, "metadata", freeze_metadata(self.metadata))

    @classmethod
    def from_orm_model(cls, agent: Any) -> AgentSpec:
        """Project an ``Agent`` ORM instance into a detached, deep-frozen ``AgentSpec``."""
        raw_metadata = getattr(agent, "metadata_json", None)
        if raw_metadata is None:
            normalized_metadata: Mapping[str, Any] = {}
        elif isinstance(raw_metadata, Mapping):
            normalized_metadata = raw_metadata
        else:
            raise ValidationError(
                "Agent metadata must be a JSON object.",
                details={"field": "metadata"},
            )
        raw_version = agent.version
        if isinstance(raw_version, bool) or not isinstance(raw_version, int):
            raise ValidationError(
                "Agent version must be an integer >= 1.",
                details={"field": "version"},
            )
        return cls(
            id=agent.id,
            slug=agent.slug,
            name=agent.name,
            description=agent.description,
            scope=agent.scope,
            owner_id=agent.owner_id,
            is_default=bool(agent.is_default),
            status=agent.status,
            version=raw_version,
            system_instructions=agent.system_instructions,
            model_override=agent.model_override,
            temperature=agent.temperature,
            max_output_tokens=agent.max_output_tokens,
            top_p=agent.top_p,
            metadata=normalized_metadata,
        )


@dataclass(frozen=True, slots=True)
class AgentExecutionSnapshot:
    """Immutable, server-enforced agent configuration snapshot for a single turn execution."""

    agent_id: uuid.UUID
    agent_slug: str
    agent_name: str
    agent_scope: AgentScope
    agent_version: int
    generation_config: GenerationConfig
    metadata: Mapping[str, Any]
    resolved_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "agent_slug", normalize_agent_slug(self.agent_slug))
        object.__setattr__(self, "agent_name", normalize_agent_name(self.agent_name))
        if self.agent_scope not in AGENT_SCOPE_VALUES:
            raise ValidationError(
                "Unsupported agent scope.",
                details={"field": "agent_scope"},
            )
        if (
            isinstance(self.agent_version, bool)
            or not isinstance(self.agent_version, int)
            or self.agent_version < 1
        ):
            raise ValidationError(
                "Agent version must be an integer >= 1.",
                details={"field": "agent_version"},
            )
        if self.resolved_at.tzinfo is None or self.resolved_at.utcoffset() is None:
            raise ValidationError(
                "Snapshot resolved_at timestamp must be timezone-aware.",
                details={"field": "resolved_at"},
            )
        object.__setattr__(self, "metadata", freeze_metadata(self.metadata))


def serialize_builtin_metadata(entries: Sequence[tuple[str, Any]]) -> Mapping[str, Any]:
    """Build deep-frozen metadata from static key-value pairs."""
    return freeze_metadata(dict(entries))


__all__ = [
    "AGENT_SCOPE_VALUES",
    "AGENT_SLUG_PATTERN",
    "AGENT_STATUS_VALUES",
    "MAX_AGENT_DESCRIPTION_LENGTH",
    "MAX_AGENT_INSTRUCTIONS_LENGTH",
    "MAX_AGENT_METADATA_BYTES",
    "MAX_AGENT_METADATA_DEPTH",
    "MAX_AGENT_METADATA_KEYS",
    "MAX_AGENT_MODEL_NAME_LENGTH",
    "MAX_AGENT_NAME_LENGTH",
    "MAX_AGENT_OUTPUT_TOKENS",
    "MAX_AGENT_SLUG_LENGTH",
    "MAX_AGENT_TEMPERATURE",
    "MAX_AGENT_TOP_P",
    "MIN_AGENT_OUTPUT_TOKENS",
    "MIN_AGENT_TEMPERATURE",
    "MIN_AGENT_TOP_P",
    "AgentExecutionSnapshot",
    "AgentScope",
    "AgentSpec",
    "AgentStatus",
    "BuiltinAgentDefinition",
    "freeze_json_value",
    "freeze_metadata",
    "normalize_agent_description",
    "normalize_agent_name",
    "normalize_agent_slug",
    "serialize_builtin_metadata",
    "thaw_json_value",
    "validate_agent_generation_params",
    "validate_agent_instructions",
    "validate_agent_metadata",
    "validate_agent_model_name",
    "validate_turn_generation_params",
]
