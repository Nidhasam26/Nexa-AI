"""Provider-independent declarative rule AST, validation, safety, and specifications.

Architectural Boundaries:
    - Declarative data structures only: NEVER executes code (no ``eval``,
      ``exec``, ``compile``, arbitrary Python expressions, or callables).
    - Completely independent of SQLAlchemy sessions, FastAPI HTTP transport,
      and LLM inference providers.
    - Enforces bounded structural limits, strict operand/operator type checks,
      and structural Datalog range-restriction variable safety so Phase 4.1b
      can interpret rules deterministically via forward or backward chaining.

Phase 4.1b Reference Resolution & Precedence Semantics:
    - ``system`` rules resolve ``entity_slug`` and ``relation_slug`` strictly
      within ``scope='system'``. Declaring explicit ``scope='user'`` or
      ``relation_scope='user'`` inside a system rule is rejected at validation
      time so shared system rules never implicitly depend on private user data.
    - ``user`` rules resolve explicit qualifiers (``scope='system'`` or
      ``scope='user'``, and ``relation_scope='system'`` or ``'user'``) against
      that exact scope; unqualified references (``scope=None`` /
      ``relation_scope=None``) resolve deterministically with **user-overrides-system**
      precedence (matching ``KnowledgeAcquisitionService`` CSV resolution): the
      owning user's active entity/relation matching the slug is selected first,
      falling back to the active ``system`` record if no user-owned record exists.

Message Template Variable Grammar:
    - Inside ``EmitFlagConclusion.message_template``, ``?`` followed immediately
      by one or more ``[A-Za-z0-9_]`` characters is reserved exclusively for
      logical variable placeholders matching ``?[a-z][a-z0-9_]{0,31}``.
    - Standalone prose question marks (e.g., ``"Review ?x?"``) are permitted.
      URL query strings such as ``?id=1`` are tokenized as logical variable
      placeholder ``?id`` followed by literal ``=1`` (rejected whenever ``?id``
      is unbound, and therefore unsuitable for literal URL query parameters).
      Phase 4.1b message rendering uses the exact same placeholder grammar.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal

from nexa_ai.core.exceptions import ValidationError
from nexa_ai.knowledge.contracts import (
    FACT_POLARITY_VALUES,
    KNOWLEDGE_SCOPE_VALUES,
    KNOWLEDGE_STATUS_VALUES,
    MAX_DESCRIPTION_LENGTH,
    MAX_LOCATOR_LENGTH,
    MAX_NAME_LENGTH,
    VERIFICATION_STATUS_VALUES,
    FactPolarity,
    KnowledgeScope,
    KnowledgeStatus,
    ObjectDatatype,
    VerificationStatus,
    _has_ascii_control_chars,
    _require_valid_utf8,
    freeze_metadata,
    normalize_entity_type,
    normalize_knowledge_description,
    normalize_knowledge_name,
    normalize_knowledge_slug,
    validate_confidence,
    validate_object_target,
)

RULE_AST_SCHEMA_VERSION: Final[int] = 1
MAX_RULE_AST_DEPTH: Final[int] = 4
MAX_RULE_CONDITIONS: Final[int] = 16
MAX_RULE_CONJUNCT_CHILDREN: Final[int] = 16
MAX_RULE_CONCLUSIONS: Final[int] = 8
MAX_RULE_VARIABLES: Final[int] = 16
MAX_RULE_LIST_ITEMS: Final[int] = 32
MAX_RULE_AST_BYTES: Final[int] = 32_768
MIN_RULE_PRIORITY: Final[int] = -1000
MAX_RULE_PRIORITY: Final[int] = 1000
MAX_RULE_SPECIFICITY: Final[int] = 10_000
MAX_RULE_MESSAGE_TEMPLATE_LENGTH: Final[int] = 300
MAX_RULE_VAR_NAME_LENGTH: Final[int] = 32

ComparisonOperator = Literal[
    "eq",
    "ne",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "contains",
    "starts_with",
]
COMPARISON_OPERATOR_VALUES: Final[tuple[ComparisonOperator, ...]] = (
    "eq",
    "ne",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "contains",
    "starts_with",
)
ORDERED_COMPARISON_OPERATORS: Final[frozenset[ComparisonOperator]] = frozenset(
    {"gt", "gte", "lt", "lte"}
)
STRING_COMPARISON_OPERATORS: Final[frozenset[ComparisonOperator]] = frozenset(
    {"contains", "starts_with"}
)
LIST_COMPARISON_OPERATORS: Final[frozenset[ComparisonOperator]] = frozenset({"in", "not_in"})
ORDERED_LITERAL_DATATYPES: Final[frozenset[ObjectDatatype]] = frozenset(
    {"number", "datetime", "string"}
)
ListLiteralDatatype = Literal["string", "number", "boolean", "datetime"]
LIST_LITERAL_DATATYPE_VALUES: Final[tuple[ListLiteralDatatype, ...]] = (
    "string",
    "number",
    "boolean",
    "datetime",
)

RuleConfidenceMode = Literal["fixed", "min_premise", "product_premise"]
RULE_CONFIDENCE_MODE_VALUES: Final[tuple[RuleConfidenceMode, ...]] = (
    "fixed",
    "min_premise",
    "product_premise",
)

RuleFlagSeverity = Literal["info", "warning", "critical"]
RULE_FLAG_SEVERITY_VALUES: Final[tuple[RuleFlagSeverity, ...]] = (
    "info",
    "warning",
    "critical",
)

_VAR_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^\?[a-z][a-z0-9_]{0,31}$")
_TEMPLATE_VAR_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"\?[A-Za-z0-9_]+")
_STRICT_JSON_NUMBER_RE: Final[re.Pattern[str]] = re.compile(
    r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$"
)

_TERM_VAR_KEYS: Final[frozenset[str]] = frozenset({"kind", "name"})
_TERM_ENTITY_REF_KEYS: Final[frozenset[str]] = frozenset({"kind", "entity_slug", "scope"})
_TERM_LITERAL_KEYS: Final[frozenset[str]] = frozenset({"kind", "value", "datatype"})
_TERM_LITERAL_LIST_KEYS: Final[frozenset[str]] = frozenset({"kind", "datatype", "values"})

_COND_AND_KEYS: Final[frozenset[str]] = frozenset({"node_type", "children"})
_COND_OR_KEYS: Final[frozenset[str]] = frozenset({"node_type", "children"})
_COND_NOT_KEYS: Final[frozenset[str]] = frozenset({"node_type", "child"})
_COND_FACT_PATTERN_KEYS: Final[frozenset[str]] = frozenset(
    {
        "node_type",
        "subject",
        "relation_slug",
        "relation_scope",
        "object",
        "polarity",
        "min_confidence",
        "verification_statuses",
    }
)
_COND_ENTITY_TYPE_KEYS: Final[frozenset[str]] = frozenset(
    {"node_type", "entity", "entity_type"}
)
_COND_COMPARISON_KEYS: Final[frozenset[str]] = frozenset(
    {"node_type", "left", "operator", "right"}
)

_CONCL_ASSERT_FACT_KEYS: Final[frozenset[str]] = frozenset(
    {
        "conclusion_type",
        "subject",
        "relation_slug",
        "relation_scope",
        "object",
        "polarity",
        "confidence_mode",
        "confidence_value",
    }
)
_CONCL_EMIT_FLAG_KEYS: Final[frozenset[str]] = frozenset(
    {
        "conclusion_type",
        "flag_code",
        "target",
        "severity",
        "message_template",
    }
)

DEFAULT_FACT_VERIFICATION_STATUSES: Final[tuple[VerificationStatus, ...]] = (
    "verified",
    "unverified",
)


def _reject_unknown_keys(
    mapping: Mapping[str, Any],
    *,
    allowed: frozenset[str],
    context: str,
    field: str,
) -> None:
    for key in mapping:
        if not isinstance(key, str):
            raise ValidationError(
                f"{context} keys must be strings.",
                details={"field": field},
            )
    unknown = sorted(set(mapping.keys()) - allowed)
    if unknown:
        raise ValidationError(
            f"{context} contains unsupported keys: {', '.join(unknown)}.",
            details={"field": field, "unknown_keys": unknown},
        )


def _validate_optional_scope(
    raw_scope: KnowledgeScope | None,
    *,
    field: str,
) -> KnowledgeScope | None:
    if raw_scope is None:
        return None
    if raw_scope not in KNOWLEDGE_SCOPE_VALUES:
        raise ValidationError(
            f"{field} must be 'system' or 'user'.",
            details={"field": field},
        )
    return raw_scope


def validate_rule_ast_schema_version(
    value: Any,
    *,
    field: str = "ast_schema_version",
) -> int:
    """Validate strict non-bool integer AST schema version matching the supported version."""
    if isinstance(value, bool) or not isinstance(value, int) or value != RULE_AST_SCHEMA_VERSION:
        raise ValidationError(
            f"Unsupported rule AST schema version (expected {RULE_AST_SCHEMA_VERSION}).",
            details={"field": field},
        )
    return RULE_AST_SCHEMA_VERSION


def normalize_rule_source_locator(
    raw_locator: str | None,
    *,
    field: str = "source_locator",
) -> str:
    """Validate UTF-8, reject control characters before trimming, and normalize source locator."""
    if raw_locator is None:
        return ""
    if not isinstance(raw_locator, str):
        raise ValidationError(f"{field} must be a string.", details={"field": field})
    _require_valid_utf8(raw_locator, field=field)
    if _has_ascii_control_chars(raw_locator):
        raise ValidationError(
            f"{field} cannot contain control characters.",
            details={"field": field},
        )
    trimmed = raw_locator.strip()
    if len(trimmed) > MAX_LOCATOR_LENGTH:
        raise ValidationError(
            f"{field} cannot exceed {MAX_LOCATOR_LENGTH} characters.",
            details={"field": field},
        )
    return trimmed


def _reject_non_finite_json(constant: str) -> Any:
    raise ValidationError(
        f"JSON literal cannot contain non-finite constant '{constant}'.",
        details={"field": "value"},
    )


def _parse_finite_json_float(token: str) -> float:
    parsed = float(token)
    if not math.isfinite(parsed):
        raise ValidationError(
            "JSON literal cannot contain non-finite floating-point values.",
            details={"field": "value"},
        )
    return parsed


def _validate_strict_json_number_literal(norm_value: str, *, field: str = "value") -> str:
    """Enforce RFC 8259 strict finite JSON number grammar for rule numeric literals."""
    if not _STRICT_JSON_NUMBER_RE.match(norm_value):
        raise ValidationError(
            f"{field} must use strict JSON number syntax (no underscores, '+', leading zeros, "
            "or non-finite literals).",
            details={"field": field},
        )
    try:
        parsed = float(norm_value)
    except ValueError as exc:
        raise ValidationError(
            f"{field} must be a valid finite JSON number.",
            details={"field": field},
        ) from exc
    if not math.isfinite(parsed):
        raise ValidationError(
            f"{field} must be a finite JSON number.",
            details={"field": field},
        )
    return norm_value


def validate_rule_priority(value: int, *, field: str = "priority") -> int:
    """Validate strict non-bool integer rule priority within [-1000, 1000]."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field} must be an integer.",
            details={"field": field},
        )
    if value < MIN_RULE_PRIORITY or value > MAX_RULE_PRIORITY:
        raise ValidationError(
            f"{field} must be between {MIN_RULE_PRIORITY} and {MAX_RULE_PRIORITY}.",
            details={"field": field},
        )
    return value


