"""Strict Pydantic v2 request/response DTOs for Phase 4.1c Rule & Reasoning API endpoints."""

from __future__ import annotations

import math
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
    model_validator,
)

from nexa_ai.knowledge import (
    DEFAULT_FACT_VERIFICATION_STATUSES,
    MAX_DESCRIPTION_LENGTH,
    MAX_LOCATOR_LENGTH,
    MAX_NAME_LENGTH,
    MAX_RULE_CONCLUSIONS,
    MAX_RULE_PRIORITY,
    MAX_SLUG_LENGTH,
    MIN_RULE_PRIORITY,
    BackwardChainQuery,
    BackwardChainResult,
    BackwardStatus,
    ConflictResolutionOutcome,
    ConflictResolutionPolicy,
    ConflictType,
    DerivedFact,
    EmittedFlag,
    FactPolarity,
    ForwardChainResult,
    InferenceConflict,
    InferenceLimits,
    InferenceStats,
    KnowledgeRuleSpec,
    KnowledgeScope,
    KnowledgeStatus,
    ObjectDatatype,
    ProofNode,
    ReasoningTrace,
    RuleFlagSeverity,
    TerminationReason,
    TraceStep,
    VerificationStatus,
    serialize_conclusions_ast,
    serialize_condition_ast,
    thaw_json_value,
)
from nexa_ai.knowledge.inference import (
    MAX_DERIVED_FACTS_CEILING,
    MAX_EMITTED_FLAGS_CEILING,
    MAX_EXECUTION_SECONDS_CEILING,
    MAX_ITERATIONS_CEILING,
    MAX_RECURSION_DEPTH_CEILING,
    MAX_RULE_EVALUATIONS_CEILING,
    MAX_RULES_CEILING,
    MAX_SNAPSHOT_ENTITIES_CEILING,
    MAX_SNAPSHOT_FACTS_CEILING,
    MAX_SNAPSHOT_RELATIONS_CEILING,
    MAX_SUBSTITUTIONS_PER_RULE_CEILING,
    MAX_TRACE_STEPS_CEILING,
)

# ------------------------------------------------------------------------------
# Knowledge Rule DTOs
# ------------------------------------------------------------------------------


class KnowledgeRuleResponse(BaseModel):
    """Serialized declarative knowledge rule DTO."""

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
    condition: dict[str, Any]
    conclusions: list[dict[str, Any]]
    source_id: uuid.UUID | None
    source_locator: str
    version: int
    metadata: dict[str, Any]
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_spec(cls, spec: KnowledgeRuleSpec) -> KnowledgeRuleResponse:
        """Build a response DTO from an immutable ``KnowledgeRuleSpec``."""
        return cls(
            id=spec.id,
            scope=spec.scope,
            owner_id=spec.owner_id,
            slug=spec.slug,
            name=spec.name,
            description=spec.description,
            status=spec.status,
            is_enabled=spec.is_enabled,
            priority=spec.priority,
            specificity=spec.specificity,
            ast_schema_version=spec.ast_schema_version,
            condition=serialize_condition_ast(spec.condition),
            conclusions=serialize_conclusions_ast(spec.conclusions),
            source_id=spec.source_id,
            source_locator=spec.source_locator,
            version=spec.version,
            metadata=dict(thaw_json_value(spec.metadata)),
            deleted_at=spec.deleted_at,
            created_at=spec.created_at,
            updated_at=spec.updated_at,
        )


class CreateKnowledgeRuleRequest(BaseModel):
    """Request payload for creating a user- or system-scoped declarative rule."""

    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=MAX_SLUG_LENGTH)
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)
    condition: dict[str, Any]
    conclusions: list[dict[str, Any]] = Field(min_length=1, max_length=MAX_RULE_CONCLUSIONS)
    is_enabled: StrictBool = True
    priority: StrictInt = Field(default=0, ge=MIN_RULE_PRIORITY, le=MAX_RULE_PRIORITY)
    source_id: uuid.UUID | None = None
    source_locator: str = Field(default="", max_length=MAX_LOCATOR_LENGTH)
    metadata: dict[str, Any] | None = None


