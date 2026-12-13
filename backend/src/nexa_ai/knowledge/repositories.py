"""SQLAlchemy repositories for the Nexa-AI structured knowledge base."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Literal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, aliased, selectinload
from sqlalchemy.orm.util import AliasedClass
from sqlalchemy.sql.elements import ColumnElement

from nexa_ai.core.exceptions import ValidationError
from nexa_ai.core.repository import Page, PageRequest
from nexa_ai.knowledge.contracts import (
    FACT_POLARITY_VALUES,
    KNOWLEDGE_SCOPE_VALUES,
    KNOWLEDGE_STATUS_VALUES,
    VERIFICATION_STATUS_VALUES,
    FactPolarity,
    KnowledgeScope,
    KnowledgeStatus,
    VerificationStatus,
    validate_confidence,
)
from nexa_ai.knowledge.models import (
    KnowledgeDocumentSegment,
    KnowledgeEntity,
    KnowledgeFact,
    KnowledgeFactEvidence,
    KnowledgeRelation,
    KnowledgeSource,
)


def _escape_like_pattern(raw: str) -> str:
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _validate_scope_filter(scope: KnowledgeScope | None) -> None:
    if scope is not None and scope not in KNOWLEDGE_SCOPE_VALUES:
        raise ValidationError("Unsupported knowledge scope filter.", details={"field": "scope"})


def _validate_status_filter(status: KnowledgeStatus | None) -> None:
    if status is not None and status not in KNOWLEDGE_STATUS_VALUES:
        raise ValidationError(
            "Unsupported knowledge status filter.",
            details={"field": "status"},
        )


def _visibility_clause(
    model: type[KnowledgeEntity]
    | AliasedClass[KnowledgeEntity]
    | type[KnowledgeRelation]
    | type[KnowledgeSource]
    | type[KnowledgeDocumentSegment]
    | type[KnowledgeFact],
    *,
    actor_user_id: uuid.UUID | None,
) -> ColumnElement[bool]:
    if actor_user_id is None:
        return model.scope == "system"
    return or_(
        model.scope == "system",
        and_(model.scope == "user", model.owner_id == actor_user_id),
    )


type AnyClause = ColumnElement[bool]


class KnowledgeEntityRepository:
    """Data access methods for ``KnowledgeEntity`` records."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, entity: KnowledgeEntity) -> KnowledgeEntity:
        self._session.add(entity)
        return entity

    def get_visible_by_id(
        self,
        entity_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None,
        include_deleted: bool = False,
        for_update: bool = False,
    ) -> KnowledgeEntity | None:
        stmt = select(KnowledgeEntity).where(
            KnowledgeEntity.id == entity_id,
            _visibility_clause(KnowledgeEntity, actor_user_id=actor_user_id),
        )
        if not include_deleted:
            stmt = stmt.where(KnowledgeEntity.status != "deleted")
        if for_update:
            stmt = stmt.with_for_update()
        return self._session.scalars(stmt).first()

    def lock_in_order(self, entity_ids: Sequence[uuid.UUID]) -> list[KnowledgeEntity]:
        """Lock entities in deterministic ascending UUID order to prevent deadlocks."""
        ordered_ids = sorted(set(entity_ids))
        if not ordered_ids:
            return []
        stmt = (
            select(KnowledgeEntity)
            .where(KnowledgeEntity.id.in_(ordered_ids))
            .order_by(KnowledgeEntity.id.asc())
            .with_for_update()
        )
        return list(self._session.scalars(stmt).all())

    def get_by_slug(
        self,
        *,
        slug: str,
        scope: KnowledgeScope,
        owner_id: uuid.UUID | None,
        include_deleted: bool = False,
    ) -> KnowledgeEntity | None:
        _validate_scope_filter(scope)
        stmt = select(KnowledgeEntity).where(
            KnowledgeEntity.slug == slug,
            KnowledgeEntity.scope == scope,
        )
        if scope == "system":
            stmt = stmt.where(KnowledgeEntity.owner_id.is_(None))
        else:
            stmt = stmt.where(KnowledgeEntity.owner_id == owner_id)
        if not include_deleted:
            stmt = stmt.where(KnowledgeEntity.status != "deleted")
        stmt = stmt.order_by(KnowledgeEntity.updated_at.desc(), KnowledgeEntity.id.asc())
        return self._session.scalars(stmt).first()

    def list_visible(
        self,
        *,
        actor_user_id: uuid.UUID | None,
        page: PageRequest,
        scope: KnowledgeScope | None = None,
        status: KnowledgeStatus | None = None,
        entity_type: str | None = None,
    ) -> Page[KnowledgeEntity]:
        _validate_scope_filter(scope)
        _validate_status_filter(status)

        filters: list[AnyClause] = [
            _visibility_clause(KnowledgeEntity, actor_user_id=actor_user_id)
        ]
        if scope is not None:
            filters.append(KnowledgeEntity.scope == scope)
        if status is not None:
            filters.append(KnowledgeEntity.status == status)
        else:
            filters.append(KnowledgeEntity.status != "deleted")
        if entity_type is not None:
            filters.append(KnowledgeEntity.entity_type == entity_type)

        base_stmt = select(KnowledgeEntity).where(
            *filters
        )
        count_stmt = select(func.count()).select_from(base_stmt.subquery())
        total = int(self._session.scalar(count_stmt) or 0)

        items_stmt = (
            base_stmt.order_by(KnowledgeEntity.updated_at.desc(), KnowledgeEntity.id.asc())
            .limit(page.limit)
            .offset(page.offset)
        )
        items = tuple(self._session.scalars(items_stmt).all())
        return Page(items=items, total=total, limit=page.limit, offset=page.offset)

    def get_visible_by_ids(
        self,
        entity_ids: Sequence[uuid.UUID],
        *,
        actor_user_id: uuid.UUID | None,
        include_deleted: bool = False,
    ) -> dict[uuid.UUID, KnowledgeEntity]:
        """Batch-load visible entities keyed by ID without N+1 queries."""
        ordered_ids = sorted(set(entity_ids))
        if not ordered_ids:
            return {}
        stmt = select(KnowledgeEntity).where(
            KnowledgeEntity.id.in_(ordered_ids),
            _visibility_clause(KnowledgeEntity, actor_user_id=actor_user_id),
        )
        if not include_deleted:
            stmt = stmt.where(KnowledgeEntity.status != "deleted")
        rows = self._session.scalars(stmt).all()
        return {row.id: row for row in rows}

    def search_visible(
        self,
        *,
        query: str,
        actor_user_id: uuid.UUID | None,
        page: PageRequest,
        scope: KnowledgeScope | None = None,
        entity_type: str | None = None,
    ) -> Page[KnowledgeEntity]:
        """Search visible active entities by slug or display name with bounded pagination."""
        _validate_scope_filter(scope)
        trimmed = query.strip()
        filters: list[AnyClause] = [
            _visibility_clause(KnowledgeEntity, actor_user_id=actor_user_id),
            KnowledgeEntity.status == "active",
        ]
        if scope is not None:
            filters.append(KnowledgeEntity.scope == scope)
        if entity_type is not None:
            filters.append(KnowledgeEntity.entity_type == entity_type)
        if trimmed:
            pattern = f"%{_escape_like_pattern(trimmed.lower())}%"
            filters.append(
                or_(
                    func.lower(KnowledgeEntity.slug).like(pattern, escape="\\"),
                    func.lower(KnowledgeEntity.name).like(pattern, escape="\\"),
                )
            )

        base_stmt = select(KnowledgeEntity).where(*filters)
        count_stmt = select(func.count()).select_from(base_stmt.subquery())
        total = int(self._session.scalar(count_stmt) or 0)
        if total == 0 or page.offset >= total:
            return Page(items=(), total=total, limit=page.limit, offset=page.offset)

        items_stmt = (
            base_stmt.order_by(KnowledgeEntity.name.asc(), KnowledgeEntity.id.asc())
            .limit(page.limit)
            .offset(page.offset)
        )
        items = tuple(self._session.scalars(items_stmt).all())
        return Page(items=items, total=total, limit=page.limit, offset=page.offset)