def validate_rule_var_name(raw_name: str, *, field: str = "name") -> str:
    """Validate logical variable name matching ``?[a-z][a-z0-9_]{0,31}``."""
    if not isinstance(raw_name, str):
        raise ValidationError(f"{field} must be a string.", details={"field": field})
    _require_valid_utf8(raw_name, field=field)
    if _has_ascii_control_chars(raw_name):
        raise ValidationError(
            f"{field} cannot contain control characters.",
            details={"field": field},
        )
    trimmed = raw_name.strip()
    if len(trimmed) > MAX_RULE_VAR_NAME_LENGTH + 1 or not _VAR_NAME_RE.match(trimmed):
        raise ValidationError(
            f"{field} must match '?[a-z][a-z0-9_]{{0,31}}'.",
            details={"field": field},
        )
    return trimmed


def extract_message_template_vars(template: str) -> tuple[str, ...]:
    """Validate and return ordered unique ``?var`` tokens referenced in a template.

    Grammar contract (shared with Phase 4.1b template rendering): any ``?``
    followed immediately by ``[A-Za-z0-9_]+`` is treated as a variable token
    and must match ``?[a-z][a-z0-9_]{0,31}``. Standalone prose ``?`` punctuation
    (such as ``"Is ?x valid?"``) is allowed. Sequences like ``?id=1`` are
    tokenized as variable placeholder ``?id`` followed by literal ``=1`` (failing
    validation when ``?id`` is unbound, so literal URL query parameters should
    not be embedded in rule message templates).
    """
    if not isinstance(template, str):
        raise ValidationError(
            "message_template must be a string.",
            details={"field": "message_template"},
        )
    _require_valid_utf8(template, field="message_template")
    if "\x00" in template or _has_ascii_control_chars(template):
        raise ValidationError(
            "message_template cannot contain NUL or control characters.",
            details={"field": "message_template"},
        )
    if len(template) > MAX_RULE_MESSAGE_TEMPLATE_LENGTH:
        raise ValidationError(
            f"message_template cannot exceed {MAX_RULE_MESSAGE_TEMPLATE_LENGTH} characters.",
            details={"field": "message_template"},
        )
    found: list[str] = []
    seen: set[str] = set()
    for match in _TEMPLATE_VAR_TOKEN_RE.finditer(template):
        token = match.group(0)
        valid = validate_rule_var_name(token, field="message_template")
        if valid not in seen:
            seen.add(valid)
            found.append(valid)
    return tuple(found)


# ------------------------------------------------------------------------------
# Declarative Operands (RuleTerm)
# ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VarTerm:
    """Logical unification variable (e.g., ``?x``)."""

    name: str
    kind: Literal["var"] = "var"

    def __post_init__(self) -> None:
        if self.kind != "var":
            raise ValidationError("Invalid VarTerm kind.", details={"field": "kind"})
        clean_name = validate_rule_var_name(self.name, field="name")
        object.__setattr__(self, "name", clean_name)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "var", "name": self.name}


@dataclass(frozen=True, slots=True)
class EntityRefTerm:
    """Declarative reference to a knowledge entity by normalized slug and optional scope."""

    entity_slug: str
    scope: KnowledgeScope | None = None
    kind: Literal["entity_ref"] = "entity_ref"

    def __post_init__(self) -> None:
        if self.kind != "entity_ref":
            raise ValidationError("Invalid EntityRefTerm kind.", details={"field": "kind"})
        clean_slug = normalize_knowledge_slug(self.entity_slug, field="entity_slug")
        clean_scope = _validate_optional_scope(self.scope, field="scope")
        object.__setattr__(self, "entity_slug", clean_slug)
        object.__setattr__(self, "scope", clean_scope)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"kind": "entity_ref", "entity_slug": self.entity_slug}
        if self.scope is not None:
            data["scope"] = self.scope
        return data