class UpdateKnowledgeRuleRequest(BaseModel):
    """Optimistic-concurrency PATCH payload for updating a declarative rule."""

    model_config = ConfigDict(extra="forbid")

    expected_version: StrictInt = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=MAX_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)
    condition: dict[str, Any] | None = None
    conclusions: list[dict[str, Any]] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_RULE_CONCLUSIONS,
    )
    is_enabled: StrictBool | None = None
    priority: StrictInt | None = Field(default=None, ge=MIN_RULE_PRIORITY, le=MAX_RULE_PRIORITY)
    source_id: uuid.UUID | None = None
    source_locator: str | None = Field(default=None, max_length=MAX_LOCATOR_LENGTH)
    metadata: dict[str, Any] | None = None


class ArchiveKnowledgeRuleRequest(BaseModel):
    """Optimistic-concurrency request payload for archiving a declarative rule."""

    model_config = ConfigDict(extra="forbid")

    expected_version: StrictInt = Field(ge=1)


# ------------------------------------------------------------------------------
# Deterministic Reasoning DTOs
# ------------------------------------------------------------------------------


class InferenceLimitsRequest(BaseModel):
    """Client-supplied bounded execution overrides capped at strict server ceilings."""

    model_config = ConfigDict(extra="forbid")

    max_snapshot_entities: StrictInt = Field(default=2_000, ge=1, le=MAX_SNAPSHOT_ENTITIES_CEILING)
    max_snapshot_relations: StrictInt = Field(default=500, ge=1, le=MAX_SNAPSHOT_RELATIONS_CEILING)
    max_snapshot_facts: StrictInt = Field(default=5_000, ge=1, le=MAX_SNAPSHOT_FACTS_CEILING)
    max_rules: StrictInt = Field(default=200, ge=1, le=MAX_RULES_CEILING)
    max_iterations: StrictInt = Field(default=16, ge=1, le=MAX_ITERATIONS_CEILING)
    max_rule_evaluations: StrictInt = Field(default=2_000, ge=1, le=MAX_RULE_EVALUATIONS_CEILING)
    max_derived_facts: StrictInt = Field(default=500, ge=1, le=MAX_DERIVED_FACTS_CEILING)
    max_emitted_flags: StrictInt = Field(default=500, ge=1, le=MAX_EMITTED_FLAGS_CEILING)
    max_recursion_depth: StrictInt = Field(default=6, ge=1, le=MAX_RECURSION_DEPTH_CEILING)
    max_substitutions_per_rule: StrictInt = Field(
        default=500,
        ge=1,
        le=MAX_SUBSTITUTIONS_PER_RULE_CEILING,
    )
    max_trace_steps: StrictInt = Field(default=1_000, ge=1, le=MAX_TRACE_STEPS_CEILING)
    max_execution_seconds: StrictFloat | StrictInt = Field(
        default=5.0,
        ge=0.01,
        le=MAX_EXECUTION_SECONDS_CEILING,
    )

    @model_validator(mode="after")
    def _validate_finite_timeout(self) -> InferenceLimitsRequest:
        if not math.isfinite(float(self.max_execution_seconds)):
            raise ValueError("max_execution_seconds must be finite.")
        return self

    def to_limits(self) -> InferenceLimits:
        """Convert validated request overrides into an immutable ``InferenceLimits``."""
        return InferenceLimits(
            max_snapshot_entities=self.max_snapshot_entities,
            max_snapshot_relations=self.max_snapshot_relations,
            max_snapshot_facts=self.max_snapshot_facts,
            max_rules=self.max_rules,
            max_iterations=self.max_iterations,
            max_rule_evaluations=self.max_rule_evaluations,
            max_derived_facts=self.max_derived_facts,
            max_emitted_flags=self.max_emitted_flags,
            max_recursion_depth=self.max_recursion_depth,
            max_substitutions_per_rule=self.max_substitutions_per_rule,
            max_trace_steps=self.max_trace_steps,
            max_execution_seconds=float(self.max_execution_seconds),
        )


class ForwardReasoningRequest(BaseModel):
    """Request payload for user-scoped deterministic forward chaining."""

    model_config = ConfigDict(extra="forbid")

    include_system: StrictBool = True
    as_of: datetime | None = None
    rule_ids: list[uuid.UUID] | None = Field(default=None, max_length=MAX_RULES_CEILING)
    conflict_policy: ConflictResolutionPolicy = "mark_disputed"
    persist_derived: StrictBool = False
    limits: InferenceLimitsRequest | None = None


