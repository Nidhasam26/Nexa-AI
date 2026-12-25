"""Provider-independent, immutable, strictly validated tool contracts and schemas.

Zero FastAPI, SQLAlchemy, LLM-provider, or dynamic code-execution dependencies.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Final, Literal

from nexa_ai.tools.errors import ToolValidationError

# Hard security and complexity ceilings
MAX_TOOL_NAME_LENGTH: Final[int] = 80
MAX_TOOL_TITLE_LENGTH: Final[int] = 120
MAX_TOOL_DESCRIPTION_LENGTH: Final[int] = 500
MAX_TOOL_VERSION_LENGTH: Final[int] = 32
MAX_TOOL_TAGS: Final[int] = 12
MAX_TAG_LENGTH: Final[int] = 40
MAX_SCHEMA_DEPTH: Final[int] = 4
MAX_SCHEMA_PROPERTIES: Final[int] = 32
MAX_SCHEMA_ENUM_VALUES: Final[int] = 32
MAX_STRING_LENGTH_CEILING: Final[int] = 8_192
MAX_ARRAY_ITEMS_CEILING: Final[int] = 200
MAX_INPUT_PAYLOAD_BYTES_CEILING: Final[int] = 16_384
MAX_OUTPUT_PAYLOAD_BYTES_CEILING: Final[int] = 65_536
MIN_TIMEOUT_SECONDS: Final[float] = 0.1
MAX_TIMEOUT_SECONDS_CEILING: Final[float] = 30.0
MAX_CALLS_PER_TURN_CEILING: Final[int] = 10

_TOOL_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9._-]{1,79}$")
_SEMVER_RE: Final[re.Pattern[str]] = re.compile(r"^\d+\.\d+\.\d+$")
_FIELD_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_TAG_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")

ToolValueType = Literal[
    "string",
    "integer",
    "number",
    "boolean",
    "uuid",
    "array",
    "object",
]
VALID_TOOL_VALUE_TYPES: Final[frozenset[str]] = frozenset(
    {"string", "integer", "number", "boolean", "uuid", "array", "object"}
)


class ToolExecutionClassification(StrEnum):
    """Explicit side-effect and approval classification for every tool."""

    READ_ONLY = "read_only"
    SIDE_EFFECT = "side_effect"
    REQUIRES_APPROVAL = "requires_approval"


class ToolCategory(StrEnum):
    """Logical capability category for deterministic tool discovery."""

    KNOWLEDGE = "knowledge"
    REASONING = "reasoning"
    RETRIEVAL = "retrieval"
    ANALYSIS = "analysis"
    WORKFLOW = "workflow"


class ToolPermission(StrEnum):
    """Explicit server-enforced permission identifiers for tool authorization."""

    KNOWLEDGE_READ = "knowledge:read"
    KNOWLEDGE_GRAPH_READ = "knowledge:graph:read"
    KNOWLEDGE_REASON_READ = "knowledge:reason:read"
    KNOWLEDGE_DOCUMENT_READ = "knowledge:document:read"
    KNOWLEDGE_WRITE = "knowledge:write"
    SYSTEM_KNOWLEDGE_READ = "knowledge:system:read"
    SYSTEM_KNOWLEDGE_WRITE = "knowledge:system:write"
    TOOL_ADMIN = "tools:admin"


class ToolAvailability(StrEnum):
    """Operational availability state of a registered tool."""

    AVAILABLE = "available"
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"


WRITE_PERMISSIONS: Final[frozenset[ToolPermission]] = frozenset(
    {
        ToolPermission.KNOWLEDGE_WRITE,
        ToolPermission.SYSTEM_KNOWLEDGE_WRITE,
        ToolPermission.TOOL_ADMIN,
    }
)

ADMIN_ONLY_PERMISSIONS: Final[frozenset[ToolPermission]] = frozenset(
    {
        ToolPermission.SYSTEM_KNOWLEDGE_WRITE,
        ToolPermission.TOOL_ADMIN,
    }
)


def _has_control_chars(value: str) -> bool:
    return any((ord(ch) < 32 or ord(ch) == 127) for ch in value)


def _freeze_value(value: Any) -> Any:
    """Deep-freeze JSON-compatible structures so validated payloads are immutable."""
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze_value(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_value(v) for v in value)
    return value


def _thaw_value(value: Any) -> Any:
    """Convert deep-frozen values back to plain JSON-serializable Python structures."""
    if isinstance(value, Mapping):
        return {str(k): _thaw_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw_value(v) for v in value]
    return value


def _measure_payload_bytes(payload: Mapping[str, Any], *, field_label: str) -> int:
    try:
        encoded = json.dumps(
            _thaw_value(payload),
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ToolValidationError(
            f"{field_label} must be strictly JSON-serializable without non-finite numbers.",
            details={"field": field_label},
        ) from exc
    return len(encoded)


@dataclass(frozen=True, slots=True)
class ToolFieldSchema:
    """Strictly validated schema descriptor for a single input/output field."""

    value_type: ToolValueType
    description: str
    required: bool = True
    nullable: bool = False
    min_length: int | None = None
    max_length: int | None = None
    minimum: float | None = None
    maximum: float | None = None
    enum: tuple[str, ...] | None = None
    item_schema: ToolFieldSchema | None = None
    min_items: int | None = None
    max_items: int | None = None
    properties: Mapping[str, ToolFieldSchema] | None = None

    def __post_init__(self) -> None:
        if self.value_type not in VALID_TOOL_VALUE_TYPES:
            raise ToolValidationError(
                f"Unsupported schema value_type '{self.value_type}'.",
                details={"field": "value_type"},
            )
        if not isinstance(self.description, str) or not self.description.strip():
            raise ToolValidationError(
                "Schema field description must be a non-empty string.",
                details={"field": "description"},
            )
        if len(self.description) > MAX_TOOL_DESCRIPTION_LENGTH or _has_control_chars(
            self.description
        ):
            raise ToolValidationError(
                "Schema field description exceeds limits or contains control characters.",
                details={"field": "description"},
            )
        if not isinstance(self.required, bool) or not isinstance(self.nullable, bool):
            raise ToolValidationError(
                "Schema required and nullable flags must be booleans.",
                details={"field": "required"},
            )

        if self.min_length is not None and (
            isinstance(self.min_length, bool)
            or not isinstance(self.min_length, int)
            or self.min_length < 0
        ):
            raise ToolValidationError("min_length must be a non-negative integer.")
        if self.max_length is not None and (
            isinstance(self.max_length, bool)
            or not isinstance(self.max_length, int)
            or not (1 <= self.max_length <= MAX_STRING_LENGTH_CEILING)
        ):
            raise ToolValidationError(
                f"max_length must be between 1 and {MAX_STRING_LENGTH_CEILING}."
            )
        if (
            self.min_length is not None
            and self.max_length is not None
            and self.min_length > self.max_length
        ):
            raise ToolValidationError("min_length cannot exceed max_length.")

        for bound_name, bound_val in (("minimum", self.minimum), ("maximum", self.maximum)):
            if bound_val is not None and (
                isinstance(bound_val, bool)
                or not isinstance(bound_val, (int, float))
                or not math.isfinite(bound_val)
            ):
                raise ToolValidationError(f"{bound_name} must be a finite number.")
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum > self.maximum
        ):
            raise ToolValidationError("minimum cannot exceed maximum.")

        if self.enum is not None:
            if self.value_type != "string":
                raise ToolValidationError("enum constraint is only supported for string fields.")
            if not isinstance(self.enum, (tuple, list)):
                raise ToolValidationError("enum must be a tuple or list of non-empty strings.")
            if not (1 <= len(self.enum) <= MAX_SCHEMA_ENUM_VALUES):
                raise ToolValidationError(
                    f"enum must contain between 1 and {MAX_SCHEMA_ENUM_VALUES} values."
                )
            deduped_enum: list[str] = []
            seen_enum: set[str] = set()
            for item in self.enum:
                if not isinstance(item, str) or not item:
                    raise ToolValidationError("enum entries must be non-empty strings.")
                if item not in seen_enum:
                    seen_enum.add(item)
                    deduped_enum.append(item)
            object.__setattr__(self, "enum", tuple(deduped_enum))

        if self.value_type == "array":
            if not isinstance(self.item_schema, ToolFieldSchema):
                raise ToolValidationError(
                    "Array fields must define item_schema as a ToolFieldSchema."
                )
            if self.min_items is not None and (
                isinstance(self.min_items, bool)
                or not isinstance(self.min_items, int)
                or self.min_items < 0
            ):
                raise ToolValidationError("min_items must be a non-negative integer.")
            if self.max_items is not None and (
                isinstance(self.max_items, bool)
                or not isinstance(self.max_items, int)
                or not (1 <= self.max_items <= MAX_ARRAY_ITEMS_CEILING)
            ):
                raise ToolValidationError(
                    f"max_items must be between 1 and {MAX_ARRAY_ITEMS_CEILING}."
                )
            if (
                self.min_items is not None
                and self.max_items is not None
                and self.min_items > self.max_items
            ):
                raise ToolValidationError("min_items cannot exceed max_items.")
        elif self.item_schema is not None:
            raise ToolValidationError("item_schema is only supported for array fields.")

        if self.value_type == "object":
            if self.properties is None or not isinstance(self.properties, Mapping):
                raise ToolValidationError("Object fields must define a properties mapping.")
            if len(self.properties) > MAX_SCHEMA_PROPERTIES:
                raise ToolValidationError(
                    f"Object schema cannot exceed {MAX_SCHEMA_PROPERTIES} properties."
                )
            frozen_props: dict[str, ToolFieldSchema] = {}
            for key, sub_schema in self.properties.items():
                if not isinstance(key, str) or not _FIELD_NAME_RE.match(key):
                    raise ToolValidationError(
                        f"Invalid schema property name '{key}'.",
                        details={"field": str(key)},
                    )
                if not isinstance(sub_schema, ToolFieldSchema):
                    raise ToolValidationError(
                        f"Property '{key}' must be a ToolFieldSchema.",
                        details={"field": key},
                    )
                frozen_props[key] = sub_schema
            object.__setattr__(self, "properties", MappingProxyType(frozen_props))
        elif self.properties is not None:
            raise ToolValidationError("properties is only supported for object fields.")

        self._check_depth(1)

    def _check_depth(self, depth: int) -> None:
        if depth > MAX_SCHEMA_DEPTH:
            raise ToolValidationError(
                f"Schema nesting depth exceeds maximum of {MAX_SCHEMA_DEPTH}.",
                details={"max_depth": MAX_SCHEMA_DEPTH},
            )
        if self.value_type == "array" and self.item_schema is not None:
            self.item_schema._check_depth(depth + 1)
        elif self.value_type == "object" and self.properties is not None:
            for sub in self.properties.values():
                sub._check_depth(depth + 1)

    def validate(self, value: Any, *, path: str) -> Any:
        """Strictly validate a runtime value against this field schema."""
        if value is None:
            if self.nullable:
                return None
            raise ToolValidationError(
                f"Field '{path}' cannot be null.",
                details={"field": path},
            )

        if self.value_type == "string":
            if not isinstance(value, str):
                raise ToolValidationError(
                    f"Field '{path}' must be a string.",
                    details={"field": path},
                )
            max_len = self.max_length or MAX_STRING_LENGTH_CEILING
            if len(value) > max_len:
                raise ToolValidationError(
                    f"Field '{path}' exceeds maximum length of {max_len}.",
                    details={"field": path},
                )
            if self.min_length is not None and len(value) < self.min_length:
                raise ToolValidationError(
                    f"Field '{path}' must be at least {self.min_length} characters.",
                    details={"field": path},
                )
            if self.enum is not None and value not in self.enum:
                raise ToolValidationError(
                    f"Field '{path}' must be one of {list(self.enum)}.",
                    details={"field": path},
                )
            return value

        if self.value_type == "uuid":
            if not isinstance(value, str):
                raise ToolValidationError(
                    f"Field '{path}' must be a UUID string.",
                    details={"field": path},
                )
            try:
                parsed_uuid = uuid.UUID(value)
            except ValueError as exc:
                raise ToolValidationError(
                    f"Field '{path}' must be a valid UUID.",
                    details={"field": path},
                ) from exc
            return str(parsed_uuid)

        if self.value_type == "boolean":
            if not isinstance(value, bool):
                raise ToolValidationError(
                    f"Field '{path}' must be a boolean.",
                    details={"field": path},
                )
            return value

        if self.value_type == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ToolValidationError(
                    f"Field '{path}' must be an integer.",
                    details={"field": path},
                )
            if self.minimum is not None and value < self.minimum:
                raise ToolValidationError(
                    f"Field '{path}' must be >= {self.minimum}.",
                    details={"field": path},
                )
            if self.maximum is not None and value > self.maximum:
                raise ToolValidationError(
                    f"Field '{path}' must be <= {self.maximum}.",
                    details={"field": path},
                )
            return value

        if self.value_type == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ToolValidationError(
                    f"Field '{path}' must be a finite number.",
                    details={"field": path},
                )
            try:
                num_val = float(value)
            except OverflowError as exc:
                raise ToolValidationError(
                    f"Field '{path}' overflows finite floating-point range.",
                    details={"field": path},
                ) from exc
            if not math.isfinite(num_val):
                raise ToolValidationError(
                    f"Field '{path}' must be a finite number.",
                    details={"field": path},
                )
            if self.minimum is not None and num_val < self.minimum:
                raise ToolValidationError(
                    f"Field '{path}' must be >= {self.minimum}.",
                    details={"field": path},
                )
            if self.maximum is not None and num_val > self.maximum:
                raise ToolValidationError(
                    f"Field '{path}' must be <= {self.maximum}.",
                    details={"field": path},
                )
            return num_val

        if self.value_type == "array":
            if not isinstance(value, (list, tuple)):
                raise ToolValidationError(
                    f"Field '{path}' must be an array.",
                    details={"field": path},
                )
            max_items = self.max_items or MAX_ARRAY_ITEMS_CEILING
            if len(value) > max_items:
                raise ToolValidationError(
                    f"Field '{path}' cannot contain more than {max_items} items.",
                    details={"field": path},
                )
            if self.min_items is not None and len(value) < self.min_items:
                raise ToolValidationError(
                    f"Field '{path}' must contain at least {self.min_items} items.",
                    details={"field": path},
                )
            assert self.item_schema is not None
            return tuple(
                self.item_schema.validate(item, path=f"{path}[{idx}]")
                for idx, item in enumerate(value)
            )

        if self.value_type == "object":
            if not isinstance(value, Mapping):
                raise ToolValidationError(
                    f"Field '{path}' must be an object.",
                    details={"field": path},
                )
            if any(not isinstance(k, str) for k in value):
                raise ToolValidationError(
                    f"Field '{path}' must contain only string keys.",
                    details={"field": path},
                )
            assert self.properties is not None
            unknown = sorted(set(value.keys()) - set(self.properties.keys()))
            if unknown:
                raise ToolValidationError(
                    f"Field '{path}' contains unsupported properties: {unknown}.",
                    details={"field": path, "unknown_fields": unknown},
                )
            validated: dict[str, Any] = {}
            for prop_name, prop_schema in self.properties.items():
                if prop_name not in value:
                    if prop_schema.required:
                        raise ToolValidationError(
                            f"Missing required field '{path}.{prop_name}'.",
                            details={"field": f"{path}.{prop_name}"},
                        )
                    continue
                validated[prop_name] = prop_schema.validate(
                    value[prop_name],
                    path=f"{path}.{prop_name}",
                )
            return MappingProxyType(validated)

        raise ToolValidationError(f"Unsupported field schema type for '{path}'.")

    def to_json_schema(self) -> dict[str, Any]:
        """Export a deterministic, bounded JSON Schema representation."""
        schema_type = "string" if self.value_type == "uuid" else self.value_type
        out: dict[str, Any] = {
            "type": [schema_type, "null"] if self.nullable else schema_type,
            "description": self.description,
        }
        if self.value_type == "uuid":
            out["format"] = "uuid"
        if self.min_length is not None:
            out["minLength"] = self.min_length
        if self.max_length is not None:
            out["maxLength"] = self.max_length
        if self.minimum is not None:
            out["minimum"] = self.minimum
        if self.maximum is not None:
            out["maximum"] = self.maximum
        if self.enum is not None:
            out["enum"] = [*self.enum, None] if self.nullable else list(self.enum)
        if self.value_type == "array" and self.item_schema is not None:
            out["items"] = self.item_schema.to_json_schema()
            if self.min_items is not None:
                out["minItems"] = self.min_items
            if self.max_items is not None:
                out["maxItems"] = self.max_items
        if self.value_type == "object" and self.properties is not None:
            out["properties"] = {
                key: self.properties[key].to_json_schema()
                for key in sorted(self.properties.keys())
            }
            req = sorted(k for k, v in self.properties.items() if v.required)
            if req:
                out["required"] = req
            out["additionalProperties"] = False
        return out


@dataclass(frozen=True, slots=True)
class ToolObjectSchema:
    """Top-level object schema for a tool's input or output contract."""

    properties: Mapping[str, ToolFieldSchema]
    description: str = "Structured object payload."

    def __post_init__(self) -> None:
        if (
            not isinstance(self.description, str)
            or not self.description.strip()
            or len(self.description) > MAX_TOOL_DESCRIPTION_LENGTH
            or _has_control_chars(self.description)
        ):
            raise ToolValidationError(
                "ToolObjectSchema.description must be a non-empty bounded string "
                "without control characters.",
                details={"field": "description"},
            )
        if not isinstance(self.properties, Mapping):
            raise ToolValidationError("ToolObjectSchema.properties must be a mapping.")
        if len(self.properties) > MAX_SCHEMA_PROPERTIES:
            raise ToolValidationError(
                f"ToolObjectSchema cannot exceed {MAX_SCHEMA_PROPERTIES} properties."
            )
        frozen_props: dict[str, ToolFieldSchema] = {}
        for key, sub in self.properties.items():
            if not isinstance(key, str) or not _FIELD_NAME_RE.match(key):
                raise ToolValidationError(
                    f"Invalid top-level schema property '{key}'.",
                    details={"field": str(key)},
                )
            if not isinstance(sub, ToolFieldSchema):
                raise ToolValidationError(
                    f"Property '{key}' must be a ToolFieldSchema.",
                    details={"field": key},
                )
            sub._check_depth(1)
            frozen_props[key] = sub
        object.__setattr__(self, "properties", MappingProxyType(frozen_props))

    def validate(
        self,
        payload: Mapping[str, Any],
        *,
        max_bytes: int,
        label: str = "payload",
    ) -> Mapping[str, Any]:
        """Validate payload strictly (no unknown keys, bounded byte size, immutable output)."""
        if not isinstance(payload, Mapping):
            raise ToolValidationError(
                f"Tool {label} must be a mapping/object.",
                details={"field": label},
            )
        if any(not isinstance(k, str) for k in payload):
            raise ToolValidationError(
                f"Tool {label} must contain only string keys.",
                details={"field": label},
            )
        byte_size = _measure_payload_bytes(payload, field_label=label)
        if byte_size > max_bytes:
            raise ToolValidationError(
                f"Tool {label} exceeds maximum allowed size of {max_bytes} bytes.",
                details={"field": label, "max_bytes": max_bytes, "actual_bytes": byte_size},
            )
        unknown = sorted(set(payload.keys()) - set(self.properties.keys()))
        if unknown:
            raise ToolValidationError(
                f"Tool {label} contains unexpected properties: {unknown}.",
                details={"field": label, "unknown_fields": unknown},
            )
        validated: dict[str, Any] = {}
        for key, field_schema in self.properties.items():
            if key not in payload:
                if field_schema.required:
                    raise ToolValidationError(
                        f"Missing required {label} field '{key}'.",
                        details={"field": key},
                    )
                continue
            validated[key] = field_schema.validate(payload[key], path=key)
        return MappingProxyType(validated)

    def to_json_schema(self) -> dict[str, Any]:
        """Export a deterministic JSON Schema with additionalProperties=false."""
        required = sorted(k for k, v in self.properties.items() if v.required)
        schema: dict[str, Any] = {
            "type": "object",
            "description": self.description,
            "properties": {
                key: self.properties[key].to_json_schema()
                for key in sorted(self.properties.keys())
            },
            "additionalProperties": False,
        }
        if required:
            schema["required"] = required
        return schema


