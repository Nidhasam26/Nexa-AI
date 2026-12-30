"""Provider-independent deterministic inference engine (forward & backward chaining).

Architectural Boundaries:
    - Pure in-memory deterministic reasoning engine: ZERO SQLAlchemy, FastAPI,
      or LLM inference provider dependencies.
    - Never uses ``eval``, ``exec``, ``compile``, or dynamic code execution.
    - Operates over an immutable ``KnowledgeSnapshot`` produced by a short
      read-only transaction, guaranteeing snapshot consistency and bit-for-bit
      deterministic outputs and traces for identical inputs.
    - Enforces stratified negation (refusing unstratifiable negative cycles and
      never treating absence in a truncated snapshot as proof), order-independent
      conflict resolution with cascading retraction, and strict resource limits.
"""

from __future__ import annotations

import math
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final, Literal

from nexa_ai.core.exceptions import ValidationError
from nexa_ai.knowledge.contracts import (
    FACT_POLARITY_VALUES,
    VERIFICATION_STATUS_VALUES,
    FactPolarity,
    KnowledgeEntitySpec,
    KnowledgeFactSpec,
    KnowledgeRelationSpec,
    KnowledgeScope,
    ObjectDatatype,
    VerificationStatus,
    normalize_utc_datetime,
    validate_confidence,
    validate_object_target,
)
from nexa_ai.knowledge.rules import (
    _TEMPLATE_VAR_TOKEN_RE,
    DEFAULT_FACT_VERIFICATION_STATUSES,
    AndNode,
    AssertFactConclusion,
    ComparisonNode,
    ConditionNode,
    EmitFlagConclusion,
    EntityRefTerm,
    EntityTypeNode,
    FactPatternNode,
    KnowledgeRuleSpec,
    LiteralListTerm,
    LiteralTerm,
    NotNode,
    OrNode,
    RuleFlagSeverity,
    VarTerm,
)

ConflictResolutionPolicy = Literal[
    "mark_disputed",
    "priority_wins_record_conflict",
    "reject_conflicting",
]
CONFLICT_RESOLUTION_POLICY_VALUES: Final[tuple[ConflictResolutionPolicy, ...]] = (
    "mark_disputed",
    "priority_wins_record_conflict",
    "reject_conflicting",
)

TerminationReason = Literal[
    "fixpoint",
    "proved",
    "not_proved",
    "disproved_by_conflict",
    "max_iterations",
    "max_rule_evaluations",
    "max_derived_facts",
    "max_emitted_flags",
    "max_substitutions",
    "max_recursion_depth",
    "timeout",
    "cancelled",
    "snapshot_truncated",
    "unstratifiable_negation",
]

BackwardStatus = Literal[
    "proved",
    "disproved_by_conflict",
    "not_proved",
    "truncated",
]

ConflictType = Literal["polarity_conflict", "functional_conflict"]
ConflictResolutionOutcome = Literal[
    "marked_disputed",
    "superseded_existing",
    "suppressed_candidate",
    "rejected_candidate",
    "retracted_conflicting",
    "detected_in_backward",
]

MAX_SNAPSHOT_ENTITIES_CEILING: Final[int] = 5_000
MAX_SNAPSHOT_RELATIONS_CEILING: Final[int] = 1_000
MAX_SNAPSHOT_FACTS_CEILING: Final[int] = 10_000
MAX_RULES_CEILING: Final[int] = 500
MAX_ITERATIONS_CEILING: Final[int] = 64
MAX_RULE_EVALUATIONS_CEILING: Final[int] = 10_000
MAX_DERIVED_FACTS_CEILING: Final[int] = 2_000
MAX_EMITTED_FLAGS_CEILING: Final[int] = 2_000
MAX_RECURSION_DEPTH_CEILING: Final[int] = 12
MAX_SUBSTITUTIONS_PER_RULE_CEILING: Final[int] = 2_000
MAX_TRACE_STEPS_CEILING: Final[int] = 5_000
MAX_EXECUTION_SECONDS_CEILING: Final[float] = 30.0