class SystemForwardReasoningRequest(BaseModel):
    """Request payload for admin-only system-scoped deterministic forward chaining."""

    model_config = ConfigDict(extra="forbid")

    as_of: datetime | None = None
    rule_ids: list[uuid.UUID] | None = Field(default=None, max_length=MAX_RULES_CEILING)
    conflict_policy: ConflictResolutionPolicy = "mark_disputed"
    persist_derived: StrictBool = False
    limits: InferenceLimitsRequest | None = None


class BackwardReasoningRequest(BaseModel):
    """Request payload for bounded goal-directed backward-chaining proof search."""

    model_config = ConfigDict(extra="forbid")

    subject_entity_id: uuid.UUID
    relation_id: uuid.UUID
    object_entity_id: uuid.UUID | None = None
    object_value: str | None = None
    object_datatype: ObjectDatatype | None = None
    polarity: FactPolarity = "affirmed"
    min_confidence: StrictFloat | StrictInt | None = None
    verification_statuses: list[VerificationStatus] | None = Field(
        default=None,
        min_length=1,
        max_length=4,
    )
    as_of: datetime | None = None
    include_system: StrictBool = True
    rule_ids: list[uuid.UUID] | None = Field(default=None, max_length=MAX_RULES_CEILING)
    limits: InferenceLimitsRequest | None = None

    @model_validator(mode="after")
    def _validate_target_and_confidence(self) -> BackwardReasoningRequest:
        if self.object_entity_id is not None:
            if self.object_value is not None or self.object_datatype is not None:
                raise ValueError(
                    "Specify either object_entity_id OR (object_value and object_datatype), "
                    "not both."
                )
        elif self.object_value is None or self.object_datatype is None:
            raise ValueError(
                "Backward query must specify either object_entity_id or both "
                "object_value and object_datatype."
            )
        if self.min_confidence is not None and (
            not math.isfinite(float(self.min_confidence))
            or not (0.0 <= float(self.min_confidence) <= 1.0)
        ):
            raise ValueError("min_confidence must be a finite number between 0.0 and 1.0.")
        return self

    def to_query(self) -> BackwardChainQuery:
        """Convert validated request payload into an immutable ``BackwardChainQuery``."""
        return BackwardChainQuery(
            subject_entity_id=self.subject_entity_id,
            relation_id=self.relation_id,
            object_entity_id=self.object_entity_id,
            object_value=self.object_value,
            object_datatype=self.object_datatype,
            polarity=self.polarity,
            min_confidence=(
                float(self.min_confidence) if self.min_confidence is not None else None
            ),
            verification_statuses=(
                tuple(self.verification_statuses)
                if self.verification_statuses is not None
                else DEFAULT_FACT_VERIFICATION_STATUSES
            ),
            as_of=self.as_of,
        )


class InferenceLimitsResponse(BaseModel):
    """Serialized execution bounds applied to an inference run."""

    max_snapshot_entities: int
    max_snapshot_relations: int
    max_snapshot_facts: int
    max_rules: int
    max_iterations: int
    max_rule_evaluations: int
    max_derived_facts: int
    max_emitted_flags: int
    max_recursion_depth: int
    max_substitutions_per_rule: int
    max_trace_steps: int
    max_execution_seconds: float

    @classmethod
    def from_limits(cls, limits: InferenceLimits) -> InferenceLimitsResponse:
        return cls(
            max_snapshot_entities=limits.max_snapshot_entities,
            max_snapshot_relations=limits.max_snapshot_relations,
            max_snapshot_facts=limits.max_snapshot_facts,
            max_rules=limits.max_rules,
            max_iterations=limits.max_iterations,
            max_rule_evaluations=limits.max_rule_evaluations,
            max_derived_facts=limits.max_derived_facts,
            max_emitted_flags=limits.max_emitted_flags,
            max_recursion_depth=limits.max_recursion_depth,
            max_substitutions_per_rule=limits.max_substitutions_per_rule,
            max_trace_steps=limits.max_trace_steps,
            max_execution_seconds=limits.max_execution_seconds,
        )


