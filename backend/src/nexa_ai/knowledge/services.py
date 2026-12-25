"""Transactional domain service for the Nexa-AI structured knowledge base.

Canonical Lock Ordering (preventing deadlocks under concurrent PostgreSQL writes):
    1. ``knowledge_entities`` rows locked in ascending UUID order
    2. ``knowledge_relations`` row locked ``FOR UPDATE``
    3. ``knowledge_sources`` rows locked in ascending UUID order
    4. ``knowledge_facts`` rows locked in ascending UUID order

Deterministic Contradiction & Verification-Status Policy:
    - Contradictory assertions are NEVER silently overwritten; all competing
      assertions are preserved with their own provenance.
    - When a new active fact has opposing ``polarity`` on the same SPO target,
      or introduces a distinct active ``affirmed`` target on a ``is_functional``
      relation, the new fact is recorded with ``verification_status='disputed'``
      and existing conflicting active ``unverified``/``verified`` assertions in
      the same scope are transitioned to ``'disputed'`` (incrementing ``version``).
"""

from __future__ import annotations

import uuid
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from nexa_ai.core.orm import utc_now
from nexa_ai.core.repository import PageRequest
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.contracts import (
    FACT_POLARITY_VALUES,
    KNOWLEDGE_SCOPE_VALUES,
    MAX_CYCLE_CHECK_DEPTH,
    SOURCE_TYPE_VALUES,
    VERIFICATION_STATUS_VALUES,
    EvidenceInput,
    FactPolarity,
    KnowledgeEntitySpec,
    KnowledgeFactSpec,
    KnowledgeRelationSpec,
    KnowledgeScope,
    KnowledgeSourceSpec,
    KnowledgeStatus,
    ObjectDatatype,
    SourceType,
    VerificationStatus,
    _has_ascii_control_chars,
    _require_valid_utf8,
    normalize_aliases,
    normalize_entity_type,
    normalize_knowledge_description,
    normalize_knowledge_name,
    normalize_knowledge_slug,
    normalize_utc_datetime,
    validate_confidence,
    validate_content_hash,
    validate_knowledge_metadata,
    validate_object_target,
    validate_source_uri,
    validate_temporal_bounds,
)
from nexa_ai.knowledge.models import (
    KnowledgeEntity,
    KnowledgeFact,
    KnowledgeFactEvidence,
    KnowledgeRelation,
    KnowledgeSource,
)
from nexa_ai.knowledge.repositories import (
    KnowledgeDocumentSegmentRepository,
    KnowledgeEntityRepository,
    KnowledgeFactRepository,
    KnowledgeRelationRepository,
    KnowledgeSemanticOutboxRepository,
    KnowledgeSourceRepository,
)


class _UnsetType:
    """Sentinel distinguishing omitted PATCH fields from explicit None."""


UNSET = _UnsetType()


def _require_expected_version(expected_version: int) -> None:
    if (
        isinstance(expected_version, bool)
        or not isinstance(expected_version, int)
        or expected_version < 1
    ):
        raise ValidationError(
            "expected_version must be >= 1.",
            details={"field": "expected_version"},
        )


def _enforce_required_scope(
    record: KnowledgeEntity | KnowledgeRelation | KnowledgeSource | KnowledgeFact,
    *,
    required_scope: KnowledgeScope | None,
    resource_name: str,
) -> None:
    if required_scope is not None and record.scope != required_scope:
        raise NotFoundError(f"{resource_name.capitalize()} not found.")