def _validate_bounded_int(value: int, *, minimum: int, maximum: int, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (minimum <= value <= maximum):
        raise ValidationError(
            f"{field} must be an integer between {minimum} and {maximum}.",
            details={"field": field},
        )
    return value


@dataclass(frozen=True, slots=True)
class InferenceLimits:
    """Hard resource, recursion, and execution-time bounds for deterministic inference."""

    max_snapshot_entities: int = 2_000
    max_snapshot_relations: int = 500
    max_snapshot_facts: int = 5_000
    max_rules: int = 200
    max_iterations: int = 16
    max_rule_evaluations: int = 2_000
    max_derived_facts: int = 500
    max_emitted_flags: int = 500
    max_recursion_depth: int = 6
    max_substitutions_per_rule: int = 500
    max_trace_steps: int = 1_000
    max_execution_seconds: float = 5.0

    def __post_init__(self) -> None:
        _validate_bounded_int(
            self.max_snapshot_entities,
            minimum=1,
            maximum=MAX_SNAPSHOT_ENTITIES_CEILING,
            field="max_snapshot_entities",
        )
        _validate_bounded_int(
            self.max_snapshot_relations,
            minimum=1,
            maximum=MAX_SNAPSHOT_RELATIONS_CEILING,
            field="max_snapshot_relations",
        )
        _validate_bounded_int(
            self.max_snapshot_facts,
            minimum=1,
            maximum=MAX_SNAPSHOT_FACTS_CEILING,
            field="max_snapshot_facts",
        )
        _validate_bounded_int(
            self.max_rules,
            minimum=1,
            maximum=MAX_RULES_CEILING,
            field="max_rules",
        )
        _validate_bounded_int(
            self.max_iterations,
            minimum=1,
            maximum=MAX_ITERATIONS_CEILING,
            field="max_iterations",
        )
        _validate_bounded_int(
            self.max_rule_evaluations,
            minimum=1,
            maximum=MAX_RULE_EVALUATIONS_CEILING,
            field="max_rule_evaluations",
        )
        _validate_bounded_int(
            self.max_derived_facts,
            minimum=1,
            maximum=MAX_DERIVED_FACTS_CEILING,
            field="max_derived_facts",
        )
        _validate_bounded_int(
            self.max_emitted_flags,
            minimum=1,
            maximum=MAX_EMITTED_FLAGS_CEILING,
            field="max_emitted_flags",
        )
        _validate_bounded_int(
            self.max_recursion_depth,
            minimum=1,
            maximum=MAX_RECURSION_DEPTH_CEILING,
            field="max_recursion_depth",
        )
        _validate_bounded_int(
            self.max_substitutions_per_rule,
            minimum=1,
            maximum=MAX_SUBSTITUTIONS_PER_RULE_CEILING,
            field="max_substitutions_per_rule",
        )
        _validate_bounded_int(
            self.max_trace_steps,
            minimum=1,
            maximum=MAX_TRACE_STEPS_CEILING,
            field="max_trace_steps",
        )
        if (
            isinstance(self.max_execution_seconds, bool)
            or not isinstance(self.max_execution_seconds, (int, float))
            or not math.isfinite(float(self.max_execution_seconds))
            or not (0.01 <= float(self.max_execution_seconds) <= MAX_EXECUTION_SECONDS_CEILING)
        ):
            raise ValidationError(
                f"max_execution_seconds must be a finite number between 0.01 and "
                f"{MAX_EXECUTION_SECONDS_CEILING}.",
                details={"field": "max_execution_seconds"},
            )


@dataclass(frozen=True, slots=True)
class BoundValue:
    """Typed runtime binding for a logical rule variable."""

    kind: Literal["entity", "literal"]
    entity_id: uuid.UUID | None = None
    value: str | None = None
    datatype: ObjectDatatype | None = None

    def sort_key(self) -> tuple[str, str, str]:
        if self.kind == "entity":
            return ("entity", str(self.entity_id), "")
        return ("literal", str(self.datatype or ""), str(self.value or ""))

    def render_display(self, entities: Mapping[uuid.UUID, KnowledgeEntitySpec]) -> str:
        if self.kind == "entity" and self.entity_id is not None:
            ent = entities.get(self.entity_id)
            return ent.slug if ent is not None else str(self.entity_id)
        return str(self.value or "")


@dataclass(frozen=True, slots=True)
class CanonicalFactKey:
    """Canonical deduplication and identity key for SPO facts in working memory."""

    subject_entity_id: uuid.UUID
    relation_id: uuid.UUID
    object_entity_id: uuid.UUID | None
    object_value: str | None
    object_datatype: ObjectDatatype | None
    polarity: FactPolarity

    def target_key(self) -> tuple[str, str, str]:
        if self.object_entity_id is not None:
            return ("entity", str(self.object_entity_id), "")
        return ("literal", str(self.object_datatype or ""), str(self.object_value or ""))

    def opposite_polarity(self) -> CanonicalFactKey:
        opp: FactPolarity = "negated" if self.polarity == "affirmed" else "affirmed"
        return CanonicalFactKey(
            subject_entity_id=self.subject_entity_id,
            relation_id=self.relation_id,
            object_entity_id=self.object_entity_id,
            object_value=self.object_value,
            object_datatype=self.object_datatype,
            polarity=opp,
        )

    def key_str(self) -> str:
        if self.object_entity_id is not None:
            obj_part = f"e:{self.object_entity_id}"
        else:
            obj_part = f"l:{self.object_datatype}:{self.object_value}"
        return f"{self.subject_entity_id}|{self.relation_id}|{obj_part}|{self.polarity}"


@dataclass(frozen=True, slots=True)
class KnowledgeSnapshot:
    """Immutable point-in-time slice of visible active knowledge for pure reasoning."""

    entities: tuple[KnowledgeEntitySpec, ...]
    relations: tuple[KnowledgeRelationSpec, ...]
    facts: tuple[KnowledgeFactSpec, ...]
    rules: tuple[KnowledgeRuleSpec, ...]
    truncated: bool = False
    as_of: datetime | None = None


@dataclass(frozen=True, slots=True)
class DerivedFact:
    """Deterministic derived fact with full rule and premise provenance."""

    canonical_key: str
    subject_entity_id: uuid.UUID
    relation_id: uuid.UUID
    object_entity_id: uuid.UUID | None
    object_value: str | None
    object_datatype: ObjectDatatype | None
    polarity: FactPolarity
    confidence: float
    verification_status: VerificationStatus
    derived_by_rule_id: uuid.UUID
    derived_by_rule_slug: str
    derived_by_rule_version: int
    derived_by_rule_scope: KnowledgeScope
    rule_priority: int
    rule_specificity: int
    premise_fact_ids: tuple[uuid.UUID, ...]
    premise_derived_keys: tuple[str, ...]
    derivation_depth: int
    persisted_fact_id: uuid.UUID | None = None

    def to_fact_key(self) -> CanonicalFactKey:
        return CanonicalFactKey(
            subject_entity_id=self.subject_entity_id,
            relation_id=self.relation_id,
            object_entity_id=self.object_entity_id,
            object_value=self.object_value,
            object_datatype=self.object_datatype,
            polarity=self.polarity,
        )


@dataclass(frozen=True, slots=True)
class EmittedFlag:
    """Deterministic advisory/policy flag emitted by a matched rule."""

    rule_id: uuid.UUID
    rule_slug: str
    rule_version: int
    flag_code: str
    target_entity_id: uuid.UUID
    severity: RuleFlagSeverity
    message: str
    premise_fact_ids: tuple[uuid.UUID, ...]
    premise_derived_keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InferenceConflict:
    """Explicit record of a conflict detected during forward or backward chaining."""

    conflict_type: ConflictType
    resolution: ConflictResolutionOutcome
    subject_entity_id: uuid.UUID
    relation_id: uuid.UUID
    candidate_key: str
    existing_key: str
    candidate_rule_id: uuid.UUID | None
    existing_fact_id: uuid.UUID | None
    existing_rule_id: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class TraceStep:
    """Deterministic explanation record for a single rule evaluation."""

    iteration: int
    stratum: int
    rule_id: uuid.UUID
    rule_slug: str
    rule_version: int
    rule_scope: KnowledgeScope
    priority: int
    specificity: int
    matched: bool
    match_count: int
    bindings: tuple[tuple[tuple[str, str], ...], ...]
    premise_fact_ids: tuple[uuid.UUID, ...]
    derived_keys: tuple[str, ...]
    emitted_flags: tuple[str, ...]
    skipped_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InferenceStats:
    """Execution statistics for an inference run."""

    iterations: int
    strata_evaluated: int
    rules_loaded: int
    rule_evaluations: int
    facts_loaded: int
    facts_derived: int
    flags_emitted: int
    conflicts_detected: int
    snapshot_truncated: bool
    trace_truncated: bool


@dataclass(frozen=True, slots=True)
class ReasoningTrace:
    """Deterministic, tenant-isolated explanation trace (no random IDs or timestamps)."""

    mode: Literal["forward", "backward"]
    conflict_policy: ConflictResolutionPolicy
    termination_reason: TerminationReason
    limits: InferenceLimits
    stats: InferenceStats
    steps: tuple[TraceStep, ...]
    conflicts: tuple[InferenceConflict, ...]


@dataclass(frozen=True, slots=True)
class ForwardChainResult:
    """Complete immutable output of a deterministic forward-chaining run."""

    derived_facts: tuple[DerivedFact, ...]
    emitted_flags: tuple[EmittedFlag, ...]
    conflicts: tuple[InferenceConflict, ...]
    termination_reason: TerminationReason
    complete: bool
    truncated: bool
    trace: ReasoningTrace


@dataclass(frozen=True, slots=True)
class BackwardChainQuery:
    """Validated target fact query for bounded backward-chaining proof search."""

    subject_entity_id: uuid.UUID
    relation_id: uuid.UUID
    object_entity_id: uuid.UUID | None = None
    object_value: str | None = None
    object_datatype: ObjectDatatype | None = None
    polarity: FactPolarity = "affirmed"
    min_confidence: float | None = None
    verification_statuses: tuple[VerificationStatus, ...] = DEFAULT_FACT_VERIFICATION_STATUSES
    as_of: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.subject_entity_id, uuid.UUID):
            raise ValidationError(
                "subject_entity_id must be a UUID.",
                details={"field": "subject_entity_id"},
            )
        if not isinstance(self.relation_id, uuid.UUID):
            raise ValidationError(
                "relation_id must be a UUID.",
                details={"field": "relation_id"},
            )
        clean_obj_id, clean_obj_val, clean_obj_dt = validate_object_target(
            object_entity_id=self.object_entity_id,
            object_value=self.object_value,
            object_datatype=self.object_datatype,
        )
        if self.polarity not in FACT_POLARITY_VALUES:
            raise ValidationError(
                "Unsupported polarity in BackwardChainQuery.",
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
        dedup: list[VerificationStatus] = []
        seen: set[VerificationStatus] = set()
        for status in self.verification_statuses:
            if status not in VERIFICATION_STATUS_VALUES:
                raise ValidationError(
                    "Unsupported verification_status.",
                    details={"field": "verification_statuses"},
                )
            if status not in seen:
                seen.add(status)
                dedup.append(status)
        norm_as_of = normalize_utc_datetime(self.as_of, field="as_of")
        object.__setattr__(self, "object_entity_id", clean_obj_id)
        object.__setattr__(self, "object_value", clean_obj_val)
        object.__setattr__(self, "object_datatype", clean_obj_dt)
        object.__setattr__(self, "min_confidence", clean_conf)
        object.__setattr__(self, "verification_statuses", tuple(dedup))
        object.__setattr__(self, "as_of", norm_as_of)

    def to_fact_key(self) -> CanonicalFactKey:
        return CanonicalFactKey(
            subject_entity_id=self.subject_entity_id,
            relation_id=self.relation_id,
            object_entity_id=self.object_entity_id,
            object_value=self.object_value,
            object_datatype=self.object_datatype,
            polarity=self.polarity,
        )


@dataclass(frozen=True, slots=True)
class ProofNode:
    """Recursive explanation tree node for a backward-chaining proof."""

    kind: Literal["fact", "rule"]
    fact_key: str
    fact_id: uuid.UUID | None = None
    rule_id: uuid.UUID | None = None
    rule_slug: str | None = None
    rule_version: int | None = None
    confidence: float = 1.0
    bindings: tuple[tuple[str, str], ...] = ()
    children: tuple[ProofNode, ...] = ()


@dataclass(frozen=True, slots=True)
class BackwardChainResult:
    """Complete immutable output of a bounded backward-chaining query."""

    proved: bool
    status: BackwardStatus
    confidence: float | None
    proof_tree: ProofNode | None
    supporting_fact_ids: tuple[uuid.UUID, ...]
    conflicts: tuple[InferenceConflict, ...]
    termination_reason: TerminationReason
    complete: bool
    truncated: bool
    trace: ReasoningTrace


# ------------------------------------------------------------------------------
# Internal Working Memory & Resolution Helpers
# ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _WMFact:
    """Uniform working-memory entry representing either a base KB fact or derived fact."""

    key: CanonicalFactKey
    key_str: str
    confidence: float
    verification_status: VerificationStatus
    is_base: bool
    base_fact_id: uuid.UUID | None = None
    derived: DerivedFact | None = None


@dataclass(frozen=True, slots=True)
class _MatchEnv:
    """Candidate variable substitution with accumulated proof premises."""

    bindings: dict[str, BoundValue]
    premise_fact_ids: frozenset[uuid.UUID]
    premise_derived_keys: frozenset[str]
    premise_confidences: tuple[float, ...]
    max_premise_depth: int


def _rule_sort_key(rule: KnowledgeRuleSpec) -> tuple[int, int, int, str]:
    scope_rank = 0 if rule.scope == "system" else 1
    return (-rule.priority, -rule.specificity, scope_rank, str(rule.id))


def _invert_uuid_str(raw: str) -> tuple[int, ...]:
    return tuple(-ord(ch) for ch in raw)


def _fact_precedence_key(fact: _WMFact) -> tuple[Any, ...]:
    """Total deterministic precedence order (larger tuple = higher precedence)."""
    if fact.is_base:
        tier = 3 if fact.verification_status == "verified" else 2
        return (tier, 0, 0, 0, _invert_uuid_str(str(fact.base_fact_id or "")))
    assert fact.derived is not None
    scope_rank = 1 if fact.derived.derived_by_rule_scope == "system" else 0
    return (
        1,
        fact.derived.rule_priority,
        fact.derived.rule_specificity,
        scope_rank,
        _invert_uuid_str(str(fact.derived.derived_by_rule_id)),
    )


class _ScopeResolver:
    """Deterministic Phase 4.1a scope resolver for entity and relation slugs."""

    def __init__(self, snapshot: KnowledgeSnapshot) -> None:
        self.entities_by_id: dict[uuid.UUID, KnowledgeEntitySpec] = {
            e.id: e for e in snapshot.entities if e.status == "active"
        }
        self.relations_by_id: dict[uuid.UUID, KnowledgeRelationSpec] = {
            r.id: r for r in snapshot.relations if r.status == "active"
        }
        self._sys_entities: dict[str, KnowledgeEntitySpec] = {}
        self._user_entities: dict[str, KnowledgeEntitySpec] = {}
        for ent in sorted(self.entities_by_id.values(), key=lambda e: str(e.id)):
            if ent.scope == "system":
                self._sys_entities[ent.slug] = ent
            else:
                self._user_entities[ent.slug] = ent

        self._sys_relations: dict[str, KnowledgeRelationSpec] = {}
        self._user_relations: dict[str, KnowledgeRelationSpec] = {}
        for rel in sorted(self.relations_by_id.values(), key=lambda r: str(r.id)):
            if rel.scope == "system":
                self._sys_relations[rel.slug] = rel
            else:
                self._user_relations[rel.slug] = rel

    def resolve_entity(
        self,
        slug: str,
        *,
        explicit_scope: KnowledgeScope | None,
        rule_scope: KnowledgeScope,
    ) -> KnowledgeEntitySpec | None:
        if rule_scope == "system":
            if explicit_scope == "user":
                return None
            return self._sys_entities.get(slug)
        if explicit_scope == "system":
            return self._sys_entities.get(slug)
        if explicit_scope == "user":
            return self._user_entities.get(slug)
        # User-overrides-system precedence for unqualified references in user rules.
        return self._user_entities.get(slug) or self._sys_entities.get(slug)

    def resolve_relation(
        self,
        slug: str,
        *,
        explicit_scope: KnowledgeScope | None,
        rule_scope: KnowledgeScope,
    ) -> KnowledgeRelationSpec | None:
        if rule_scope == "system":
            if explicit_scope == "user":
                return None
            return self._sys_relations.get(slug)
        if explicit_scope == "system":
            return self._sys_relations.get(slug)
        if explicit_scope == "user":
            return self._user_relations.get(slug)
        return self._user_relations.get(slug) or self._sys_relations.get(slug)


class _WorkingMemory:
    """Indexed in-memory store for base and derived facts with cascading retraction."""

    def __init__(self, snapshot: KnowledgeSnapshot, resolver: _ScopeResolver) -> None:
        self.resolver = resolver
        self.entities_by_type: dict[str, list[KnowledgeEntitySpec]] = defaultdict(list)
        for ent in sorted(resolver.entities_by_id.values(), key=lambda e: str(e.id)):
            self.entities_by_type[ent.entity_type].append(ent)

        self._facts_by_key: dict[str, _WMFact] = {}
        self._base_key_by_fact_id: dict[uuid.UUID, str] = {}
        self._by_relation: dict[uuid.UUID, list[str]] = defaultdict(list)
        self._by_subject_relation: dict[tuple[uuid.UUID, uuid.UUID], list[str]] = defaultdict(list)
        self._by_object_relation: dict[tuple[uuid.UUID, uuid.UUID], list[str]] = defaultdict(list)

        # Load base KB facts deterministically.
        for fact in sorted(snapshot.facts, key=lambda f: (f.created_at, str(f.id))):
            if fact.status != "active" or fact.verification_status == "deprecated":
                continue
            if fact.subject_entity_id not in resolver.entities_by_id:
                continue
            if fact.relation_id not in resolver.relations_by_id:
                continue
            if (
                fact.object_entity_id is not None
                and fact.object_entity_id not in resolver.entities_by_id
            ):
                continue
            key = CanonicalFactKey(
                subject_entity_id=fact.subject_entity_id,
                relation_id=fact.relation_id,
                object_entity_id=fact.object_entity_id,
                object_value=fact.object_value,
                object_datatype=fact.object_datatype,
                polarity=fact.polarity,
            )
            key_str = key.key_str()
            entry = _WMFact(
                key=key,
                key_str=key_str,
                confidence=fact.confidence,
                verification_status=fact.verification_status,
                is_base=True,
                base_fact_id=fact.id,
            )
            existing = self._facts_by_key.get(key_str)
            if existing is None or _fact_precedence_key(entry) > _fact_precedence_key(existing):
                if existing is None:
                    self._index_key(key, key_str)
                self._facts_by_key[key_str] = entry
            self._base_key_by_fact_id[fact.id] = key_str

    def _index_key(self, key: CanonicalFactKey, key_str: str) -> None:
        self._by_relation[key.relation_id].append(key_str)
        self._by_subject_relation[(key.subject_entity_id, key.relation_id)].append(key_str)
        if key.object_entity_id is not None:
            self._by_object_relation[(key.object_entity_id, key.relation_id)].append(key_str)

    def _unindex_key(self, key: CanonicalFactKey, key_str: str) -> None:
        rel_list = self._by_relation.get(key.relation_id)
        if rel_list and key_str in rel_list:
            rel_list.remove(key_str)
        sr_list = self._by_subject_relation.get((key.subject_entity_id, key.relation_id))
        if sr_list and key_str in sr_list:
            sr_list.remove(key_str)
        if key.object_entity_id is not None:
            or_list = self._by_object_relation.get((key.object_entity_id, key.relation_id))
            if or_list and key_str in or_list:
                or_list.remove(key_str)

    def get(self, key_str: str) -> _WMFact | None:
        return self._facts_by_key.get(key_str)

    def key_for_base_fact_id(self, fact_id: uuid.UUID) -> str:
        return self._base_key_by_fact_id.get(fact_id, f"fact:{fact_id}")

    def put_derived(self, derived: DerivedFact) -> None:
        key = derived.to_fact_key()
        key_str = derived.canonical_key
        entry = _WMFact(
            key=key,
            key_str=key_str,
            confidence=derived.confidence,
            verification_status=derived.verification_status,
            is_base=False,
            derived=derived,
        )
        if key_str not in self._facts_by_key:
            self._index_key(key, key_str)
        self._facts_by_key[key_str] = entry

    def demote_derived_to_disputed(self, key_str: str) -> tuple[bool, set[str]]:
        """Demote a derived fact to ``disputed`` and retract downstream dependents."""
        entry = self._facts_by_key.get(key_str)
        if entry is None or entry.is_base or entry.derived is None:
            return False, set()
        if entry.verification_status == "disputed":
            return False, set()
        d = entry.derived
        demoted = DerivedFact(
            canonical_key=d.canonical_key,
            subject_entity_id=d.subject_entity_id,
            relation_id=d.relation_id,
            object_entity_id=d.object_entity_id,
            object_value=d.object_value,
            object_datatype=d.object_datatype,
            polarity=d.polarity,
            confidence=d.confidence,
            verification_status="disputed",
            derived_by_rule_id=d.derived_by_rule_id,
            derived_by_rule_slug=d.derived_by_rule_slug,
            derived_by_rule_version=d.derived_by_rule_version,
            derived_by_rule_scope=d.derived_by_rule_scope,
            rule_priority=d.rule_priority,
            rule_specificity=d.rule_specificity,
            premise_fact_ids=d.premise_fact_ids,
            premise_derived_keys=d.premise_derived_keys,
            derivation_depth=d.derivation_depth,
            persisted_fact_id=d.persisted_fact_id,
        )
        self._facts_by_key[key_str] = _WMFact(
            key=entry.key,
            key_str=key_str,
            confidence=demoted.confidence,
            verification_status="disputed",
            is_base=False,
            derived=demoted,
        )
        retracted = self._retract_dependents_of({key_str})
        return True, retracted

    def remove_derived_cascade(self, key_str: str) -> set[str]:
        """Remove a derived fact and recursively retract all dependent derived facts."""
        entry = self._facts_by_key.get(key_str)
        if entry is None or entry.is_base:
            return set()
        removed = {key_str}
        self._unindex_key(entry.key, key_str)
        del self._facts_by_key[key_str]
        removed.update(self._retract_dependents_of({key_str}))
        return removed

    def _retract_dependents_of(self, invalidated_keys: set[str]) -> set[str]:
        retracted: set[str] = set()
        frontier = set(invalidated_keys)
        while frontier:
            next_frontier: set[str] = set()
            for key_str, entry in list(self._facts_by_key.items()):
                if entry.is_base or entry.derived is None:
                    continue
                if any(pk in frontier for pk in entry.derived.premise_derived_keys):
                    self._unindex_key(entry.key, key_str)
                    del self._facts_by_key[key_str]
                    retracted.add(key_str)
                    next_frontier.add(key_str)
            frontier = next_frontier
        return retracted

    def query_facts(
        self,
        *,
        relation_id: uuid.UUID,
        subject_entity_id: uuid.UUID | None = None,
        object_entity_id: uuid.UUID | None = None,
        polarity: FactPolarity | None = None,
        verification_statuses: Sequence[VerificationStatus] | None = None,
        min_confidence: float | None = None,
    ) -> list[_WMFact]:
        if subject_entity_id is not None:
            keys = self._by_subject_relation.get((subject_entity_id, relation_id), ())
        elif object_entity_id is not None:
            keys = self._by_object_relation.get((object_entity_id, relation_id), ())
        else:
            keys = self._by_relation.get(relation_id, ())

        allowed_statuses = set(verification_statuses) if verification_statuses is not None else None
        matched: list[_WMFact] = []
        for key_str in keys:
            entry = self._facts_by_key.get(key_str)
            if entry is None:
                continue
            if subject_entity_id is not None and entry.key.subject_entity_id != subject_entity_id:
                continue
            if object_entity_id is not None and entry.key.object_entity_id != object_entity_id:
                continue
            if polarity is not None and entry.key.polarity != polarity:
                continue
            if allowed_statuses is not None and entry.verification_status not in allowed_statuses:
                continue
            if min_confidence is not None and entry.confidence < min_confidence:
                continue
            matched.append(entry)
        matched.sort(key=lambda item: item.key_str)
        return matched

    def get_functional_conflict_items(
        self,
        subject_entity_id: uuid.UUID,
        relation_id: uuid.UUID,
    ) -> list[_WMFact]:
        """Return conflicting active base facts on a functional relation, if any."""
        rel = self.resolver.relations_by_id.get(relation_id)
        if rel is None or not rel.is_functional:
            return []
        keys = self._by_subject_relation.get((subject_entity_id, relation_id), ())
        base_entries: list[_WMFact] = []
        distinct_affirmed_targets: set[tuple[Any, ...]] = set()
        has_disputed = False
        for key_str in keys:
            entry = self._facts_by_key.get(key_str)
            if entry is None or not entry.is_base or entry.verification_status == "deprecated":
                continue
            base_entries.append(entry)
            if entry.verification_status == "disputed":
                has_disputed = True
            if entry.key.polarity == "affirmed":
                distinct_affirmed_targets.add(entry.key.target_key())
        if has_disputed or len(distinct_affirmed_targets) > 1:
            base_entries.sort(key=lambda item: item.key_str)
            return base_entries
        return []

    def get_all_functional_conflicts_for_relation(
        self,
        relation_id: uuid.UUID,
        *,
        subject_entity_id: uuid.UUID | None = None,
    ) -> list[list[_WMFact]]:
        """Return conflict groups for active base facts on a functional relation."""
        rel = self.resolver.relations_by_id.get(relation_id)
        if rel is None or not rel.is_functional:
            return []
        if subject_entity_id is not None:
            grp = self.get_functional_conflict_items(subject_entity_id, relation_id)
            return [grp] if grp else []
        seen_subjs: set[uuid.UUID] = set()
        groups: list[list[_WMFact]] = []
        for key_str in self._by_relation.get(relation_id, ()):
            entry = self._facts_by_key.get(key_str)
            if entry is None or not entry.is_base:
                continue
            sid = entry.key.subject_entity_id
            if sid in seen_subjs:
                continue
            seen_subjs.add(sid)
            grp = self.get_functional_conflict_items(sid, relation_id)
            if grp:
                groups.append(grp)
        return groups

    def find_conflicts(
        self,
        candidate_key: CanonicalFactKey,
        relation: KnowledgeRelationSpec,
    ) -> list[tuple[ConflictType, _WMFact]]:
        conflicts: list[tuple[ConflictType, _WMFact]] = []
        same_sr = self._by_subject_relation.get(
            (candidate_key.subject_entity_id, candidate_key.relation_id),
            (),
        )
        cand_target = candidate_key.target_key()
        for key_str in same_sr:
            existing = self._facts_by_key.get(key_str)
            if existing is None or existing.verification_status == "deprecated":
                continue
            same_target = existing.key.target_key() == cand_target
            if same_target and existing.key.polarity != candidate_key.polarity:
                conflicts.append(("polarity_conflict", existing))
            elif (
                relation.is_functional
                and candidate_key.polarity == "affirmed"
                and existing.key.polarity == "affirmed"
                and not same_target
            ):
                conflicts.append(("functional_conflict", existing))
        conflicts.sort(key=lambda pair: (pair[0], pair[1].key_str))
        return conflicts

    def would_create_cycle(
        self,
        *,
        subject_entity_id: uuid.UUID,
        object_entity_id: uuid.UUID,
        relation_id: uuid.UUID,
        max_hops: int = 128,
    ) -> bool:
        """Bounded BFS checking whether ``subject_entity_id`` is reachable from ``object``."""
        if subject_entity_id == object_entity_id:
            return True
        visited: set[uuid.UUID] = {object_entity_id}
        queue: deque[uuid.UUID] = deque([object_entity_id])
        steps = 0
        while queue and steps < max_hops:
            current = queue.popleft()
            steps += 1
            for key_str in self._by_subject_relation.get((current, relation_id), ()):
                entry = self._facts_by_key.get(key_str)
                if (
                    entry is None
                    or entry.key.polarity != "affirmed"
                    or entry.key.object_entity_id is None
                ):
                    continue
                nxt = entry.key.object_entity_id
                if nxt == subject_entity_id:
                    return True
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        return False

    def derived_facts_sorted(self) -> tuple[DerivedFact, ...]:
        items = [
            entry.derived
            for entry in self._facts_by_key.values()
            if not entry.is_base and entry.derived is not None
        ]
        items.sort(key=lambda d: d.canonical_key)
        return tuple(items)


# ------------------------------------------------------------------------------
# Typed Comparison & Template Rendering
# ------------------------------------------------------------------------------


def _parse_comparable_value(val: str, datatype: ObjectDatatype) -> Any:
    if datatype == "number":
        try:
            dec = Decimal(val)
        except InvalidOperation:
            return None
        if not dec.is_finite():
            return None
        return dec
    if datatype == "datetime":
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            return normalize_utc_datetime(dt, field="value")
        except (ValueError, ValidationError):
            return None
    if datatype == "boolean":
        low = val.strip().lower()
        return low == "true" if low in ("true", "false") else None
    if datatype == "string":
        return val
    return None


def _evaluate_comparison(node: ComparisonNode, bindings: Mapping[str, BoundValue]) -> bool:
    def _resolve_operand(term: VarTerm | LiteralTerm) -> BoundValue | None:
        if isinstance(term, VarTerm):
            return bindings.get(term.name)
        return BoundValue(kind="literal", value=term.value, datatype=term.datatype)

    left_val = _resolve_operand(node.left)
    if left_val is None:
        return False

    if node.operator in ("in", "not_in"):
        assert isinstance(node.right, LiteralListTerm)
        if left_val.kind != "literal" or left_val.datatype != node.right.datatype:
            return False
        assert left_val.value is not None and left_val.datatype is not None
        parsed_left = _parse_comparable_value(left_val.value, left_val.datatype)
        if parsed_left is None:
            return False
        parsed_items = [
            _parse_comparable_value(item, node.right.datatype) for item in node.right.values
        ]
        in_list = any(item is not None and parsed_left == item for item in parsed_items)
        return in_list if node.operator == "in" else not in_list

    assert isinstance(node.right, (VarTerm, LiteralTerm))
    right_val = _resolve_operand(node.right)
    if right_val is None:
        return False

    if left_val.kind == "entity" or right_val.kind == "entity":
        if left_val.kind != right_val.kind:
            return False
        if node.operator == "eq":
            return left_val.entity_id == right_val.entity_id
        if node.operator == "ne":
            return left_val.entity_id != right_val.entity_id
        return False

    if left_val.datatype != right_val.datatype or left_val.datatype is None:
        return False
    assert left_val.value is not None and right_val.value is not None
    if left_val.datatype == "json":
        return False

    if node.operator in ("contains", "starts_with"):
        if left_val.datatype != "string":
            return False
        if node.operator == "contains":
            return right_val.value in left_val.value
        return left_val.value.startswith(right_val.value)

    lhs = _parse_comparable_value(left_val.value, left_val.datatype)
    rhs = _parse_comparable_value(right_val.value, left_val.datatype)
    if lhs is None or rhs is None:
        return False

    if node.operator in ("gt", "gte", "lt", "lte") and left_val.datatype not in (
        "number",
        "datetime",
        "string",
    ):
        return False
    if node.operator == "eq":
        return bool(lhs == rhs)
    if node.operator == "ne":
        return bool(lhs != rhs)
    if node.operator == "gt":
        return bool(lhs > rhs)
    if node.operator == "gte":
        return bool(lhs >= rhs)
    if node.operator == "lt":
        return bool(lhs < rhs)
    if node.operator == "lte":
        return bool(lhs <= rhs)
    return False


def _render_message_template(
    template: str,
    bindings: Mapping[str, BoundValue],
    entities: Mapping[uuid.UUID, KnowledgeEntitySpec],
) -> str:
    if not template:
        return ""

    def _replace(match: Any) -> str:
        token = str(match.group(0))
        bound = bindings.get(token)
        if bound is None:
            return token
        return bound.render_display(entities)

    return _TEMPLATE_VAR_TOKEN_RE.sub(_replace, template)


def _compute_derived_confidence(
    conclusion: AssertFactConclusion,
    premise_confidences: Sequence[float],
) -> float:
    base = float(conclusion.confidence_value)
    if conclusion.confidence_mode == "fixed" or not premise_confidences:
        raw = base
    elif conclusion.confidence_mode == "min_premise":
        raw = min(premise_confidences) * base
    else:
        acc = 1.0
        for conf in premise_confidences:
            acc *= conf
        raw = acc * base
    clamped = min(max(raw, 1e-6), 1.0)
    return round(clamped, 6)


# ------------------------------------------------------------------------------
# Datalog Stratification Analysis (Safe Negation)
# ------------------------------------------------------------------------------

_PredKey = tuple[str, str]  # ("id", str(rel_id)) or ("slug", scope:slug)


def _predicate_key_for_relation(
    *,
    relation_slug: str,
    relation_scope: KnowledgeScope | None,
    rule_scope: KnowledgeScope,
    resolver: _ScopeResolver,
) -> _PredKey:
    rel = resolver.resolve_relation(
        relation_slug,
        explicit_scope=relation_scope,
        rule_scope=rule_scope,
    )
    if rel is not None:
        return ("id", str(rel.id))
    return ("slug", f"{relation_scope or rule_scope}:{relation_slug}")


def _collect_body_predicates(
    node: ConditionNode,
    *,
    rule_scope: KnowledgeScope,
    resolver: _ScopeResolver,
    in_negation: bool,
    pos_out: set[_PredKey],
    neg_out: set[_PredKey],
) -> None:
    if isinstance(node, FactPatternNode):
        pred = _predicate_key_for_relation(
            relation_slug=node.relation_slug,
            relation_scope=node.relation_scope,
            rule_scope=rule_scope,
            resolver=resolver,
        )
        if in_negation:
            neg_out.add(pred)
        else:
            pos_out.add(pred)
        return
    if isinstance(node, NotNode):
        _collect_body_predicates(
            node.child,
            rule_scope=rule_scope,
            resolver=resolver,
            in_negation=not in_negation,
            pos_out=pos_out,
            neg_out=neg_out,
        )
        return
    if isinstance(node, (AndNode, OrNode)):
        for child in node.children:
            _collect_body_predicates(
                child,
                rule_scope=rule_scope,
                resolver=resolver,
                in_negation=in_negation,
                pos_out=pos_out,
                neg_out=neg_out,
            )


def _node_contains_negation(node: ConditionNode) -> bool:
    if isinstance(node, NotNode):
        return True
    if isinstance(node, (AndNode, OrNode)):
        return any(_node_contains_negation(c) for c in node.children)
    return False


def _stratify_rules(
    rules: Sequence[KnowledgeRuleSpec],
    resolver: _ScopeResolver,
) -> tuple[dict[int, list[KnowledgeRuleSpec]] | None, list[uuid.UUID]]:
    """Compute Datalog strata so negated predicates reach fixpoint before negation runs.

    Returns ``(strata_map, [])`` when stratifiable, or ``(None, cyclic_rule_ids)`` when
    a negative dependency cycle makes stratification impossible.
    """
    predicates: set[_PredKey] = set()
    # Directed edges: body_pred -> head_pred with weight 0 (positive) or 1 (negative).
    edges: list[tuple[_PredKey, _PredKey, int, uuid.UUID]] = []
    rule_pos_preds: dict[uuid.UUID, set[_PredKey]] = {}
    rule_neg_preds: dict[uuid.UUID, set[_PredKey]] = {}
    rule_head_preds: dict[uuid.UUID, set[_PredKey]] = {}

    for rule in rules:
        pos_body: set[_PredKey] = set()
        neg_body: set[_PredKey] = set()
        _collect_body_predicates(
            rule.condition,
            rule_scope=rule.scope,
            resolver=resolver,
            in_negation=False,
            pos_out=pos_body,
            neg_out=neg_body,
        )
        heads: set[_PredKey] = set()
        for concl in rule.conclusions:
            if isinstance(concl, AssertFactConclusion):
                heads.add(
                    _predicate_key_for_relation(
                        relation_slug=concl.relation_slug,
                        relation_scope=concl.relation_scope,
                        rule_scope=rule.scope,
                        resolver=resolver,
                    )
                )
        rule_pos_preds[rule.id] = pos_body
        rule_neg_preds[rule.id] = neg_body
        rule_head_preds[rule.id] = heads
        predicates.update(pos_body)
        predicates.update(neg_body)
        predicates.update(heads)
        for head in heads:
            for pb in pos_body:
                edges.append((pb, head, 0, rule.id))
            for nb in neg_body:
                edges.append((nb, head, 1, rule.id))

    stratum_of_pred: dict[_PredKey, int] = {pred: 0 for pred in predicates}
    max_allowed = max(len(predicates), 1)
    for _ in range(max_allowed + 1):
        updated = False
        for src, dst, weight, _rid in edges:
            candidate = stratum_of_pred[src] + weight
            if candidate > stratum_of_pred[dst]:
                stratum_of_pred[dst] = candidate
                updated = True
                if candidate > max_allowed:
                    cyclic = sorted(
                        {rid for _, _, w, rid in edges if w == 1},
                        key=str,
                    )
                    return None, cyclic
        if not updated:
            break

    strata: dict[int, list[KnowledgeRuleSpec]] = defaultdict(list)
    for rule in sorted(rules, key=_rule_sort_key):
        heads = rule_head_preds[rule.id]
        pos_body = rule_pos_preds[rule.id]
        negs = rule_neg_preds[rule.id]
        level = 0
        for head in heads:
            level = max(level, stratum_of_pred[head])
        for pb in pos_body:
            level = max(level, stratum_of_pred[pb])
        for nb in negs:
            level = max(level, stratum_of_pred[nb] + 1)
        strata[level].append(rule)

    return dict(sorted(strata.items())), []


# ------------------------------------------------------------------------------
# Condition Evaluator (Forward Chaining)
# ------------------------------------------------------------------------------


def _env_sort_key(env: _MatchEnv) -> tuple[Any, ...]:
    bound_tuple = tuple(
        (var, env.bindings[var].sort_key()) for var in sorted(env.bindings.keys())
    )
    fact_tuple = tuple(sorted(str(fid) for fid in env.premise_fact_ids))
    derived_tuple = tuple(sorted(env.premise_derived_keys))
    return (bound_tuple, fact_tuple, derived_tuple)


class _ConditionEvaluator:
    """Deterministic evaluator for Phase 4.1a condition ASTs against working memory."""

    def __init__(
        self,
        *,
        wm: _WorkingMemory,
        snapshot_truncated: bool,
        max_substitutions: int,
    ) -> None:
        self._wm = wm
        self._snapshot_truncated = snapshot_truncated
        self._max_substitutions = max_substitutions

    def evaluate(
        self,
        node: ConditionNode,
        *,
        rule_scope: KnowledgeScope,
        initial_env: _MatchEnv | None = None,
        rule_id: uuid.UUID | None = None,
        conflicts_out: list[InferenceConflict] | None = None,
    ) -> tuple[list[_MatchEnv], list[str], bool]:
        """Return ``(matches, skipped_reasons, truncated_substitutions)``."""
        start = (
            initial_env
            if initial_env is not None
            else _MatchEnv(
                bindings={},
                premise_fact_ids=frozenset(),
                premise_derived_keys=frozenset(),
                premise_confidences=(),
                max_premise_depth=0,
            )
        )
        skipped: list[str] = []
        trunc_flag = [False]
        results = self._eval_node(
            node,
            envs=[start],
            rule_scope=rule_scope,
            skipped=skipped,
            trunc_flag=trunc_flag,
            rule_id=rule_id,
            conflicts_out=conflicts_out,
        )
        results.sort(key=_env_sort_key)
        dedup_skipped = list(dict.fromkeys(skipped))
        return results, dedup_skipped, trunc_flag[0]

    def _eval_node(
        self,
        node: ConditionNode,
        *,
        envs: list[_MatchEnv],
        rule_scope: KnowledgeScope,
        skipped: list[str],
        trunc_flag: list[bool],
        rule_id: uuid.UUID | None = None,
        conflicts_out: list[InferenceConflict] | None = None,
    ) -> list[_MatchEnv]:
        if not envs:
            return []
        if isinstance(node, FactPatternNode):
            return self._eval_fact_pattern(
                node,
                envs=envs,
                rule_scope=rule_scope,
                skipped=skipped,
                trunc_flag=trunc_flag,
                rule_id=rule_id,
                conflicts_out=conflicts_out,
            )
        if isinstance(node, EntityTypeNode):
            return self._eval_entity_type(
                node,
                envs=envs,
                rule_scope=rule_scope,
                skipped=skipped,
                trunc_flag=trunc_flag,
            )
        if isinstance(node, ComparisonNode):
            return [env for env in envs if _evaluate_comparison(node, env.bindings)]
        if isinstance(node, NotNode):
            if self._snapshot_truncated:
                skipped.append("negation_blocked_by_truncated_snapshot")
                return []
            out: list[_MatchEnv] = []
            for env in envs:
                sub_trunc = [False]
                sub_skipped: list[str] = []
                sub_matches = self._eval_node(
                    node.child,
                    envs=[env],
                    rule_scope=rule_scope,
                    skipped=sub_skipped,
                    trunc_flag=sub_trunc,
                    rule_id=rule_id,
                    conflicts_out=conflicts_out,
                )
                conflicting_skips = [s for s in sub_skipped if s.startswith("conflicting_premise:")]
                if conflicting_skips:
                    skipped.extend(conflicting_skips)
                    continue
                if sub_trunc[0]:
                    trunc_flag[0] = True
                    skipped.append("negation_blocked_by_substitution_limit")
                    continue
                if not sub_matches:
                    out.append(env)
            return out
        if isinstance(node, AndNode):
            # Evaluate positive binders before guards (Comparison / Not) so order-independent
            # Phase 4.1a conjunctions always bind variables before filtering.
            positive = [c for c in node.children if not isinstance(c, (ComparisonNode, NotNode))]
            guards = [c for c in node.children if isinstance(c, (ComparisonNode, NotNode))]
            current = envs
            for child in positive:
                current = self._eval_node(
                    child,
                    envs=current,
                    rule_scope=rule_scope,
                    skipped=skipped,
                    trunc_flag=trunc_flag,
                    rule_id=rule_id,
                    conflicts_out=conflicts_out,
                )
                if not current:
                    return []
            for guard in guards:
                current = self._eval_node(
                    guard,
                    envs=current,
                    rule_scope=rule_scope,
                    skipped=skipped,
                    trunc_flag=trunc_flag,
                    rule_id=rule_id,
                    conflicts_out=conflicts_out,
                )
                if not current:
                    return []
            return current

        # OrNode: evaluate each branch independently and union deterministically.
        combined: list[_MatchEnv] = []
        seen_keys: set[tuple[Any, ...]] = set()
        for branch in node.children:
            branch_matches = self._eval_node(
                branch,
                envs=envs,
                rule_scope=rule_scope,
                skipped=skipped,
                trunc_flag=trunc_flag,
                rule_id=rule_id,
                conflicts_out=conflicts_out,
            )
            for item in branch_matches:
                ek = _env_sort_key(item)
                if ek in seen_keys:
                    continue
                if len(combined) >= self._max_substitutions:
                    trunc_flag[0] = True
                    return combined
                seen_keys.add(ek)
                combined.append(item)
        return combined

    def _eval_entity_type(
        self,
        node: EntityTypeNode,
        *,
        envs: list[_MatchEnv],
        rule_scope: KnowledgeScope,
        skipped: list[str],
        trunc_flag: list[bool],
    ) -> list[_MatchEnv]:
        out: list[_MatchEnv] = []
        if isinstance(node.entity, EntityRefTerm):
            ent = self._wm.resolver.resolve_entity(
                node.entity.entity_slug,
                explicit_scope=node.entity.scope,
                rule_scope=rule_scope,
            )
            if ent is None:
                skipped.append(f"unresolved_entity:{node.entity.entity_slug}")
                return []
            if ent.entity_type != node.entity_type:
                return []
            return list(envs)

        var_name = node.entity.name
        candidates = self._wm.entities_by_type.get(node.entity_type, ())
        for env in envs:
            existing = env.bindings.get(var_name)
            if existing is not None:
                if existing.kind == "entity" and existing.entity_id is not None:
                    ent = self._wm.resolver.entities_by_id.get(existing.entity_id)
                    if ent is not None and ent.entity_type == node.entity_type:
                        out.append(env)
                continue
            for ent in candidates:
                if len(out) >= self._max_substitutions:
                    trunc_flag[0] = True
                    return out
                new_bindings = dict(env.bindings)
                new_bindings[var_name] = BoundValue(kind="entity", entity_id=ent.id)
                out.append(
                    _MatchEnv(
                        bindings=new_bindings,
                        premise_fact_ids=env.premise_fact_ids,
                        premise_derived_keys=env.premise_derived_keys,
                        premise_confidences=env.premise_confidences,
                        max_premise_depth=env.max_premise_depth,
                    )
                )
        return out

    def _eval_fact_pattern(
        self,
        node: FactPatternNode,
        *,
        envs: list[_MatchEnv],
        rule_scope: KnowledgeScope,
        skipped: list[str],
        trunc_flag: list[bool],
        rule_id: uuid.UUID | None = None,
        conflicts_out: list[InferenceConflict] | None = None,
    ) -> list[_MatchEnv]:
        rel = self._wm.resolver.resolve_relation(
            node.relation_slug,
            explicit_scope=node.relation_scope,
            rule_scope=rule_scope,
        )
        if rel is None:
            skipped.append(f"unresolved_relation:{node.relation_slug}")
            return []

        fixed_subject_id: uuid.UUID | None = None
        if isinstance(node.subject, EntityRefTerm):
            subj_ent = self._wm.resolver.resolve_entity(
                node.subject.entity_slug,
                explicit_scope=node.subject.scope,
                rule_scope=rule_scope,
            )
            if subj_ent is None:
                skipped.append(f"unresolved_entity:{node.subject.entity_slug}")
                return []
            fixed_subject_id = subj_ent.id

        fixed_object_id: uuid.UUID | None = None
        fixed_literal: LiteralTerm | None = None
        if isinstance(node.object, EntityRefTerm):
            obj_ent = self._wm.resolver.resolve_entity(
                node.object.entity_slug,
                explicit_scope=node.object.scope,
                rule_scope=rule_scope,
            )
            if obj_ent is None:
                skipped.append(f"unresolved_entity:{node.object.entity_slug}")
                return []
            fixed_object_id = obj_ent.id
        elif isinstance(node.object, LiteralTerm):
            fixed_literal = node.object

        out: list[_MatchEnv] = []
        for env in envs:
            subj_id = fixed_subject_id
            if isinstance(node.subject, VarTerm):
                bound_s = env.bindings.get(node.subject.name)
                if bound_s is not None:
                    if bound_s.kind != "entity" or bound_s.entity_id is None:
                        continue
                    subj_id = bound_s.entity_id

            if (
                conflicts_out is not None
                and rel.is_functional
                and "disputed" not in node.verification_statuses
            ):
                conflict_groups = self._wm.get_all_functional_conflicts_for_relation(
                    rel.id,
                    subject_entity_id=subj_id,
                )
                if conflict_groups:
                    skipped.append(f"conflicting_premise:{rel.slug}")
                    for grp in conflict_groups:
                        conflicts_out.append(
                            InferenceConflict(
                                conflict_type="functional_conflict",
                                resolution="marked_disputed",
                                subject_entity_id=grp[0].key.subject_entity_id,
                                relation_id=rel.id,
                                candidate_key=grp[-1].key_str,
                                existing_key=grp[0].key_str,
                                candidate_rule_id=rule_id,
                                existing_fact_id=grp[0].base_fact_id,
                                existing_rule_id=None,
                            )
                        )

            obj_id = fixed_object_id
            obj_lit = fixed_literal
            if isinstance(node.object, VarTerm):
                bound_o = env.bindings.get(node.object.name)
                if bound_o is not None:
                    if bound_o.kind == "entity":
                        obj_id = bound_o.entity_id
                    else:
                        assert bound_o.value is not None and bound_o.datatype is not None
                        obj_lit = LiteralTerm(value=bound_o.value, datatype=bound_o.datatype)

            facts = self._wm.query_facts(
                relation_id=rel.id,
                subject_entity_id=subj_id,
                object_entity_id=obj_id,
                polarity=node.polarity,
                verification_statuses=node.verification_statuses,
                min_confidence=node.min_confidence,
            )
            for fact in facts:
                if (
                    fact.is_base
                    and "disputed" not in node.verification_statuses
                ):
                    conflicted_items = self._wm.get_functional_conflict_items(
                        fact.key.subject_entity_id,
                        rel.id,
                    )
                    if conflicted_items:
                        skipped.append(f"conflicting_premise:{rel.slug}")
                        if conflicts_out is not None:
                            conflicts_out.append(
                                InferenceConflict(
                                    conflict_type="functional_conflict",
                                    resolution="marked_disputed",
                                    subject_entity_id=fact.key.subject_entity_id,
                                    relation_id=rel.id,
                                    candidate_key=conflicted_items[-1].key_str,
                                    existing_key=conflicted_items[0].key_str,
                                    candidate_rule_id=rule_id,
                                    existing_fact_id=conflicted_items[0].base_fact_id,
                                    existing_rule_id=None,
                                )
                            )
                        continue
                if obj_lit is not None:
                    if fact.key.object_entity_id is not None:
                        continue
                    if (
                        fact.key.object_datatype != obj_lit.datatype
                        or fact.key.object_value != obj_lit.value
                    ):
                        continue
                elif fixed_object_id is not None and fact.key.object_entity_id != fixed_object_id:
                    continue

                new_bindings = dict(env.bindings)
                if isinstance(node.subject, VarTerm) and node.subject.name not in new_bindings:
                    new_bindings[node.subject.name] = BoundValue(
                        kind="entity",
                        entity_id=fact.key.subject_entity_id,
                    )
                if isinstance(node.object, VarTerm) and node.object.name not in new_bindings:
                    if fact.key.object_entity_id is not None:
                        new_bindings[node.object.name] = BoundValue(
                            kind="entity",
                            entity_id=fact.key.object_entity_id,
                        )
                    else:
                        new_bindings[node.object.name] = BoundValue(
                            kind="literal",
                            value=fact.key.object_value,
                            datatype=fact.key.object_datatype,
                        )

                # Guard when subject and object share the same variable name (e.g. ?x rel ?x).
                if (
                    isinstance(node.subject, VarTerm)
                    and isinstance(node.object, VarTerm)
                    and node.subject.name == node.object.name
                    and fact.key.object_entity_id != fact.key.subject_entity_id
                ):
                    continue

                new_premise_ids = env.premise_fact_ids
                new_derived_keys = env.premise_derived_keys
                new_depth = env.max_premise_depth
                if fact.is_base and fact.base_fact_id is not None:
                    new_premise_ids = new_premise_ids | {fact.base_fact_id}
                elif not fact.is_base and fact.derived is not None:
                    new_premise_ids = new_premise_ids | set(fact.derived.premise_fact_ids)
                    new_derived_keys = new_derived_keys | {fact.key_str} | set(
                        fact.derived.premise_derived_keys
                    )
                    new_depth = max(new_depth, fact.derived.derivation_depth)

                if len(out) >= self._max_substitutions:
                    trunc_flag[0] = True
                    return out
                out.append(
                    _MatchEnv(
                        bindings=new_bindings,
                        premise_fact_ids=new_premise_ids,
                        premise_derived_keys=new_derived_keys,
                        premise_confidences=(*env.premise_confidences, fact.confidence),
                        max_premise_depth=new_depth,
                    )
                )
        return out


# ------------------------------------------------------------------------------
# Forward Chaining Engine
# ------------------------------------------------------------------------------


def run_forward_chaining(
    snapshot: KnowledgeSnapshot,
    *,
    conflict_policy: ConflictResolutionPolicy = "mark_disputed",
    limits: InferenceLimits | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> ForwardChainResult:
    """Execute bounded, stratified, deterministic forward chaining over ``snapshot``."""
    if conflict_policy not in CONFLICT_RESOLUTION_POLICY_VALUES:
        raise ValidationError(
            "Unsupported conflict_policy.",
            details={"field": "conflict_policy"},
        )
    eff_limits = limits or InferenceLimits()
    deadline = time.monotonic() + float(eff_limits.max_execution_seconds)

    resolver = _ScopeResolver(snapshot)
    wm = _WorkingMemory(snapshot, resolver)
    all_active_rules = sorted(
        (r for r in snapshot.rules if r.status == "active" and r.is_enabled),
        key=_rule_sort_key,
    )
    rules_truncated = len(all_active_rules) > eff_limits.max_rules
    ordered_rules = all_active_rules[: eff_limits.max_rules]
    effective_snapshot_truncated = snapshot.truncated or rules_truncated

    strata_map, _cyclic_rules = _stratify_rules(ordered_rules, resolver)
    if strata_map is None:
        stats = InferenceStats(
            iterations=0,
            strata_evaluated=0,
            rules_loaded=len(ordered_rules),
            rule_evaluations=0,
            facts_loaded=len(snapshot.facts),
            facts_derived=0,
            flags_emitted=0,
            conflicts_detected=0,
            snapshot_truncated=snapshot.truncated,
            trace_truncated=False,
        )
        trace = ReasoningTrace(
            mode="forward",
            conflict_policy=conflict_policy,
            termination_reason="unstratifiable_negation",
            limits=eff_limits,
            stats=stats,
            steps=(),
            conflicts=(),
        )
        return ForwardChainResult(
            derived_facts=(),
            emitted_flags=(),
            conflicts=(),
            termination_reason="unstratifiable_negation",
            complete=False,
            truncated=False,
            trace=trace,
        )

    evaluator = _ConditionEvaluator(
        wm=wm,
        snapshot_truncated=effective_snapshot_truncated,
        max_substitutions=eff_limits.max_substitutions_per_rule,
    )

    trace_steps: list[TraceStep] = []
    trace_truncated = False
    conflicts_list: list[InferenceConflict] = []
    seen_conflict_sigs: set[tuple[Any, ...]] = set()
    emitted_flags_map: dict[tuple[uuid.UUID, str, uuid.UUID, str], EmittedFlag] = {}
    suppressed_winner_prec: dict[str, tuple[Any, ...]] = {}
    rejected_keys: set[str] = set()

    total_iterations = 0
    strata_evaluated = 0
    rule_evaluations = 0
    termination_reason: TerminationReason = "fixpoint"
    incomplete_due_to_truncation = effective_snapshot_truncated
    hit_limit = False

    def _prune_flags_for_keys(invalidated_keys: set[str]) -> None:
        if not invalidated_keys:
            return
        for fkey, fobj in list(emitted_flags_map.items()):
            if any(pk in invalidated_keys for pk in fobj.premise_derived_keys):
                del emitted_flags_map[fkey]

    def _record_conflict(conflict: InferenceConflict) -> None:
        sig = (
            conflict.conflict_type,
            conflict.resolution,
            conflict.candidate_key,
            conflict.existing_key,
            conflict.candidate_rule_id,
            conflict.existing_fact_id,
            conflict.existing_rule_id,
        )
        if sig not in seen_conflict_sigs:
            seen_conflict_sigs.add(sig)
            conflicts_list.append(conflict)

    for stratum_idx, stratum_rules in strata_map.items():
        if hit_limit:
            break
        strata_evaluated += 1

        while True:
            if cancel_check is not None and cancel_check():
                termination_reason = "cancelled"
                hit_limit = True
                break
            if time.monotonic() >= deadline:
                termination_reason = "timeout"
                hit_limit = True
                break
            if total_iterations >= eff_limits.max_iterations:
                termination_reason = "max_iterations"
                hit_limit = True
                break

            total_iterations += 1
            changed_in_iteration = False

            for rule in stratum_rules:
                if cancel_check is not None and cancel_check():
                    termination_reason = "cancelled"
                    hit_limit = True
                    break
                if time.monotonic() >= deadline:
                    termination_reason = "timeout"
                    hit_limit = True
                    break
                if rule_evaluations >= eff_limits.max_rule_evaluations:
                    termination_reason = "max_rule_evaluations"
                    hit_limit = True
                    break

                rule_evaluations += 1
                premise_conflicts: list[InferenceConflict] = []
                matches, skipped_reasons, subst_truncated = evaluator.evaluate(
                    rule.condition,
                    rule_scope=rule.scope,
                    rule_id=rule.id,
                    conflicts_out=premise_conflicts,
                )
                for p_conflict in premise_conflicts:
                    _record_conflict(p_conflict)
                if subst_truncated:
                    incomplete_due_to_truncation = True
                    skipped_reasons.append("max_substitutions_reached")
                if snapshot.truncated and _node_contains_negation(rule.condition):
                    incomplete_due_to_truncation = True

                step_derived_keys: list[str] = []
                step_flag_codes: list[str] = []
                step_premise_ids: set[uuid.UUID] = set()
                step_bindings: list[tuple[tuple[str, str], ...]] = []

                for env in matches:
                    step_premise_ids.update(env.premise_fact_ids)
                    step_bindings.append(
                        tuple(
                            (k, env.bindings[k].render_display(resolver.entities_by_id))
                            for k in sorted(env.bindings.keys())
                        )
                    )
                    for concl in rule.conclusions:
                        if isinstance(concl, EmitFlagConclusion):
                            target_id: uuid.UUID | None = None
                            if isinstance(concl.target, EntityRefTerm):
                                t_ent = resolver.resolve_entity(
                                    concl.target.entity_slug,
                                    explicit_scope=concl.target.scope,
                                    rule_scope=rule.scope,
                                )
                                target_id = t_ent.id if t_ent is not None else None
                            else:
                                bound_t = env.bindings.get(concl.target.name)
                                if bound_t is not None and bound_t.kind == "entity":
                                    target_id = bound_t.entity_id
                            if target_id is None:
                                skipped_reasons.append("unresolved_flag_target")
                                continue
                            msg = _render_message_template(
                                concl.message_template,
                                env.bindings,
                                resolver.entities_by_id,
                            )
                            flag_key = (rule.id, concl.flag_code, target_id, msg)
                            if flag_key not in emitted_flags_map:
                                if len(emitted_flags_map) >= eff_limits.max_emitted_flags:
                                    termination_reason = "max_emitted_flags"
                                    hit_limit = True
                                    break
                                emitted_flags_map[flag_key] = EmittedFlag(
                                    rule_id=rule.id,
                                    rule_slug=rule.slug,
                                    rule_version=rule.version,
                                    flag_code=concl.flag_code,
                                    target_entity_id=target_id,
                                    severity=concl.severity,
                                    message=msg,
                                    premise_fact_ids=tuple(sorted(env.premise_fact_ids)),
                                    premise_derived_keys=tuple(sorted(env.premise_derived_keys)),
                                )
                                step_flag_codes.append(concl.flag_code)
                            continue

                        # AssertFactConclusion
                        rel = resolver.resolve_relation(
                            concl.relation_slug,
                            explicit_scope=concl.relation_scope,
                            rule_scope=rule.scope,
                        )
                        if rel is None:
                            skipped_reasons.append(f"unresolved_relation:{concl.relation_slug}")
                            continue

                        subj_id: uuid.UUID | None = None
                        if isinstance(concl.subject, EntityRefTerm):
                            s_ent = resolver.resolve_entity(
                                concl.subject.entity_slug,
                                explicit_scope=concl.subject.scope,
                                rule_scope=rule.scope,
                            )
                            subj_id = s_ent.id if s_ent is not None else None
                        else:
                            bs = env.bindings.get(concl.subject.name)
                            if bs is not None and bs.kind == "entity":
                                subj_id = bs.entity_id
                        if subj_id is None:
                            skipped_reasons.append("unresolved_conclusion_subject")
                            continue

                        obj_ent_id: uuid.UUID | None = None
                        obj_val: str | None = None
                        obj_dt: ObjectDatatype | None = None
                        if isinstance(concl.object, EntityRefTerm):
                            o_ent = resolver.resolve_entity(
                                concl.object.entity_slug,
                                explicit_scope=concl.object.scope,
                                rule_scope=rule.scope,
                            )
                            if o_ent is None:
                                skipped_reasons.append(
                                    f"unresolved_entity:{concl.object.entity_slug}"
                                )
                                continue
                            obj_ent_id = o_ent.id
                        elif isinstance(concl.object, LiteralTerm):
                            obj_val = concl.object.value
                            obj_dt = concl.object.datatype
                        else:
                            bo = env.bindings.get(concl.object.name)
                            if bo is None:
                                skipped_reasons.append("unbound_conclusion_object")
                                continue
                            if bo.kind == "entity":
                                obj_ent_id = bo.entity_id
                            else:
                                obj_val = bo.value
                                obj_dt = bo.datatype

                        # Enforce relation structural integrity guards.
                        if obj_ent_id is not None and concl.polarity == "affirmed":
                            if subj_id == obj_ent_id and not rel.allows_self_loop:
                                skipped_reasons.append("self_loop_disallowed")
                                continue
                            if not rel.allows_cycles and wm.would_create_cycle(
                                subject_entity_id=subj_id,
                                object_entity_id=obj_ent_id,
                                relation_id=rel.id,
                            ):
                                skipped_reasons.append("cycle_disallowed")
                                continue

                        cand_key = CanonicalFactKey(
                            subject_entity_id=subj_id,
                            relation_id=rel.id,
                            object_entity_id=obj_ent_id,
                            object_value=obj_val,
                            object_datatype=obj_dt,
                            polarity=concl.polarity,
                        )
                        cand_key_str = cand_key.key_str()

                        derived_conf = _compute_derived_confidence(
                            concl,
                            env.premise_confidences,
                        )
                        cand_derived = DerivedFact(
                            canonical_key=cand_key_str,
                            subject_entity_id=subj_id,
                            relation_id=rel.id,
                            object_entity_id=obj_ent_id,
                            object_value=obj_val,
                            object_datatype=obj_dt,
                            polarity=concl.polarity,
                            confidence=derived_conf,
                            verification_status="unverified",
                            derived_by_rule_id=rule.id,
                            derived_by_rule_slug=rule.slug,
                            derived_by_rule_version=rule.version,
                            derived_by_rule_scope=rule.scope,
                            rule_priority=rule.priority,
                            rule_specificity=rule.specificity,
                            premise_fact_ids=tuple(sorted(env.premise_fact_ids)),
                            premise_derived_keys=tuple(sorted(env.premise_derived_keys)),
                            derivation_depth=env.max_premise_depth + 1,
                        )
                        cand_wm = _WMFact(
                            key=cand_key,
                            key_str=cand_key_str,
                            confidence=derived_conf,
                            verification_status="unverified",
                            is_base=False,
                            derived=cand_derived,
                        )
                        cand_prec = _fact_precedence_key(cand_wm)

                        # Deduplicate against existing working memory, upgrading if higher
                        # precedence derivation arrives for the same derived canonical fact.
                        existing_same = wm.get(cand_key_str)
                        if existing_same is not None:
                            if (
                                not existing_same.is_base
                                and cand_prec > _fact_precedence_key(existing_same)
                            ):
                                upgraded = DerivedFact(
                                    canonical_key=cand_derived.canonical_key,
                                    subject_entity_id=cand_derived.subject_entity_id,
                                    relation_id=cand_derived.relation_id,
                                    object_entity_id=cand_derived.object_entity_id,
                                    object_value=cand_derived.object_value,
                                    object_datatype=cand_derived.object_datatype,
                                    polarity=cand_derived.polarity,
                                    confidence=cand_derived.confidence,
                                    verification_status=existing_same.verification_status,
                                    derived_by_rule_id=cand_derived.derived_by_rule_id,
                                    derived_by_rule_slug=cand_derived.derived_by_rule_slug,
                                    derived_by_rule_version=cand_derived.derived_by_rule_version,
                                    derived_by_rule_scope=cand_derived.derived_by_rule_scope,
                                    rule_priority=cand_derived.rule_priority,
                                    rule_specificity=cand_derived.rule_specificity,
                                    premise_fact_ids=cand_derived.premise_fact_ids,
                                    premise_derived_keys=cand_derived.premise_derived_keys,
                                    derivation_depth=cand_derived.derivation_depth,
                                )
                                wm.put_derived(upgraded)
                                changed_in_iteration = True
                            continue
                        if cand_key_str in rejected_keys:
                            continue
                        prev_winner = suppressed_winner_prec.get(cand_key_str)
                        if prev_winner is not None and cand_prec <= prev_winner:
                            continue

                        existing_conflicts = wm.find_conflicts(cand_key, rel)
                        if existing_conflicts:
                            if conflict_policy == "mark_disputed":
                                disputed_cand = DerivedFact(
                                    canonical_key=cand_derived.canonical_key,
                                    subject_entity_id=cand_derived.subject_entity_id,
                                    relation_id=cand_derived.relation_id,
                                    object_entity_id=cand_derived.object_entity_id,
                                    object_value=cand_derived.object_value,
                                    object_datatype=cand_derived.object_datatype,
                                    polarity=cand_derived.polarity,
                                    confidence=cand_derived.confidence,
                                    verification_status="disputed",
                                    derived_by_rule_id=cand_derived.derived_by_rule_id,
                                    derived_by_rule_slug=cand_derived.derived_by_rule_slug,
                                    derived_by_rule_version=cand_derived.derived_by_rule_version,
                                    derived_by_rule_scope=cand_derived.derived_by_rule_scope,
                                    rule_priority=cand_derived.rule_priority,
                                    rule_specificity=cand_derived.rule_specificity,
                                    premise_fact_ids=cand_derived.premise_fact_ids,
                                    premise_derived_keys=cand_derived.premise_derived_keys,
                                    derivation_depth=cand_derived.derivation_depth,
                                )
                                for ctype, existing_wm in existing_conflicts:
                                    _record_conflict(
                                        InferenceConflict(
                                            conflict_type=ctype,
                                            resolution="marked_disputed",
                                            subject_entity_id=subj_id,
                                            relation_id=rel.id,
                                            candidate_key=cand_key_str,
                                            existing_key=existing_wm.key_str,
                                            candidate_rule_id=rule.id,
                                            existing_fact_id=existing_wm.base_fact_id,
                                            existing_rule_id=(
                                                existing_wm.derived.derived_by_rule_id
                                                if existing_wm.derived is not None
                                                else None
                                            ),
                                        )
                                    )
                                    if not existing_wm.is_base:
                                        demoted_ok, retracted_keys = wm.demote_derived_to_disputed(
                                            existing_wm.key_str
                                        )
                                        if demoted_ok:
                                            _prune_flags_for_keys(
                                                {existing_wm.key_str} | retracted_keys
                                            )
                                if len(wm.derived_facts_sorted()) >= eff_limits.max_derived_facts:
                                    termination_reason = "max_derived_facts"
                                    hit_limit = True
                                    break
                                wm.put_derived(disputed_cand)
                                step_derived_keys.append(cand_key_str)
                                changed_in_iteration = True
                            elif conflict_policy == "priority_wins_record_conflict":
                                max_existing_prec = max(
                                    _fact_precedence_key(ex) for _, ex in existing_conflicts
                                )
                                if max_existing_prec >= cand_prec:
                                    suppressed_winner_prec[cand_key_str] = max_existing_prec
                                    for ctype, existing_wm in existing_conflicts:
                                        _record_conflict(
                                            InferenceConflict(
                                                conflict_type=ctype,
                                                resolution="suppressed_candidate",
                                                subject_entity_id=subj_id,
                                                relation_id=rel.id,
                                                candidate_key=cand_key_str,
                                                existing_key=existing_wm.key_str,
                                                candidate_rule_id=rule.id,
                                                existing_fact_id=existing_wm.base_fact_id,
                                                existing_rule_id=(
                                                    existing_wm.derived.derived_by_rule_id
                                                    if existing_wm.derived is not None
                                                    else None
                                                ),
                                            )
                                        )
                                    continue
                                # Candidate strictly outranks all conflicting derived facts:
                                # retract inferior derivations + their dependents & flags cleanly.
                                for ctype, existing_wm in existing_conflicts:
                                    _record_conflict(
                                        InferenceConflict(
                                            conflict_type=ctype,
                                            resolution="superseded_existing",
                                            subject_entity_id=subj_id,
                                            relation_id=rel.id,
                                            candidate_key=cand_key_str,
                                            existing_key=existing_wm.key_str,
                                            candidate_rule_id=rule.id,
                                            existing_fact_id=existing_wm.base_fact_id,
                                            existing_rule_id=(
                                                existing_wm.derived.derived_by_rule_id
                                                if existing_wm.derived is not None
                                                else None
                                            ),
                                        )
                                    )
                                    suppressed_winner_prec[existing_wm.key_str] = cand_prec
                                    removed = wm.remove_derived_cascade(existing_wm.key_str)
                                    _prune_flags_for_keys(removed)
                                if len(wm.derived_facts_sorted()) >= eff_limits.max_derived_facts:
                                    termination_reason = "max_derived_facts"
                                    hit_limit = True
                                    break
                                wm.put_derived(cand_derived)
                                step_derived_keys.append(cand_key_str)
                                changed_in_iteration = True
                            else:
                                # reject_conflicting: never retain conflicting derivations.
                                rejected_keys.add(cand_key_str)
                                for ctype, existing_wm in existing_conflicts:
                                    resolution_outcome: ConflictResolutionOutcome = (
                                        "rejected_candidate"
                                        if existing_wm.is_base
                                        else "retracted_conflicting"
                                    )
                                    _record_conflict(
                                        InferenceConflict(
                                            conflict_type=ctype,
                                            resolution=resolution_outcome,
                                            subject_entity_id=subj_id,
                                            relation_id=rel.id,
                                            candidate_key=cand_key_str,
                                            existing_key=existing_wm.key_str,
                                            candidate_rule_id=rule.id,
                                            existing_fact_id=existing_wm.base_fact_id,
                                            existing_rule_id=(
                                                existing_wm.derived.derived_by_rule_id
                                                if existing_wm.derived is not None
                                                else None
                                            ),
                                        )
                                    )
                                    if not existing_wm.is_base:
                                        rejected_keys.add(existing_wm.key_str)
                                        removed = wm.remove_derived_cascade(existing_wm.key_str)
                                        _prune_flags_for_keys(removed)
                                        changed_in_iteration = True
                                continue
                        else:
                            if len(wm.derived_facts_sorted()) >= eff_limits.max_derived_facts:
                                termination_reason = "max_derived_facts"
                                hit_limit = True
                                break
                            wm.put_derived(cand_derived)
                            step_derived_keys.append(cand_key_str)
                            changed_in_iteration = True

                    if hit_limit:
                        break

                if len(trace_steps) < eff_limits.max_trace_steps:
                    trace_steps.append(
                        TraceStep(
                            iteration=total_iterations,
                            stratum=stratum_idx,
                            rule_id=rule.id,
                            rule_slug=rule.slug,
                            rule_version=rule.version,
                            rule_scope=rule.scope,
                            priority=rule.priority,
                            specificity=rule.specificity,
                            matched=bool(matches),
                            match_count=len(matches),
                            bindings=tuple(step_bindings),
                            premise_fact_ids=tuple(sorted(step_premise_ids)),
                            derived_keys=tuple(step_derived_keys),
                            emitted_flags=tuple(step_flag_codes),
                            skipped_reasons=tuple(dict.fromkeys(skipped_reasons)),
                        )
                    )
                else:
                    trace_truncated = True

                if hit_limit:
                    break

            if hit_limit or not changed_in_iteration:
                break

    derived_facts = wm.derived_facts_sorted()
    emitted_flags = tuple(
        emitted_flags_map[k]
        for k in sorted(
            emitted_flags_map.keys(),
            key=lambda item: (str(item[0]), item[1], str(item[2]), item[3]),
        )
    )
    if termination_reason == "fixpoint" and incomplete_due_to_truncation:
        termination_reason = (
            "snapshot_truncated" if effective_snapshot_truncated else "max_substitutions"
        )
    is_truncated = hit_limit or incomplete_due_to_truncation or trace_truncated
    is_complete = (
        termination_reason == "fixpoint"
        and not hit_limit
        and not incomplete_due_to_truncation
    )

    stats = InferenceStats(
        iterations=total_iterations,
        strata_evaluated=strata_evaluated,
        rules_loaded=len(ordered_rules),
        rule_evaluations=rule_evaluations,
        facts_loaded=len(snapshot.facts),
        facts_derived=len(derived_facts),
        flags_emitted=len(emitted_flags),
        conflicts_detected=len(conflicts_list),
        snapshot_truncated=effective_snapshot_truncated,
        trace_truncated=trace_truncated,
    )
    trace = ReasoningTrace(
        mode="forward",
        conflict_policy=conflict_policy,
        termination_reason=termination_reason,
        limits=eff_limits,
        stats=stats,
        steps=tuple(trace_steps),
        conflicts=tuple(conflicts_list),
    )
    return ForwardChainResult(
        derived_facts=derived_facts,
        emitted_flags=emitted_flags,
        conflicts=tuple(conflicts_list),
        termination_reason=termination_reason,
        complete=is_complete,
        truncated=is_truncated,
        trace=trace,
    )


# ------------------------------------------------------------------------------
# Backward Chaining Engine (Bounded Goal-Directed Proof Search)
# ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _GoalProof:
    proved: bool
    truncated: bool
    confidence: float
    proof_node: ProofNode | None
    supporting_fact_ids: frozenset[uuid.UUID]


def run_backward_chaining(
    snapshot: KnowledgeSnapshot,
    query: BackwardChainQuery,
    *,
    limits: InferenceLimits | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> BackwardChainResult:
    """Execute bounded goal-directed backward chaining to prove ``query``."""
    eff_limits = limits or InferenceLimits()
    deadline = time.monotonic() + float(eff_limits.max_execution_seconds)

    resolver = _ScopeResolver(snapshot)
    wm = _WorkingMemory(snapshot, resolver)
    all_active_rules = sorted(
        (r for r in snapshot.rules if r.status == "active" and r.is_enabled),
        key=_rule_sort_key,
    )
    rules_truncated = len(all_active_rules) > eff_limits.max_rules
    ordered_rules = all_active_rules[: eff_limits.max_rules]
    effective_snapshot_truncated = snapshot.truncated or rules_truncated

    # HIGH-3: Enforce Datalog stratification before backward chaining so negative cycles
    # (e.g. NOT p -> p) can never be falsely proved via cycle pruning.
    strata_map, _ = _stratify_rules(ordered_rules, resolver)
    if strata_map is None:
        stats = InferenceStats(
            iterations=0,
            strata_evaluated=0,
            rules_loaded=len(ordered_rules),
            rule_evaluations=0,
            facts_loaded=len(snapshot.facts),
            facts_derived=0,
            flags_emitted=0,
            conflicts_detected=0,
            snapshot_truncated=effective_snapshot_truncated,
            trace_truncated=False,
        )
        trace = ReasoningTrace(
            mode="backward",
            conflict_policy="mark_disputed",
            termination_reason="unstratifiable_negation",
            limits=eff_limits,
            stats=stats,
            steps=(),
            conflicts=(),
        )
        return BackwardChainResult(
            proved=False,
            status="truncated",
            confidence=None,
            proof_tree=None,
            supporting_fact_ids=(),
            conflicts=(),
            termination_reason="unstratifiable_negation",
            complete=False,
            truncated=effective_snapshot_truncated,
            trace=trace,
        )

    evaluator = _ConditionEvaluator(
        wm=wm,
        snapshot_truncated=effective_snapshot_truncated,
        max_substitutions=eff_limits.max_substitutions_per_rule,
    )

    trace_steps: list[TraceStep] = []
    trace_truncated = False
    conflicts_list: list[InferenceConflict] = []
    rule_evaluations = 0
    abort_reason: list[TerminationReason | None] = [None]

    target_key = query.to_fact_key()
    target_key_str = target_key.key_str()

    # Check direct base conflicts on target goal.
    target_rel = resolver.relations_by_id.get(query.relation_id)
    if target_rel is not None:
        for ctype, existing_wm in wm.find_conflicts(target_key, target_rel):
            conflicts_list.append(
                InferenceConflict(
                    conflict_type=ctype,
                    resolution="detected_in_backward",
                    subject_entity_id=query.subject_entity_id,
                    relation_id=query.relation_id,
                    candidate_key=target_key_str,
                    existing_key=existing_wm.key_str,
                    candidate_rule_id=None,
                    existing_fact_id=existing_wm.base_fact_id,
                    existing_rule_id=None,
                )
            )

    def _check_budget() -> bool:
        if abort_reason[0] is not None:
            return False
        if cancel_check is not None and cancel_check():
            abort_reason[0] = "cancelled"
            return False
        if time.monotonic() >= deadline:
            abort_reason[0] = "timeout"
            return False
        if rule_evaluations >= eff_limits.max_rule_evaluations:
            abort_reason[0] = "max_rule_evaluations"
            return False
        return True

    def _prove_goal(
        goal_key: CanonicalFactKey,
        *,
        min_confidence: float | None,
        verification_statuses: Sequence[VerificationStatus],
        depth: int,
        visiting: frozenset[str],
    ) -> _GoalProof:
        goal_str = goal_key.key_str()
        # 1. Direct match in base working memory.
        direct = wm.get(goal_str)
        if (
            direct is not None
            and direct.verification_status in verification_statuses
            and (min_confidence is None or direct.confidence >= min_confidence)
        ):
            supp = (
                frozenset({direct.base_fact_id})
                if direct.base_fact_id is not None
                else frozenset()
            )
            return _GoalProof(
                proved=True,
                truncated=False,
                confidence=direct.confidence,
                proof_node=ProofNode(
                    kind="fact",
                    fact_key=goal_str,
                    fact_id=direct.base_fact_id,
                    confidence=direct.confidence,
                ),
                supporting_fact_ids=supp,
            )

        # 2. Cycle, verification_statuses, and per-branch depth guards.
        if "unverified" not in verification_statuses:
            return _GoalProof(False, False, 0.0, None, frozenset())
        if goal_str in visiting:
            return _GoalProof(False, False, 0.0, None, frozenset())
        if depth >= eff_limits.max_recursion_depth:
            return _GoalProof(False, True, 0.0, None, frozenset())

        any_truncated = False
        next_visiting = visiting | {goal_str}

        # 3. Try candidate rules whose AssertFactConclusion unifies with goal_key.
        for rule in ordered_rules:
            if not _check_budget():
                return _GoalProof(False, True, 0.0, None, frozenset())

            for concl in rule.conclusions:
                if not isinstance(concl, AssertFactConclusion):
                    continue
                if concl.polarity != goal_key.polarity:
                    continue
                concl_rel = resolver.resolve_relation(
                    concl.relation_slug,
                    explicit_scope=concl.relation_scope,
                    rule_scope=rule.scope,
                )
                if concl_rel is None or concl_rel.id != goal_key.relation_id:
                    continue

                # Unify conclusion subject & object against goal_key.
                init_bindings: dict[str, BoundValue] = {}
                if isinstance(concl.subject, EntityRefTerm):
                    s_ent = resolver.resolve_entity(
                        concl.subject.entity_slug,
                        explicit_scope=concl.subject.scope,
                        rule_scope=rule.scope,
                    )
                    if s_ent is None or s_ent.id != goal_key.subject_entity_id:
                        continue
                else:
                    init_bindings[concl.subject.name] = BoundValue(
                        kind="entity",
                        entity_id=goal_key.subject_entity_id,
                    )

                obj_ok = True
                if isinstance(concl.object, EntityRefTerm):
                    o_ent = resolver.resolve_entity(
                        concl.object.entity_slug,
                        explicit_scope=concl.object.scope,
                        rule_scope=rule.scope,
                    )
                    if o_ent is None or o_ent.id != goal_key.object_entity_id:
                        obj_ok = False
                elif isinstance(concl.object, LiteralTerm):
                    if (
                        goal_key.object_entity_id is not None
                        or goal_key.object_datatype != concl.object.datatype
                        or goal_key.object_value != concl.object.value
                    ):
                        obj_ok = False
                else:
                    goal_obj_val = (
                        BoundValue(kind="entity", entity_id=goal_key.object_entity_id)
                        if goal_key.object_entity_id is not None
                        else BoundValue(
                            kind="literal",
                            value=goal_key.object_value,
                            datatype=goal_key.object_datatype,
                        )
                    )
                    existing_b = init_bindings.get(concl.object.name)
                    if existing_b is not None and existing_b != goal_obj_val:
                        obj_ok = False
                    else:
                        init_bindings[concl.object.name] = goal_obj_val
                if not obj_ok:
                    continue

                nonlocal rule_evaluations, trace_truncated
                rule_evaluations += 1
                proved_envs, sub_trunc = _prove_condition(
                    rule.condition,
                    rule_scope=rule.scope,
                    initial_bindings=init_bindings,
                    depth=depth + 1,
                    visiting=next_visiting,
                )
                if sub_trunc:
                    any_truncated = True

                matched_proof: _GoalProof | None = None
                for env_bindings, child_nodes, confs, supp_ids in proved_envs:
                    derived_conf = _compute_derived_confidence(concl, confs)
                    if min_confidence is not None and derived_conf < min_confidence:
                        continue
                    binding_pairs = tuple(
                        (k, env_bindings[k].render_display(resolver.entities_by_id))
                        for k in sorted(env_bindings.keys())
                    )
                    matched_proof = _GoalProof(
                        proved=True,
                        truncated=False,
                        confidence=derived_conf,
                        proof_node=ProofNode(
                            kind="rule",
                            fact_key=goal_str,
                            rule_id=rule.id,
                            rule_slug=rule.slug,
                            rule_version=rule.version,
                            confidence=derived_conf,
                            bindings=binding_pairs,
                            children=tuple(child_nodes),
                        ),
                        supporting_fact_ids=supp_ids,
                    )
                    break

                if len(trace_steps) < eff_limits.max_trace_steps:
                    trace_steps.append(
                        TraceStep(
                            iteration=depth + 1,
                            stratum=0,
                            rule_id=rule.id,
                            rule_slug=rule.slug,
                            rule_version=rule.version,
                            rule_scope=rule.scope,
                            priority=rule.priority,
                            specificity=rule.specificity,
                            matched=matched_proof is not None,
                            match_count=1 if matched_proof is not None else 0,
                            bindings=(
                                (matched_proof.proof_node.bindings,)
                                if matched_proof is not None
                                and matched_proof.proof_node is not None
                                else ()
                            ),
                            premise_fact_ids=(
                                tuple(sorted(matched_proof.supporting_fact_ids))
                                if matched_proof is not None
                                else ()
                            ),
                            derived_keys=(goal_str,) if matched_proof is not None else (),
                            emitted_flags=(),
                            skipped_reasons=(),
                        )
                    )
                else:
                    trace_truncated = True

                if matched_proof is not None:
                    return matched_proof

        return _GoalProof(False, any_truncated, 0.0, None, frozenset())

    type _ProveResult = tuple[
        list[
            tuple[
                dict[str, BoundValue],
                list[ProofNode],
                tuple[float, ...],
                frozenset[uuid.UUID],
            ]
        ],
        bool,
    ]

    def _prove_condition(
        node: ConditionNode,
        *,
        rule_scope: KnowledgeScope,
        initial_bindings: dict[str, BoundValue],
        depth: int,
        visiting: frozenset[str],
        skipped_out: list[str] | None = None,
    ) -> _ProveResult:
        """Prove ``node`` under ``initial_bindings`` via direct KB lookup + subgoal recursion."""
        # Fast direct evaluation for leaf nodes or when direct facts already satisfy node.
        if isinstance(node, EntityTypeNode):
            matches, et_skipped, trunc = evaluator.evaluate(
                node,
                rule_scope=rule_scope,
                initial_env=_MatchEnv(initial_bindings, frozenset(), frozenset(), (), 0),
            )
            if skipped_out is not None and et_skipped:
                skipped_out.extend(et_skipped)
            return [
                (m.bindings, [], (), frozenset())
                for m in matches
            ], trunc

        if isinstance(node, ComparisonNode):
            if _evaluate_comparison(node, initial_bindings):
                return [(dict(initial_bindings), [], (), frozenset())], False
            return [], False

        if isinstance(node, NotNode):
            if effective_snapshot_truncated:
                if abort_reason[0] is None:
                    abort_reason[0] = "snapshot_truncated"
                return [], True
            sub_skipped: list[str] = []
            sub_res, sub_trunc = _prove_condition(
                node.child,
                rule_scope=rule_scope,
                initial_bindings=initial_bindings,
                depth=depth,
                visiting=visiting,
                skipped_out=sub_skipped,
            )
            conflicting_skips = [s for s in sub_skipped if s.startswith("conflicting_premise:")]
            if conflicting_skips:
                if skipped_out is not None:
                    skipped_out.extend(conflicting_skips)
                return [], False
            if sub_trunc:
                # Never treat truncated/incomplete search as proof of absence.
                return [], True
            if not sub_res:
                return [(dict(initial_bindings), [], (), frozenset())], False
            return [], False

        if isinstance(node, FactPatternNode):
            # 1. Try direct facts first.
            matches, fp_skipped, trunc = evaluator.evaluate(
                node,
                rule_scope=rule_scope,
                initial_env=_MatchEnv(initial_bindings, frozenset(), frozenset(), (), 0),
                conflicts_out=conflicts_list,
            )
            if skipped_out is not None and fp_skipped:
                skipped_out.extend(fp_skipped)
            results: list[
                tuple[
                    dict[str, BoundValue],
                    list[ProofNode],
                    tuple[float, ...],
                    frozenset[uuid.UUID],
                ]
            ] = []
            for m in matches:
                # Build direct fact ProofNode.
                direct_nodes: list[ProofNode] = []
                for fid in sorted(m.premise_fact_ids):
                    direct_nodes.append(
                        ProofNode(
                            kind="fact",
                            fact_key=wm.key_for_base_fact_id(fid),
                            fact_id=fid,
                            confidence=m.premise_confidences[-1] if m.premise_confidences else 1.0,
                        )
                    )
                results.append(
                    (m.bindings, direct_nodes, m.premise_confidences, m.premise_fact_ids)
                )
            if results:
                return results, trunc

            # 2. If ground subgoal, attempt recursive backward-chaining proof.
            rel = resolver.resolve_relation(
                node.relation_slug,
                explicit_scope=node.relation_scope,
                rule_scope=rule_scope,
            )
            if rel is None:
                return [], trunc

            subj_id: uuid.UUID | None = None
            if isinstance(node.subject, EntityRefTerm):
                se = resolver.resolve_entity(
                    node.subject.entity_slug,
                    explicit_scope=node.subject.scope,
                    rule_scope=rule_scope,
                )
                subj_id = se.id if se is not None else None
            else:
                bs = initial_bindings.get(node.subject.name)
                if bs is not None and bs.kind == "entity":
                    subj_id = bs.entity_id

            obj_id: uuid.UUID | None = None
            obj_val: str | None = None
            obj_dt: ObjectDatatype | None = None
            obj_ground = False
            if isinstance(node.object, EntityRefTerm):
                oe = resolver.resolve_entity(
                    node.object.entity_slug,
                    explicit_scope=node.object.scope,
                    rule_scope=rule_scope,
                )
                if oe is not None:
                    obj_id = oe.id
                    obj_ground = True
            elif isinstance(node.object, LiteralTerm):
                obj_val = node.object.value
                obj_dt = node.object.datatype
                obj_ground = True
            else:
                bo = initial_bindings.get(node.object.name)
                if bo is not None:
                    obj_ground = True
                    if bo.kind == "entity":
                        obj_id = bo.entity_id
                    else:
                        obj_val = bo.value
                        obj_dt = bo.datatype

            if subj_id is not None and obj_ground:
                sub_goal = CanonicalFactKey(
                    subject_entity_id=subj_id,
                    relation_id=rel.id,
                    object_entity_id=obj_id,
                    object_value=obj_val,
                    object_datatype=obj_dt,
                    polarity=node.polarity,
                )
                sub_proof = _prove_goal(
                    sub_goal,
                    min_confidence=node.min_confidence,
                    verification_statuses=node.verification_statuses,
                    depth=depth,
                    visiting=visiting,
                )
                if sub_proof.proved and sub_proof.proof_node is not None:
                    return [
                        (
                            dict(initial_bindings),
                            [sub_proof.proof_node],
                            (sub_proof.confidence,),
                            sub_proof.supporting_fact_ids,
                        )
                    ], trunc
                return [], trunc or sub_proof.truncated

            return [], trunc

        if isinstance(node, AndNode):
            positive = [c for c in node.children if not isinstance(c, (ComparisonNode, NotNode))]
            guards = [c for c in node.children if isinstance(c, (ComparisonNode, NotNode))]
            states: list[
                tuple[
                    dict[str, BoundValue],
                    list[ProofNode],
                    tuple[float, ...],
                    frozenset[uuid.UUID],
                ]
            ] = [(dict(initial_bindings), [], (), frozenset())]
            any_trunc = False
            for child in [*positive, *guards]:
                next_states: list[
                    tuple[
                        dict[str, BoundValue],
                        list[ProofNode],
                        tuple[float, ...],
                        frozenset[uuid.UUID],
                    ]
                ] = []
                for bmap, nodes, confs, supp in states:
                    child_res, child_trunc = _prove_condition(
                        child,
                        rule_scope=rule_scope,
                        initial_bindings=bmap,
                        depth=depth,
                        visiting=visiting,
                        skipped_out=skipped_out,
                    )
                    if child_trunc:
                        any_trunc = True
                    for cb, cn, cc, cs in child_res:
                        if len(next_states) >= eff_limits.max_substitutions_per_rule:
                            any_trunc = True
                            break
                        next_states.append((cb, [*nodes, *cn], (*confs, *cc), supp | cs))
                    if len(next_states) >= eff_limits.max_substitutions_per_rule and any_trunc:
                        break
                states = next_states
                if not states:
                    return [], any_trunc
            return states, any_trunc

        # OrNode
        combined: list[
            tuple[dict[str, BoundValue], list[ProofNode], tuple[float, ...], frozenset[uuid.UUID]]
        ] = []
        any_trunc = False
        for branch in node.children:
            res, b_trunc = _prove_condition(
                branch,
                rule_scope=rule_scope,
                initial_bindings=initial_bindings,
                depth=depth,
                visiting=visiting,
                skipped_out=skipped_out,
            )
            if b_trunc:
                any_trunc = True
            combined.extend(res)
            if combined:
                break
        return combined, any_trunc

    goal_proof = _prove_goal(
        target_key,
        min_confidence=query.min_confidence,
        verification_statuses=query.verification_statuses,
        depth=0,
        visiting=frozenset(),
    )

    has_conflict = bool(conflicts_list)
    if goal_proof.proved:
        if has_conflict:
            status: BackwardStatus = "disproved_by_conflict"
            term_reason: TerminationReason = "disproved_by_conflict"
            proved_flag = False
            complete_flag = not effective_snapshot_truncated
        else:
            status = "proved"
            term_reason = "proved"
            proved_flag = True
            complete_flag = True
    elif goal_proof.truncated or abort_reason[0] is not None or effective_snapshot_truncated:
        status = "truncated"
        term_reason = (
            abort_reason[0]
            if abort_reason[0] is not None
            else (
                "max_recursion_depth"
                if goal_proof.truncated
                else "snapshot_truncated"
            )
        )
        proved_flag = False
        complete_flag = False
    else:
        status = "not_proved"
        term_reason = "not_proved"
        proved_flag = False
        complete_flag = True

    is_truncated = (
        goal_proof.truncated
        or effective_snapshot_truncated
        or trace_truncated
        or (abort_reason[0] is not None)
    )
    derived_via_rule = (
        goal_proof.proved
        and goal_proof.proof_node is not None
        and goal_proof.proof_node.kind == "rule"
    )
    stats = InferenceStats(
        iterations=1,
        strata_evaluated=1,
        rules_loaded=len(ordered_rules),
        rule_evaluations=rule_evaluations,
        facts_loaded=len(snapshot.facts),
        facts_derived=1 if derived_via_rule else 0,
        flags_emitted=0,
        conflicts_detected=len(conflicts_list),
        snapshot_truncated=effective_snapshot_truncated,
        trace_truncated=trace_truncated,
    )
    trace = ReasoningTrace(
        mode="backward",
        conflict_policy="mark_disputed",
        termination_reason=term_reason,
        limits=eff_limits,
        stats=stats,
        steps=tuple(trace_steps),
        conflicts=tuple(conflicts_list),
    )
    return BackwardChainResult(
        proved=proved_flag,
        status=status,
        confidence=goal_proof.confidence if goal_proof.proved else None,
        proof_tree=goal_proof.proof_node,
        supporting_fact_ids=tuple(sorted(goal_proof.supporting_fact_ids)),
        conflicts=tuple(conflicts_list),
        termination_reason=term_reason,
        complete=complete_flag,
        truncated=is_truncated,
        trace=trace,
    )