class KnowledgeRelationRepository:
    """Data access methods for ``KnowledgeRelation`` definitions."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, relation: KnowledgeRelation) -> KnowledgeRelation:
        self._session.add(relation)
        return relation

    def get_visible_by_id(
        self,
        relation_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None,
        include_deleted: bool = False,
        for_update: bool = False,
    ) -> KnowledgeRelation | None:
        stmt = select(KnowledgeRelation).where(
            KnowledgeRelation.id == relation_id,
            _visibility_clause(KnowledgeRelation, actor_user_id=actor_user_id),
        )
        if not include_deleted:
            stmt = stmt.where(KnowledgeRelation.status != "deleted")
        if for_update:
            stmt = stmt.with_for_update()
        return self._session.scalars(stmt).first()

    def get_by_slug(
        self,
        *,
        slug: str,
        scope: KnowledgeScope,
        owner_id: uuid.UUID | None,
        include_deleted: bool = False,
    ) -> KnowledgeRelation | None:
        _validate_scope_filter(scope)
        stmt = select(KnowledgeRelation).where(
            KnowledgeRelation.slug == slug,
            KnowledgeRelation.scope == scope,
        )
        if scope == "system":
            stmt = stmt.where(KnowledgeRelation.owner_id.is_(None))
        else:
            stmt = stmt.where(KnowledgeRelation.owner_id == owner_id)
        if not include_deleted:
            stmt = stmt.where(KnowledgeRelation.status != "deleted")
        stmt = stmt.order_by(KnowledgeRelation.updated_at.desc(), KnowledgeRelation.id.asc())
        return self._session.scalars(stmt).first()

    def lock_in_order(self, relation_ids: Sequence[uuid.UUID]) -> list[KnowledgeRelation]:
        """Acquire ``FOR UPDATE`` row locks on relations in ascending UUID order."""
        ordered_ids = sorted(set(relation_ids))
        if not ordered_ids:
            return []
        stmt = (
            select(KnowledgeRelation)
            .where(KnowledgeRelation.id.in_(ordered_ids))
            .order_by(KnowledgeRelation.id.asc())
            .with_for_update()
        )
        return list(self._session.scalars(stmt).all())


class KnowledgeSourceRepository:
    """Data access methods for ``KnowledgeSource`` provenance records."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, source: KnowledgeSource) -> KnowledgeSource:
        self._session.add(source)
        return source

    def get_visible_by_id(
        self,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None,
        include_deleted: bool = False,
        for_update: bool = False,
    ) -> KnowledgeSource | None:
        stmt = select(KnowledgeSource).where(
            KnowledgeSource.id == source_id,
            _visibility_clause(KnowledgeSource, actor_user_id=actor_user_id),
        )
        if not include_deleted:
            stmt = stmt.where(KnowledgeSource.status != "deleted")
        if for_update:
            stmt = stmt.with_for_update()
        return self._session.scalars(stmt).first()

    def get_visible_by_ids_for_update(
        self,
        source_ids: Sequence[uuid.UUID],
        *,
        actor_user_id: uuid.UUID | None,
    ) -> list[KnowledgeSource]:
        ordered_ids = sorted(set(source_ids))
        if not ordered_ids:
            return []
        stmt = (
            select(KnowledgeSource)
            .where(
                KnowledgeSource.id.in_(ordered_ids),
                KnowledgeSource.status == "active",
                _visibility_clause(KnowledgeSource, actor_user_id=actor_user_id),
            )
            .order_by(KnowledgeSource.id.asc())
            .with_for_update()
        )
        return list(self._session.scalars(stmt).all())

    def get_by_content_hash(
        self,
        *,
        content_hash: str,
        scope: KnowledgeScope,
        owner_id: uuid.UUID | None,
        for_update: bool = False,
    ) -> KnowledgeSource | None:
        """Return active source matching (scope, owner_id, content_hash), if any."""
        _validate_scope_filter(scope)
        stmt = select(KnowledgeSource).where(
            KnowledgeSource.content_hash == content_hash,
            KnowledgeSource.scope == scope,
            KnowledgeSource.status == "active",
        )
        if scope == "system":
            stmt = stmt.where(KnowledgeSource.owner_id.is_(None))
        else:
            stmt = stmt.where(KnowledgeSource.owner_id == owner_id)
        if for_update:
            stmt = stmt.with_for_update()
        return self._session.scalars(stmt).first()