def _as_utc_or_none(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _is_source_content_hash_conflict(exc: IntegrityError) -> bool:
    diag = getattr(exc.orig, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    if constraint_name in {
        "uq_knowledge_sources_system_content_hash",
        "uq_knowledge_sources_owner_content_hash",
    }:
        return True
    msg = str(exc.orig).lower()
    return (
        "uq_knowledge_sources_system_content_hash" in msg
        or "uq_knowledge_sources_owner_content_hash" in msg
        or "unique constraint failed: knowledge_sources.content_hash" in msg
        or "unique constraint failed: knowledge_sources.owner_id, knowledge_sources.content_hash"
        in msg
    )


def _resolve_actor_scope(
    *,
    scope: KnowledgeScope,
    actor_user_id: uuid.UUID | None,
    is_admin: bool,
) -> uuid.UUID | None:
    if scope not in KNOWLEDGE_SCOPE_VALUES:
        raise ValidationError("Unsupported knowledge scope.", details={"field": "scope"})
    if scope == "system":
        if not is_admin:
            raise PermissionDeniedError(
                "Administrator privileges are required to manage system knowledge.",
            )
        return None
    if actor_user_id is None:
        raise ValidationError(
            "User-scoped knowledge requires an authenticated actor.",
            details={"field": "actor_user_id"},
        )
    return actor_user_id


def _assert_mutation_permission(
    record: KnowledgeEntity | KnowledgeRelation | KnowledgeSource | KnowledgeFact,
    *,
    actor_user_id: uuid.UUID | None,
    is_admin: bool,
    resource_name: str,
) -> None:
    if record.scope == "system":
        if not is_admin:
            raise PermissionDeniedError(
                f"Administrator privileges are required to modify system {resource_name}.",
            )
        return
    if actor_user_id is None or record.owner_id != actor_user_id:
        raise NotFoundError(f"{resource_name.capitalize()} not found.")


def _check_acyclic_in_session(
    session: Session,
    *,
    subject_entity_id: uuid.UUID,
    object_entity_id: uuid.UUID,
    relation_id: uuid.UUID,
    scope: KnowledgeScope,
    actor_user_id: uuid.UUID | None,
) -> None:
    """Bounded BFS verifying subject is not reachable from object."""
    fact_repo = KnowledgeFactRepository(session)
    scope_actor = None if scope == "system" else actor_user_id
    visited: set[uuid.UUID] = {object_entity_id}
    frontier: deque[uuid.UUID] = deque([object_entity_id])
    depth = 0

    while frontier and depth < MAX_CYCLE_CHECK_DEPTH:
        batch = list(frontier)
        frontier.clear()
        edges = fact_repo.list_active_entity_neighbors(
            entity_ids=batch,
            relation_id=relation_id,
            actor_user_id=scope_actor,
        )
        for _src, dst in edges:
            if dst == subject_entity_id:
                raise ValidationError(
                    "Fact would introduce a cycle on an acyclic relation.",
                    details={"field": "object_entity_id"},
                )
            if dst not in visited:
                visited.add(dst)
                frontier.append(dst)
        depth += 1

    if frontier:
        raise ValidationError(
            "Acyclic relation traversal depth limit exceeded.",
            details={"field": "object_entity_id", "max_depth": MAX_CYCLE_CHECK_DEPTH},
        )


def create_fact_in_session(
    session: Session,
    *,
    subject_entity_id: uuid.UUID,
    relation_id: uuid.UUID,
    evidence: Sequence[EvidenceInput],
    object_entity_id: uuid.UUID | None = None,
    object_value: str | None = None,
    object_datatype: ObjectDatatype | None = None,
    polarity: FactPolarity = "affirmed",
    confidence: float = 1.0,
    verification_status: VerificationStatus = "unverified",
    valid_from: datetime | None = None,
    valid_until: datetime | None = None,
    metadata: Mapping[str, Any] | None = None,
    scope: KnowledgeScope = "user",
    actor_user_id: uuid.UUID | None = None,
    is_admin: bool = False,
    deduplicate: bool = False,
) -> tuple[KnowledgeFact, bool]:
    """Validate, lock in canonical order, and persist/deduplicate a fact in ``session``.

    Returns ``(fact_orm, deduplicated)`` without committing ``session``.
    """
    owner_id = _resolve_actor_scope(
        scope=scope,
        actor_user_id=actor_user_id,
        is_admin=is_admin,
    )
    if not evidence:
        raise ValidationError(
            "At least one evidence source is required to assert a fact.",
            details={"field": "evidence"},
        )
    if polarity not in FACT_POLARITY_VALUES:
        raise ValidationError("Unsupported fact polarity.", details={"field": "polarity"})
    if verification_status not in VERIFICATION_STATUS_VALUES:
        raise ValidationError(
            "Unsupported verification_status.",
            details={"field": "verification_status"},
        )
    clean_confidence = validate_confidence(confidence, field="confidence")
    norm_from, norm_until = validate_temporal_bounds(valid_from, valid_until)
    clean_obj_id, clean_obj_val, clean_obj_dt = validate_object_target(
        object_entity_id=object_entity_id,
        object_value=object_value,
        object_datatype=object_datatype,
    )
    clean_meta = validate_knowledge_metadata(metadata)

    entity_repo = KnowledgeEntityRepository(session)
    relation_repo = KnowledgeRelationRepository(session)
    source_repo = KnowledgeSourceRepository(session)
    fact_repo = KnowledgeFactRepository(session)

    # Canonical lock order: entities -> relation -> sources -> facts.
    entity_ids = [subject_entity_id]
    if clean_obj_id is not None:
        entity_ids.append(clean_obj_id)
    locked_entities = {item.id: item for item in entity_repo.lock_in_order(entity_ids)}

    subject = locked_entities.get(subject_entity_id)
    if subject is None or subject.status != "active":
        raise NotFoundError("Subject knowledge entity not found.")
    if subject.scope == "user" and subject.owner_id != actor_user_id:
        raise NotFoundError("Subject knowledge entity not found.")
    if scope == "system" and subject.scope != "system":
        raise ValidationError(
            "System facts can only reference system-scoped entities.",
            details={"field": "subject_entity_id"},
        )

    if clean_obj_id is not None:
        obj_entity = locked_entities.get(clean_obj_id)
        if obj_entity is None or obj_entity.status != "active":
            raise NotFoundError("Object knowledge entity not found.")
        if obj_entity.scope == "user" and obj_entity.owner_id != actor_user_id:
            raise NotFoundError("Object knowledge entity not found.")
        if scope == "system" and obj_entity.scope != "system":
            raise ValidationError(
                "System facts can only reference system-scoped entities.",
                details={"field": "object_entity_id"},
            )

    relation = relation_repo.get_visible_by_id(
        relation_id,
        actor_user_id=actor_user_id,
        for_update=True,
    )
    if relation is None or relation.status != "active":
        raise NotFoundError("Knowledge relation not found.")
    if scope == "system" and relation.scope != "system":
        raise ValidationError(
            "System facts can only reference system-scoped relations.",
            details={"field": "relation_id"},
        )

    source_ids = [ev.source_id for ev in evidence]
    locked_sources = {
        src.id: src
        for src in source_repo.get_visible_by_ids_for_update(
            source_ids,
            actor_user_id=actor_user_id,
        )
    }
    for ev in evidence:
        src = locked_sources.get(ev.source_id)
        if src is None:
            raise NotFoundError("Knowledge source not found.")
        if scope == "system" and src.scope != "system":
            raise ValidationError(
                "System facts can only reference system-scoped sources.",
                details={"field": "evidence"},
            )

    if deduplicate:
        existing_match = fact_repo.find_matching_active_fact(
            subject_entity_id=subject_entity_id,
            relation_id=relation_id,
            polarity=polarity,
            object_entity_id=clean_obj_id,
            object_value=clean_obj_val,
            object_datatype=clean_obj_dt,
            valid_from=norm_from,
            valid_until=norm_until,
            scope=scope,
            owner_id=owner_id,
            for_update=True,
        )
        if existing_match is not None:
            existing_pairs = {(ev.source_id, ev.locator) for ev in existing_match.evidence_links}
            added = False
            for ev in evidence:
                pair = (ev.source_id, ev.locator)
                if pair not in existing_pairs:
                    existing_pairs.add(pair)
                    fact_repo.add_evidence(
                        KnowledgeFactEvidence(
                            fact_id=existing_match.id,
                            source_id=ev.source_id,
                            excerpt=ev.excerpt,
                            locator=ev.locator,
                            source_confidence=ev.source_confidence,
                            observed_at=ev.observed_at,
                        )
                    )
                    added = True
            if added:
                session.flush()
                session.expire(existing_match, ["evidence_links"])
            return existing_match, True

    if clean_obj_id is not None and polarity == "affirmed":
        if subject_entity_id == clean_obj_id and not relation.allows_self_loop:
            raise ValidationError(
                "Self-loop facts are not allowed for this relation.",
                details={"field": "object_entity_id"},
            )
        if not relation.allows_cycles:
            _check_acyclic_in_session(
                session,
                subject_entity_id=subject_entity_id,
                object_entity_id=clean_obj_id,
                relation_id=relation_id,
                scope=scope,
                actor_user_id=actor_user_id,
            )

    existing_facts = fact_repo.find_conflicting_facts(
        subject_entity_id=subject_entity_id,
        relation_id=relation_id,
        scope=scope,
        owner_id=owner_id,
    )

    fact = KnowledgeFact(
        scope=scope,
        owner_id=owner_id,
        subject_entity_id=subject_entity_id,
        relation_id=relation_id,
        object_entity_id=clean_obj_id,
        object_value=clean_obj_val,
        object_datatype=clean_obj_dt,
        polarity=polarity,
        confidence=clean_confidence,
        verification_status=verification_status,
        valid_from=norm_from,
        valid_until=norm_until,
        verified_by_user_id=actor_user_id if verification_status == "verified" else None,
        verified_at=utc_now() if verification_status == "verified" else None,
        metadata_json=clean_meta,
    )

    conflicts: list[KnowledgeFact] = []
    for existing in existing_facts:
        same_target = _same_fact_target(fact, existing)
        if (same_target and existing.polarity != polarity) or (
            relation.is_functional
            and polarity == "affirmed"
            and existing.polarity == "affirmed"
            and not same_target
        ):
            conflicts.append(existing)

    if conflicts:
        fact.verification_status = "disputed"
        fact.verified_by_user_id = None
        fact.verified_at = None
        for conflict in conflicts:
            if conflict.verification_status in ("unverified", "verified"):
                conflict.verification_status = "disputed"
                conflict.verified_by_user_id = None
                conflict.verified_at = None
                conflict.version += 1

    fact_repo.add(fact)
    session.flush()

    for ev in evidence:
        fact_repo.add_evidence(
            KnowledgeFactEvidence(
                fact_id=fact.id,
                source_id=ev.source_id,
                excerpt=ev.excerpt,
                locator=ev.locator,
                source_confidence=ev.source_confidence,
                observed_at=ev.observed_at,
            )
        )
    session.flush()
    return fact, False


def _enqueue_source_cleanup_outbox(
    session: Session,
    *,
    source: KnowledgeSource,
) -> None:
    """Supersede pending upserts and enqueue delete jobs for all historical collections."""
    outbox_repo = KnowledgeSemanticOutboxRepository(session)
    seg_repo = KnowledgeDocumentSegmentRepository(session)
    outbox_repo.supersede_pending_upserts(source.id)
    targets = outbox_repo.list_distinct_upsert_targets_for_source(source.id)
    if not targets:
        return
    point_ids = seg_repo.list_ids_for_source(source.id)
    scope_val: KnowledgeScope = source.scope  # type: ignore[assignment]
    for collection_name, model_id, dimensions in targets:
        outbox_repo.enqueue(
            operation="delete",
            source_id=source.id,
            scope=scope_val,
            owner_id=source.owner_id,
            embedding_model=model_id,
            embedding_dimensions=dimensions,
            collection_name=collection_name,
            point_ids=point_ids,
        )


def _same_fact_target(a: KnowledgeFact, b: KnowledgeFact) -> bool:
    if a.object_entity_id is not None or b.object_entity_id is not None:
        return a.object_entity_id == b.object_entity_id
    return a.object_value == b.object_value and a.object_datatype == b.object_datatype


@dataclass(frozen=True, slots=True)
class KnowledgeEntityListPage:
    """Paginated slice of immutable ``KnowledgeEntitySpec`` items."""

    items: tuple[KnowledgeEntitySpec, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class KnowledgeFactPage:
    """Paginated slice of immutable ``KnowledgeFactSpec`` items."""

    items: tuple[KnowledgeFactSpec, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class KnowledgeRelationPage:
    """Paginated slice of immutable ``KnowledgeRelationSpec`` items."""

    items: tuple[KnowledgeRelationSpec, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class DocumentSegmentSearchHit:
    """Authoritative PostgreSQL lexical search hit over active document segments."""

    segment_id: uuid.UUID
    source: KnowledgeSourceSpec
    content: str
    segment_index: int
    locator: str
    matched_terms: int
    score: float


@dataclass(frozen=True, slots=True)
class KnowledgeSourcePage:
    """Paginated slice of immutable ``KnowledgeSourceSpec`` items."""

    items: tuple[KnowledgeSourceSpec, ...]
    total: int
    limit: int
    offset: int


class KnowledgeService:
    """Transactional application service for structured knowledge management."""

    def __init__(self, uow_factory: Callable[[], UnitOfWork]) -> None:
        self._uow_factory = uow_factory

    def create_entity(
        self,
        *,
        slug: str,
        name: str,
        entity_type: str,
        description: str | None = None,
        aliases: Sequence[str] | None = None,
        metadata: Mapping[str, Any] | None = None,
        scope: KnowledgeScope = "user",
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
    ) -> KnowledgeEntitySpec:
        owner_id = _resolve_actor_scope(
            scope=scope,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
        )
        clean_slug = normalize_knowledge_slug(slug)
        clean_name = normalize_knowledge_name(name)
        clean_type = normalize_entity_type(entity_type)
        clean_desc = normalize_knowledge_description(description)
        clean_aliases = list(normalize_aliases(aliases))
        clean_meta = validate_knowledge_metadata(metadata)

        with self._uow_factory() as uow:
            repo = KnowledgeEntityRepository(uow.session)
            entity = KnowledgeEntity(
                slug=clean_slug,
                name=clean_name,
                entity_type=clean_type,
                description=clean_desc,
                aliases_json=clean_aliases,
                scope=scope,
                owner_id=owner_id,
                metadata_json=clean_meta,
            )
            repo.add(entity)
            try:
                uow.session.flush()
                uow.commit()
            except IntegrityError as exc:
                uow.rollback()
                raise ConflictError(
                    "Knowledge entity slug already exists in this scope.",
                    error_code="knowledge_slug_conflict",
                ) from exc
            uow.session.refresh(entity)
            return KnowledgeEntitySpec.from_orm_model(entity)

    def list_entities(
        self,
        *,
        actor_user_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
        scope: KnowledgeScope | None = None,
        status: KnowledgeStatus | None = None,
        entity_type: str | None = None,
        query: str = "",
    ) -> KnowledgeEntityListPage:
        """List non-deleted (or status-filtered) entities visible to ``actor_user_id``."""
        if not isinstance(query, str):
            raise ValidationError("query must be a string.", details={"field": "query"})
        _require_valid_utf8(query, field="query")
        if _has_ascii_control_chars(query):
            raise ValidationError(
                "query cannot contain control characters.",
                details={"field": "query"},
            )
        if len(query) > 200:
            raise ValidationError("query cannot exceed 200 characters.", details={"field": "query"})
        clean_type = normalize_entity_type(entity_type) if entity_type is not None else None
        page_req = PageRequest(limit=limit, offset=offset)
        with self._uow_factory() as uow:
            repo = KnowledgeEntityRepository(uow.session)
            page = repo.list_visible(
                actor_user_id=actor_user_id,
                page=page_req,
                scope=scope,
                status=status,
                entity_type=clean_type,
                query=query,
            )
            return KnowledgeEntityListPage(
                items=tuple(KnowledgeEntitySpec.from_orm_model(item) for item in page.items),
                total=page.total,
                limit=page.limit,
                offset=page.offset,
            )

    def get_entity(
        self,
        entity_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None = None,
    ) -> KnowledgeEntitySpec:
        with self._uow_factory() as uow:
            repo = KnowledgeEntityRepository(uow.session)
            entity = repo.get_visible_by_id(entity_id, actor_user_id=actor_user_id)
            if entity is None:
                raise NotFoundError("Knowledge entity not found.")
            return KnowledgeEntitySpec.from_orm_model(entity)

    def update_entity(
        self,
        entity_id: uuid.UUID,
        *,
        expected_version: int,
        name: str | None = None,
        description: str | None = None,
        aliases: Sequence[str] | None = None,
        metadata: Mapping[str, Any] | None = None,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeEntitySpec:
        _require_expected_version(expected_version)

        with self._uow_factory() as uow:
            repo = KnowledgeEntityRepository(uow.session)
            entity = repo.get_visible_by_id(
                entity_id,
                actor_user_id=actor_user_id,
                for_update=True,
            )
            if entity is None:
                raise NotFoundError("Knowledge entity not found.")
            _enforce_required_scope(
                entity,
                required_scope=required_scope,
                resource_name="knowledge entity",
            )
            _assert_mutation_permission(
                entity,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
                resource_name="knowledge entity",
            )
            if entity.version != expected_version:
                raise ConflictError(
                    "Knowledge entity version conflict.",
                    error_code="knowledge_version_conflict",
                )

            changed = False
            if name is not None:
                clean_name = normalize_knowledge_name(name)
                if clean_name != entity.name:
                    entity.name = clean_name
                    changed = True
            if description is not None:
                clean_desc = normalize_knowledge_description(description)
                if clean_desc != entity.description:
                    entity.description = clean_desc
                    changed = True
            if aliases is not None:
                clean_aliases = list(normalize_aliases(aliases))
                if clean_aliases != entity.aliases_json:
                    entity.aliases_json = clean_aliases
                    changed = True
            if metadata is not None:
                clean_meta = validate_knowledge_metadata(metadata)
                if clean_meta != entity.metadata_json:
                    entity.metadata_json = clean_meta
                    changed = True

            if changed:
                entity.version += 1
                uow.session.flush()
                uow.commit()
                uow.session.refresh(entity)
            return KnowledgeEntitySpec.from_orm_model(entity)

    def delete_entity(
        self,
        entity_id: uuid.UUID,
        *,
        expected_version: int,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeEntitySpec:
        _require_expected_version(expected_version)

        with self._uow_factory() as uow:
            repo = KnowledgeEntityRepository(uow.session)
            entity = repo.get_visible_by_id(
                entity_id,
                actor_user_id=actor_user_id,
                for_update=True,
            )
            if entity is None:
                raise NotFoundError("Knowledge entity not found.")
            _enforce_required_scope(
                entity,
                required_scope=required_scope,
                resource_name="knowledge entity",
            )
            _assert_mutation_permission(
                entity,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
                resource_name="knowledge entity",
            )
            if entity.version != expected_version:
                raise ConflictError(
                    "Knowledge entity version conflict.",
                    error_code="knowledge_version_conflict",
                )
            entity.status = "deleted"
            entity.deleted_at = utc_now()
            entity.version += 1
            uow.session.flush()
            uow.commit()
            uow.session.refresh(entity)
            return KnowledgeEntitySpec.from_orm_model(entity)

    def create_relation(
        self,
        *,
        slug: str,
        name: str,
        description: str | None = None,
        is_symmetric: bool = False,
        is_transitive: bool = False,
        is_functional: bool = False,
        allows_cycles: bool = True,
        allows_self_loop: bool = False,
        metadata: Mapping[str, Any] | None = None,
        scope: KnowledgeScope = "user",
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
    ) -> KnowledgeRelationSpec:
        owner_id = _resolve_actor_scope(
            scope=scope,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
        )
        clean_slug = normalize_knowledge_slug(slug)
        clean_name = normalize_knowledge_name(name, max_length=120)
        clean_desc = normalize_knowledge_description(description)
        clean_meta = validate_knowledge_metadata(metadata)
        if allows_self_loop and not allows_cycles:
            raise ValidationError(
                "A relation with allows_cycles=False cannot set allows_self_loop=True.",
                details={"field": "allows_self_loop"},
            )

        with self._uow_factory() as uow:
            repo = KnowledgeRelationRepository(uow.session)
            relation = KnowledgeRelation(
                slug=clean_slug,
                name=clean_name,
                description=clean_desc,
                is_symmetric=bool(is_symmetric),
                is_transitive=bool(is_transitive),
                is_functional=bool(is_functional),
                allows_cycles=bool(allows_cycles),
                allows_self_loop=bool(allows_self_loop),
                scope=scope,
                owner_id=owner_id,
                metadata_json=clean_meta,
            )
            repo.add(relation)
            try:
                uow.session.flush()
                uow.commit()
            except IntegrityError as exc:
                uow.rollback()
                raise ConflictError(
                    "Knowledge relation slug already exists in this scope.",
                    error_code="knowledge_slug_conflict",
                ) from exc
            uow.session.refresh(relation)
            return KnowledgeRelationSpec.from_orm_model(relation)

    def list_relations(
        self,
        *,
        actor_user_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
        scope: KnowledgeScope | None = None,
        status: KnowledgeStatus | None = None,
        query: str = "",
    ) -> KnowledgeRelationPage:
        """List non-deleted (or status-filtered) relations visible to ``actor_user_id``."""
        if not isinstance(query, str):
            raise ValidationError("query must be a string.", details={"field": "query"})
        _require_valid_utf8(query, field="query")
        if _has_ascii_control_chars(query):
            raise ValidationError(
                "query cannot contain control characters.",
                details={"field": "query"},
            )
        if len(query) > 200:
            raise ValidationError("query cannot exceed 200 characters.", details={"field": "query"})
        page_req = PageRequest(limit=limit, offset=offset)
        with self._uow_factory() as uow:
            repo = KnowledgeRelationRepository(uow.session)
            page = repo.list_visible(
                actor_user_id=actor_user_id,
                page=page_req,
                scope=scope,
                status=status,
                query=query,
            )
            return KnowledgeRelationPage(
                items=tuple(KnowledgeRelationSpec.from_orm_model(item) for item in page.items),
                total=page.total,
                limit=page.limit,
                offset=page.offset,
            )

    def get_relation(
        self,
        relation_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None = None,
    ) -> KnowledgeRelationSpec:
        """Retrieve a visible non-deleted knowledge relation."""
        with self._uow_factory() as uow:
            repo = KnowledgeRelationRepository(uow.session)
            relation = repo.get_visible_by_id(relation_id, actor_user_id=actor_user_id)
            if relation is None:
                raise NotFoundError("Knowledge relation not found.")
            return KnowledgeRelationSpec.from_orm_model(relation)

    def update_relation(
        self,
        relation_id: uuid.UUID,
        *,
        expected_version: int,
        name: str | None = None,
        description: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeRelationSpec:
        """Update mutable descriptive fields on a relation with ``expected_version``."""
        _require_expected_version(expected_version)

        with self._uow_factory() as uow:
            repo = KnowledgeRelationRepository(uow.session)
            relation = repo.get_visible_by_id(
                relation_id,
                actor_user_id=actor_user_id,
                for_update=True,
            )
            if relation is None:
                raise NotFoundError("Knowledge relation not found.")
            _enforce_required_scope(
                relation,
                required_scope=required_scope,
                resource_name="knowledge relation",
            )
            _assert_mutation_permission(
                relation,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
                resource_name="knowledge relation",
            )
            if relation.version != expected_version:
                raise ConflictError(
                    "Knowledge relation version conflict.",
                    error_code="knowledge_version_conflict",
                )

            changed = False
            if name is not None:
                clean_name = normalize_knowledge_name(name, max_length=120)
                if clean_name != relation.name:
                    relation.name = clean_name
                    changed = True
            if description is not None:
                clean_desc = normalize_knowledge_description(description)
                if clean_desc != relation.description:
                    relation.description = clean_desc
                    changed = True
            if metadata is not None:
                clean_meta = validate_knowledge_metadata(metadata)
                if clean_meta != relation.metadata_json:
                    relation.metadata_json = clean_meta
                    changed = True

            if changed:
                relation.version += 1
                uow.session.flush()
                uow.commit()
                uow.session.refresh(relation)
            return KnowledgeRelationSpec.from_orm_model(relation)

    def delete_relation(
        self,
        relation_id: uuid.UUID,
        *,
        expected_version: int,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeRelationSpec:
        """Soft-delete a knowledge relation unless referenced by active facts."""
        _require_expected_version(expected_version)

        with self._uow_factory() as uow:
            repo = KnowledgeRelationRepository(uow.session)
            fact_repo = KnowledgeFactRepository(uow.session)
            relation = repo.get_visible_by_id(
                relation_id,
                actor_user_id=actor_user_id,
                for_update=True,
            )
            if relation is None:
                raise NotFoundError("Knowledge relation not found.")
            _enforce_required_scope(
                relation,
                required_scope=required_scope,
                resource_name="knowledge relation",
            )
            _assert_mutation_permission(
                relation,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
                resource_name="knowledge relation",
            )
            if relation.version != expected_version:
                raise ConflictError(
                    "Knowledge relation version conflict.",
                    error_code="knowledge_version_conflict",
                )
            if fact_repo.has_active_facts_for_relation(relation.id):
                raise ConflictError(
                    "Cannot delete a knowledge relation referenced by active facts.",
                    error_code="knowledge_relation_in_use",
                )
            relation.status = "deleted"
            relation.deleted_at = utc_now()
            relation.version += 1
            uow.session.flush()
            uow.commit()
            uow.session.refresh(relation)
            return KnowledgeRelationSpec.from_orm_model(relation)

    def create_source(
        self,
        *,
        source_type: SourceType,
        title: str,
        uri: str | None = None,
        content_hash: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        scope: KnowledgeScope = "user",
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
    ) -> KnowledgeSourceSpec:
        owner_id = _resolve_actor_scope(
            scope=scope,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
        )
        if source_type not in SOURCE_TYPE_VALUES:
            raise ValidationError(
                "Unsupported source_type.",
                details={"field": "source_type"},
            )
        clean_title = normalize_knowledge_name(title, field="title", max_length=200)
        clean_uri = validate_source_uri(uri)
        clean_hash = validate_content_hash(content_hash)
        clean_meta = validate_knowledge_metadata(metadata)

        with self._uow_factory() as uow:
            repo = KnowledgeSourceRepository(uow.session)
            source = KnowledgeSource(
                source_type=source_type,
                title=clean_title,
                uri=clean_uri,
                content_hash=clean_hash,
                scope=scope,
                owner_id=owner_id,
                metadata_json=clean_meta,
            )
            repo.add(source)
            try:
                uow.session.flush()
                uow.commit()
            except IntegrityError as exc:
                uow.rollback()
                if clean_hash is not None and _is_source_content_hash_conflict(exc):
                    raise ConflictError(
                        "Active knowledge source with this content_hash already exists "
                        "in this scope.",
                        error_code="knowledge_source_hash_conflict",
                    ) from exc
                raise
            uow.session.refresh(source)
            return KnowledgeSourceSpec.from_orm_model(source)

    def list_sources(
        self,
        *,
        actor_user_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
        scope: KnowledgeScope | None = None,
        status: KnowledgeStatus | None = None,
        source_type: SourceType | None = None,
    ) -> KnowledgeSourcePage:
        """List non-deleted (or status-filtered) sources visible to ``actor_user_id``."""
        page_req = PageRequest(limit=limit, offset=offset)
        with self._uow_factory() as uow:
            repo = KnowledgeSourceRepository(uow.session)
            page = repo.list_visible(
                actor_user_id=actor_user_id,
                page=page_req,
                scope=scope,
                status=status,
                source_type=source_type,
            )
            return KnowledgeSourcePage(
                items=tuple(KnowledgeSourceSpec.from_orm_model(item) for item in page.items),
                total=page.total,
                limit=page.limit,
                offset=page.offset,
            )

    def get_source(
        self,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None = None,
    ) -> KnowledgeSourceSpec:
        """Retrieve a visible non-deleted knowledge source."""
        with self._uow_factory() as uow:
            repo = KnowledgeSourceRepository(uow.session)
            source = repo.get_visible_by_id(source_id, actor_user_id=actor_user_id)
            if source is None:
                raise NotFoundError("Knowledge source not found.")
            return KnowledgeSourceSpec.from_orm_model(source)

    def archive_source_with_change(
        self,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> tuple[KnowledgeSourceSpec, bool]:
        """Archive an active source and return ``(spec, changed)``."""
        with self._uow_factory() as uow:
            repo = KnowledgeSourceRepository(uow.session)
            source = repo.get_visible_by_id(
                source_id,
                actor_user_id=actor_user_id,
                for_update=True,
            )
            if source is None:
                raise NotFoundError("Knowledge source not found.")
            _enforce_required_scope(
                source,
                required_scope=required_scope,
                resource_name="knowledge source",
            )
            _assert_mutation_permission(
                source,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
                resource_name="knowledge source",
            )
            if source.status == "archived":
                return KnowledgeSourceSpec.from_orm_model(source), False
            source.status = "archived"
            source.deleted_at = None
            uow.session.flush()
            _enqueue_source_cleanup_outbox(uow.session, source=source)
            uow.commit()
            uow.session.refresh(source)
            return KnowledgeSourceSpec.from_orm_model(source), True

    def archive_source(
        self,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeSourceSpec:
        """Archive an active source, hiding segments while preserving fact provenance.

        Archival is idempotent: calling ``archive_source`` on an already-archived
        source returns its current specification without modifying timestamps.
        Unlike deletion, archival can later be superseded by a new active source
        with the same ``content_hash``.
        """
        spec, _changed = self.archive_source_with_change(
            source_id,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
            required_scope=required_scope,
        )
        return spec

    def delete_source(
        self,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeSourceSpec:
        """Soft-delete a visible source while preserving fact evidence provenance.

        Repeated ``delete_source`` calls on an already-deleted source raise
        ``NotFoundError`` (consistent with ``delete_entity`` and ``delete_fact``).
        """
        with self._uow_factory() as uow:
            repo = KnowledgeSourceRepository(uow.session)
            source = repo.get_visible_by_id(
                source_id,
                actor_user_id=actor_user_id,
                for_update=True,
            )
            if source is None:
                raise NotFoundError("Knowledge source not found.")
            _enforce_required_scope(
                source,
                required_scope=required_scope,
                resource_name="knowledge source",
            )
            _assert_mutation_permission(
                source,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
                resource_name="knowledge source",
            )
            source.status = "deleted"
            source.deleted_at = utc_now()
            uow.session.flush()
            _enqueue_source_cleanup_outbox(uow.session, source=source)
            uow.commit()
            uow.session.refresh(source)
            return KnowledgeSourceSpec.from_orm_model(source)

    def _check_acyclic(
        self,
        session: Session,
        *,
        subject_entity_id: uuid.UUID,
        object_entity_id: uuid.UUID,
        relation_id: uuid.UUID,
        scope: KnowledgeScope,
        actor_user_id: uuid.UUID | None,
    ) -> None:
        """Bounded BFS verifying subject is not reachable from object."""
        _check_acyclic_in_session(
            session,
            subject_entity_id=subject_entity_id,
            object_entity_id=object_entity_id,
            relation_id=relation_id,
            scope=scope,
            actor_user_id=actor_user_id,
        )

    def create_fact(
        self,
        *,
        subject_entity_id: uuid.UUID,
        relation_id: uuid.UUID,
        evidence: Sequence[EvidenceInput],
        object_entity_id: uuid.UUID | None = None,
        object_value: str | None = None,
        object_datatype: ObjectDatatype | None = None,
        polarity: FactPolarity = "affirmed",
        confidence: float = 1.0,
        verification_status: VerificationStatus = "unverified",
        valid_from: datetime | None = None,
        valid_until: datetime | None = None,
        metadata: Mapping[str, Any] | None = None,
        scope: KnowledgeScope = "user",
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
    ) -> KnowledgeFactSpec:
        with self._uow_factory() as uow:
            fact_repo = KnowledgeFactRepository(uow.session)
            fact, _dedup = create_fact_in_session(
                uow.session,
                subject_entity_id=subject_entity_id,
                relation_id=relation_id,
                evidence=evidence,
                object_entity_id=object_entity_id,
                object_value=object_value,
                object_datatype=object_datatype,
                polarity=polarity,
                confidence=confidence,
                verification_status=verification_status,
                valid_from=valid_from,
                valid_until=valid_until,
                metadata=metadata,
                scope=scope,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
                deduplicate=False,
            )
            try:
                uow.commit()
            except IntegrityError as exc:
                uow.rollback()
                raise ConflictError(
                    "Duplicate evidence locator for fact and source.",
                    error_code="knowledge_evidence_conflict",
                ) from exc

            loaded = fact_repo.get_visible_by_id(fact.id, actor_user_id=actor_user_id)
            assert loaded is not None
            return KnowledgeFactSpec.from_orm_model(loaded)

    def get_fact(
        self,
        fact_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None = None,
    ) -> KnowledgeFactSpec:
        """Retrieve a visible non-deleted fact with eager-loaded evidence links."""
        with self._uow_factory() as uow:
            fact_repo = KnowledgeFactRepository(uow.session)
            fact = fact_repo.get_visible_by_id(fact_id, actor_user_id=actor_user_id)
            if fact is None:
                raise NotFoundError("Knowledge fact not found.")
            return KnowledgeFactSpec.from_orm_model(fact)

    def add_fact_evidence(
        self,
        fact_id: uuid.UUID,
        *,
        evidence: EvidenceInput,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeFactSpec:
        with self._uow_factory() as uow:
            source_repo = KnowledgeSourceRepository(uow.session)
            fact_repo = KnowledgeFactRepository(uow.session)

            # Lock source before fact to maintain canonical lock order (sources -> facts).
            locked_sources = source_repo.get_visible_by_ids_for_update(
                [evidence.source_id],
                actor_user_id=actor_user_id,
            )
            source = locked_sources[0] if locked_sources else None
            if source is None:
                raise NotFoundError("Knowledge source not found.")

            fact = fact_repo.get_visible_by_id(
                fact_id,
                actor_user_id=actor_user_id,
                for_update=True,
            )
            if fact is None or fact.status != "active":
                raise NotFoundError("Knowledge fact not found.")
            _enforce_required_scope(
                fact,
                required_scope=required_scope,
                resource_name="knowledge fact",
            )
            _assert_mutation_permission(
                fact,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
                resource_name="knowledge fact",
            )
            if fact.scope == "system" and source.scope != "system":
                raise ValidationError(
                    "System facts can only reference system-scoped sources.",
                    details={"field": "source_id"},
                )

            link = KnowledgeFactEvidence(
                fact_id=fact.id,
                source_id=evidence.source_id,
                excerpt=evidence.excerpt,
                locator=evidence.locator,
                source_confidence=evidence.source_confidence,
                observed_at=evidence.observed_at,
            )
            fact_repo.add_evidence(link)
            try:
                uow.session.flush()
                uow.commit()
            except IntegrityError as exc:
                uow.rollback()
                raise ConflictError(
                    "Duplicate evidence locator for fact and source.",
                    error_code="knowledge_evidence_conflict",
                ) from exc

            uow.session.expire(fact, ["evidence_links"])
            refreshed = fact_repo.get_visible_by_id(fact.id, actor_user_id=actor_user_id)
            assert refreshed is not None
            return KnowledgeFactSpec.from_orm_model(refreshed)

    def update_fact(
        self,
        fact_id: uuid.UUID,
        *,
        expected_version: int,
        confidence: float | None = None,
        verification_status: VerificationStatus | None = None,
        valid_from: datetime | None | _UnsetType = UNSET,
        valid_until: datetime | None | _UnsetType = UNSET,
        update_temporal_bounds: bool = False,
        metadata: Mapping[str, Any] | None = None,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeFactSpec:
        _require_expected_version(expected_version)

        with self._uow_factory() as uow:
            fact_repo = KnowledgeFactRepository(uow.session)
            fact = fact_repo.get_visible_by_id(
                fact_id,
                actor_user_id=actor_user_id,
                for_update=True,
            )
            if fact is None or fact.status != "active":
                raise NotFoundError("Knowledge fact not found.")
            _enforce_required_scope(
                fact,
                required_scope=required_scope,
                resource_name="knowledge fact",
            )
            _assert_mutation_permission(
                fact,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
                resource_name="knowledge fact",
            )
            if fact.version != expected_version:
                raise ConflictError(
                    "Knowledge fact version conflict.",
                    error_code="knowledge_version_conflict",
                )

            changed = False
            if confidence is not None:
                clean_conf = validate_confidence(confidence, field="confidence")
                if clean_conf != fact.confidence:
                    fact.confidence = clean_conf
                    changed = True

            if verification_status is not None:
                if verification_status not in VERIFICATION_STATUS_VALUES:
                    raise ValidationError(
                        "Unsupported verification_status.",
                        details={"field": "verification_status"},
                    )
                if verification_status != fact.verification_status:
                    fact.verification_status = verification_status
                    if verification_status == "verified":
                        fact.verified_by_user_id = actor_user_id
                        fact.verified_at = utc_now()
                    else:
                        fact.verified_by_user_id = None
                        fact.verified_at = None
                    changed = True

            existing_from = _as_utc_or_none(fact.valid_from)
            existing_until = _as_utc_or_none(fact.valid_until)
            if update_temporal_bounds:
                raw_from = None if isinstance(valid_from, _UnsetType) else valid_from
                raw_until = None if isinstance(valid_until, _UnsetType) else valid_until
                norm_from, norm_until = validate_temporal_bounds(raw_from, raw_until)
                if norm_from != existing_from or norm_until != existing_until:
                    fact.valid_from = norm_from
                    fact.valid_until = norm_until
                    changed = True
            elif not isinstance(valid_from, _UnsetType) or not isinstance(valid_until, _UnsetType):
                raw_from = existing_from if isinstance(valid_from, _UnsetType) else valid_from
                raw_until = (
                    existing_until if isinstance(valid_until, _UnsetType) else valid_until
                )
                norm_from, norm_until = validate_temporal_bounds(raw_from, raw_until)
                if norm_from != existing_from or norm_until != existing_until:
                    fact.valid_from = norm_from
                    fact.valid_until = norm_until
                    changed = True

            if metadata is not None:
                clean_meta = validate_knowledge_metadata(metadata)
                if clean_meta != fact.metadata_json:
                    fact.metadata_json = clean_meta
                    changed = True

            if changed:
                fact.version += 1
                uow.session.flush()
                uow.commit()

            refreshed = fact_repo.get_visible_by_id(fact.id, actor_user_id=actor_user_id)
            assert refreshed is not None
            return KnowledgeFactSpec.from_orm_model(refreshed)

    def delete_fact(
        self,
        fact_id: uuid.UUID,
        *,
        expected_version: int,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeFactSpec:
        _require_expected_version(expected_version)

        with self._uow_factory() as uow:
            fact_repo = KnowledgeFactRepository(uow.session)
            fact = fact_repo.get_visible_by_id(
                fact_id,
                actor_user_id=actor_user_id,
                for_update=True,
            )
            if fact is None or fact.status != "active":
                raise NotFoundError("Knowledge fact not found.")
            _enforce_required_scope(
                fact,
                required_scope=required_scope,
                resource_name="knowledge fact",
            )
            _assert_mutation_permission(
                fact,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
                resource_name="knowledge fact",
            )
            if fact.version != expected_version:
                raise ConflictError(
                    "Knowledge fact version conflict.",
                    error_code="knowledge_version_conflict",
                )
            fact.status = "deleted"
            fact.deleted_at = utc_now()
            fact.version += 1
            uow.session.flush()
            uow.commit()
            refreshed = fact_repo.get_visible_by_id(
                fact.id,
                actor_user_id=actor_user_id,
                include_deleted=True,
            )
            assert refreshed is not None
            return KnowledgeFactSpec.from_orm_model(refreshed)

    def list_facts(
        self,
        *,
        actor_user_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
        subject_entity_id: uuid.UUID | None = None,
        object_entity_id: uuid.UUID | None = None,
        relation_id: uuid.UUID | None = None,
        scope: KnowledgeScope | None = None,
        verification_status: VerificationStatus | None = None,
        as_of: datetime | None = None,
    ) -> KnowledgeFactPage:
        norm_as_of = normalize_utc_datetime(as_of, field="as_of") if as_of is not None else None
        page_req = PageRequest(limit=limit, offset=offset)
        with self._uow_factory() as uow:
            fact_repo = KnowledgeFactRepository(uow.session)
            page = fact_repo.list_facts(
                actor_user_id=actor_user_id,
                page=page_req,
                subject_entity_id=subject_entity_id,
                object_entity_id=object_entity_id,
                relation_id=relation_id,
                scope=scope,
                verification_status=verification_status,
                as_of=norm_as_of,
            )
            return KnowledgeFactPage(
                items=tuple(
                    KnowledgeFactSpec.from_orm_model(item) for item in page.items
                ),
                total=page.total,
                limit=page.limit,
                offset=page.offset,
            )

    def search_facts_by_terms(
        self,
        terms: Sequence[str],
        *,
        actor_user_id: uuid.UUID | None = None,
        include_system: bool = True,
        limit: int = 15,
    ) -> tuple[KnowledgeFactSpec, ...]:
        """Search visible active non-deprecated facts by entity, relation, value, or evidence."""
        if isinstance(terms, (str, bytes)) or not isinstance(terms, Sequence):
            raise ValidationError(
                "terms must be a sequence of strings.",
                details={"field": "terms"},
            )
        if not isinstance(include_system, bool):
            raise ValidationError("include_system must be a boolean.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 50):
            raise ValidationError(
                "limit must be an integer between 1 and 50.",
                details={"field": "limit"},
            )
        with self._uow_factory() as uow:
            fact_repo = KnowledgeFactRepository(uow.session)
            facts = fact_repo.search_visible_facts_by_terms(
                terms=terms,
                actor_user_id=actor_user_id,
                include_system=include_system,
                limit=limit,
            )
            return tuple(KnowledgeFactSpec.from_orm_model(item) for item in facts)

    def search_document_segments(
        self,
        terms: Sequence[str],
        *,
        actor_user_id: uuid.UUID | None = None,
        include_system: bool = True,
        limit: int = 5,
    ) -> tuple[DocumentSegmentSearchHit, ...]:
        """Search visible active document segments in PostgreSQL deterministically by terms."""
        if isinstance(terms, (str, bytes)) or not isinstance(terms, Sequence):
            raise ValidationError(
                "terms must be a sequence of strings.",
                details={"field": "terms"},
            )
        if not isinstance(include_system, bool):
            raise ValidationError("include_system must be a boolean.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 20):
            raise ValidationError(
                "limit must be an integer between 1 and 20.",
                details={"field": "limit"},
            )
        with self._uow_factory() as uow:
            seg_repo = KnowledgeDocumentSegmentRepository(uow.session)
            hits = seg_repo.search_visible_segments(
                terms=terms,
                actor_user_id=actor_user_id,
                include_system=include_system,
                limit=limit,
            )
            concept_count = len({t.strip().lower() for t in terms if len(t.strip()) >= 2})
            denom = float(max(1, min(10, concept_count)))
            return tuple(
                DocumentSegmentSearchHit(
                    segment_id=seg.id,
                    source=KnowledgeSourceSpec.from_orm_model(src),
                    content=seg.content,
                    segment_index=seg.segment_index,
                    locator=seg.locator,
                    matched_terms=matched_count,
                    score=min(1.0, round(matched_count / denom, 4)),
                )
                for seg, src, matched_count in hits
            )

    def list_visible_segments_for_sources(
        self,
        source_ids: Sequence[uuid.UUID],
        *,
        actor_user_id: uuid.UUID | None = None,
        include_system: bool = True,
        limit: int = 5,
    ) -> tuple[DocumentSegmentSearchHit, ...]:
        """Return active document segments for explicit source IDs within actor scope."""
        if isinstance(source_ids, (str, bytes)) or not isinstance(source_ids, Sequence):
            raise ValidationError(
                "source_ids must be a sequence of UUIDs.",
                details={"field": "source_ids"},
            )
        if not isinstance(include_system, bool):
            raise ValidationError("include_system must be a boolean.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 20):
            raise ValidationError(
                "limit must be an integer between 1 and 20.",
                details={"field": "limit"},
            )
        clean_ids = [sid for sid in source_ids if isinstance(sid, uuid.UUID)]
        if not clean_ids:
            return ()
        with self._uow_factory() as uow:
            seg_repo = KnowledgeDocumentSegmentRepository(uow.session)
            rows = seg_repo.list_visible_segments_for_sources(
                source_ids=clean_ids,
                actor_user_id=actor_user_id,
                include_system=include_system,
                limit=limit,
            )
            return tuple(
                DocumentSegmentSearchHit(
                    segment_id=seg.id,
                    source=KnowledgeSourceSpec.from_orm_model(src),
                    content=seg.content,
                    segment_index=seg.segment_index,
                    locator=seg.locator,
                    matched_terms=1,
                    score=1.0,
                )
                for seg, src in rows
            )