@dataclass(frozen=True, slots=True)
class LiteralTerm:
    """Typed scalar/JSON literal aligned with ``KnowledgeFact`` literal representations."""

    value: str
    datatype: ObjectDatatype
    kind: Literal["literal"] = "literal"

    def __post_init__(self) -> None:
        if self.kind != "literal":
            raise ValidationError("Invalid LiteralTerm kind.", details={"field": "kind"})
        _, norm_value, norm_dt = validate_object_target(
            object_entity_id=None,
            object_value=self.value,
            object_datatype=self.datatype,
        )
        assert norm_value is not None and norm_dt is not None
        if norm_dt == "json":
            try:
                json.loads(
                    norm_value,
                    parse_constant=_reject_non_finite_json,
                    parse_float=_parse_finite_json_float,
                )
            except ValidationError:
                raise
            except ValueError as exc:
                raise ValidationError(
                    "JSON literal must be valid finite JSON.",
                    details={"field": "value"},
                ) from exc
        elif norm_dt == "number":
            norm_value = _validate_strict_json_number_literal(norm_value, field="value")
        object.__setattr__(self, "value", norm_value)
        object.__setattr__(self, "datatype", norm_dt)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "literal", "value": self.value, "datatype": self.datatype}


@dataclass(frozen=True, slots=True)
class LiteralListTerm:
    """Homogeneous non-empty tuple of typed literals for ``in`` / ``not_in`` comparisons."""

    datatype: ListLiteralDatatype
    values: tuple[str, ...]
    kind: Literal["literal_list"] = "literal_list"

    def __post_init__(self) -> None:
        if self.kind != "literal_list":
            raise ValidationError("Invalid LiteralListTerm kind.", details={"field": "kind"})
        if self.datatype not in LIST_LITERAL_DATATYPE_VALUES:
            raise ValidationError(
                "LiteralListTerm datatype must be 'string', 'number', 'boolean', or 'datetime'.",
                details={"field": "datatype"},
            )
        if isinstance(self.values, (str, bytes)) or not isinstance(self.values, Sequence):
            raise ValidationError(
                "LiteralListTerm values must be a sequence of strings.",
                details={"field": "values"},
            )
        if not (1 <= len(self.values) <= MAX_RULE_LIST_ITEMS):
            raise ValidationError(
                f"LiteralListTerm must contain between 1 and {MAX_RULE_LIST_ITEMS} items.",
                details={"field": "values"},
            )
        normalized: list[str] = []
        for raw_val in self.values:
            _, norm_val, _ = validate_object_target(
                object_entity_id=None,
                object_value=raw_val,
                object_datatype=self.datatype,
            )
            assert norm_val is not None
            if self.datatype == "number":
                norm_val = _validate_strict_json_number_literal(norm_val, field="values")
            normalized.append(norm_val)
        object.__setattr__(self, "values", tuple(normalized))

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "literal_list",
            "datatype": self.datatype,
            "values": list(self.values),
        }


RuleTerm = VarTerm | EntityRefTerm | LiteralTerm | LiteralListTerm
EntityOrVarTerm = VarTerm | EntityRefTerm
PatternObjectTerm = VarTerm | EntityRefTerm | LiteralTerm
ComparisonLeftTerm = VarTerm | LiteralTerm
ComparisonRightTerm = VarTerm | LiteralTerm | LiteralListTerm


# ------------------------------------------------------------------------------
# Condition AST Nodes (Antecedent)
# ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FactPatternNode:
    """Atomic subject-predicate-object fact pattern over visible knowledge."""

    subject: EntityOrVarTerm
    relation_slug: str
    object: PatternObjectTerm
    relation_scope: KnowledgeScope | None = None
    polarity: FactPolarity = "affirmed"
    min_confidence: float | None = None
    verification_statuses: tuple[VerificationStatus, ...] = DEFAULT_FACT_VERIFICATION_STATUSES
    node_type: Literal["fact_pattern"] = "fact_pattern"

    def __post_init__(self) -> None:
        if self.node_type != "fact_pattern":
            raise ValidationError("Invalid FactPatternNode type.", details={"field": "node_type"})
        if not isinstance(self.subject, (VarTerm, EntityRefTerm)):
            raise ValidationError(
                "FactPatternNode.subject must be VarTerm or EntityRefTerm.",
                details={"field": "subject"},
            )
        clean_rel = normalize_knowledge_slug(self.relation_slug, field="relation_slug")
        clean_rel_scope = _validate_optional_scope(self.relation_scope, field="relation_scope")
        if not isinstance(self.object, (VarTerm, EntityRefTerm, LiteralTerm)):
            raise ValidationError(
                "FactPatternNode.object must be VarTerm, EntityRefTerm, or LiteralTerm.",
                details={"field": "object"},
            )
        if self.polarity not in FACT_POLARITY_VALUES:
            raise ValidationError(
                "Unsupported FactPatternNode polarity.",
                details={"field": "polarity"},
            )
        clean_conf: float | None = None
        if self.min_confidence is not None:
            clean_conf = validate_confidence(self.min_confidence, field="min_confidence")
            if clean_conf == 0.0:
                clean_conf = 0.0
        if isinstance(self.verification_statuses, (str, bytes)) or not isinstance(
            self.verification_statuses, Sequence
        ):
            raise ValidationError(
                "verification_statuses must be a non-empty sequence.",
                details={"field": "verification_statuses"},
            )
        if not (1 <= len(self.verification_statuses) <= len(VERIFICATION_STATUS_VALUES)):
            raise ValidationError(
                f"verification_statuses must contain between 1 and "
                f"{len(VERIFICATION_STATUS_VALUES)} items.",
                details={"field": "verification_statuses"},
            )
        dedup_statuses: list[VerificationStatus] = []
        seen_statuses: set[VerificationStatus] = set()
        for item in self.verification_statuses:
            if item not in VERIFICATION_STATUS_VALUES:
                raise ValidationError(
                    "Unsupported verification_status in FactPatternNode.",
                    details={"field": "verification_statuses"},
                )
            if item not in seen_statuses:
                seen_statuses.add(item)
                dedup_statuses.append(item)
        if not dedup_statuses:
            raise ValidationError(
                "verification_statuses cannot be empty.",
                details={"field": "verification_statuses"},
            )
        object.__setattr__(self, "relation_slug", clean_rel)
        object.__setattr__(self, "relation_scope", clean_rel_scope)
        object.__setattr__(self, "min_confidence", clean_conf)
        object.__setattr__(self, "verification_statuses", tuple(dedup_statuses))

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "node_type": "fact_pattern",
            "subject": self.subject.to_dict(),
            "relation_slug": self.relation_slug,
            "object": self.object.to_dict(),
            "polarity": self.polarity,
            "verification_statuses": list(self.verification_statuses),
        }
        if self.relation_scope is not None:
            data["relation_scope"] = self.relation_scope
        if self.min_confidence is not None:
            data["min_confidence"] = self.min_confidence
        return data


@dataclass(frozen=True, slots=True)
class EntityTypeNode:
    """Atomic predicate asserting an entity's ``entity_type``."""

    entity: EntityOrVarTerm
    entity_type: str
    node_type: Literal["entity_type"] = "entity_type"

    def __post_init__(self) -> None:
        if self.node_type != "entity_type":
            raise ValidationError("Invalid EntityTypeNode type.", details={"field": "node_type"})
        if not isinstance(self.entity, (VarTerm, EntityRefTerm)):
            raise ValidationError(
                "EntityTypeNode.entity must be VarTerm or EntityRefTerm.",
                details={"field": "entity"},
            )
        clean_type = normalize_entity_type(self.entity_type)
        object.__setattr__(self, "entity_type", clean_type)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_type": "entity_type",
            "entity": self.entity.to_dict(),
            "entity_type": self.entity_type,
        }