class InferenceStatsResponse(BaseModel):
    """Serialized execution statistics for an inference run."""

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

    @classmethod
    def from_stats(cls, stats: InferenceStats) -> InferenceStatsResponse:
        return cls(
            iterations=stats.iterations,
            strata_evaluated=stats.strata_evaluated,
            rules_loaded=stats.rules_loaded,
            rule_evaluations=stats.rule_evaluations,
            facts_loaded=stats.facts_loaded,
            facts_derived=stats.facts_derived,
            flags_emitted=stats.flags_emitted,
            conflicts_detected=stats.conflicts_detected,
            snapshot_truncated=stats.snapshot_truncated,
            trace_truncated=stats.trace_truncated,
        )


class DerivedFactResponse(BaseModel):
    """Serialized derived fact with complete rule and premise provenance."""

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
    premise_fact_ids: list[uuid.UUID]
    premise_derived_keys: list[str]
    derivation_depth: int
    persisted_fact_id: uuid.UUID | None

    @classmethod
    def from_derived(cls, item: DerivedFact) -> DerivedFactResponse:
        return cls(
            canonical_key=item.canonical_key,
            subject_entity_id=item.subject_entity_id,
            relation_id=item.relation_id,
            object_entity_id=item.object_entity_id,
            object_value=item.object_value,
            object_datatype=item.object_datatype,
            polarity=item.polarity,
            confidence=item.confidence,
            verification_status=item.verification_status,
            derived_by_rule_id=item.derived_by_rule_id,
            derived_by_rule_slug=item.derived_by_rule_slug,
            derived_by_rule_version=item.derived_by_rule_version,
            derived_by_rule_scope=item.derived_by_rule_scope,
            rule_priority=item.rule_priority,
            rule_specificity=item.rule_specificity,
            premise_fact_ids=list(item.premise_fact_ids),
            premise_derived_keys=list(item.premise_derived_keys),
            derivation_depth=item.derivation_depth,
            persisted_fact_id=item.persisted_fact_id,
        )


class EmittedFlagResponse(BaseModel):
    """Serialized advisory/policy flag emitted by a matched rule."""

    rule_id: uuid.UUID
    rule_slug: str
    rule_version: int
    flag_code: str
    target_entity_id: uuid.UUID
    severity: RuleFlagSeverity
    message: str
    premise_fact_ids: list[uuid.UUID]
    premise_derived_keys: list[str]

    @classmethod
    def from_flag(cls, item: EmittedFlag) -> EmittedFlagResponse:
        return cls(
            rule_id=item.rule_id,
            rule_slug=item.rule_slug,
            rule_version=item.rule_version,
            flag_code=item.flag_code,
            target_entity_id=item.target_entity_id,
            severity=item.severity,
            message=item.message,
            premise_fact_ids=list(item.premise_fact_ids),
            premise_derived_keys=list(item.premise_derived_keys),
        )


class InferenceConflictResponse(BaseModel):
    """Serialized inference conflict record."""

    conflict_type: ConflictType
    resolution: ConflictResolutionOutcome
    subject_entity_id: uuid.UUID
    relation_id: uuid.UUID
    candidate_key: str
    existing_key: str
    candidate_rule_id: uuid.UUID | None
    existing_fact_id: uuid.UUID | None
    existing_rule_id: uuid.UUID | None

    @classmethod
    def from_conflict(cls, item: InferenceConflict) -> InferenceConflictResponse:
        return cls(
            conflict_type=item.conflict_type,
            resolution=item.resolution,
            subject_entity_id=item.subject_entity_id,
            relation_id=item.relation_id,
            candidate_key=item.candidate_key,
            existing_key=item.existing_key,
            candidate_rule_id=item.candidate_rule_id,
            existing_fact_id=item.existing_fact_id,
            existing_rule_id=item.existing_rule_id,
        )


class TraceStepResponse(BaseModel):
    """Serialized deterministic rule-evaluation trace step."""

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
    bindings: list[dict[str, str]]
    premise_fact_ids: list[uuid.UUID]
    derived_keys: list[str]
    emitted_flags: list[str]
    skipped_reasons: list[str]

    @classmethod
    def from_step(cls, item: TraceStep) -> TraceStepResponse:
        return cls(
            iteration=item.iteration,
            stratum=item.stratum,
            rule_id=item.rule_id,
            rule_slug=item.rule_slug,
            rule_version=item.rule_version,
            rule_scope=item.rule_scope,
            priority=item.priority,
            specificity=item.specificity,
            matched=item.matched,
            match_count=item.match_count,
            bindings=[dict(group) for group in item.bindings],
            premise_fact_ids=list(item.premise_fact_ids),
            derived_keys=list(item.derived_keys),
            emitted_flags=list(item.emitted_flags),
            skipped_reasons=list(item.skipped_reasons),
        )