@dataclass(frozen=True, slots=True)
class ToolExecutionLimits:
    """Explicit resource and timeout ceilings for a registered tool."""

    timeout_seconds: float = 5.0
    max_input_bytes: int = 8_192
    max_output_bytes: int = 32_768
    max_calls_per_turn: int = 3

    def __post_init__(self) -> None:
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not math.isfinite(self.timeout_seconds)
            or not (MIN_TIMEOUT_SECONDS <= self.timeout_seconds <= MAX_TIMEOUT_SECONDS_CEILING)
        ):
            raise ToolValidationError(
                f"timeout_seconds must be between {MIN_TIMEOUT_SECONDS} and "
                f"{MAX_TIMEOUT_SECONDS_CEILING}.",
                details={"field": "timeout_seconds"},
            )
        object.__setattr__(self, "timeout_seconds", float(self.timeout_seconds))

        if (
            isinstance(self.max_input_bytes, bool)
            or not isinstance(self.max_input_bytes, int)
            or not (64 <= self.max_input_bytes <= MAX_INPUT_PAYLOAD_BYTES_CEILING)
        ):
            raise ToolValidationError(
                f"max_input_bytes must be between 64 and {MAX_INPUT_PAYLOAD_BYTES_CEILING}.",
                details={"field": "max_input_bytes"},
            )
        if (
            isinstance(self.max_output_bytes, bool)
            or not isinstance(self.max_output_bytes, int)
            or not (64 <= self.max_output_bytes <= MAX_OUTPUT_PAYLOAD_BYTES_CEILING)
        ):
            raise ToolValidationError(
                f"max_output_bytes must be between 64 and {MAX_OUTPUT_PAYLOAD_BYTES_CEILING}.",
                details={"field": "max_output_bytes"},
            )
        if (
            isinstance(self.max_calls_per_turn, bool)
            or not isinstance(self.max_calls_per_turn, int)
            or not (1 <= self.max_calls_per_turn <= MAX_CALLS_PER_TURN_CEILING)
        ):
            raise ToolValidationError(
                f"max_calls_per_turn must be between 1 and {MAX_CALLS_PER_TURN_CEILING}.",
                details={"field": "max_calls_per_turn"},
            )