@dataclass(frozen=True, slots=True)
class ComparisonNode:
    """Typed deterministic comparison predicate over bound variables and literals."""

    left: ComparisonLeftTerm
    operator: ComparisonOperator
    right: ComparisonRightTerm
    node_type: Literal["comparison"] = "comparison"

    def __post_init__(self) -> None:
        if self.node_type != "comparison":
            raise ValidationError("Invalid ComparisonNode type.", details={"field": "node_type"})
        if not isinstance(self.left, (VarTerm, LiteralTerm)):
            raise ValidationError(
                "ComparisonNode.left must be VarTerm or LiteralTerm.",
                details={"field": "left"},
            )
        if self.operator not in COMPARISON_OPERATOR_VALUES:
            raise ValidationError(
                "Unsupported ComparisonNode operator.",
                details={"field": "operator"},
            )
        if not isinstance(self.right, (VarTerm, LiteralTerm, LiteralListTerm)):
            raise ValidationError(
                "ComparisonNode.right must be VarTerm, LiteralTerm, or LiteralListTerm.",
                details={"field": "right"},
            )

        if self.operator in LIST_COMPARISON_OPERATORS:
            if not isinstance(self.left, VarTerm) or not isinstance(self.right, LiteralListTerm):
                raise ValidationError(
                    "Operators 'in' and 'not_in' require VarTerm on left and "
                    "LiteralListTerm on right.",
                    details={"field": "operator"},
                )
            return

        if isinstance(self.right, LiteralListTerm):
            raise ValidationError(
                "LiteralListTerm right operand is only valid with 'in' or 'not_in'.",
                details={"field": "right"},
            )
        if not isinstance(self.left, VarTerm) and not isinstance(self.right, VarTerm):
            raise ValidationError(
                "ComparisonNode must reference at least one VarTerm.",
                details={"field": "left"},
            )

        for side in (self.left, self.right):
            if not isinstance(side, LiteralTerm):
                continue
            if side.datatype == "json":
                raise ValidationError(
                    "Datatype 'json' cannot be used in ComparisonNode.",
                    details={"field": "datatype"},
                )
            if self.operator in STRING_COMPARISON_OPERATORS and side.datatype != "string":
                raise ValidationError(
                    f"Operator '{self.operator}' requires 'string' literal operands.",
                    details={"field": "datatype"},
                )
            if (
                self.operator in ORDERED_COMPARISON_OPERATORS
                and side.datatype not in ORDERED_LITERAL_DATATYPES
            ):
                raise ValidationError(
                    f"Operator '{self.operator}' requires ordered datatype "
                    "('number', 'datetime', or 'string').",
                    details={"field": "datatype"},
                )

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_type": "comparison",
            "left": self.left.to_dict(),
            "operator": self.operator,
            "right": self.right.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class AndNode:
    """Logical conjunction over 1..16 condition nodes."""

    children: tuple[ConditionNode, ...]
    node_type: Literal["and"] = "and"

    def __post_init__(self) -> None:
        if self.node_type != "and":
            raise ValidationError("Invalid AndNode type.", details={"field": "node_type"})
        if isinstance(self.children, (str, bytes)) or not isinstance(self.children, Sequence):
            raise ValidationError(
                "AndNode.children must be a sequence.",
                details={"field": "children"},
            )
        if not (1 <= len(self.children) <= MAX_RULE_CONJUNCT_CHILDREN):
            raise ValidationError(
                f"AndNode must contain between 1 and {MAX_RULE_CONJUNCT_CHILDREN} children.",
                details={"field": "children"},
            )
        for child in self.children:
            if not isinstance(child, _CONDITION_NODE_CLASSES):
                raise ValidationError(
                    "AndNode.children must contain valid ConditionNode instances.",
                    details={"field": "children"},
                )
        object.__setattr__(self, "children", tuple(self.children))

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_type": "and",
            "children": [child.to_dict() for child in self.children],
        }


@dataclass(frozen=True, slots=True)
class OrNode:
    """Logical disjunction over 2..16 condition nodes."""

    children: tuple[ConditionNode, ...]
    node_type: Literal["or"] = "or"

    def __post_init__(self) -> None:
        if self.node_type != "or":
            raise ValidationError("Invalid OrNode type.", details={"field": "node_type"})
        if isinstance(self.children, (str, bytes)) or not isinstance(self.children, Sequence):
            raise ValidationError(
                "OrNode.children must be a sequence.",
                details={"field": "children"},
            )
        if not (2 <= len(self.children) <= MAX_RULE_CONJUNCT_CHILDREN):
            raise ValidationError(
                f"OrNode must contain between 2 and {MAX_RULE_CONJUNCT_CHILDREN} children.",
                details={"field": "children"},
            )
        for child in self.children:
            if not isinstance(child, _CONDITION_NODE_CLASSES):
                raise ValidationError(
                    "OrNode.children must contain valid ConditionNode instances.",
                    details={"field": "children"},
                )
        object.__setattr__(self, "children", tuple(self.children))

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_type": "or",
            "children": [child.to_dict() for child in self.children],
        }


@dataclass(frozen=True, slots=True)
class NotNode:
    """Safe bounded negation wrapping a ConditionNode."""

    child: ConditionNode
    node_type: Literal["not"] = "not"

    def __post_init__(self) -> None:
        if self.node_type != "not":
            raise ValidationError("Invalid NotNode type.", details={"field": "node_type"})
        if not isinstance(self.child, _CONDITION_NODE_CLASSES):
            raise ValidationError(
                "NotNode.child must be a valid ConditionNode.",
                details={"field": "child"},
            )

    def to_dict(self) -> dict[str, Any]:
        return {"node_type": "not", "child": self.child.to_dict()}


ConditionNode = (
    AndNode | OrNode | NotNode | FactPatternNode | EntityTypeNode | ComparisonNode
)
_CONDITION_NODE_CLASSES: Final[tuple[type[Any], ...]] = (
    AndNode,
    OrNode,
    NotNode,
    FactPatternNode,
    EntityTypeNode,
    ComparisonNode,
)


# ------------------------------------------------------------------------------
# Conclusion AST Nodes (Consequent / Head)
# ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AssertFactConclusion:
    """Declarative rule conclusion deriving an SPO fact assertion."""

    subject: EntityOrVarTerm
    relation_slug: str
    object: PatternObjectTerm
    relation_scope: KnowledgeScope | None = None
    polarity: FactPolarity = "affirmed"
    confidence_mode: RuleConfidenceMode = "min_premise"
    confidence_value: float = 1.0
    conclusion_type: Literal["assert_fact"] = "assert_fact"

    def __post_init__(self) -> None:
        if self.conclusion_type != "assert_fact":
            raise ValidationError(
                "Invalid AssertFactConclusion type.",
                details={"field": "conclusion_type"},
            )
        if not isinstance(self.subject, (VarTerm, EntityRefTerm)):
            raise ValidationError(
                "AssertFactConclusion.subject must be VarTerm or EntityRefTerm.",
                details={"field": "subject"},
            )
        clean_rel = normalize_knowledge_slug(self.relation_slug, field="relation_slug")
        clean_rel_scope = _validate_optional_scope(self.relation_scope, field="relation_scope")
        if not isinstance(self.object, (VarTerm, EntityRefTerm, LiteralTerm)):
            raise ValidationError(
                "AssertFactConclusion.object must be VarTerm, EntityRefTerm, or LiteralTerm.",
                details={"field": "object"},
            )
        if self.polarity not in FACT_POLARITY_VALUES:
            raise ValidationError(
                "Unsupported AssertFactConclusion polarity.",
                details={"field": "polarity"},
            )
        if self.confidence_mode not in RULE_CONFIDENCE_MODE_VALUES:
            raise ValidationError(
                "Unsupported confidence_mode.",
                details={"field": "confidence_mode"},
            )
        clean_conf = validate_confidence(self.confidence_value, field="confidence_value")
        if clean_conf <= 0.0:
            raise ValidationError(
                "confidence_value must be strictly greater than 0.0.",
                details={"field": "confidence_value"},
            )
        object.__setattr__(self, "relation_slug", clean_rel)
        object.__setattr__(self, "relation_scope", clean_rel_scope)
        object.__setattr__(self, "confidence_value", clean_conf)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "conclusion_type": "assert_fact",
            "subject": self.subject.to_dict(),
            "relation_slug": self.relation_slug,
            "object": self.object.to_dict(),
            "polarity": self.polarity,
            "confidence_mode": self.confidence_mode,
            "confidence_value": self.confidence_value,
        }
        if self.relation_scope is not None:
            data["relation_scope"] = self.relation_scope
        return data


