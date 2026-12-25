"""Transactional application service orchestrating deterministic knowledge inference.

Transaction & Locking Discipline:
    1. Read phase: loads an immutable, bounded ``KnowledgeSnapshot`` in a short
       read-only ``UnitOfWork`` and closes the database transaction BEFORE pure
       in-memory inference executes.
    2. Compute phase: executes forward or backward chaining purely in memory
       with zero open database transactions or row locks.
    3. Optional write phase (``persist_derived=True`` only): opens a separate
       short ``UnitOfWork``, acquires a transaction-scoped advisory lock on the
       scope's ``rule_derived`` source key (on PostgreSQL), pre-locks entities,
       relations, and source in canonical ``entities -> relations -> sources ->
       facts`` order, and persists derived facts idempotently via
       ``create_fact_in_session(..., deduplicate=True)``.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nexa_ai.core.exceptions import ValidationError
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.contracts import (
    EvidenceInput,
    KnowledgeEntitySpec,
    KnowledgeFactSpec,
    KnowledgeRelationSpec,
    KnowledgeScope,
    normalize_utc_datetime,
)
from nexa_ai.knowledge.inference import (
    BackwardChainQuery,
    BackwardChainResult,
    ConflictResolutionPolicy,
    DerivedFact,
    ForwardChainResult,
    InferenceLimits,
    KnowledgeSnapshot,
    run_backward_chaining,
    run_forward_chaining,
)
from nexa_ai.knowledge.models import KnowledgeSource
from nexa_ai.knowledge.repositories import (
    KnowledgeEntityRepository,
    KnowledgeFactRepository,
    KnowledgeRelationRepository,
    KnowledgeRuleRepository,
    KnowledgeSourceRepository,
)
from nexa_ai.knowledge.rules import KnowledgeRuleSpec
from nexa_ai.knowledge.services import (
    _resolve_actor_scope,
    create_fact_in_session,
)


def _advisory_lock_key(namespace: str, value: str) -> int:
    digest = hashlib.sha256(f"{namespace}:{value}".encode()).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


def _acquire_pg_advisory_xact_lock(session: Session, *, namespace: str, value: str) -> None:
    bind = session.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return
    key = _advisory_lock_key(namespace, value)
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def _get_or_create_rule_derived_source(
    session: Session,
    *,
    scope: KnowledgeScope,
    owner_id: uuid.UUID | None,
) -> KnowledgeSource:
    owner_tag = str(owner_id) if owner_id is not None else "system"
    content_hash = hashlib.sha256(
        f"nexa:rule_derived:{scope}:{owner_tag}".encode()
    ).hexdigest()
    source_repo = KnowledgeSourceRepository(session)
    existing = source_repo.get_by_content_hash(
        content_hash=content_hash,
        scope=scope,
        owner_id=owner_id,
        for_update=True,
    )
    if existing is not None:
        return existing

    source = KnowledgeSource(
        source_type="rule_derived",
        title="Deterministic Inference Engine",
        uri=None,
        content_hash=content_hash,
        scope=scope,
        owner_id=owner_id,
        metadata_json={"generator": "nexa_ai.knowledge.inference"},
    )
    try:
        with session.begin_nested():
            source_repo.add(source)
            session.flush()
        return source
    except IntegrityError:
        winner = source_repo.get_by_content_hash(
            content_hash=content_hash,
            scope=scope,
            owner_id=owner_id,
            for_update=True,
        )
        if winner is None:
            raise
        return winner


class KnowledgeInferenceService:
    """Transactional service for deterministic forward and backward chaining."""

    def __init__(self, uow_factory: Callable[[], UnitOfWork]) -> None:
        self._uow_factory = uow_factory

    def _load_snapshot(
        self,
        *,
        actor_user_id: uuid.UUID | None,
        include_system: bool,
        as_of: datetime | None,
        rule_ids: Sequence[uuid.UUID] | None,
        limits: InferenceLimits,
    ) -> KnowledgeSnapshot:
        if not isinstance(include_system, bool):
            raise ValidationError(
                "include_system must be a boolean.",
                details={"field": "include_system"},
            )
        norm_as_of = normalize_utc_datetime(as_of, field="as_of")
        rule_id_filter: set[uuid.UUID] | None = None
        if rule_ids is not None:
            if isinstance(rule_ids, (str, bytes)) or not isinstance(rule_ids, Sequence):
                raise ValidationError(
                    "rule_ids must be a sequence of UUIDs.",
                    details={"field": "rule_ids"},
                )
            rule_id_filter = set()
            for rid in rule_ids:
                if not isinstance(rid, uuid.UUID):
                    raise ValidationError(
                        "rule_ids must contain valid UUID instances.",
                        details={"field": "rule_ids"},
                    )
                rule_id_filter.add(rid)

        with self._uow_factory() as uow:
            entity_repo = KnowledgeEntityRepository(uow.session)
            relation_repo = KnowledgeRelationRepository(uow.session)
            fact_repo = KnowledgeFactRepository(uow.session)
            rule_repo = KnowledgeRuleRepository(uow.session)

            # Always load visible system entities/relations alongside user records so
            # user-owned facts/rules referencing shared system vocabulary resolve cleanly.
            entities_orm, ent_trunc = entity_repo.list_active_for_inference(
                actor_user_id=actor_user_id,
                include_system=True,
                limit=limits.max_snapshot_entities,
            )
            relations_orm, rel_trunc = relation_repo.list_active_for_inference(
                actor_user_id=actor_user_id,
                include_system=True,
                limit=limits.max_snapshot_relations,
            )
            facts_orm, fact_trunc = fact_repo.list_active_for_inference(
                actor_user_id=actor_user_id,
                include_system=include_system,
                as_of=norm_as_of,
                limit=limits.max_snapshot_facts,
            )
            rules_orm, rule_trunc = rule_repo.list_runnable_for_inference(
                actor_user_id=actor_user_id,
                include_system=include_system,
                rule_ids=tuple(rule_id_filter) if rule_id_filter is not None else None,
                limit=limits.max_rules,
            )

            return KnowledgeSnapshot(
                entities=tuple(KnowledgeEntitySpec.from_orm_model(e) for e in entities_orm),
                relations=tuple(KnowledgeRelationSpec.from_orm_model(r) for r in relations_orm),
                facts=tuple(KnowledgeFactSpec.from_orm_model(f) for f in facts_orm),
                rules=tuple(KnowledgeRuleSpec.from_orm_model(r) for r in rules_orm),
                truncated=ent_trunc or rel_trunc or fact_trunc or rule_trunc,
                as_of=norm_as_of,
            )

    def run_forward(
        self,
        *,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        include_system: bool = True,
        as_of: datetime | None = None,
        rule_ids: Sequence[uuid.UUID] | None = None,
        conflict_policy: ConflictResolutionPolicy = "mark_disputed",
        persist_derived: bool = False,
        persist_scope: KnowledgeScope = "user",
        limits: InferenceLimits | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> ForwardChainResult:
        """Load visible knowledge, run deterministic forward chaining, and optionally persist."""
        if not isinstance(persist_derived, bool):
            raise ValidationError(
                "persist_derived must be a boolean.",
                details={"field": "persist_derived"},
            )
        persist_owner_id: uuid.UUID | None = None
        if persist_derived:
            persist_owner_id = _resolve_actor_scope(
                scope=persist_scope,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
            )

        eff_limits = limits or InferenceLimits()
        snapshot = self._load_snapshot(
            actor_user_id=actor_user_id,
            include_system=include_system,
            as_of=as_of,
            rule_ids=rule_ids,
            limits=eff_limits,
        )

        # Pure in-memory reasoning: no database transaction held open.
        result = run_forward_chaining(
            snapshot,
            conflict_policy=conflict_policy,
            limits=eff_limits,
            cancel_check=cancel_check,
        )

        if not persist_derived or not result.derived_facts:
            return result

        persisted_derived = self._persist_derived_facts(
            result.derived_facts,
            snapshot=snapshot,
            persist_scope=persist_scope,
            persist_owner_id=persist_owner_id,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
        )
        return ForwardChainResult(
            derived_facts=persisted_derived,
            emitted_flags=result.emitted_flags,
            conflicts=result.conflicts,
            termination_reason=result.termination_reason,
            complete=result.complete,
            truncated=result.truncated,
            trace=result.trace,
        )

    def _persist_derived_facts(
        self,
        derived_facts: tuple[DerivedFact, ...],
        *,
        snapshot: KnowledgeSnapshot,
        persist_scope: KnowledgeScope,
        persist_owner_id: uuid.UUID | None,
        actor_user_id: uuid.UUID | None,
        is_admin: bool,
    ) -> tuple[DerivedFact, ...]:
        entities_by_id = {e.id: e for e in snapshot.entities}
        relations_by_id = {r.id: r for r in snapshot.relations}

        eligible: list[DerivedFact] = []
        for item in derived_facts:
            if persist_scope == "system":
                subj = entities_by_id.get(item.subject_entity_id)
                rel = relations_by_id.get(item.relation_id)
                obj = (
                    entities_by_id.get(item.object_entity_id)
                    if item.object_entity_id is not None
                    else None
                )
                if (
                    subj is None
                    or subj.scope != "system"
                    or rel is None
                    or rel.scope != "system"
                    or (obj is not None and obj.scope != "system")
                ):
                    continue
            eligible.append(item)

        if not eligible:
            return derived_facts

        persisted_ids: dict[str, uuid.UUID] = {}
        with self._uow_factory() as uow:
            owner_tag = str(persist_owner_id) if persist_owner_id is not None else "system"
            _acquire_pg_advisory_xact_lock(
                uow.session,
                namespace="knowledge_inference_persist",
                value=f"{persist_scope}:{owner_tag}",
            )

            entity_repo = KnowledgeEntityRepository(uow.session)
            relation_repo = KnowledgeRelationRepository(uow.session)
            source_repo = KnowledgeSourceRepository(uow.session)

            # Canonical batch-wide lock order: entities -> relations -> sources -> facts.
            all_entity_ids: list[uuid.UUID] = []
            all_relation_ids: list[uuid.UUID] = []
            for item in eligible:
                all_entity_ids.append(item.subject_entity_id)
                if item.object_entity_id is not None:
                    all_entity_ids.append(item.object_entity_id)
                all_relation_ids.append(item.relation_id)
            entity_repo.lock_in_order(all_entity_ids)
            relation_repo.lock_in_order(all_relation_ids)

            derived_source = _get_or_create_rule_derived_source(
                uow.session,
                scope=persist_scope,
                owner_id=persist_owner_id,
            )
            source_repo.get_visible_by_ids_for_update(
                [derived_source.id],
                actor_user_id=actor_user_id,
            )

            for item in eligible:
                premise_summary = ",".join(str(fid) for fid in item.premise_fact_ids[:10])
                excerpt = (
                    f"Derived by rule '{item.derived_by_rule_slug}' v{item.derived_by_rule_version}"
                    + (f" from facts [{premise_summary}]" if premise_summary else "")
                )[:500]
                locator = f"rule:{item.derived_by_rule_slug}:v{item.derived_by_rule_version}"[:200]
                evidence = (
                    EvidenceInput(
                        source_id=derived_source.id,
                        excerpt=excerpt,
                        locator=locator,
                        source_confidence=item.confidence,
                    ),
                )
                meta = {
                    "derived_by_rule_id": str(item.derived_by_rule_id),
                    "derived_by_rule_slug": item.derived_by_rule_slug,
                    "derived_by_rule_version": item.derived_by_rule_version,
                    "derivation_depth": item.derivation_depth,
                    "premise_fact_ids": [str(fid) for fid in item.premise_fact_ids],
                }
                fact, _dedup = create_fact_in_session(
                    uow.session,
                    subject_entity_id=item.subject_entity_id,
                    relation_id=item.relation_id,
                    evidence=evidence,
                    object_entity_id=item.object_entity_id,
                    object_value=item.object_value,
                    object_datatype=item.object_datatype,
                    polarity=item.polarity,
                    confidence=item.confidence,
                    verification_status=item.verification_status,
                    metadata=meta,
                    scope=persist_scope,
                    actor_user_id=actor_user_id,
                    is_admin=is_admin,
                    deduplicate=True,
                )
                persisted_ids[item.canonical_key] = fact.id

            uow.commit()

        updated: list[DerivedFact] = []
        for item in derived_facts:
            pid = persisted_ids.get(item.canonical_key)
            if pid is not None:
                updated.append(
                    DerivedFact(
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
                        premise_fact_ids=item.premise_fact_ids,
                        premise_derived_keys=item.premise_derived_keys,
                        derivation_depth=item.derivation_depth,
                        persisted_fact_id=pid,
                    )
                )
            else:
                updated.append(item)
        return tuple(updated)

    def prove_fact(
        self,
        query: BackwardChainQuery,
        *,
        actor_user_id: uuid.UUID | None = None,
        include_system: bool = True,
        rule_ids: Sequence[uuid.UUID] | None = None,
        limits: InferenceLimits | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> BackwardChainResult:
        """Load visible knowledge and execute bounded backward-chaining proof search."""
        if not isinstance(query, BackwardChainQuery):
            raise ValidationError(
                "query must be a BackwardChainQuery instance.",
                details={"field": "query"},
            )
        eff_limits = limits or InferenceLimits()
        snapshot = self._load_snapshot(
            actor_user_id=actor_user_id,
            include_system=include_system,
            as_of=query.as_of,
            rule_ids=rule_ids,
            limits=eff_limits,
        )
        return run_backward_chaining(
            snapshot,
            query,
            limits=eff_limits,
            cancel_check=cancel_check,
        )