class ReasoningTraceResponse(BaseModel):
    """Serialized deterministic explanation trace."""

    mode: Literal["forward", "backward"]
    conflict_policy: ConflictResolutionPolicy
    termination_reason: TerminationReason
    limits: InferenceLimitsResponse
    stats: InferenceStatsResponse
    steps: list[TraceStepResponse]
    conflicts: list[InferenceConflictResponse]

    @classmethod
    def from_trace(cls, trace: ReasoningTrace) -> ReasoningTraceResponse:
        return cls(
            mode=trace.mode,
            conflict_policy=trace.conflict_policy,
            termination_reason=trace.termination_reason,
            limits=InferenceLimitsResponse.from_limits(trace.limits),
            stats=InferenceStatsResponse.from_stats(trace.stats),
            steps=[TraceStepResponse.from_step(s) for s in trace.steps],
            conflicts=[InferenceConflictResponse.from_conflict(c) for c in trace.conflicts],
        )


class ProofNodeResponse(BaseModel):
    """Serialized recursive backward-chaining proof tree node."""

    kind: Literal["fact", "rule"]
    fact_key: str
    fact_id: uuid.UUID | None
    rule_id: uuid.UUID | None
    rule_slug: str | None
    rule_version: int | None
    confidence: float
    bindings: dict[str, str]
    children: list[ProofNodeResponse]

    @classmethod
    def from_node(cls, node: ProofNode) -> ProofNodeResponse:
        return cls(
            kind=node.kind,
            fact_key=node.fact_key,
            fact_id=node.fact_id,
            rule_id=node.rule_id,
            rule_slug=node.rule_slug,
            rule_version=node.rule_version,
            confidence=node.confidence,
            bindings=dict(node.bindings),
            children=[cls.from_node(child) for child in node.children],
        )


class ForwardChainResponse(BaseModel):
    """Serialized response for deterministic forward-chaining execution."""

    derived_facts: list[DerivedFactResponse]
    emitted_flags: list[EmittedFlagResponse]
    conflicts: list[InferenceConflictResponse]
    termination_reason: TerminationReason
    complete: bool
    truncated: bool
    trace: ReasoningTraceResponse

    @classmethod
    def from_result(cls, result: ForwardChainResult) -> ForwardChainResponse:
        return cls(
            derived_facts=[DerivedFactResponse.from_derived(d) for d in result.derived_facts],
            emitted_flags=[EmittedFlagResponse.from_flag(f) for f in result.emitted_flags],
            conflicts=[InferenceConflictResponse.from_conflict(c) for c in result.conflicts],
            termination_reason=result.termination_reason,
            complete=result.complete,
            truncated=result.truncated,
            trace=ReasoningTraceResponse.from_trace(result.trace),
        )


class BackwardChainResponse(BaseModel):
    """Serialized response for bounded backward-chaining proof search."""

    proved: bool
    status: BackwardStatus
    confidence: float | None
    proof_tree: ProofNodeResponse | None
    supporting_fact_ids: list[uuid.UUID]
    conflicts: list[InferenceConflictResponse]
    termination_reason: TerminationReason
    complete: bool
    truncated: bool
    trace: ReasoningTraceResponse

    @classmethod
    def from_result(cls, result: BackwardChainResult) -> BackwardChainResponse:
        return cls(
            proved=result.proved,
            status=result.status,
            confidence=result.confidence,
            proof_tree=(
                ProofNodeResponse.from_node(result.proof_tree)
                if result.proof_tree is not None
                else None
            ),
            supporting_fact_ids=list(result.supporting_fact_ids),
            conflicts=[InferenceConflictResponse.from_conflict(c) for c in result.conflicts],
            termination_reason=result.termination_reason,
            complete=result.complete,
            truncated=result.truncated,
            trace=ReasoningTraceResponse.from_trace(result.trace),
        )