@dataclass(frozen=True, slots=True)
class EmitFlagConclusion:
    """Declarative advisory/policy flag emitted cleanly for reasoning traces."""

    flag_code: str
    target: EntityOrVarTerm
    severity: RuleFlagSeverity = "info"
    message_template: str = ""
    conclusion_type: Literal["emit_flag"] = "emit_flag"

    def __post_init__(self) -> None:
        if self.conclusion_type != "emit_flag":
            raise ValidationError(
                "Invalid EmitFlagConclusion type.",
                details={"field": "conclusion_type"},
            )
        clean_code = normalize_knowledge_slug(self.flag_code, field="flag_code")
        if not isinstance(self.target, (VarTerm, EntityRefTerm)):
            raise ValidationError(
                "EmitFlagConclusion.target must be VarTerm or EntityRefTerm.",
                details={"field": "target"},
            )
        if self.severity not in RULE_FLAG_SEVERITY_VALUES:
            raise ValidationError(
                "Unsupported EmitFlagConclusion severity.",
                details={"field": "severity"},
            )
        extract_message_template_vars(self.message_template)
        object.__setattr__(self, "flag_code", clean_code)

    def to_dict(self) -> dict[str, Any]:
        return {
            "conclusion_type": "emit_flag",
            "flag_code": self.flag_code,
            "target": self.target.to_dict(),
            "severity": self.severity,
            "message_template": self.message_template,
        }


RuleConclusion = AssertFactConclusion | EmitFlagConclusion


# ------------------------------------------------------------------------------
# Strict AST Parsing & Canonical Serialization
# ------------------------------------------------------------------------------


def _parse_term(raw: Any, *, seen_ids: set[int]) -> RuleTerm:
    if isinstance(raw, (VarTerm, EntityRefTerm, LiteralTerm, LiteralListTerm)):
        return raw
    if not isinstance(raw, Mapping):
        raise ValidationError("Rule term must be an object.", details={"field": "condition_ast"})
    obj_id = id(raw)
    if obj_id in seen_ids:
        raise ValidationError("Cyclic AST structure detected.", details={"field": "condition_ast"})
    seen_ids.add(obj_id)
    try:
        kind = raw.get("kind")
        if kind == "var":
            _reject_unknown_keys(
                raw, allowed=_TERM_VAR_KEYS, context="VarTerm", field="condition_ast"
            )
            if "name" not in raw:
                raise ValidationError("VarTerm missing 'name'.", details={"field": "name"})
            return VarTerm(name=raw["name"])
        if kind == "entity_ref":
            _reject_unknown_keys(
                raw,
                allowed=_TERM_ENTITY_REF_KEYS,
                context="EntityRefTerm",
                field="condition_ast",
            )
            if "entity_slug" not in raw:
                raise ValidationError(
                    "EntityRefTerm missing 'entity_slug'.",
                    details={"field": "entity_slug"},
                )
            return EntityRefTerm(
                entity_slug=raw["entity_slug"],
                scope=raw.get("scope"),
            )
        if kind == "literal":
            _reject_unknown_keys(
                raw,
                allowed=_TERM_LITERAL_KEYS,
                context="LiteralTerm",
                field="condition_ast",
            )
            if "value" not in raw or "datatype" not in raw:
                raise ValidationError(
                    "LiteralTerm requires 'value' and 'datatype'.",
                    details={"field": "value"},
                )
            return LiteralTerm(value=raw["value"], datatype=raw["datatype"])
        if kind == "literal_list":
            _reject_unknown_keys(
                raw,
                allowed=_TERM_LITERAL_LIST_KEYS,
                context="LiteralListTerm",
                field="condition_ast",
            )
            if "datatype" not in raw or "values" not in raw:
                raise ValidationError(
                    "LiteralListTerm requires 'datatype' and 'values'.",
                    details={"field": "values"},
                )
            raw_vals = raw["values"]
            if isinstance(raw_vals, (str, bytes)) or not isinstance(raw_vals, Sequence):
                raise ValidationError(
                    "LiteralListTerm values must be a list of strings.",
                    details={"field": "values"},
                )
            if not (1 <= len(raw_vals) <= MAX_RULE_LIST_ITEMS):
                raise ValidationError(
                    f"LiteralListTerm must contain between 1 and {MAX_RULE_LIST_ITEMS} items.",
                    details={"field": "values"},
                )
            return LiteralListTerm(datatype=raw["datatype"], values=tuple(raw_vals))
        raise ValidationError(
            "Unsupported rule term kind.",
            details={"field": "kind"},
        )
    finally:
        seen_ids.remove(obj_id)