@dataclass(frozen=True, slots=True)
class ToolPublicDescriptor:
    """Safe, immutable, bounded tool descriptor exposed for agent discovery."""

    name: str
    version: str
    title: str
    description: str
    category: ToolCategory
    classification: ToolExecutionClassification
    required_permissions: tuple[ToolPermission, ...]
    availability: ToolAvailability
    supports_execution: bool
    timeout_seconds: float
    max_input_bytes: int
    max_output_bytes: int
    input_schema: Mapping[str, Any]
    output_schema: Mapping[str, Any]
    tags: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return a fresh, JSON-serializable copy of this descriptor."""
        return {
            "name": self.name,
            "version": self.version,
            "title": self.title,
            "description": self.description,
            "category": self.category.value,
            "classification": self.classification.value,
            "required_permissions": [p.value for p in self.required_permissions],
            "availability": self.availability.value,
            "supports_execution": self.supports_execution,
            "limits": {
                "timeout_seconds": self.timeout_seconds,
                "max_input_bytes": self.max_input_bytes,
                "max_output_bytes": self.max_output_bytes,
            },
            "input_schema": _thaw_value(self.input_schema),
            "output_schema": _thaw_value(self.output_schema),
            "tags": list(self.tags),
        }


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Authoritative immutable contract for a controlled NEXA-AI tool."""

    name: str
    version: str
    title: str
    description: str
    category: ToolCategory
    classification: ToolExecutionClassification
    required_permissions: frozenset[ToolPermission]
    input_schema: ToolObjectSchema
    output_schema: ToolObjectSchema
    limits: ToolExecutionLimits = field(default_factory=ToolExecutionLimits)
    availability: ToolAvailability = ToolAvailability.AVAILABLE
    supports_execution: bool = False
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.name, str)
            or len(self.name) > MAX_TOOL_NAME_LENGTH
            or not _TOOL_NAME_RE.match(self.name)
        ):
            raise ToolValidationError(
                "Tool name must be lowercase alphanumeric/dot/dash/underscore (2..80 chars).",
                details={"field": "name"},
            )
        if (
            not isinstance(self.version, str)
            or len(self.version) > MAX_TOOL_VERSION_LENGTH
            or not _SEMVER_RE.match(self.version)
        ):
            raise ToolValidationError(
                "Tool version must follow semantic versioning 'MAJOR.MINOR.PATCH'.",
                details={"field": "version"},
            )
        if (
            not isinstance(self.title, str)
            or not self.title.strip()
            or len(self.title) > MAX_TOOL_TITLE_LENGTH
            or _has_control_chars(self.title)
        ):
            raise ToolValidationError(
                "Tool title must be a non-empty string without control characters.",
                details={"field": "title"},
            )
        if (
            not isinstance(self.description, str)
            or not self.description.strip()
            or len(self.description) > MAX_TOOL_DESCRIPTION_LENGTH
            or _has_control_chars(self.description)
        ):
            raise ToolValidationError(
                "Tool description must be a non-empty bounded string without control characters.",
                details={"field": "description"},
            )
        if not isinstance(self.category, ToolCategory):
            raise ToolValidationError(
                "Tool category must be a valid ToolCategory enum member.",
                details={"field": "category"},
            )
        if not isinstance(self.classification, ToolExecutionClassification):
            raise ToolValidationError(
                "Tool classification must be a valid ToolExecutionClassification enum member.",
                details={"field": "classification"},
            )
        if not isinstance(self.availability, ToolAvailability):
            raise ToolValidationError(
                "Tool availability must be a valid ToolAvailability enum member.",
                details={"field": "availability"},
            )
        if not isinstance(self.supports_execution, bool):
            raise ToolValidationError(
                "supports_execution must be a boolean.",
                details={"field": "supports_execution"},
            )

        if not isinstance(self.required_permissions, (frozenset, set, tuple, list)):
            raise ToolValidationError(
                "required_permissions must be a collection of ToolPermission members.",
                details={"field": "required_permissions"},
            )
        perms = frozenset(self.required_permissions)
        if not perms:
            raise ToolValidationError(
                "Every tool must declare at least one required permission (fail-closed).",
                details={"field": "required_permissions"},
            )
        for perm in perms:
            if not isinstance(perm, ToolPermission):
                raise ToolValidationError(
                    f"Unknown or invalid tool permission '{perm}'.",
                    details={"field": "required_permissions"},
                )
        object.__setattr__(self, "required_permissions", perms)

        # Safety invariant: write/admin permissions can NEVER be classified as READ_ONLY.
        if (
            self.classification == ToolExecutionClassification.READ_ONLY
            and perms & WRITE_PERMISSIONS
        ):
            raise ToolValidationError(
                "Tools requiring write or admin permissions cannot be classified as READ_ONLY.",
                details={"field": "classification"},
            )

        if not isinstance(self.input_schema, ToolObjectSchema):
            raise ToolValidationError("input_schema must be a ToolObjectSchema.")
        if not isinstance(self.output_schema, ToolObjectSchema):
            raise ToolValidationError("output_schema must be a ToolObjectSchema.")
        if not isinstance(self.limits, ToolExecutionLimits):
            raise ToolValidationError("limits must be a ToolExecutionLimits instance.")

        if not isinstance(self.tags, (tuple, list)):
            raise ToolValidationError(
                "Tool tags must be a tuple or list of tag strings.",
                details={"field": "tags"},
            )
        if len(self.tags) > MAX_TOOL_TAGS:
            raise ToolValidationError(f"Tool cannot declare more than {MAX_TOOL_TAGS} tags.")
        clean_tags: list[str] = []
        seen_tags: set[str] = set()
        for tag in self.tags:
            if not isinstance(tag, str) or len(tag) > MAX_TAG_LENGTH or not _TAG_RE.match(tag):
                raise ToolValidationError(f"Invalid tool tag '{tag}'.", details={"field": "tags"})
            if tag not in seen_tags:
                seen_tags.add(tag)
                clean_tags.append(tag)
        object.__setattr__(self, "tags", tuple(clean_tags))

    @property
    def is_available(self) -> bool:
        """Return True only when the tool is explicitly available."""
        return self.availability == ToolAvailability.AVAILABLE

    def validate_input(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        """Strictly validate a tool input payload against this contract."""
        return self.input_schema.validate(
            payload,
            max_bytes=self.limits.max_input_bytes,
            label="input",
        )

    def validate_output(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        """Strictly validate a tool output payload against this contract."""
        return self.output_schema.validate(
            payload,
            max_bytes=self.limits.max_output_bytes,
            label="output",
        )

    def to_public_descriptor(self) -> ToolPublicDescriptor:
        """Project a safe, immutable public descriptor for discovery."""
        return ToolPublicDescriptor(
            name=self.name,
            version=self.version,
            title=self.title,
            description=self.description,
            category=self.category,
            classification=self.classification,
            required_permissions=tuple(sorted(self.required_permissions, key=lambda p: p.value)),
            availability=self.availability,
            supports_execution=self.supports_execution,
            timeout_seconds=self.limits.timeout_seconds,
            max_input_bytes=self.limits.max_input_bytes,
            max_output_bytes=self.limits.max_output_bytes,
            input_schema=_freeze_value(self.input_schema.to_json_schema()),
            output_schema=_freeze_value(self.output_schema.to_json_schema()),
            tags=self.tags,
        )


@dataclass(frozen=True, slots=True)
class ToolResult:
    """Structured immutable result envelope for tool invocations."""

    tool_name: str
    tool_version: str
    ok: bool
    data: Mapping[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    duration_ms: float | None = None
    truncated: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.tool_name, str) or not _TOOL_NAME_RE.match(self.tool_name):
            raise ToolValidationError("Invalid tool_name in ToolResult.")
        if (
            not isinstance(self.tool_version, str)
            or len(self.tool_version) > MAX_TOOL_VERSION_LENGTH
            or not _SEMVER_RE.match(self.tool_version)
        ):
            raise ToolValidationError("Invalid tool_version in ToolResult.")
        if not isinstance(self.ok, bool) or not isinstance(self.truncated, bool):
            raise ToolValidationError("ok and truncated must be booleans.")
        if self.duration_ms is not None:
            if (
                isinstance(self.duration_ms, bool)
                or not isinstance(self.duration_ms, (int, float))
                or not math.isfinite(self.duration_ms)
                or self.duration_ms < 0.0
            ):
                raise ToolValidationError("duration_ms must be a finite non-negative number.")
            object.__setattr__(self, "duration_ms", float(self.duration_ms))

        if self.ok:
            if self.data is None or not isinstance(self.data, Mapping):
                raise ToolValidationError("Successful ToolResult must include a data mapping.")
            if self.error_code is not None or self.error_message is not None:
                raise ToolValidationError("Successful ToolResult cannot include error fields.")
            _measure_payload_bytes(self.data, field_label="data")
            object.__setattr__(self, "data", _freeze_value(self.data))
        else:
            if self.data is not None:
                raise ToolValidationError("Failed ToolResult cannot include data.")
            if not isinstance(self.error_code, str) or not self.error_code.strip():
                raise ToolValidationError("Failed ToolResult must include a non-empty error_code.")
            if not isinstance(self.error_message, str) or not self.error_message.strip():
                raise ToolValidationError(
                    "Failed ToolResult must include a non-empty error_message."
                )

    @classmethod
    def success(
        cls,
        spec: ToolSpec,
        data: Mapping[str, Any],
        *,
        duration_ms: float | None = None,
        truncated: bool = False,
    ) -> ToolResult:
        """Validate output against ``spec`` and construct a successful ToolResult."""
        validated = spec.validate_output(data)
        return cls(
            tool_name=spec.name,
            tool_version=spec.version,
            ok=True,
            data=validated,
            duration_ms=duration_ms,
            truncated=truncated,
        )

    @classmethod
    def failure(
        cls,
        spec: ToolSpec,
        *,
        error_code: str,
        error_message: str,
        duration_ms: float | None = None,
    ) -> ToolResult:
        """Construct a failed ToolResult without leaking internal payloads."""
        return cls(
            tool_name=spec.name,
            tool_version=spec.version,
            ok=False,
            data=None,
            error_code=error_code,
            error_message=error_message,
            duration_ms=duration_ms,
        )


def validate_tool_sequence(items: Sequence[ToolSpec]) -> tuple[ToolSpec, ...]:
    """Validate and freeze a sequence of ToolSpec contracts."""
    if isinstance(items, (str, bytes)) or not isinstance(items, Sequence):
        raise ToolValidationError("Tool specifications must be a sequence.")
    for item in items:
        if not isinstance(item, ToolSpec):
            raise ToolValidationError("Every entry must be a ToolSpec instance.")
    return tuple(items)
