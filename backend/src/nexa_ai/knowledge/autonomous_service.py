"""Transactional lifecycle manager for Autonomous Knowledge Acquisition.

Coordinates existing NEXA-AI knowledge primitives without duplicating storage:
  - Document parsing & segmentation -> ``KnowledgeSource`` & ``KnowledgeDocumentSegment``
    & ``KnowledgeSemanticOutbox`` (Qdrant indexing).
  - Fact creation & contradiction safety -> ``create_fact_in_session``.
  - Declarative rules -> ``KnowledgeRule`` validated via ``validate_rule_ast``.
  - Consistency & deterministic reasoning -> ``KnowledgeInferenceService``.
  - Confirmation staging & conflict resolution -> ``KnowledgeAcquisitionProposal``.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Final, Literal

from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nexa_ai.core.exceptions import ConflictError, NotFoundError, ValidationError
from nexa_ai.core.orm import utc_now
from nexa_ai.core.repository import PageRequest
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.acquisition import (
    DocumentIngestionInput,
    KnowledgeAcquisitionService,
    SemanticIndexingPolicy,
    compute_content_sha256,
)
from nexa_ai.knowledge.autonomous_extractor import (
    CandidateEntityDraft,
    CandidateFactDraft,
    CandidateRelationDraft,
    CandidateRuleDraft,
    ExtractionBundleResult,
    LlmTextAssistFn,
    extract_candidates_with_optional_llm,
)
from nexa_ai.knowledge.contracts import (
    ACQUISITION_LIFECYCLE_STAGE_VALUES,
    AcquisitionLifecycleStage,
    EpistemicItemStatus,
    EvidenceInput,
    KnowledgeScope,
    freeze_json_value,
    normalize_knowledge_name,
)
from nexa_ai.knowledge.document_parser import ParsedDocumentResult, parse_uploaded_document
from nexa_ai.knowledge.inference import InferenceLimits
from nexa_ai.knowledge.inference_service import KnowledgeInferenceService
from nexa_ai.knowledge.models import (
    KnowledgeAcquisitionProposal,
    KnowledgeEntity,
    KnowledgeFact,
    KnowledgeFactEvidence,
    KnowledgeRelation,
    KnowledgeRule,
    KnowledgeSource,
)
from nexa_ai.knowledge.repositories import (
    KnowledgeEntityRepository,
    KnowledgeFactRepository,
    KnowledgeRelationRepository,
    KnowledgeRuleRepository,
    KnowledgeSourceRepository,
)
from nexa_ai.knowledge.rules import (
    RULE_AST_SCHEMA_VERSION,
    serialize_conclusions_ast,
    serialize_condition_ast,
    validate_rule_ast,
)
from nexa_ai.knowledge.services import (
    _enqueue_source_cleanup_outbox,
    _require_expected_version,
    create_fact_in_session,
)

ProposalResolutionAction = Literal[
    "confirm_all",
    "verify_all",
    "reject",
    "keep_existing",
    "replace_existing",
    "keep_both_disputed",
]
PROPOSAL_RESOLUTION_ACTIONS: Final[tuple[ProposalResolutionAction, ...]] = (
    "confirm_all",
    "verify_all",
    "reject",
    "keep_existing",
    "replace_existing",
    "keep_both_disputed",
)


@dataclass(frozen=True, slots=True)
class DetectedConflict:
    conflict_kind: Literal["fact_conflict", "rule_conflict", "system_policy_conflict"]
    candidate_item_id: str
    subject_or_rule: str
    relation_or_metric: str
    existing_value: str
    existing_id: str
    existing_scope: str
    existing_source_title: str | None
    candidate_value: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "conflict_kind": self.conflict_kind,
            "candidate_item_id": self.candidate_item_id,
            "subject_or_rule": self.subject_or_rule,
            "relation_or_metric": self.relation_or_metric,
            "existing_value": self.existing_value,
            "existing_id": self.existing_id,
            "existing_scope": self.existing_scope,
            "existing_source_title": self.existing_source_title,
            "candidate_value": self.candidate_value,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class AutonomousProposalSpec:
    """Immutable DTO representing an autonomous knowledge acquisition lifecycle proposal."""

    id: uuid.UUID
    scope: KnowledgeScope
    owner_id: uuid.UUID | None
    source_id: uuid.UUID | None
    conversation_id: uuid.UUID | None
    source_message_id: uuid.UUID | None
    title: str
    input_mode: str
    original_filename: str | None
    original_format: str
    content_hash: str | None
    raw_excerpt: str
    lifecycle_stage: AcquisitionLifecycleStage
    candidates: Mapping[str, Any]
    epistemic_summary: Mapping[str, Any]
    persisted_fact_ids: tuple[str, ...]
    persisted_rule_ids: tuple[str, ...]
    error_detail: str | None
    version: int
    created_at: datetime
    updated_at: datetime
    deduplicated: bool = False
    consistency_summary: Mapping[str, Any] = MappingProxyType({})

    @classmethod
    def from_orm_model(
        cls,
        model: KnowledgeAcquisitionProposal,
        *,
        deduplicated: bool = False,
        consistency_summary: Mapping[str, Any] | None = None,
    ) -> AutonomousProposalSpec:
        return cls(
            id=model.id,
            scope=model.scope,  # type: ignore[arg-type]
            owner_id=model.owner_id,
            source_id=model.source_id,
            conversation_id=model.conversation_id,
            source_message_id=model.source_message_id,
            title=model.title,
            input_mode=model.input_mode,
            original_filename=model.original_filename,
            original_format=model.original_format,
            content_hash=model.content_hash,
            raw_excerpt=model.raw_excerpt,
            lifecycle_stage=model.lifecycle_stage,  # type: ignore[arg-type]
            candidates=freeze_json_value(model.candidates_json),
            epistemic_summary=freeze_json_value(model.epistemic_summary_json),
            persisted_fact_ids=tuple(str(x) for x in model.persisted_fact_ids_json),
            persisted_rule_ids=tuple(str(x) for x in model.persisted_rule_ids_json),
            error_detail=model.error_detail,
            version=model.version,
            created_at=model.created_at,
            updated_at=model.updated_at,
            deduplicated=deduplicated,
            consistency_summary=freeze_json_value(consistency_summary or {}),
        )


@dataclass(frozen=True, slots=True)
class AutonomousProposalPage:
    """Paginated slice of immutable autonomous acquisition proposals."""

    items: tuple[AutonomousProposalSpec, ...]
    total: int
    limit: int
    offset: int


def _ensure_entity_in_session(
    session: Session,
    *,
    draft: CandidateEntityDraft,
    scope: KnowledgeScope,
    owner_id: uuid.UUID | None,
) -> KnowledgeEntity:
    repo = KnowledgeEntityRepository(session)
    existing = repo.get_by_slug(slug=draft.slug, scope=scope, owner_id=owner_id)
    if existing is not None:
        return existing
    if scope == "user":
        sys_ent = repo.get_by_slug(slug=draft.slug, scope="system", owner_id=None)
        if sys_ent is not None and sys_ent.status == "active":
            return sys_ent
    created = KnowledgeEntity(
        slug=draft.slug,
        name=draft.name,
        entity_type=draft.entity_type,
        description="",
        aliases_json=[],
        scope=scope,
        owner_id=owner_id,
        metadata_json={"autonomous": True},
    )
    repo.add(created)
    session.flush()
    return created


def _ensure_relation_in_session(
    session: Session,
    *,
    draft: CandidateRelationDraft,
    scope: KnowledgeScope,
    owner_id: uuid.UUID | None,
) -> KnowledgeRelation:
    repo = KnowledgeRelationRepository(session)
    existing = repo.get_by_slug(slug=draft.slug, scope=scope, owner_id=owner_id)
    if existing is not None:
        return existing
    if scope == "user":
        sys_rel = repo.get_by_slug(slug=draft.slug, scope="system", owner_id=None)
        if sys_rel is not None and sys_rel.status == "active":
            return sys_rel
    created = KnowledgeRelation(
        slug=draft.slug,
        name=draft.name,
        description="",
        is_functional=draft.is_functional,
        allows_cycles=True,
        allows_self_loop=False,
        scope=scope,
        owner_id=owner_id,
        metadata_json={"autonomous": True},
    )
    repo.add(created)
    session.flush()
    return created


def _build_epistemic_summary(
    *,
    facts: Sequence[Mapping[str, Any]],
    rules: Sequence[Mapping[str, Any]],
    conflicts: Sequence[Mapping[str, Any]],
    ambiguities: Sequence[Mapping[str, Any]],
    derived_count: int = 0,
) -> dict[str, Any]:
    counts: dict[str, int] = {
        "extracted": 0,
        "user_confirmed": 0,
        "verified": 0,
        "derived": derived_count,
        "unverified": 0,
        "conflicting": len(conflicts),
        "rejected": 0,
    }
    for f in facts:
        st = str(f.get("epistemic_status", "unverified"))
        if st in counts and st != "conflicting":
            counts[st] += 1
        elif st != "conflicting":
            counts["unverified"] += 1
    for r in rules:
        st = str(r.get("epistemic_status", "extracted"))
        if st in counts and st != "conflicting":
            counts[st] += 1
    counts["ambiguities"] = len(ambiguities)
    return counts


def should_preblock_source_ingestion(
    bundle: ExtractionBundleResult,
    *,
    input_mode: str,
    storage_format: str,
) -> bool:
    """Block ingestion on sensitive data, blocking ambiguities, or structured-bundle uncertainty.

    Advisory ``llm_ambiguity_flag`` notes on unstructured ``document_upload`` files still allow
    raw segment indexing (into PostgreSQL/Qdrant) while holding candidate facts/rules for review.
    Structured ``json_bundle`` and ``csv_triples`` uploads directly persist ``KnowledgeFact`` rows
    and must therefore block on any ambiguity before confirmation.
    """
    if bundle.sensitive_data_blocked:
        return True
    allow_llm_flag_bypass = (
        input_mode == "document_upload"
        and storage_format not in {"json_bundle", "csv_triples"}
    )
    return any(
        a.code != "llm_ambiguity_flag" or not allow_llm_flag_bypass
        for a in bundle.ambiguities
    )


class AutonomousKnowledgeService:
    """Orchestrates end-to-end autonomous knowledge ingestion, validation, and lifecycle."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        *,
        acquisition_service: KnowledgeAcquisitionService | None = None,
        inference_service: KnowledgeInferenceService | None = None,
        indexing_policy: SemanticIndexingPolicy | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._indexing_policy = indexing_policy or SemanticIndexingPolicy(enabled=False)
        self._acquisition = acquisition_service or KnowledgeAcquisitionService(
            uow_factory,
            indexing_policy=self._indexing_policy,
        )
        self._inference = inference_service or KnowledgeInferenceService(uow_factory)

    def _run_consistency_preview(
        self,
        *,
        actor_user_id: uuid.UUID,
    ) -> dict[str, Any]:
        """Run bounded deterministic forward inference to summarize newly entailed state."""
        try:
            res = self._inference.run_forward(
                actor_user_id=actor_user_id,
                include_system=True,
                persist_derived=False,
                conflict_policy="mark_disputed",
                limits=InferenceLimits(
                    max_rules=50,
                    max_iterations=8,
                    max_rule_evaluations=400,
                    max_derived_facts=100,
                    max_emitted_flags=100,
                    max_execution_seconds=1.5,
                ),
            )
            return {
                "rules_evaluated": res.trace.stats.rule_evaluations,
                "derived_facts_count": len(res.derived_facts),
                "emitted_flags_count": len(res.emitted_flags),
                "conflicts_count": len(res.conflicts),
                "termination_reason": res.termination_reason,
                "derived_previews": [
                    (
                        f"{d.subject_entity_id} -> {d.object_value or d.object_entity_id} "
                        f"({d.derived_by_rule_slug})"
                    )
                    for d in res.derived_facts[:5]
                ],
                "flag_previews": [
                    f"{fl.flag_code}: {fl.message}" for fl in res.emitted_flags[:5]
                ],
            }
        except Exception:
            return {"rules_evaluated": 0, "derived_facts_count": 0}

    def _detect_conflicts_in_session(
        self,
        session: Session,
        *,
        actor_user_id: uuid.UUID,
        bundle: ExtractionBundleResult,
        explicit_update_mode: bool = False,
    ) -> tuple[list[DetectedConflict], list[CandidateFactDraft], list[CandidateRuleDraft]]:
        """Compare candidate facts & rules against active KB without mutating active records."""
        conflicts: list[DetectedConflict] = []
        updated_facts: list[CandidateFactDraft] = []
        updated_rules: list[CandidateRuleDraft] = []

        entity_repo = KnowledgeEntityRepository(session)
        relation_repo = KnowledgeRelationRepository(session)
        fact_repo = KnowledgeFactRepository(session)
        rule_repo = KnowledgeRuleRepository(session)
        source_repo = KnowledgeSourceRepository(session)

        # Track intra-bundle functional assertions so single-document or multi-clause
        # contradictions also stage conflict_detected cleanly.
        seen_bundle_functional: dict[tuple[str, str], tuple[str, CandidateFactDraft]] = {}

        # Check fact candidates against existing active non-deprecated facts
        for fact in bundle.facts:
            cand_repr = (
                fact.object_slug if fact.object_slug is not None else (fact.object_value or "")
            )
            is_functional_bundle_rel = any(
                r.slug == fact.relation_slug and r.is_functional for r in bundle.relations
            )

            subj = entity_repo.get_by_slug(
                slug=fact.subject_slug, scope="user", owner_id=actor_user_id
            )
            if subj is None:
                subj = entity_repo.get_by_slug(
                    slug=fact.subject_slug, scope="system", owner_id=None
                )
            rel = relation_repo.get_by_slug(
                slug=fact.relation_slug, scope="user", owner_id=actor_user_id
            )
            if rel is None:
                rel = relation_repo.get_by_slug(
                    slug=fact.relation_slug, scope="system", owner_id=None
                )

            is_functional_rel = bool(
                (rel is not None and rel.is_functional) or is_functional_bundle_rel
            )
            fact_conflict: DetectedConflict | None = None
            if subj is not None and rel is not None:
                existing_rows = session.scalars(
                    select(KnowledgeFact).where(
                        KnowledgeFact.subject_entity_id == subj.id,
                        KnowledgeFact.relation_id == rel.id,
                        KnowledgeFact.status == "active",
                        KnowledgeFact.verification_status != "deprecated",
                        (KnowledgeFact.scope == "system")
                        | (
                            and_(
                                KnowledgeFact.scope == "user",
                                KnowledgeFact.owner_id == actor_user_id,
                            )
                        ),
                    )
                ).all()
                for ex in existing_rows:
                    ex_repr = ex.object_value or ""
                    if ex.object_entity_id is not None:
                        obj_e = entity_repo.get_visible_by_id(
                            ex.object_entity_id, actor_user_id=actor_user_id
                        )
                        if obj_e is not None:
                            ex_repr = obj_e.slug
                    if ex_repr == cand_repr and ex.polarity == "affirmed":
                        continue
                    if is_functional_rel or ex.polarity != "affirmed":
                        # Explicit user update on own user fact can auto-supersede
                        if (
                            explicit_update_mode
                            and ex.scope == "user"
                            and (
                                fact.is_update_from_value is None
                                or ex_repr == fact.is_update_from_value
                            )
                        ):
                            continue
                        src_title: str | None = None
                        session.refresh(ex, ["evidence_links"])
                        if ex.evidence_links:
                            src_obj = source_repo.get_visible_by_id(
                                ex.evidence_links[0].source_id,
                                actor_user_id=actor_user_id,
                            )
                            if src_obj is not None:
                                src_title = src_obj.title
                        fact_conflict = DetectedConflict(
                            conflict_kind=(
                                "system_policy_conflict"
                                if ex.scope == "system"
                                else "fact_conflict"
                            ),
                            candidate_item_id=fact.item_id,
                            subject_or_rule=fact.subject_slug,
                            relation_or_metric=fact.relation_slug,
                            existing_value=ex_repr,
                            existing_id=str(ex.id),
                            existing_scope=ex.scope,
                            existing_source_title=src_title,
                            candidate_value=cand_repr,
                            message=(
                                f"Conflict for {fact.subject_slug} ({fact.relation_slug}): "
                                f"existing knowledge states '{ex_repr}', while new input "
                                f"states '{cand_repr}'."
                            ),
                        )
                        conflicts.append(fact_conflict)
                        break

            if fact_conflict is None and is_functional_rel and fact.is_update_from_value is None:
                sr_key = (fact.subject_slug, fact.relation_slug)
                prev_entry = seen_bundle_functional.get(sr_key)
                if prev_entry is None:
                    seen_bundle_functional[sr_key] = (cand_repr, fact)
                elif prev_entry[0] != cand_repr:
                    fact_conflict = DetectedConflict(
                        conflict_kind="fact_conflict",
                        candidate_item_id=fact.item_id,
                        subject_or_rule=fact.subject_slug,
                        relation_or_metric=fact.relation_slug,
                        existing_value=prev_entry[0],
                        existing_id="",
                        existing_scope="user",
                        existing_source_title=None,
                        candidate_value=cand_repr,
                        message=(
                            f"Intra-input conflict for {fact.subject_slug} "
                            f"({fact.relation_slug}): '{prev_entry[0]}' vs '{cand_repr}'."
                        ),
                    )
                    conflicts.append(fact_conflict)

            if fact_conflict is not None:
                updated_facts.append(
                    CandidateFactDraft(
                        item_id=fact.item_id,
                        subject_slug=fact.subject_slug,
                        relation_slug=fact.relation_slug,
                        object_slug=fact.object_slug,
                        object_value=fact.object_value,
                        object_datatype=fact.object_datatype,
                        confidence=fact.confidence,
                        epistemic_status="conflicting",
                        excerpt=fact.excerpt,
                        locator=fact.locator,
                        valid_from=fact.valid_from,
                        valid_until=fact.valid_until,
                        is_update_from_value=fact.is_update_from_value,
                        needs_confirmation=True,
                        ambiguity_reason=fact_conflict.message,
                    )
                )
            else:
                updated_facts.append(fact)

        # Check rule candidates against active enabled rules with matching condition & target
        existing_rules = session.scalars(
            select(KnowledgeRule).where(
                KnowledgeRule.status == "active",
                (KnowledgeRule.scope == "system")
                | (
                    and_(
                        KnowledgeRule.scope == "user",
                        KnowledgeRule.owner_id == actor_user_id,
                    )
                ),
            )
        ).all()

        for rule in bundle.rules:
            rule_conflict: DetectedConflict | None = None
            for ex_r in existing_rules:
                cond_json = ex_r.condition_ast or {}
                concl_json = ex_r.conclusions_ast or []
                ex_cond_rels = {
                    ch.get("relation_slug")
                    for ch in cond_json.get("children", [])
                    if isinstance(ch, Mapping) and ch.get("node_type") == "fact_pattern"
                }
                if cond_json.get("node_type") == "fact_pattern":
                    ex_cond_rels.add(cond_json.get("relation_slug"))
                ex_concl_rels = {
                    c.get("relation_slug")
                    for c in concl_json
                    if isinstance(c, Mapping) and c.get("conclusion_type") == "assert_fact"
                }
                ex_thresholds = [
                    (ch.get("operator"), ch.get("right", {}).get("value"))
                    for ch in cond_json.get("children", [])
                    if isinstance(ch, Mapping)
                    and ch.get("node_type") == "comparison"
                    and isinstance(ch.get("right"), Mapping)
                ]
                ex_targets = {
                    c.get("object", {}).get("entity_slug")
                    for c in concl_json
                    if isinstance(c, Mapping)
                    and c.get("conclusion_type") == "assert_fact"
                    and isinstance(c.get("object"), Mapping)
                }
                if (
                    rule.condition_relation_slug in ex_cond_rels
                    and rule.conclusion_relation_slug in ex_concl_rels
                    and rule.threshold_value is not None
                ):
                    for ex_op, ex_val in ex_thresholds:
                        same_target = bool(
                            rule.conclusion_target_slug
                            and ex_targets == {rule.conclusion_target_slug}
                        )
                        opposite_target = bool(
                            rule.conclusion_target_slug
                            and ex_targets
                            and rule.conclusion_target_slug not in ex_targets
                        )
                        contradicts_same_op = (
                            ex_op == rule.threshold_operator
                            and (str(ex_val) != str(rule.threshold_value) or opposite_target)
                        )
                        shifts_boundary = same_target and (
                            ex_op != rule.threshold_operator
                            or str(ex_val) != str(rule.threshold_value)
                        )
                        gap_or_overlap = opposite_target and str(ex_val) != str(
                            rule.threshold_value
                        )
                        if contradicts_same_op or shifts_boundary or gap_or_overlap:
                            src_title_r: str | None = None
                            if ex_r.source_id is not None:
                                src_obj_r = source_repo.get_visible_by_id(
                                    ex_r.source_id,
                                    actor_user_id=actor_user_id,
                                )
                                if src_obj_r is not None:
                                    src_title_r = src_obj_r.title
                            rule_conflict = DetectedConflict(
                                conflict_kind=(
                                    "system_policy_conflict"
                                    if ex_r.scope == "system"
                                    else "rule_conflict"
                                ),
                                candidate_item_id=rule.item_id,
                                subject_or_rule=ex_r.name,
                                relation_or_metric=rule.condition_relation_slug,
                                existing_value=f"{ex_op} {ex_val}",
                                existing_id=str(ex_r.id),
                                existing_scope=ex_r.scope,
                                existing_source_title=src_title_r,
                                candidate_value=(
                                    f"{rule.threshold_operator} {rule.threshold_value}"
                                ),
                                message=(
                                    f"Rule conflict on '{rule.name}': active rule '{ex_r.name}' "
                                    f"uses '{ex_op} {ex_val}', whereas new policy specifies "
                                    f"'{rule.threshold_operator} {rule.threshold_value}'."
                                ),
                            )
                            conflicts.append(rule_conflict)
                            break
                if rule_conflict is not None:
                    break

            if rule_conflict is not None:
                updated_rules.append(
                    CandidateRuleDraft(
                        item_id=rule.item_id,
                        slug=rule.slug,
                        name=rule.name,
                        description=rule.description,
                        condition_ast=rule.condition_ast,
                        conclusions_ast=rule.conclusions_ast,
                        priority=rule.priority,
                        confidence=min(rule.confidence, 0.6),
                        epistemic_status="conflicting",
                        source_locator=rule.source_locator,
                        excerpt=rule.excerpt,
                        needs_confirmation=True,
                        ambiguity_reason=rule_conflict.message,
                        condition_relation_slug=rule.condition_relation_slug,
                        conclusion_relation_slug=rule.conclusion_relation_slug,
                        threshold_value=rule.threshold_value,
                        threshold_operator=rule.threshold_operator,
                        conclusion_target_slug=rule.conclusion_target_slug,
                    )
                )
            else:
                updated_rules.append(rule)

        del fact_repo, rule_repo
        return conflicts, updated_facts, updated_rules

    def _persist_validated_candidates_in_session(
        self,
        session: Session,
        *,
        actor_user_id: uuid.UUID,
        source_id: uuid.UUID | None,
        entities: Sequence[CandidateEntityDraft],
        relations: Sequence[CandidateRelationDraft],
        facts: Sequence[CandidateFactDraft],
        rules: Sequence[CandidateRuleDraft],
        proposal_id: uuid.UUID,
        epistemic_override: EpistemicItemStatus | None = None,
        verification_status_override: Literal["unverified", "verified", "disputed"] = "unverified",
        disputed_item_ids: frozenset[str] | None = None,
        replace_existing_conflicts: Sequence[DetectedConflict] = (),
        explicit_update_mode: bool = False,
        fallback_title: str | None = None,
        fallback_raw_content: str | None = None,
    ) -> tuple[list[str], list[str]]:
        """Persist validated entities, relations, facts, and AST rules into existing KB tables."""
        entity_map: dict[str, KnowledgeEntity] = {}
        relation_map: dict[str, KnowledgeRelation] = {}

        for e_draft in entities:
            entity_map[e_draft.slug] = _ensure_entity_in_session(
                session,
                draft=e_draft,
                scope="user",
                owner_id=actor_user_id,
            )

        for r_draft in relations:
            relation_map[r_draft.slug] = _ensure_relation_in_session(
                session,
                draft=r_draft,
                scope="user",
                owner_id=actor_user_id,
            )

        # Ensure a valid backing KnowledgeSource exists when persisting facts or rules
        effective_source_id = source_id
        if effective_source_id is None and (facts or rules):
            fallback_src = KnowledgeSource(
                source_type="manual",
                title=(fallback_title or "Autonomous Conversational Knowledge")[:200],
                raw_content=fallback_raw_content,
                scope="user",
                owner_id=actor_user_id,
                metadata_json={"autonomous": True, "proposal_id": str(proposal_id)},
            )
            session.add(fallback_src)
            session.flush()
            effective_source_id = fallback_src.id

        # Handle explicit superseding replacements when requested cleanly
        conflict_by_item = {c.candidate_item_id: c for c in replace_existing_conflicts}
        fact_repo = KnowledgeFactRepository(session)
        rule_repo = KnowledgeRuleRepository(session)

        persisted_fact_ids: list[str] = []
        persisted_rule_ids: list[str] = []
        kept_new_fact_ids: set[uuid.UUID] = set()
        superseded_fact_ids: list[uuid.UUID] = []

        for f in facts:
            if (
                f.needs_confirmation
                and epistemic_override is None
                and disputed_item_ids is None
                and not replace_existing_conflicts
            ):
                continue
            subj = entity_map.get(f.subject_slug) or _ensure_entity_in_session(
                session,
                draft=CandidateEntityDraft(
                    slug=f.subject_slug, name=f.subject_slug.replace("-", " ").title()
                ),
                scope="user",
                owner_id=actor_user_id,
            )
            rel = relation_map.get(f.relation_slug) or _ensure_relation_in_session(
                session,
                draft=CandidateRelationDraft(
                    slug=f.relation_slug,
                    name=f.relation_slug.replace("-", " ").title(),
                    is_functional=True,
                ),
                scope="user",
                owner_id=actor_user_id,
            )
            obj_id: uuid.UUID | None = None
            if f.object_slug is not None:
                obj_ent = entity_map.get(f.object_slug) or _ensure_entity_in_session(
                    session,
                    draft=CandidateEntityDraft(
                        slug=f.object_slug, name=f.object_slug.replace("-", " ").title()
                    ),
                    scope="user",
                    owner_id=actor_user_id,
                )
                obj_id = obj_ent.id

            # Supersede existing user fact when explicit update or replacement is chosen
            target_conflict = conflict_by_item.get(f.item_id)
            if (
                target_conflict is not None
                and target_conflict.existing_scope == "user"
                and target_conflict.existing_id
            ):
                old_f = fact_repo.get_visible_by_id(
                    uuid.UUID(target_conflict.existing_id),
                    actor_user_id=actor_user_id,
                    for_update=True,
                )
                if old_f is not None and old_f.owner_id == actor_user_id:
                    old_f.verification_status = "deprecated"
                    old_f.status = "archived"
                    old_f.version += 1
                    superseded_fact_ids.append(old_f.id)
                    session.flush()
            elif f.is_update_from_value is not None or explicit_update_mode:
                old_candidates = session.scalars(
                    select(KnowledgeFact)
                    .where(
                        KnowledgeFact.subject_entity_id == subj.id,
                        KnowledgeFact.relation_id == rel.id,
                        KnowledgeFact.scope == "user",
                        KnowledgeFact.owner_id == actor_user_id,
                        KnowledgeFact.status == "active",
                        KnowledgeFact.verification_status != "deprecated",
                    )
                    .with_for_update()
                ).all()
                for old_c in old_candidates:
                    if old_c.id in kept_new_fact_ids:
                        continue
                    matches_from_val = (
                        f.is_update_from_value is not None
                        and old_c.object_value == f.is_update_from_value
                    )
                    differs_target = (
                        old_c.object_value != f.object_value
                        or old_c.object_entity_id != obj_id
                    )
                    if matches_from_val or differs_target:
                        old_c.verification_status = "deprecated"
                        old_c.status = "archived"
                        old_c.version += 1
                        superseded_fact_ids.append(old_c.id)
                        session.flush()

            item_disputed = disputed_item_ids is not None and f.item_id in disputed_item_ids
            fact_epistemic: EpistemicItemStatus = (
                "conflicting"
                if item_disputed
                else (epistemic_override or f.epistemic_status)
            )
            fact_ver_status: Literal["unverified", "verified", "disputed"] = (
                "disputed" if item_disputed else verification_status_override
            )
            assert effective_source_id is not None
            ev_list = [
                EvidenceInput(
                    source_id=effective_source_id,
                    excerpt=f.excerpt or f"{f.subject_slug} {f.relation_slug}",
                    locator=f.locator or "autonomous:extracted",
                    source_confidence=f.confidence,
                )
            ]
            # Parse optional ISO date strings safely
            valid_from_dt: datetime | None = None
            valid_until_dt: datetime | None = None
            if f.valid_from:
                valid_from_dt = datetime.fromisoformat(f.valid_from).replace(tzinfo=UTC)
            if f.valid_until:
                valid_until_dt = datetime.fromisoformat(f.valid_until).replace(tzinfo=UTC)

            fact_orm, _ = create_fact_in_session(
                session,
                subject_entity_id=subj.id,
                relation_id=rel.id,
                evidence=ev_list,
                object_entity_id=obj_id,
                object_value=f.object_value,
                object_datatype=f.object_datatype,
                polarity="affirmed",
                confidence=f.confidence,
                verification_status=fact_ver_status,
                valid_from=valid_from_dt,
                valid_until=valid_until_dt,
                metadata={
                    "epistemic_origin": fact_epistemic,
                    "proposal_id": str(proposal_id),
                    "autonomous": True,
                },
                scope="user",
                actor_user_id=actor_user_id,
                deduplicate=True,
            )
            if str(fact_orm.id) not in persisted_fact_ids:
                persisted_fact_ids.append(str(fact_orm.id))
            kept_new_fact_ids.add(fact_orm.id)

        if superseded_fact_ids:
            self._archive_orphaned_conversational_sources_in_session(
                session,
                actor_user_id=actor_user_id,
                archived_fact_ids=superseded_fact_ids,
            )

        # Persist validated declarative rules
        for r in rules:
            if (
                r.needs_confirmation
                and epistemic_override is None
                and not replace_existing_conflicts
            ):
                continue
            target_r_conflict = conflict_by_item.get(r.item_id)
            if target_r_conflict is not None and target_r_conflict.existing_scope == "user":
                old_r = rule_repo.get_visible_by_id(
                    uuid.UUID(target_r_conflict.existing_id),
                    actor_user_id=actor_user_id,
                    for_update=True,
                )
                if old_r is not None and old_r.owner_id == actor_user_id:
                    old_r.status = "archived"
                    old_r.is_enabled = False
                    old_r.version += 1
                    session.flush()

            # Check if a user rule with exact slug already exists
            existing_slug_rule = rule_repo.get_by_slug(
                slug=r.slug,
                scope="user",
                owner_id=actor_user_id,
                for_update=True,
            )
            if existing_slug_rule is not None and existing_slug_rule.status == "active":
                candidate_ast = validate_rule_ast(
                    r.condition_ast,
                    r.conclusions_ast,
                    rule_scope="user",
                )
                same_ast = (
                    existing_slug_rule.is_enabled
                    and existing_slug_rule.condition_ast
                    == serialize_condition_ast(candidate_ast.condition)
                    and existing_slug_rule.conclusions_ast
                    == serialize_conclusions_ast(candidate_ast.conclusions)
                )
                if replace_existing_conflicts:
                    existing_slug_rule.status = "archived"
                    existing_slug_rule.is_enabled = False
                    existing_slug_rule.version += 1
                    session.flush()
                elif same_ast:
                    # Deduplicate / reuse if identical enabled rule already active
                    if str(existing_slug_rule.id) not in persisted_rule_ids:
                        persisted_rule_ids.append(str(existing_slug_rule.id))
                    continue

            # Ensure all referenced entities/relations inside rule exist cleanly
            if r.condition_relation_slug:
                _ensure_relation_in_session(
                    session,
                    draft=CandidateRelationDraft(
                        slug=r.condition_relation_slug,
                        name=r.condition_relation_slug.replace("-", " ").title(),
                        is_functional=True,
                    ),
                    scope="user",
                    owner_id=actor_user_id,
                )
            if r.conclusion_relation_slug:
                _ensure_relation_in_session(
                    session,
                    draft=CandidateRelationDraft(
                        slug=r.conclusion_relation_slug,
                        name=r.conclusion_relation_slug.replace("-", " ").title(),
                        is_functional=True,
                    ),
                    scope="user",
                    owner_id=actor_user_id,
                )
            if r.conclusion_target_slug:
                _ensure_entity_in_session(
                    session,
                    draft=CandidateEntityDraft(
                        slug=r.conclusion_target_slug,
                        name=r.conclusion_target_slug.replace("-", " ").title(),
                        entity_type="status",
                    ),
                    scope="user",
                    owner_id=actor_user_id,
                )

            validated_ast = validate_rule_ast(
                r.condition_ast,
                r.conclusions_ast,
                rule_scope="user",
            )
            rule_slug = r.slug
            if existing_slug_rule is not None and (
                existing_slug_rule.status == "archived"
                or existing_slug_rule.status == "active"
            ):
                rule_slug = f"{r.slug[:73].rstrip('-')}-{proposal_id.hex[:6]}"

            rule_disputed = disputed_item_ids is not None and r.item_id in disputed_item_ids
            rule_ver_status = "disputed" if rule_disputed else verification_status_override
            rule_epistemic = (
                "conflicting"
                if rule_disputed
                else (epistemic_override or r.epistemic_status)
            )
            enable_rule = rule_ver_status != "disputed"
            new_rule = KnowledgeRule(
                slug=rule_slug,
                name=r.name,
                description=r.description,
                scope="user",
                owner_id=actor_user_id,
                status="active",
                is_enabled=enable_rule,
                priority=r.priority,
                specificity=validated_ast.specificity,
                ast_schema_version=RULE_AST_SCHEMA_VERSION,
                condition_ast=serialize_condition_ast(validated_ast.condition),
                conclusions_ast=serialize_conclusions_ast(validated_ast.conclusions),
                source_id=effective_source_id,
                source_locator=r.source_locator if effective_source_id else "",
                metadata_json={
                    "epistemic_origin": rule_epistemic,
                    "verification_status": rule_ver_status,
                    "proposal_id": str(proposal_id),
                    "autonomous": True,
                },
            )
            rule_repo.add(new_rule)
            session.flush()
            persisted_rule_ids.append(str(new_rule.id))

        return persisted_fact_ids, persisted_rule_ids

    async def ingest_uploaded_file_async(
        self,
        *,
        actor_user_id: uuid.UUID,
        filename: str | None = None,
        declared_format: str | None = None,
        content_text: str | None = None,
        content_base64: str | None = None,
        title: str | None = None,
        conversation_id: uuid.UUID | None = None,
        compare_only: bool = False,
        auto_persist: bool = True,
        llm_assist: LlmTextAssistFn | None = None,
    ) -> AutonomousProposalSpec:
        """Run autonomous lifecycle for an uploaded file (.pdf/.docx/.xlsx/.csv/.json/.md/.txt)."""
        parsed_doc = parse_uploaded_document(
            filename=filename,
            declared_format=declared_format,
            content_text=content_text,
            content_base64=content_base64,
        )
        clean_title = normalize_knowledge_name(
            title
            or (
                re.sub(r"\.[^.]+$", "", filename.strip())
                if filename
                else "Uploaded Knowledge Document"
            ),
            field="title",
        )
        return await self._process_parsed_document_async(
            actor_user_id=actor_user_id,
            parsed_doc=parsed_doc,
            title=clean_title,
            input_mode="compare" if compare_only else "document_upload",
            original_filename=filename[:200] if filename else None,
            conversation_id=conversation_id,
            compare_only=compare_only,
            auto_persist=auto_persist,
            epistemic_default="extracted",
            llm_assist=llm_assist,
        )

    async def ingest_natural_text_async(
        self,
        *,
        actor_user_id: uuid.UUID,
        content: str,
        title: str | None = None,
        input_mode: str = "conversational",
        conversation_id: uuid.UUID | None = None,
        source_message_id: uuid.UUID | None = None,
        compare_only: bool = False,
        auto_persist: bool = True,
        explicit_update_mode: bool = False,
        epistemic_default: EpistemicItemStatus = "user_confirmed",
        llm_assist: LlmTextAssistFn | None = None,
    ) -> AutonomousProposalSpec:
        """Execute autonomous lifecycle for natural language instructions or pasted policy text."""
        if not isinstance(content, str) or not content.strip():
            raise ValidationError("Text content cannot be blank.", details={"field": "content"})
        parsed_doc = ParsedDocumentResult(
            original_format="plain_text",
            storage_format="plain_text",
            normalized_text=content.replace("\r\n", "\n").replace("\r", "\n").strip(),
            metadata={"file_format": "conversational_text"},
        )
        clean_title = normalize_knowledge_name(
            title or "User Conversational Knowledge",
            field="title",
        )
        return await self._process_parsed_document_async(
            actor_user_id=actor_user_id,
            parsed_doc=parsed_doc,
            title=clean_title,
            input_mode="compare" if compare_only else input_mode,
            original_filename=None,
            conversation_id=conversation_id,
            source_message_id=source_message_id,
            compare_only=compare_only,
            auto_persist=auto_persist,
            explicit_update_mode=explicit_update_mode,
            epistemic_default=epistemic_default,
            llm_assist=llm_assist,
        )

    async def _process_parsed_document_async(
        self,
        *,
        actor_user_id: uuid.UUID,
        parsed_doc: ParsedDocumentResult,
        title: str,
        input_mode: str,
        original_filename: str | None,
        conversation_id: uuid.UUID | None,
        source_message_id: uuid.UUID | None = None,
        compare_only: bool = False,
        auto_persist: bool = True,
        explicit_update_mode: bool = False,
        epistemic_default: EpistemicItemStatus = "extracted",
        llm_assist: LlmTextAssistFn | None = None,
    ) -> AutonomousProposalSpec:
        content_hash = compute_content_sha256(parsed_doc.normalized_text)

        # Idempotent active proposal deduplication for repeated identical uploads
        if not compare_only:
            with self._uow_factory() as uow:
                existing_prop = uow.session.scalars(
                    select(KnowledgeAcquisitionProposal).where(
                        KnowledgeAcquisitionProposal.owner_id == actor_user_id,
                        KnowledgeAcquisitionProposal.scope == "user",
                        KnowledgeAcquisitionProposal.content_hash == content_hash,
                        KnowledgeAcquisitionProposal.deleted_at.is_(None),
                        KnowledgeAcquisitionProposal.lifecycle_stage.notin_(
                            ("rejected", "cancelled", "failed")
                        ),
                    )
                ).first()
                if existing_prop is not None:
                    still_active = True
                    persisted_f_ids = [
                        uuid.UUID(str(fid))
                        for fid in (existing_prop.persisted_fact_ids_json or [])
                    ]
                    persisted_r_ids = [
                        uuid.UUID(str(rid))
                        for rid in (existing_prop.persisted_rule_ids_json or [])
                    ]
                    if persisted_f_ids:
                        active_f_count = uow.session.scalars(
                            select(KnowledgeFact.id).where(
                                KnowledgeFact.id.in_(persisted_f_ids),
                                KnowledgeFact.status == "active",
                                KnowledgeFact.verification_status != "deprecated",
                            )
                        ).all()
                        if len(active_f_count) < len(persisted_f_ids):
                            still_active = False
                    if still_active and persisted_r_ids:
                        active_r_count = uow.session.scalars(
                            select(KnowledgeRule.id).where(
                                KnowledgeRule.id.in_(persisted_r_ids),
                                KnowledgeRule.status == "active",
                                KnowledgeRule.is_enabled.is_(True),
                            )
                        ).all()
                        if len(active_r_count) < len(persisted_r_ids):
                            still_active = False
                    if still_active:
                        return AutonomousProposalSpec.from_orm_model(
                            existing_prop, deduplicated=True
                        )
                    existing_prop.lifecycle_stage = "cancelled"
                    existing_prop.content_hash = hashlib.sha256(
                        f"superseded:{existing_prop.id}:{existing_prop.content_hash}".encode()
                    ).hexdigest()
                    existing_prop.version += 1
                    uow.commit()

        # Step 1-2: Extract candidates & validate sensitivity BEFORE persisting any KB records
        bundle = await extract_candidates_with_optional_llm(
            parsed_doc.normalized_text,
            parsed_doc=parsed_doc,
            epistemic_default=epistemic_default,
            source_label=title,
            llm_assist=llm_assist,
        )

        # Pre-check conflicts when non-sensitive so conflicting docs do not pollute active KB
        pre_has_conflicts = False
        if not bundle.sensitive_data_blocked:
            with self._uow_factory() as uow_pre:
                pre_conflicts, _, _ = self._detect_conflicts_in_session(
                    uow_pre.session,
                    actor_user_id=actor_user_id,
                    bundle=bundle,
                    explicit_update_mode=explicit_update_mode,
                )
                pre_has_conflicts = len(pre_conflicts) > 0

        # Advisory LLM triple-extraction ambiguities on clean unstructured uploaded files
        # must not block indexing raw document segments into Qdrant/PostgreSQL; deterministic
        # ambiguities and structured JSON/CSV uploads still block safely before persistence.
        pre_blocking_ambiguities = should_preblock_source_ingestion(
            bundle,
            input_mode=input_mode,
            storage_format=parsed_doc.storage_format,
        )

        # Step 3-4: Persist KnowledgeSource + segments only for clean non-compare docs
        source_id: uuid.UUID | None = None
        segments_created = 0
        structured_facts_created = 0
        if (
            not bundle.sensitive_data_blocked
            and not compare_only
            and not pre_has_conflicts
            and not pre_blocking_ambiguities
        ):
            if parsed_doc.storage_format == "json_bundle":
                acq = self._acquisition.ingest_json_bundle(
                    title=title,
                    raw_json=parsed_doc.normalized_text,
                    scope="user",
                    actor_user_id=actor_user_id,
                )
                source_id = acq.source.id
                structured_facts_created = acq.facts_created
            elif parsed_doc.storage_format == "csv_triples":
                acq = self._acquisition.ingest_csv(
                    title=title,
                    raw_csv=parsed_doc.normalized_text,
                    scope="user",
                    actor_user_id=actor_user_id,
                )
                source_id = acq.source.id
                structured_facts_created = acq.facts_created
            else:
                acq = self._acquisition.ingest_document(
                    DocumentIngestionInput(
                        title=title,
                        content=parsed_doc.normalized_text,
                        format=parsed_doc.storage_format,
                        source_type="document" if input_mode == "document_upload" else "manual",
                        metadata={
                            **parsed_doc.metadata,
                            "autonomous_acquisition": True,
                        },
                    ),
                    scope="user",
                    actor_user_id=actor_user_id,
                )
                source_id = acq.source.id
                segments_created = acq.segments_created

        # Step 5-9: Validate & detect conflicts transactionally inside short UnitOfWork
        proposal_id = uuid.uuid4()
        with self._uow_factory() as uow:
            conflicts, final_facts, final_rules = self._detect_conflicts_in_session(
                uow.session,
                actor_user_id=actor_user_id,
                bundle=bundle,
                explicit_update_mode=explicit_update_mode,
            )

            has_conflicts = len(conflicts) > 0
            has_ambiguities = len(bundle.ambiguities) > 0 or bundle.sensitive_data_blocked
            persisted_fact_ids: list[str] = []
            persisted_rule_ids: list[str] = []

            if bundle.sensitive_data_blocked:
                stage: AcquisitionLifecycleStage = "rejected"
            elif compare_only:
                stage = "conflict_detected" if has_conflicts else "awaiting_confirmation"
            elif has_conflicts:
                stage = "conflict_detected"
            elif has_ambiguities:
                stage = "awaiting_confirmation"
            elif auto_persist and (final_facts or final_rules):
                persisted_fact_ids, persisted_rule_ids = (
                    self._persist_validated_candidates_in_session(
                        uow.session,
                        actor_user_id=actor_user_id,
                        source_id=source_id,
                        entities=bundle.entities,
                        relations=bundle.relations,
                        facts=final_facts,
                        rules=final_rules,
                        proposal_id=proposal_id,
                        verification_status_override="unverified",
                        explicit_update_mode=explicit_update_mode,
                        fallback_title=title,
                        fallback_raw_content=parsed_doc.normalized_text[:4000],
                    )
                )
                stage = "persisted"
            elif structured_facts_created > 0 or segments_created > 0:
                stage = "persisted"
            else:
                stage = "awaiting_confirmation"

            candidates_payload: dict[str, Any] = {
                "entities": [e.to_dict() for e in bundle.entities],
                "relations": [r.to_dict() for r in bundle.relations],
                "facts": [f.to_dict() for f in final_facts],
                "rules": [r.to_dict() for r in final_rules],
                "conflicts": [c.to_dict() for c in conflicts],
                "ambiguities": [a.to_dict() for a in bundle.ambiguities],
                "dates": list(bundle.dates),
                "prompt_injection_warnings": list(bundle.prompt_injection_warnings),
                "segments_created": segments_created,
                "structured_facts_created": structured_facts_created,
                "used_llm_assist": bundle.used_llm_assist,
            }
            epistemic_summary = _build_epistemic_summary(
                facts=candidates_payload["facts"],
                rules=candidates_payload["rules"],
                conflicts=candidates_payload["conflicts"],
                ambiguities=candidates_payload["ambiguities"],
            )

            # Handle hash uniqueness cleanly on compare_only (use distinct salt hash for compare)
            stored_hash = (
                hashlib.sha256(f"compare:{proposal_id}:{content_hash}".encode()).hexdigest()
                if compare_only
                else content_hash
            )

            proposal = KnowledgeAcquisitionProposal(
                id=proposal_id,
                scope="user",
                owner_id=actor_user_id,
                source_id=source_id,
                conversation_id=conversation_id,
                source_message_id=source_message_id,
                title=title,
                input_mode=input_mode,
                original_filename=original_filename,
                original_format=parsed_doc.original_format,
                content_hash=stored_hash,
                raw_excerpt=(
                    ""
                    if bundle.sensitive_data_blocked
                    else parsed_doc.normalized_text[:1900]
                ),
                lifecycle_stage=stage,
                candidates_json=candidates_payload,
                epistemic_summary_json=epistemic_summary,
                persisted_fact_ids_json=persisted_fact_ids,
                persisted_rule_ids_json=persisted_rule_ids,
            )
            uow.session.add(proposal)
            try:
                uow.commit()
            except IntegrityError:
                uow.rollback()
                # Concurrent identical upload won the race; load existing active proposal
                with self._uow_factory() as uow2:
                    winner = uow2.session.scalars(
                        select(KnowledgeAcquisitionProposal).where(
                            KnowledgeAcquisitionProposal.owner_id == actor_user_id,
                            KnowledgeAcquisitionProposal.scope == "user",
                            KnowledgeAcquisitionProposal.content_hash == content_hash,
                            KnowledgeAcquisitionProposal.deleted_at.is_(None),
                            KnowledgeAcquisitionProposal.lifecycle_stage.notin_(
                                ("rejected", "cancelled", "failed")
                            ),
                        )
                    ).first()
                    if winner is None:
                        raise
                    return AutonomousProposalSpec.from_orm_model(winner, deduplicated=True)

            loaded = uow.session.get(KnowledgeAcquisitionProposal, proposal_id)
            assert loaded is not None

        consistency = (
            self._run_consistency_preview(actor_user_id=actor_user_id)
            if stage == "persisted"
            else {}
        )
        return AutonomousProposalSpec.from_orm_model(
            loaded,
            deduplicated=False,
            consistency_summary=consistency,
        )

    def resolve_proposal(
        self,
        *,
        proposal_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        action: ProposalResolutionAction,
        expected_version: int | None = None,
    ) -> AutonomousProposalSpec:
        """Apply explicit user confirmation, verification, rejection, or conflict resolution."""
        if action not in PROPOSAL_RESOLUTION_ACTIONS:
            raise ValidationError(
                f"Unsupported proposal resolution action '{action}'.",
                details={"field": "action"},
            )

        with self._uow_factory() as uow:
            proposal = uow.session.scalars(
                select(KnowledgeAcquisitionProposal)
                .where(
                    KnowledgeAcquisitionProposal.id == proposal_id,
                    KnowledgeAcquisitionProposal.owner_id == actor_user_id,
                    KnowledgeAcquisitionProposal.deleted_at.is_(None),
                )
                .with_for_update()
            ).first()
            if proposal is None:
                raise NotFoundError("Autonomous knowledge proposal not found.")
            if proposal.lifecycle_stage in {"rejected", "cancelled", "failed"}:
                raise ConflictError(
                    f"Proposal in terminal stage '{proposal.lifecycle_stage}' cannot be resolved."
                )
            if expected_version is not None:
                _require_expected_version(expected_version)
                if proposal.version != expected_version:
                    raise ConflictError(
                        "Proposal was modified concurrently; refresh and retry.",
                        error_code="version_conflict",
                    )

            cands = dict(proposal.candidates_json or {})
            raw_entities = [
                CandidateEntityDraft(
                    slug=str(e["slug"]),
                    name=str(e["name"]),
                    entity_type=str(e.get("entity_type", "concept")),
                )
                for e in cands.get("entities", [])
            ]
            raw_relations = [
                CandidateRelationDraft(
                    slug=str(r["slug"]),
                    name=str(r["name"]),
                    is_functional=bool(r.get("is_functional", False)),
                )
                for r in cands.get("relations", [])
            ]
            raw_facts = [
                CandidateFactDraft(
                    item_id=str(f["item_id"]),
                    subject_slug=str(f["subject_slug"]),
                    relation_slug=str(f["relation_slug"]),
                    object_slug=f.get("object_slug"),
                    object_value=f.get("object_value"),
                    object_datatype=f.get("object_datatype"),
                    confidence=float(f.get("confidence", 0.85)),
                    epistemic_status=str(f.get("epistemic_status", "extracted")),  # type: ignore[arg-type]
                    excerpt=str(f.get("excerpt", "")),
                    locator=str(f.get("locator", "")),
                    valid_from=f.get("valid_from"),
                    valid_until=f.get("valid_until"),
                    is_update_from_value=f.get("is_update_from_value"),
                    needs_confirmation=False,
                )
                for f in cands.get("facts", [])
            ]
            raw_rules = [
                CandidateRuleDraft(
                    item_id=str(r["item_id"]),
                    slug=str(r["slug"]),
                    name=str(r["name"]),
                    description=str(r.get("description", "")),
                    condition_ast=dict(r["condition_ast"]),
                    conclusions_ast=list(r["conclusions_ast"]),
                    priority=int(r.get("priority", 10)),
                    confidence=float(r.get("confidence", 0.85)),
                    epistemic_status=str(r.get("epistemic_status", "extracted")),  # type: ignore[arg-type]
                    source_locator=str(r.get("source_locator", "")),
                    excerpt=str(r.get("excerpt", "")),
                    needs_confirmation=False,
                    condition_relation_slug=str(r.get("condition_relation_slug", "")),
                    conclusion_relation_slug=str(r.get("conclusion_relation_slug", "")),
                    threshold_value=r.get("threshold_value"),
                    threshold_operator=r.get("threshold_operator"),
                    conclusion_target_slug=r.get("conclusion_target_slug"),
                )
                for r in cands.get("rules", [])
            ]
            raw_conflicts = [
                DetectedConflict(
                    conflict_kind=str(c["conflict_kind"]),  # type: ignore[arg-type]
                    candidate_item_id=str(c["candidate_item_id"]),
                    subject_or_rule=str(c["subject_or_rule"]),
                    relation_or_metric=str(c["relation_or_metric"]),
                    existing_value=str(c["existing_value"]),
                    existing_id=str(c["existing_id"]),
                    existing_scope=str(c["existing_scope"]),
                    existing_source_title=c.get("existing_source_title"),
                    candidate_value=str(c["candidate_value"]),
                    message=str(c["message"]),
                )
                for c in cands.get("conflicts", [])
            ]

            fact_repo = KnowledgeFactRepository(uow.session)
            rule_repo = KnowledgeRuleRepository(uow.session)

            if action in {"reject", "keep_existing"}:
                # Deprecate any facts / archive any rules created exclusively by this proposal
                proposal_tag = str(proposal.id)
                for fid_str in proposal.persisted_fact_ids_json or ():
                    f_orm = fact_repo.get_visible_by_id(
                        uuid.UUID(fid_str),
                        actor_user_id=actor_user_id,
                        for_update=True,
                    )
                    if (
                        f_orm is not None
                        and f_orm.owner_id == actor_user_id
                        and (f_orm.metadata_json or {}).get("proposal_id") == proposal_tag
                    ):
                        f_orm.verification_status = "deprecated"
                        f_orm.status = "archived"
                        f_orm.version += 1
                for rid_str in proposal.persisted_rule_ids_json or ():
                    r_orm = rule_repo.get_visible_by_id(
                        uuid.UUID(rid_str),
                        actor_user_id=actor_user_id,
                        for_update=True,
                    )
                    if (
                        r_orm is not None
                        and r_orm.owner_id == actor_user_id
                        and (r_orm.metadata_json or {}).get("proposal_id") == proposal_tag
                    ):
                        r_orm.status = "archived"
                        r_orm.is_enabled = False
                        r_orm.version += 1
                for f_item in cands.get("facts", []):
                    f_item["epistemic_status"] = "rejected"
                for r_item in cands.get("rules", []):
                    r_item["epistemic_status"] = "rejected"
                proposal.lifecycle_stage = "rejected"
                proposal.epistemic_summary_json = _build_epistemic_summary(
                    facts=cands.get("facts", []),
                    rules=cands.get("rules", []),
                    conflicts=[],
                    ambiguities=cands.get("ambiguities", []),
                )
                proposal.candidates_json = cands
                proposal.version += 1
                uow.commit()
                return AutonomousProposalSpec.from_orm_model(proposal)

            if action in {"confirm_all", "verify_all", "replace_existing"}:
                if proposal.lifecycle_stage == "persisted" and action not in {"verify_all"}:
                    raise ConflictError(
                        "Already persisted proposals only support 'verify_all' or 'reject'."
                    )
                if action in {"confirm_all", "verify_all"} and (
                    proposal.lifecycle_stage == "conflict_detected" or bool(raw_conflicts)
                ):
                    raise ValidationError(
                        "Conflicting proposals require explicit conflict resolution "
                        "(keep_existing, replace_existing, or keep_both_disputed).",
                        details={"field": "action"},
                    )
                # Prevent non-admin overriding system policy automatically
                if action == "replace_existing" and any(
                    c.existing_scope == "system" for c in raw_conflicts
                ):
                    raise ValidationError(
                        "System policy conflicts cannot be overwritten by user proposals; "
                        "keep existing or save as disputed.",
                        details={"field": "action"},
                    )

                new_epistemic: EpistemicItemStatus = (
                    "verified" if action == "verify_all" else "user_confirmed"
                )
                ver_status: Literal["unverified", "verified", "disputed"] = (
                    "verified" if action == "verify_all" else "unverified"
                )

                # Promote already-persisted facts if present
                for fid_str in proposal.persisted_fact_ids_json or ():
                    f_orm = fact_repo.get_visible_by_id(
                        uuid.UUID(fid_str),
                        actor_user_id=actor_user_id,
                        for_update=True,
                    )
                    if f_orm is not None and f_orm.owner_id == actor_user_id:
                        meta = dict(f_orm.metadata_json or {})
                        meta["epistemic_origin"] = new_epistemic
                        f_orm.metadata_json = meta
                        if action == "verify_all":
                            f_orm.verification_status = "verified"
                            f_orm.verified_by_user_id = actor_user_id
                            f_orm.verified_at = utc_now()
                        f_orm.version += 1

                # Persist any staged facts/rules
                new_fids, new_rids = self._persist_validated_candidates_in_session(
                    uow.session,
                    actor_user_id=actor_user_id,
                    source_id=proposal.source_id,
                    entities=raw_entities,
                    relations=raw_relations,
                    facts=raw_facts,
                    rules=raw_rules,
                    proposal_id=proposal.id,
                    epistemic_override=new_epistemic,
                    verification_status_override=ver_status,
                    replace_existing_conflicts=raw_conflicts
                    if action == "replace_existing"
                    else (),
                    fallback_title=proposal.title,
                    fallback_raw_content=proposal.raw_excerpt,
                )
                merged_fids = list(
                    dict.fromkeys(list(proposal.persisted_fact_ids_json or []) + new_fids)
                )
                merged_rids = list(
                    dict.fromkeys(list(proposal.persisted_rule_ids_json or []) + new_rids)
                )

                for f_item in cands.get("facts", []):
                    f_item["epistemic_status"] = new_epistemic
                    f_item["needs_confirmation"] = False
                for r_item in cands.get("rules", []):
                    r_item["epistemic_status"] = new_epistemic
                    r_item["needs_confirmation"] = False
                if action == "replace_existing":
                    cands["conflicts"] = []

                proposal.persisted_fact_ids_json = merged_fids
                proposal.persisted_rule_ids_json = merged_rids
                proposal.lifecycle_stage = "persisted"
                proposal.candidates_json = cands
                proposal.epistemic_summary_json = _build_epistemic_summary(
                    facts=cands.get("facts", []),
                    rules=cands.get("rules", []),
                    conflicts=cands.get("conflicts", []),
                    ambiguities=cands.get("ambiguities", []),
                )
                proposal.version += 1
                uow.commit()
                consistency = self._run_consistency_preview(actor_user_id=actor_user_id)
                return AutonomousProposalSpec.from_orm_model(
                    proposal,
                    consistency_summary=consistency,
                )

            # keep_both_disputed: mark BOTH existing conflicting user facts and the
            # conflicting candidate items disputed without disabling unrelated sibling items.
            if proposal.lifecycle_stage == "persisted":
                raise ConflictError(
                    "Already persisted proposals only support 'verify_all' or 'reject'."
                )
            disputed_item_ids = frozenset(c.candidate_item_id for c in raw_conflicts)
            for c_conflict in raw_conflicts:
                if c_conflict.existing_scope != "user" or not c_conflict.existing_id:
                    continue
                if c_conflict.conflict_kind == "fact_conflict":
                    old_f = fact_repo.get_visible_by_id(
                        uuid.UUID(c_conflict.existing_id),
                        actor_user_id=actor_user_id,
                        for_update=True,
                    )
                    if (
                        old_f is not None
                        and old_f.owner_id == actor_user_id
                        and old_f.status == "active"
                        and old_f.verification_status in ("unverified", "verified")
                    ):
                        old_f.verification_status = "disputed"
                        old_meta = dict(old_f.metadata_json or {})
                        old_meta["epistemic_origin"] = "conflicting"
                        old_f.metadata_json = old_meta
                        old_f.version += 1
                elif c_conflict.conflict_kind == "rule_conflict":
                    old_r = rule_repo.get_visible_by_id(
                        uuid.UUID(c_conflict.existing_id),
                        actor_user_id=actor_user_id,
                        for_update=True,
                    )
                    if (
                        old_r is not None
                        and old_r.owner_id == actor_user_id
                        and old_r.status == "active"
                    ):
                        old_r.is_enabled = False
                        old_rmeta = dict(old_r.metadata_json or {})
                        old_rmeta["epistemic_origin"] = "conflicting"
                        old_rmeta["verification_status"] = "disputed"
                        old_r.metadata_json = old_rmeta
                        old_r.version += 1

            new_fids, new_rids = self._persist_validated_candidates_in_session(
                uow.session,
                actor_user_id=actor_user_id,
                source_id=proposal.source_id,
                entities=raw_entities,
                relations=raw_relations,
                facts=raw_facts,
                rules=raw_rules,
                proposal_id=proposal.id,
                epistemic_override=None,
                verification_status_override="unverified",
                disputed_item_ids=disputed_item_ids,
                fallback_title=proposal.title,
                fallback_raw_content=proposal.raw_excerpt,
            )
            proposal.persisted_fact_ids_json = list(
                dict.fromkeys(list(proposal.persisted_fact_ids_json or []) + new_fids)
            )
            proposal.persisted_rule_ids_json = list(
                dict.fromkeys(list(proposal.persisted_rule_ids_json or []) + new_rids)
            )
            for f_item in cands.get("facts", []):
                if f_item.get("item_id") in disputed_item_ids:
                    f_item["epistemic_status"] = "conflicting"
                f_item["needs_confirmation"] = False
            for r_item in cands.get("rules", []):
                if r_item.get("item_id") in disputed_item_ids:
                    r_item["epistemic_status"] = "conflicting"
                r_item["needs_confirmation"] = False
            proposal.lifecycle_stage = "partially_persisted"
            proposal.candidates_json = cands
            proposal.epistemic_summary_json = _build_epistemic_summary(
                facts=cands.get("facts", []),
                rules=cands.get("rules", []),
                conflicts=cands.get("conflicts", []),
                ambiguities=cands.get("ambiguities", []),
            )
            proposal.version += 1
            uow.commit()
            return AutonomousProposalSpec.from_orm_model(proposal)

    @staticmethod
    def _archive_orphaned_conversational_sources_in_session(
        session: Session,
        *,
        actor_user_id: uuid.UUID,
        archived_fact_ids: Sequence[uuid.UUID],
    ) -> None:
        """Archive user conversational sources once all facts backed by them are archived."""
        if not archived_fact_ids:
            return
        session.flush()
        source_ids = session.scalars(
            select(KnowledgeFactEvidence.source_id)
            .where(KnowledgeFactEvidence.fact_id.in_(archived_fact_ids))
            .distinct()
        ).all()
        for sid in source_ids:
            src = session.scalars(
                select(KnowledgeSource)
                .where(
                    KnowledgeSource.id == sid,
                    KnowledgeSource.scope == "user",
                    KnowledgeSource.owner_id == actor_user_id,
                    KnowledgeSource.status == "active",
                )
                .with_for_update()
            ).first()
            if src is None:
                continue
            meta = src.metadata_json if isinstance(src.metadata_json, Mapping) else {}
            if meta.get("file_format") != "conversational_text":
                continue
            remaining_active = session.scalars(
                select(KnowledgeFact.id)
                .join(KnowledgeFactEvidence, KnowledgeFactEvidence.fact_id == KnowledgeFact.id)
                .where(
                    KnowledgeFactEvidence.source_id == sid,
                    KnowledgeFact.status == "active",
                    KnowledgeFact.verification_status != "deprecated",
                )
            ).first()
            if remaining_active is None:
                src.status = "archived"
                src.deleted_at = None
                session.flush()
                _enqueue_source_cleanup_outbox(session, source=src)

    def archive_knowledge_by_topic(
        self,
        *,
        actor_user_id: uuid.UUID,
        topic_terms: Sequence[str],
        prefer_rules_only: bool = False,
    ) -> dict[str, list[dict[str, str]]]:
        """Safely archive owner-scoped active facts and/or rules matching 'forget ...' keywords."""
        terms = [t.strip().lower() for t in topic_terms if len(t.strip()) >= 3]
        if not terms:
            return {"archived_rules": [], "archived_facts": []}

        archived_rules: list[dict[str, str]] = []
        archived_facts: list[dict[str, str]] = []

        with self._uow_factory() as uow:
            if not prefer_rules_only:
                active_facts = uow.session.scalars(
                    select(KnowledgeFact)
                    .where(
                        KnowledgeFact.scope == "user",
                        KnowledgeFact.owner_id == actor_user_id,
                        KnowledgeFact.status == "active",
                        KnowledgeFact.verification_status != "deprecated",
                    )
                    .with_for_update()
                ).all()
                if active_facts:
                    ent_ids: set[uuid.UUID] = set()
                    rel_ids: set[uuid.UUID] = set()
                    for fact in active_facts:
                        ent_ids.add(fact.subject_entity_id)
                        rel_ids.add(fact.relation_id)
                        if fact.object_entity_id is not None:
                            ent_ids.add(fact.object_entity_id)
                    ent_map = {
                        e.id: e
                        for e in uow.session.scalars(
                            select(KnowledgeEntity).where(KnowledgeEntity.id.in_(ent_ids))
                        ).all()
                    }
                    rel_map = {
                        rel.id: rel
                        for rel in uow.session.scalars(
                            select(KnowledgeRelation).where(KnowledgeRelation.id.in_(rel_ids))
                        ).all()
                    }
                    strong_matches: list[tuple[KnowledgeFact, str]] = []
                    any_matches: list[tuple[KnowledgeFact, str]] = []
                    for fact in active_facts:
                        subj = ent_map.get(fact.subject_entity_id)
                        rel = rel_map.get(fact.relation_id)
                        obj_ent = (
                            ent_map.get(fact.object_entity_id)
                            if fact.object_entity_id is not None
                            else None
                        )
                        subj_label = subj.name if subj is not None else str(fact.subject_entity_id)
                        rel_label = rel.name if rel is not None else str(fact.relation_id)
                        obj_label = (
                            obj_ent.name
                            if obj_ent is not None
                            else (fact.object_value or "")
                        )
                        haystack = " ".join(
                            part
                            for part in (
                                subj.slug if subj is not None else "",
                                subj_label,
                                rel.slug if rel is not None else "",
                                rel_label,
                                obj_ent.slug if obj_ent is not None else "",
                                obj_label,
                            )
                            if part
                        ).lower()
                        summary = f"{subj_label} -> {rel_label}: {obj_label}".strip(": ")
                        if all(t in haystack for t in terms):
                            strong_matches.append((fact, summary))
                        elif len(terms) == 1 and any(t in haystack for t in terms):
                            any_matches.append((fact, summary))

                    chosen_facts = strong_matches if strong_matches else any_matches
                    archived_fact_uuids: list[uuid.UUID] = []
                    for fact, summary in chosen_facts:
                        fact.status = "archived"
                        fact.verification_status = "deprecated"
                        fact.version += 1
                        archived_fact_uuids.append(fact.id)
                        archived_facts.append({"id": str(fact.id), "summary": summary[:160]})
                    if archived_fact_uuids:
                        self._archive_orphaned_conversational_sources_in_session(
                            uow.session,
                            actor_user_id=actor_user_id,
                            archived_fact_ids=archived_fact_uuids,
                        )

            rules = uow.session.scalars(
                select(KnowledgeRule)
                .where(
                    KnowledgeRule.scope == "user",
                    KnowledgeRule.owner_id == actor_user_id,
                    KnowledgeRule.status == "active",
                )
                .with_for_update()
            ).all()
            strong_rule_matches = [
                r
                for r in rules
                if all(t in f"{r.slug} {r.name} {r.description}".lower() for t in terms)
            ]
            fallback_rule_matches = [
                r
                for r in rules
                if any(t in f"{r.slug} {r.name} {r.description}".lower() for t in terms)
            ]
            chosen_rules: list[KnowledgeRule] = []
            if prefer_rules_only:
                chosen_rules = strong_rule_matches or fallback_rule_matches
            elif strong_rule_matches:
                chosen_rules = strong_rule_matches
            elif not archived_facts and len(terms) == 1:
                chosen_rules = fallback_rule_matches

            for r in chosen_rules:
                r.status = "archived"
                r.is_enabled = False
                r.version += 1
                archived_rules.append({"id": str(r.id), "slug": r.slug, "name": r.name})

            uow.commit()
        return {"archived_rules": archived_rules, "archived_facts": archived_facts}

    def archive_rules_by_topic(
        self,
        *,
        actor_user_id: uuid.UUID,
        topic_terms: Sequence[str],
    ) -> list[dict[str, str]]:
        """Safely archive owner-scoped active rules matching 'forget ...' keywords."""
        result = self.archive_knowledge_by_topic(
            actor_user_id=actor_user_id,
            topic_terms=topic_terms,
            prefer_rules_only=True,
        )
        return result["archived_rules"]

    def cancel_proposal(
        self,
        *,
        proposal_id: uuid.UUID,
        actor_user_id: uuid.UUID,
    ) -> AutonomousProposalSpec:
        """Cancel an in-flight or awaiting proposal cleanly."""
        with self._uow_factory() as uow:
            proposal = uow.session.scalars(
                select(KnowledgeAcquisitionProposal)
                .where(
                    KnowledgeAcquisitionProposal.id == proposal_id,
                    KnowledgeAcquisitionProposal.owner_id == actor_user_id,
                    KnowledgeAcquisitionProposal.deleted_at.is_(None),
                )
                .with_for_update()
            ).first()
            if proposal is None:
                raise NotFoundError("Autonomous knowledge proposal not found.")
            if proposal.lifecycle_stage == "persisted":
                raise ConflictError("Persisted proposals cannot be cancelled; use reject instead.")
            proposal.lifecycle_stage = "cancelled"
            proposal.version += 1
            uow.commit()
            return AutonomousProposalSpec.from_orm_model(proposal)

    async def retry_proposal_async(
        self,
        *,
        proposal_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        llm_assist: LlmTextAssistFn | None = None,
    ) -> AutonomousProposalSpec:
        """Retry a cancelled or failed proposal idempotently."""
        with self._uow_factory() as uow:
            proposal = uow.session.scalars(
                select(KnowledgeAcquisitionProposal).where(
                    KnowledgeAcquisitionProposal.id == proposal_id,
                    KnowledgeAcquisitionProposal.owner_id == actor_user_id,
                    KnowledgeAcquisitionProposal.deleted_at.is_(None),
                )
            ).first()
            if proposal is None:
                raise NotFoundError("Autonomous knowledge proposal not found.")
            raw_text = proposal.raw_excerpt
            src_title = proposal.title
            conv_id = proposal.conversation_id
            if proposal.source_id is not None:
                src = KnowledgeSourceRepository(uow.session).get_visible_by_id(
                    proposal.source_id,
                    actor_user_id=actor_user_id,
                )
                if src is not None and src.raw_content:
                    raw_text = src.raw_content

        if not raw_text.strip():
            raise ValidationError("Proposal has no recoverable text content to retry.")
        return await self.ingest_natural_text_async(
            actor_user_id=actor_user_id,
            content=raw_text,
            title=src_title,
            input_mode="retry",
            conversation_id=conv_id,
            auto_persist=True,
            epistemic_default="extracted",
            llm_assist=llm_assist,
        )

    def list_proposals(
        self,
        *,
        actor_user_id: uuid.UUID,
        conversation_id: uuid.UUID | None = None,
        lifecycle_stage: AcquisitionLifecycleStage | None = None,
        page: PageRequest | None = None,
    ) -> AutonomousProposalPage:
        req = page or PageRequest()
        if (
            lifecycle_stage is not None
            and lifecycle_stage not in ACQUISITION_LIFECYCLE_STAGE_VALUES
        ):
            raise ValidationError(
                "Unsupported lifecycle_stage.", details={"field": "lifecycle_stage"}
            )

        with self._uow_factory() as uow:
            filters = [
                KnowledgeAcquisitionProposal.owner_id == actor_user_id,
                KnowledgeAcquisitionProposal.scope == "user",
                KnowledgeAcquisitionProposal.deleted_at.is_(None),
            ]
            if conversation_id is not None:
                filters.append(KnowledgeAcquisitionProposal.conversation_id == conversation_id)
            if lifecycle_stage is not None:
                filters.append(KnowledgeAcquisitionProposal.lifecycle_stage == lifecycle_stage)

            total = uow.session.query(KnowledgeAcquisitionProposal).filter(*filters).count()
            rows = uow.session.scalars(
                select(KnowledgeAcquisitionProposal)
                .where(*filters)
                .order_by(KnowledgeAcquisitionProposal.created_at.desc())
                .offset(req.offset)
                .limit(req.limit)
            ).all()
            return AutonomousProposalPage(
                items=tuple(AutonomousProposalSpec.from_orm_model(r) for r in rows),
                total=total,
                limit=req.limit,
                offset=req.offset,
            )

    def get_proposal(
        self,
        *,
        proposal_id: uuid.UUID,
        actor_user_id: uuid.UUID,
    ) -> AutonomousProposalSpec:
        with self._uow_factory() as uow:
            proposal = uow.session.scalars(
                select(KnowledgeAcquisitionProposal).where(
                    KnowledgeAcquisitionProposal.id == proposal_id,
                    KnowledgeAcquisitionProposal.owner_id == actor_user_id,
                    KnowledgeAcquisitionProposal.deleted_at.is_(None),
                )
            ).first()
            if proposal is None:
                raise NotFoundError("Autonomous knowledge proposal not found.")
            return AutonomousProposalSpec.from_orm_model(proposal)


__all__ = [
    "AutonomousKnowledgeService",
    "AutonomousProposalSpec",
    "DetectedConflict",
    "PROPOSAL_RESOLUTION_ACTIONS",
    "ProposalResolutionAction",
]