def _parse_condition_node(
    raw: Any,
    *,
    depth: int,
    leaf_counter: list[int],
    seen_ids: set[int],
) -> ConditionNode:
    if depth > MAX_RULE_AST_DEPTH:
        raise ValidationError(
            f"Rule condition AST depth cannot exceed {MAX_RULE_AST_DEPTH}.",
            details={"field": "condition_ast"},
        )

    if isinstance(raw, (AndNode, OrNode, NotNode, FactPatternNode, EntityTypeNode, ComparisonNode)):
        # Still inspect structural depth and leaf counts for pre-constructed dataclass trees.
        if isinstance(raw, (AndNode, OrNode)):
            parsed_children = tuple(
                _parse_condition_node(
                    c,
                    depth=depth + 1,
                    leaf_counter=leaf_counter,
                    seen_ids=seen_ids,
                )
                for c in raw.children
            )
            return (
                AndNode(children=parsed_children)
                if isinstance(raw, AndNode)
                else OrNode(children=parsed_children)
            )
        if isinstance(raw, NotNode):
            parsed_child = _parse_condition_node(
                raw.child,
                depth=depth + 1,
                leaf_counter=leaf_counter,
                seen_ids=seen_ids,
            )
            return NotNode(child=parsed_child)
        leaf_counter[0] += 1
        if leaf_counter[0] > MAX_RULE_CONDITIONS:
            raise ValidationError(
                f"Rule cannot exceed {MAX_RULE_CONDITIONS} atomic conditions.",
                details={"field": "condition_ast"},
            )
        return raw

    if not isinstance(raw, Mapping):
        raise ValidationError(
            "Rule condition node must be an object.",
            details={"field": "condition_ast"},
        )
    obj_id = id(raw)
    if obj_id in seen_ids:
        raise ValidationError("Cyclic AST structure detected.", details={"field": "condition_ast"})
    seen_ids.add(obj_id)
    try:
        node_type = raw.get("node_type")
        if node_type in ("and", "or"):
            allowed = _COND_AND_KEYS if node_type == "and" else _COND_OR_KEYS
            _reject_unknown_keys(
                raw,
                allowed=allowed,
                context=f"{node_type.upper()} node",
                field="condition_ast",
            )
            raw_children = raw.get("children")
            if isinstance(raw_children, (str, bytes)) or not isinstance(raw_children, Sequence):
                raise ValidationError(
                    f"{node_type} node requires a 'children' list.",
                    details={"field": "condition_ast"},
                )
            min_children = 1 if node_type == "and" else 2
            if not (min_children <= len(raw_children) <= MAX_RULE_CONJUNCT_CHILDREN):
                raise ValidationError(
                    f"{node_type.upper()} node must contain between {min_children} and "
                    f"{MAX_RULE_CONJUNCT_CHILDREN} children.",
                    details={"field": "children"},
                )
            parsed_children = tuple(
                _parse_condition_node(
                    child,
                    depth=depth + 1,
                    leaf_counter=leaf_counter,
                    seen_ids=seen_ids,
                )
                for child in raw_children
            )
            return AndNode(children=parsed_children) if node_type == "and" else OrNode(
                children=parsed_children
            )

        if node_type == "not":
            _reject_unknown_keys(
                raw,
                allowed=_COND_NOT_KEYS,
                context="NOT node",
                field="condition_ast",
            )
            if "child" not in raw:
                raise ValidationError(
                    "NOT node requires 'child'.",
                    details={"field": "condition_ast"},
                )
            parsed_child = _parse_condition_node(
                raw["child"],
                depth=depth + 1,
                leaf_counter=leaf_counter,
                seen_ids=seen_ids,
            )
            return NotNode(child=parsed_child)

        leaf_counter[0] += 1
        if leaf_counter[0] > MAX_RULE_CONDITIONS:
            raise ValidationError(
                f"Rule cannot exceed {MAX_RULE_CONDITIONS} atomic conditions.",
                details={"field": "condition_ast"},
            )

        if node_type == "fact_pattern":
            _reject_unknown_keys(
                raw,
                allowed=_COND_FACT_PATTERN_KEYS,
                context="FactPatternNode",
                field="condition_ast",
            )
            for req in ("subject", "relation_slug", "object"):
                if req not in raw:
                    raise ValidationError(
                        f"FactPatternNode missing '{req}'.",
                        details={"field": "condition_ast"},
                    )
            subj = _parse_term(raw["subject"], seen_ids=seen_ids)
            if not isinstance(subj, (VarTerm, EntityRefTerm)):
                raise ValidationError(
                    "FactPatternNode.subject must be VarTerm or EntityRefTerm.",
                    details={"field": "condition_ast"},
                )
            obj = _parse_term(raw["object"], seen_ids=seen_ids)
            if not isinstance(obj, (VarTerm, EntityRefTerm, LiteralTerm)):
                raise ValidationError(
                    "FactPatternNode.object must be VarTerm, EntityRefTerm, or LiteralTerm.",
                    details={"field": "condition_ast"},
                )
            ver_raw = raw.get("verification_statuses", DEFAULT_FACT_VERIFICATION_STATUSES)
            if isinstance(ver_raw, (str, bytes)) or not isinstance(ver_raw, Sequence):
                raise ValidationError(
                    "verification_statuses must be a list.",
                    details={"field": "verification_statuses"},
                )
            if not (1 <= len(ver_raw) <= len(VERIFICATION_STATUS_VALUES)):
                raise ValidationError(
                    f"verification_statuses must contain between 1 and "
                    f"{len(VERIFICATION_STATUS_VALUES)} items.",
                    details={"field": "verification_statuses"},
                )
            return FactPatternNode(
                subject=subj,
                relation_slug=raw["relation_slug"],
                relation_scope=raw.get("relation_scope"),
                object=obj,
                polarity=raw.get("polarity", "affirmed"),
                min_confidence=raw.get("min_confidence"),
                verification_statuses=tuple(ver_raw),
            )

        if node_type == "entity_type":
            _reject_unknown_keys(
                raw,
                allowed=_COND_ENTITY_TYPE_KEYS,
                context="EntityTypeNode",
                field="condition_ast",
            )
            if "entity" not in raw or "entity_type" not in raw:
                raise ValidationError(
                    "EntityTypeNode requires 'entity' and 'entity_type'.",
                    details={"field": "condition_ast"},
                )
            ent = _parse_term(raw["entity"], seen_ids=seen_ids)
            if not isinstance(ent, (VarTerm, EntityRefTerm)):
                raise ValidationError(
                    "EntityTypeNode.entity must be VarTerm or EntityRefTerm.",
                    details={"field": "condition_ast"},
                )
            return EntityTypeNode(entity=ent, entity_type=raw["entity_type"])

        if node_type == "comparison":
            _reject_unknown_keys(
                raw,
                allowed=_COND_COMPARISON_KEYS,
                context="ComparisonNode",
                field="condition_ast",
            )
            for req in ("left", "operator", "right"):
                if req not in raw:
                    raise ValidationError(
                        f"ComparisonNode missing '{req}'.",
                        details={"field": "condition_ast"},
                    )
            left = _parse_term(raw["left"], seen_ids=seen_ids)
            if not isinstance(left, (VarTerm, LiteralTerm)):
                raise ValidationError(
                    "ComparisonNode.left must be VarTerm or LiteralTerm.",
                    details={"field": "condition_ast"},
                )
            right = _parse_term(raw["right"], seen_ids=seen_ids)
            if not isinstance(right, (VarTerm, LiteralTerm, LiteralListTerm)):
                raise ValidationError(
                    "ComparisonNode.right must be VarTerm, LiteralTerm, or LiteralListTerm.",
                    details={"field": "condition_ast"},
                )
            return ComparisonNode(left=left, operator=raw["operator"], right=right)

        raise ValidationError(
            "Unsupported condition node_type.",
            details={"field": "node_type"},
        )
    finally:
        seen_ids.remove(obj_id)


def _parse_single_conclusion(raw: Any, *, seen_ids: set[int]) -> RuleConclusion:
    if isinstance(raw, (AssertFactConclusion, EmitFlagConclusion)):
        return raw
    if not isinstance(raw, Mapping):
        raise ValidationError(
            "Rule conclusion must be an object.",
            details={"field": "conclusions_ast"},
        )
    obj_id = id(raw)
    if obj_id in seen_ids:
        raise ValidationError(
            "Cyclic AST structure detected.",
            details={"field": "conclusions_ast"},
        )
    seen_ids.add(obj_id)
    try:
        ctype = raw.get("conclusion_type")
        if ctype == "assert_fact":
            _reject_unknown_keys(
                raw,
                allowed=_CONCL_ASSERT_FACT_KEYS,
                context="AssertFactConclusion",
                field="conclusions_ast",
            )
            for req in ("subject", "relation_slug", "object"):
                if req not in raw:
                    raise ValidationError(
                        f"AssertFactConclusion missing '{req}'.",
                        details={"field": "conclusions_ast"},
                    )
            subj = _parse_term(raw["subject"], seen_ids=seen_ids)
            if not isinstance(subj, (VarTerm, EntityRefTerm)):
                raise ValidationError(
                    "AssertFactConclusion.subject must be VarTerm or EntityRefTerm.",
                    details={"field": "conclusions_ast"},
                )
            obj = _parse_term(raw["object"], seen_ids=seen_ids)
            if not isinstance(obj, (VarTerm, EntityRefTerm, LiteralTerm)):
                raise ValidationError(
                    "AssertFactConclusion.object must be VarTerm, EntityRefTerm, or LiteralTerm.",
                    details={"field": "conclusions_ast"},
                )
            return AssertFactConclusion(
                subject=subj,
                relation_slug=raw["relation_slug"],
                relation_scope=raw.get("relation_scope"),
                object=obj,
                polarity=raw.get("polarity", "affirmed"),
                confidence_mode=raw.get("confidence_mode", "min_premise"),
                confidence_value=raw.get("confidence_value", 1.0),
            )

        if ctype == "emit_flag":
            _reject_unknown_keys(
                raw,
                allowed=_CONCL_EMIT_FLAG_KEYS,
                context="EmitFlagConclusion",
                field="conclusions_ast",
            )
            for req in ("flag_code", "target"):
                if req not in raw:
                    raise ValidationError(
                        f"EmitFlagConclusion missing '{req}'.",
                        details={"field": "conclusions_ast"},
                    )
            target = _parse_term(raw["target"], seen_ids=seen_ids)
            if not isinstance(target, (VarTerm, EntityRefTerm)):
                raise ValidationError(
                    "EmitFlagConclusion.target must be VarTerm or EntityRefTerm.",
                    details={"field": "conclusions_ast"},
                )
            return EmitFlagConclusion(
                flag_code=raw["flag_code"],
                target=target,
                severity=raw.get("severity", "info"),
                message_template=raw.get("message_template", ""),
            )

        raise ValidationError(
            "Unsupported rule conclusion_type.",
            details={"field": "conclusion_type"},
        )
    finally:
        seen_ids.remove(obj_id)