class KnowledgeFactRepository:
    """Data access methods for reified ``KnowledgeFact`` assertions and evidence."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, fact: KnowledgeFact) -> KnowledgeFact:
        self._session.add(fact)
        return fact

    def add_evidence(self, evidence: KnowledgeFactEvidence) -> KnowledgeFactEvidence:
        self._session.add(evidence)
        return evidence

    def get_visible_by_id(
        self,
        fact_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None,
        include_deleted: bool = False,
        for_update: bool = False,
    ) -> KnowledgeFact | None:
        stmt = (
            select(KnowledgeFact)
            .options(selectinload(KnowledgeFact.evidence_links))
            .where(
                KnowledgeFact.id == fact_id,
                _visibility_clause(KnowledgeFact, actor_user_id=actor_user_id),
            )
        )
        if not include_deleted:
            stmt = stmt.where(KnowledgeFact.status != "deleted")
        if for_update:
            stmt = stmt.with_for_update()
        return self._session.scalars(stmt).first()

    def list_active_entity_neighbors(
        self,
        *,
        entity_ids: Sequence[uuid.UUID],
        relation_id: uuid.UUID,
        actor_user_id: uuid.UUID | None,
    ) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """Return active affirmed ``(subject_entity_id, object_entity_id)`` edges."""
        if not entity_ids:
            return []
        stmt = select(KnowledgeFact.subject_entity_id, KnowledgeFact.object_entity_id).where(
            KnowledgeFact.relation_id == relation_id,
            KnowledgeFact.subject_entity_id.in_(list(entity_ids)),
            KnowledgeFact.object_entity_id.is_not(None),
            KnowledgeFact.polarity == "affirmed",
            KnowledgeFact.status == "active",
            _visibility_clause(KnowledgeFact, actor_user_id=actor_user_id),
        )
        rows = self._session.execute(stmt).all()
        return [(row[0], row[1]) for row in rows if row[1] is not None]

    def find_conflicting_facts(
        self,
        *,
        subject_entity_id: uuid.UUID,
        relation_id: uuid.UUID,
        scope: KnowledgeScope,
        owner_id: uuid.UUID | None,
        exclude_fact_id: uuid.UUID | None = None,
    ) -> list[KnowledgeFact]:
        """Lock and return active facts for the same ``(subject, relation)`` within scope."""
        stmt = select(KnowledgeFact).where(
            KnowledgeFact.subject_entity_id == subject_entity_id,
            KnowledgeFact.relation_id == relation_id,
            KnowledgeFact.scope == scope,
            KnowledgeFact.status == "active",
        )
        if scope == "system":
            stmt = stmt.where(KnowledgeFact.owner_id.is_(None))
        else:
            stmt = stmt.where(KnowledgeFact.owner_id == owner_id)
        if exclude_fact_id is not None:
            stmt = stmt.where(KnowledgeFact.id != exclude_fact_id)
        stmt = stmt.order_by(KnowledgeFact.id.asc()).with_for_update()
        return list(self._session.scalars(stmt).all())

    def list_facts(
        self,
        *,
        actor_user_id: uuid.UUID | None,
        page: PageRequest,
        subject_entity_id: uuid.UUID | None = None,
        object_entity_id: uuid.UUID | None = None,
        relation_id: uuid.UUID | None = None,
        scope: KnowledgeScope | None = None,
        status: KnowledgeStatus | None = None,
        verification_status: VerificationStatus | None = None,
        as_of: datetime | None = None,
    ) -> Page[KnowledgeFact]:
        _validate_scope_filter(scope)
        _validate_status_filter(status)
        if (
            verification_status is not None
            and verification_status not in VERIFICATION_STATUS_VALUES
        ):
            raise ValidationError(
                "Unsupported verification_status filter.",
                details={"field": "verification_status"},
            )

        filters: list[AnyClause] = [
            _visibility_clause(KnowledgeFact, actor_user_id=actor_user_id)
        ]
        if scope is not None:
            filters.append(KnowledgeFact.scope == scope)
        if status is not None:
            filters.append(KnowledgeFact.status == status)
        else:
            filters.append(KnowledgeFact.status != "deleted")
        if subject_entity_id is not None:
            filters.append(KnowledgeFact.subject_entity_id == subject_entity_id)
        if object_entity_id is not None:
            filters.append(KnowledgeFact.object_entity_id == object_entity_id)
        if relation_id is not None:
            filters.append(KnowledgeFact.relation_id == relation_id)
        if verification_status is not None:
            filters.append(KnowledgeFact.verification_status == verification_status)
        if as_of is not None:
            filters.append(
                or_(KnowledgeFact.valid_from.is_(None), KnowledgeFact.valid_from <= as_of)
            )
            filters.append(
                or_(KnowledgeFact.valid_until.is_(None), KnowledgeFact.valid_until >= as_of)
            )

        base_stmt = select(KnowledgeFact).where(*filters)
        count_stmt = select(func.count()).select_from(base_stmt.subquery())
        total = int(self._session.scalar(count_stmt) or 0)

        items_stmt = (
            base_stmt.options(selectinload(KnowledgeFact.evidence_links))
            .order_by(KnowledgeFact.updated_at.desc(), KnowledgeFact.id.asc())
            .limit(page.limit)
            .offset(page.offset)
        )
        items = tuple(self._session.scalars(items_stmt).all())
        return Page(items=items, total=total, limit=page.limit, offset=page.offset)

    def list_edges_for_entities(
        self,
        *,
        entity_ids: Sequence[uuid.UUID],
        actor_user_id: uuid.UUID | None,
        direction: Literal["outgoing", "incoming", "both"] = "both",
        relation_ids: Sequence[uuid.UUID] | None = None,
        polarity: FactPolarity | None = None,
        verification_statuses: Sequence[VerificationStatus] | None = None,
        min_confidence: float | None = None,
        as_of: datetime | None = None,
        include_literals: bool = True,
        exclude_fact_ids: Sequence[uuid.UUID] | None = None,
        limit: int = 1001,
    ) -> tuple[KnowledgeFact, ...]:
        """Batch-fetch active visible facts incident to ``entity_ids`` with SQL limit."""
        ordered_ids = sorted(set(entity_ids))
        if not ordered_ids or limit <= 0:
            return ()
        if polarity is not None and polarity not in FACT_POLARITY_VALUES:
            raise ValidationError("Unsupported polarity filter.", details={"field": "polarity"})
        if verification_statuses is not None:
            for vs in verification_statuses:
                if vs not in VERIFICATION_STATUS_VALUES:
                    raise ValidationError(
                        "Unsupported verification_status filter.",
                        details={"field": "verification_statuses"},
                    )
        if min_confidence is not None:
            validate_confidence(min_confidence, field="min_confidence")

        if direction == "outgoing":
            incident_clause: AnyClause = KnowledgeFact.subject_entity_id.in_(ordered_ids)
        elif direction == "incoming":
            incident_clause = KnowledgeFact.object_entity_id.in_(ordered_ids)
        elif direction == "both":
            incident_clause = or_(
                KnowledgeFact.subject_entity_id.in_(ordered_ids),
                KnowledgeFact.object_entity_id.in_(ordered_ids),
            )
        else:
            raise ValidationError("Unsupported graph direction.", details={"field": "direction"})

        subject_ent = aliased(KnowledgeEntity)
        object_ent = aliased(KnowledgeEntity)
        filters: list[AnyClause] = [
            _visibility_clause(KnowledgeFact, actor_user_id=actor_user_id),
            KnowledgeFact.status == "active",
            subject_ent.status == "active",
            _visibility_clause(subject_ent, actor_user_id=actor_user_id),
            or_(
                KnowledgeFact.object_entity_id.is_(None),
                and_(
                    object_ent.status == "active",
                    _visibility_clause(object_ent, actor_user_id=actor_user_id),
                ),
            ),
            incident_clause,
        ]
        if not include_literals:
            filters.append(KnowledgeFact.object_entity_id.is_not(None))
        if exclude_fact_ids:
            excluded = sorted(set(exclude_fact_ids))
            filters.append(KnowledgeFact.id.not_in(excluded))
        if relation_ids is not None:
            rel_list = sorted(set(relation_ids))
            if not rel_list:
                return ()
            filters.append(KnowledgeFact.relation_id.in_(rel_list))
        if polarity is not None:
            filters.append(KnowledgeFact.polarity == polarity)
        if verification_statuses is not None:
            vs_list = list(dict.fromkeys(verification_statuses))
            if not vs_list:
                return ()
            filters.append(KnowledgeFact.verification_status.in_(vs_list))
        if min_confidence is not None:
            filters.append(KnowledgeFact.confidence >= min_confidence)
        if as_of is not None:
            filters.append(
                or_(KnowledgeFact.valid_from.is_(None), KnowledgeFact.valid_from <= as_of)
            )
            filters.append(
                or_(KnowledgeFact.valid_until.is_(None), KnowledgeFact.valid_until >= as_of)
            )

        stmt = (
            select(KnowledgeFact)
            .join(subject_ent, KnowledgeFact.subject_entity_id == subject_ent.id)
            .outerjoin(object_ent, KnowledgeFact.object_entity_id == object_ent.id)
            .options(selectinload(KnowledgeFact.evidence_links))
            .where(*filters)
            .order_by(KnowledgeFact.created_at.asc(), KnowledgeFact.id.asc())
            .limit(limit)
        )
        return tuple(self._session.scalars(stmt).all())

    def find_matching_active_fact(
        self,
        *,
        subject_entity_id: uuid.UUID,
        relation_id: uuid.UUID,
        polarity: FactPolarity,
        object_entity_id: uuid.UUID | None,
        object_value: str | None,
        object_datatype: str | None,
        valid_from: datetime | None,
        valid_until: datetime | None,
        scope: KnowledgeScope,
        owner_id: uuid.UUID | None,
        for_update: bool = False,
    ) -> KnowledgeFact | None:
        """Find an existing active fact with identical SPO, polarity, target, and bounds."""
        _validate_scope_filter(scope)
        filters: list[AnyClause] = [
            KnowledgeFact.scope == scope,
            KnowledgeFact.owner_id.is_(None)
            if scope == "system"
            else KnowledgeFact.owner_id == owner_id,
            KnowledgeFact.status == "active",
            KnowledgeFact.subject_entity_id == subject_entity_id,
            KnowledgeFact.relation_id == relation_id,
            KnowledgeFact.polarity == polarity,
            KnowledgeFact.object_entity_id == object_entity_id
            if object_entity_id is not None
            else KnowledgeFact.object_entity_id.is_(None),
            KnowledgeFact.object_value == object_value
            if object_value is not None
            else KnowledgeFact.object_value.is_(None),
            KnowledgeFact.object_datatype == object_datatype
            if object_datatype is not None
            else KnowledgeFact.object_datatype.is_(None),
            KnowledgeFact.valid_from == valid_from
            if valid_from is not None
            else KnowledgeFact.valid_from.is_(None),
            KnowledgeFact.valid_until == valid_until
            if valid_until is not None
            else KnowledgeFact.valid_until.is_(None),
        ]
        stmt = (
            select(KnowledgeFact)
            .options(selectinload(KnowledgeFact.evidence_links))
            .where(*filters)
            .order_by(KnowledgeFact.created_at.asc(), KnowledgeFact.id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update()
        return self._session.scalars(stmt).first()


class KnowledgeDocumentSegmentRepository:
    """Data access methods for deterministic ``KnowledgeDocumentSegment`` records."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, segment: KnowledgeDocumentSegment) -> KnowledgeDocumentSegment:
        self._session.add(segment)
        return segment

    def add_all(self, segments: Sequence[KnowledgeDocumentSegment]) -> None:
        self._session.add_all(segments)

    def list_for_source(
        self,
        source_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None,
        active_source_only: bool = True,
    ) -> tuple[KnowledgeDocumentSegment, ...]:
        """Return ordered segments for a visible source, hiding archived/deleted sources."""
        filters: list[AnyClause] = [
            KnowledgeDocumentSegment.source_id == source_id,
            _visibility_clause(KnowledgeDocumentSegment, actor_user_id=actor_user_id),
            _visibility_clause(KnowledgeSource, actor_user_id=actor_user_id),
            KnowledgeSource.status == "active"
            if active_source_only
            else KnowledgeSource.status != "deleted",
        ]
        stmt = (
            select(KnowledgeDocumentSegment)
            .join(KnowledgeSource, KnowledgeDocumentSegment.source_id == KnowledgeSource.id)
            .where(*filters)
            .order_by(KnowledgeDocumentSegment.segment_index.asc())
        )
        return tuple(self._session.scalars(stmt).all())