def parse_condition_ast(raw: ConditionNode | Mapping[str, Any]) -> ConditionNode:
    """Parse and validate a condition AST from typed dataclasses or JSON dicts."""
    return _parse_condition_node(raw, depth=1, leaf_counter=[0], seen_ids=set())


def parse_conclusions_ast(
    raw: Sequence[RuleConclusion | Mapping[str, Any]],
) -> tuple[RuleConclusion, ...]:
    """Parse and validate 1..8 rule conclusion nodes."""
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise ValidationError(
            "conclusions_ast must be a non-empty list.",
            details={"field": "conclusions_ast"},
        )
    if not (1 <= len(raw) <= MAX_RULE_CONCLUSIONS):
        raise ValidationError(
            f"Rule must have between 1 and {MAX_RULE_CONCLUSIONS} conclusions.",
            details={"field": "conclusions_ast"},
        )
    seen_ids: set[int] = set()
    return tuple(_parse_single_conclusion(item, seen_ids=seen_ids) for item in raw)


def serialize_condition_ast(node: ConditionNode) -> dict[str, Any]:
    """Return canonical JSON-serializable dict for ``node``."""
    return node.to_dict()


def serialize_conclusions_ast(conclusions: Sequence[RuleConclusion]) -> list[dict[str, Any]]:
    """Return canonical JSON-serializable list for ``conclusions``."""
    return [item.to_dict() for item in conclusions]


# ------------------------------------------------------------------------------
# Structural Datalog Variable-Safety Analysis & Deterministic Specificity
# ------------------------------------------------------------------------------


def _term_vars(term: RuleTerm) -> frozenset[str]:
    return frozenset({term.name}) if isinstance(term, VarTerm) else frozenset()


def _collect_all_condition_vars(node: ConditionNode) -> frozenset[str]:
    if isinstance(node, FactPatternNode):
        return _term_vars(node.subject) | _term_vars(node.object)
    if isinstance(node, EntityTypeNode):
        return _term_vars(node.entity)
    if isinstance(node, ComparisonNode):
        return _term_vars(node.left) | _term_vars(node.right)
    if isinstance(node, NotNode):
        return _collect_all_condition_vars(node.child)
    acc: set[str] = set()
    for child in node.children:
        acc.update(_collect_all_condition_vars(child))
    return frozenset(acc)


def _collect_guaranteed_positive_vars(node: ConditionNode) -> frozenset[str]:
    """Return variables positively bound across every satisfying branch of ``node``."""
    if isinstance(node, FactPatternNode):
        return _term_vars(node.subject) | _term_vars(node.object)
    if isinstance(node, EntityTypeNode):
        return _term_vars(node.entity)
    if isinstance(node, (ComparisonNode, NotNode)):
        return frozenset()
    if isinstance(node, AndNode):
        acc: set[str] = set()
        for child in node.children:
            acc.update(_collect_guaranteed_positive_vars(child))
        return frozenset(acc)
    # OrNode: only variables bound along EVERY disjunctive branch are guaranteed bound.
    branch_sets = [_collect_guaranteed_positive_vars(child) for child in node.children]
    common = set(branch_sets[0])
    for branch_vars in branch_sets[1:]:
        common.intersection_update(branch_vars)
    return frozenset(common)


def _validate_condition_variable_safety(
    node: ConditionNode,
    *,
    incoming_bound: frozenset[str],
) -> frozenset[str]:
    if isinstance(node, FactPatternNode):
        return incoming_bound | _term_vars(node.subject) | _term_vars(node.object)
    if isinstance(node, EntityTypeNode):
        return incoming_bound | _term_vars(node.entity)
    if isinstance(node, ComparisonNode):
        referenced = _term_vars(node.left) | _term_vars(node.right)
        unbound = sorted(referenced - incoming_bound)
        if unbound:
            raise ValidationError(
                f"ComparisonNode references unbound variable(s): {', '.join(unbound)}.",
                details={"field": "condition_ast", "unbound_variables": unbound},
            )
        return incoming_bound
    if isinstance(node, NotNode):
        neg_vars = _collect_all_condition_vars(node.child)
        unbound = sorted(neg_vars - incoming_bound)
        if unbound:
            raise ValidationError(
                f"NOT condition references unbound variable(s): {', '.join(unbound)}.",
                details={"field": "condition_ast", "unbound_variables": unbound},
            )
        _validate_condition_variable_safety(node.child, incoming_bound=incoming_bound)
        return incoming_bound
    if isinstance(node, AndNode):
        conj_bound = incoming_bound | _collect_guaranteed_positive_vars(node)
        for child in node.children:
            _validate_condition_variable_safety(child, incoming_bound=conj_bound)
        return conj_bound

    # OrNode: each branch runs isolated under incoming_bound; only intersection exits.
    branch_outputs = [
        _validate_condition_variable_safety(child, incoming_bound=incoming_bound)
        for child in node.children
    ]
    common = set(branch_outputs[0])
    for branch_out in branch_outputs[1:]:
        common.intersection_update(branch_out)
    return frozenset(common)


def _check_system_scope_references_in_condition(node: ConditionNode) -> None:
    if isinstance(node, FactPatternNode):
        if node.relation_scope == "user" or (
            isinstance(node.subject, EntityRefTerm) and node.subject.scope == "user"
        ) or (
            isinstance(node.object, EntityRefTerm) and node.object.scope == "user"
        ):
            raise ValidationError(
                "System rules cannot reference user-scoped entities or relations.",
                details={"field": "condition_ast"},
            )
        return
    if isinstance(node, EntityTypeNode):
        if isinstance(node.entity, EntityRefTerm) and node.entity.scope == "user":
            raise ValidationError(
                "System rules cannot reference user-scoped entities.",
                details={"field": "condition_ast"},
            )
        return
    if isinstance(node, NotNode):
        _check_system_scope_references_in_condition(node.child)
        return
    if isinstance(node, (AndNode, OrNode)):
        for child in node.children:
            _check_system_scope_references_in_condition(child)


def compute_rule_specificity(node: ConditionNode) -> int:
    """Deterministically score condition AST specificity in [0, 10000]."""
    raw_score: int
    if isinstance(node, FactPatternNode):
        raw_score = 10
        if isinstance(node.subject, EntityRefTerm):
            raw_score += 5
        if isinstance(node.object, (EntityRefTerm, LiteralTerm)):
            raw_score += 5
        if node.min_confidence is not None:
            raw_score += 2
    elif isinstance(node, EntityTypeNode):
        raw_score = 5 + (3 if isinstance(node.entity, EntityRefTerm) else 0)
    elif isinstance(node, ComparisonNode):
        raw_score = 4 + (2 if node.operator == "eq" else 0)
    elif isinstance(node, NotNode):
        raw_score = 3 + compute_rule_specificity(node.child)
    elif isinstance(node, AndNode):
        raw_score = sum(compute_rule_specificity(child) for child in node.children)
    else:
        raw_score = min(compute_rule_specificity(child) for child in node.children)
    return min(raw_score, MAX_RULE_SPECIFICITY)


@dataclass(frozen=True, slots=True)
class ValidatedRuleAST:
    """Validated canonical declarative rule AST with computed safety/specificity metadata."""

    condition: ConditionNode
    conclusions: tuple[RuleConclusion, ...]
    condition_json: dict[str, Any]
    conclusions_json: list[dict[str, Any]]
    bound_variables: frozenset[str]
    all_variables: frozenset[str]
    specificity: int
    ast_schema_version: int = RULE_AST_SCHEMA_VERSION


def validate_rule_ast(
    raw_condition: ConditionNode | Mapping[str, Any],
    raw_conclusions: Sequence[RuleConclusion | Mapping[str, Any]],
    *,
    rule_scope: KnowledgeScope = "user",
) -> ValidatedRuleAST:
    """Parse, size-check, scope-check, and range-restrict validate a declarative rule AST."""
    if rule_scope not in KNOWLEDGE_SCOPE_VALUES:
        raise ValidationError("Unsupported rule scope.", details={"field": "scope"})

    condition = parse_condition_ast(raw_condition)
    conclusions = parse_conclusions_ast(raw_conclusions)

    bound_vars = _validate_condition_variable_safety(condition, incoming_bound=frozenset())

    conclusion_vars: set[str] = set()
    for conclusion in conclusions:
        if isinstance(conclusion, AssertFactConclusion):
            used = _term_vars(conclusion.subject) | _term_vars(conclusion.object)
            if rule_scope == "system" and (
                conclusion.relation_scope == "user"
                or (
                    isinstance(conclusion.subject, EntityRefTerm)
                    and conclusion.subject.scope == "user"
                )
                or (
                    isinstance(conclusion.object, EntityRefTerm)
                    and conclusion.object.scope == "user"
                )
            ):
                raise ValidationError(
                    "System rules cannot reference user-scoped entities or relations in "
                    "conclusions.",
                    details={"field": "conclusions_ast"},
                )
        else:
            used = _term_vars(conclusion.target) | frozenset(
                extract_message_template_vars(conclusion.message_template)
            )
            if (
                rule_scope == "system"
                and isinstance(conclusion.target, EntityRefTerm)
                and conclusion.target.scope == "user"
            ):
                raise ValidationError(
                    "System rules cannot target user-scoped entities in conclusions.",
                    details={"field": "conclusions_ast"},
                )

        unbound_head = sorted(used - bound_vars)
        if unbound_head:
            raise ValidationError(
                f"Rule conclusion references unbound variable(s): {', '.join(unbound_head)}.",
                details={"field": "conclusions_ast", "unbound_variables": unbound_head},
            )
        conclusion_vars.update(used)

    if rule_scope == "system":
        _check_system_scope_references_in_condition(condition)

    all_vars = _collect_all_condition_vars(condition) | frozenset(conclusion_vars)
    if len(all_vars) > MAX_RULE_VARIABLES:
        raise ValidationError(
            f"Rule cannot reference more than {MAX_RULE_VARIABLES} distinct variables.",
            details={"field": "condition_ast"},
        )

    cond_json = serialize_condition_ast(condition)
    concl_json = serialize_conclusions_ast(conclusions)
    try:
        encoded = json.dumps(
            {"condition": cond_json, "conclusions": concl_json},
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ValidationError(
            "Rule AST must be valid finite UTF-8 JSON.",
            details={"field": "condition_ast"},
        ) from exc

    if len(encoded) > MAX_RULE_AST_BYTES:
        raise ValidationError(
            f"Serialized rule AST exceeds {MAX_RULE_AST_BYTES} UTF-8 bytes.",
            details={"field": "condition_ast"},
        )
    if not math.isfinite(float(len(encoded))):  # pragma: no cover - defensive guard
        raise ValidationError("Invalid serialized rule size.", details={"field": "condition_ast"})

    specificity = compute_rule_specificity(condition)
    return ValidatedRuleAST(
        condition=condition,
        conclusions=conclusions,
        condition_json=cond_json,
        conclusions_json=concl_json,
        bound_variables=bound_vars,
        all_variables=all_vars,
        specificity=specificity,
        ast_schema_version=RULE_AST_SCHEMA_VERSION,
    )


# ------------------------------------------------------------------------------
# Immutable Persistent Rule Domain Specifications
# ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KnowledgeRuleSpec:
    """Immutable domain specification of a persisted declarative knowledge rule."""

    id: uuid.UUID
    scope: KnowledgeScope
    owner_id: uuid.UUID | None
    slug: str
    name: str
    description: str
    status: KnowledgeStatus
    is_enabled: bool
    priority: int
    specificity: int
    ast_schema_version: int
    condition: ConditionNode
    conclusions: tuple[RuleConclusion, ...]
    source_id: uuid.UUID | None
    source_locator: str
    version: int
    metadata: Mapping[str, Any]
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
                "System rule cannot have owner_id.",
                details={"field": "owner_id"},
            )
        if self.scope == "user" and self.owner_id is None:
            raise ValidationError(
                "User rule must have owner_id.",
                details={"field": "owner_id"},
            )
        if not isinstance(self.is_enabled, bool):
            raise ValidationError(
                "is_enabled must be a boolean.",
                details={"field": "is_enabled"},
            )
        if self.status != "active" and self.is_enabled:
            raise ValidationError(
                "Non-active rule cannot have is_enabled=True.",
                details={"field": "is_enabled"},
            )
        if (self.status == "deleted") != (self.deleted_at is not None):
            raise ValidationError(
                "deleted_at must be set if and only if status is 'deleted'.",
                details={"field": "deleted_at"},
            )
        validate_rule_ast_schema_version(self.ast_schema_version)
        if (
            isinstance(self.specificity, bool)
            or not isinstance(self.specificity, int)
            or not (0 <= self.specificity <= MAX_RULE_SPECIFICITY)
        ):
            raise ValidationError(
                f"specificity must be an integer between 0 and {MAX_RULE_SPECIFICITY}.",
                details={"field": "specificity"},
            )
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise ValidationError(
                "version must be a positive integer.",
                details={"field": "version"},
            )
        clean_locator = normalize_rule_source_locator(self.source_locator)
        if self.source_id is None and clean_locator:
            raise ValidationError(
                "source_locator cannot be set when source_id is null.",
                details={"field": "source_locator"},
            )
        object.__setattr__(self, "slug", normalize_knowledge_slug(self.slug))
        object.__setattr__(
            self, "name", normalize_knowledge_name(self.name, max_length=MAX_NAME_LENGTH)
        )
        object.__setattr__(
            self,
            "description",
            normalize_knowledge_description(
                self.description, max_length=MAX_DESCRIPTION_LENGTH
            ),
        )
        object.__setattr__(self, "priority", validate_rule_priority(self.priority))
        object.__setattr__(self, "source_locator", clean_locator)
        object.__setattr__(self, "metadata", freeze_metadata(self.metadata))

    @classmethod
    def from_orm_model(cls, model: Any) -> KnowledgeRuleSpec:
        """Build an immutable ``KnowledgeRuleSpec`` from a ``KnowledgeRule`` ORM instance."""
        schema_version = validate_rule_ast_schema_version(model.ast_schema_version)
        parsed_cond = parse_condition_ast(model.condition_ast)
        parsed_concls = parse_conclusions_ast(model.conclusions_ast)
        return cls(
            id=model.id,
            scope=model.scope,
            owner_id=model.owner_id,
            slug=model.slug,
            name=model.name,
            description=model.description,
            status=model.status,
            is_enabled=model.is_enabled,
            priority=model.priority,
            specificity=model.specificity,
            ast_schema_version=schema_version,
            condition=parsed_cond,
            conclusions=parsed_concls,
            source_id=model.source_id,
            source_locator=model.source_locator,
            version=model.version,
            metadata=freeze_metadata(model.metadata_json),
            deleted_at=model.deleted_at,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )


@dataclass(frozen=True, slots=True)
class KnowledgeRulePage:
    """Paginated slice of immutable ``KnowledgeRuleSpec`` items."""

    items: tuple[KnowledgeRuleSpec, ...]
    total: int
    limit: int
    offset: int
