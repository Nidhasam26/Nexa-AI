"""SQLAlchemy repositories for the Nexa-AI structured knowledge base."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Final, Literal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased, selectinload
from sqlalchemy.orm.util import AliasedClass
from sqlalchemy.sql.elements import ColumnElement

from nexa_ai.core.exceptions import ConflictError, ValidationError
from nexa_ai.core.orm import utc_now
from nexa_ai.core.repository import Page, PageRequest
from nexa_ai.knowledge.contracts import (
    FACT_POLARITY_VALUES,
    KNOWLEDGE_SCOPE_VALUES,
    KNOWLEDGE_STATUS_VALUES,
    SOURCE_TYPE_VALUES,
    VERIFICATION_STATUS_VALUES,
    FactPolarity,
    KnowledgeScope,
    KnowledgeStatus,
    SourceType,
    VerificationStatus,
    validate_confidence,
)
from nexa_ai.knowledge.models import (
    KnowledgeDocumentSegment,
    KnowledgeEntity,
    KnowledgeFact,
    KnowledgeFactEvidence,
    KnowledgeRelation,
    KnowledgeSemanticOutbox,
    KnowledgeSource,
)

OutboxOperation = Literal["upsert", "delete"]
OUTBOX_OPERATION_VALUES: Final[tuple[OutboxOperation, ...]] = ("upsert", "delete")

OutboxStatus = Literal["pending", "processing", "completed", "dead_letter"]
OUTBOX_STATUS_VALUES: Final[tuple[OutboxStatus, ...]] = (
    "pending",
    "processing",
    "completed",
    "dead_letter",
)


def _escape_like_pattern(raw: str) -> str:
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _validate_scope_filter(scope: KnowledgeScope | None) -> None:
    if scope is not None and scope not in KNOWLEDGE_SCOPE_VALUES:
        raise ValidationError("Unsupported knowledge scope filter.", details={"field": "scope"})


def _validate_lease_owner(value: str, *, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string.", details={"field": field})
    clean = value.strip()
    if not clean:
        raise ValidationError(f"{field} cannot be blank.", details={"field": field})
    if len(clean) > 64:
        raise ValidationError(
            f"{field} cannot exceed 64 characters.",
            details={"field": field},
        )
    return clean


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
        query: str = "",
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
        trimmed = query.strip()
        if trimmed:
            pattern = f"%{_escape_like_pattern(trimmed.lower())}%"
            filters.append(
                or_(
                    func.lower(KnowledgeEntity.slug).like(pattern, escape="\\"),
                    func.lower(KnowledgeEntity.name).like(pattern, escape="\\"),
                )
            )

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

    def list_visible(
        self,
        *,
        actor_user_id: uuid.UUID | None,
        page: PageRequest,
        scope: KnowledgeScope | None = None,
        status: KnowledgeStatus | None = None,
        query: str = "",
    ) -> Page[KnowledgeRelation]:
        """List non-deleted (or status-filtered) relations visible to ``actor_user_id``."""
        _validate_scope_filter(scope)
        _validate_status_filter(status)

        filters: list[AnyClause] = [
            _visibility_clause(KnowledgeRelation, actor_user_id=actor_user_id)
        ]
        if scope is not None:
            filters.append(KnowledgeRelation.scope == scope)
        if status is not None:
            filters.append(KnowledgeRelation.status == status)
        else:
            filters.append(KnowledgeRelation.status != "deleted")
        trimmed = query.strip()
        if trimmed:
            pattern = f"%{_escape_like_pattern(trimmed.lower())}%"
            filters.append(
                or_(
                    func.lower(KnowledgeRelation.slug).like(pattern, escape="\\"),
                    func.lower(KnowledgeRelation.name).like(pattern, escape="\\"),
                )
            )

        base_stmt = select(KnowledgeRelation).where(*filters)
        count_stmt = select(func.count()).select_from(base_stmt.subquery())
        total = int(self._session.scalar(count_stmt) or 0)
        items_stmt = (
            base_stmt.order_by(KnowledgeRelation.updated_at.desc(), KnowledgeRelation.id.asc())
            .limit(page.limit)
            .offset(page.offset)
        )
        items = tuple(self._session.scalars(items_stmt).all())
        return Page(items=items, total=total, limit=page.limit, offset=page.offset)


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

    def list_active_document_sources_after(
        self,
        *,
        after_id: uuid.UUID | None = None,
        scope: KnowledgeScope | None = None,
        owner_id: uuid.UUID | None = None,
        limit: int = 100,
    ) -> tuple[KnowledgeSource, ...]:
        """Return deterministic cursor page of active sources that have segments."""
        _validate_scope_filter(scope)
        has_segments = (
            select(KnowledgeDocumentSegment.id)
            .where(KnowledgeDocumentSegment.source_id == KnowledgeSource.id)
            .exists()
        )
        filters: list[AnyClause] = [
            KnowledgeSource.status == "active",
            has_segments,
        ]
        if after_id is not None:
            filters.append(KnowledgeSource.id > after_id)
        if scope is not None:
            filters.append(KnowledgeSource.scope == scope)
            if scope == "system":
                filters.append(KnowledgeSource.owner_id.is_(None))
            elif owner_id is not None:
                filters.append(KnowledgeSource.owner_id == owner_id)
        elif owner_id is not None:
            filters.append(KnowledgeSource.owner_id == owner_id)
        stmt = (
            select(KnowledgeSource)
            .where(*filters)
            .order_by(KnowledgeSource.id.asc())
            .limit(limit)
        )
        return tuple(self._session.scalars(stmt).all())

    def list_visible(
        self,
        *,
        actor_user_id: uuid.UUID | None,
        page: PageRequest,
        scope: KnowledgeScope | None = None,
        status: KnowledgeStatus | None = None,
        source_type: SourceType | None = None,
    ) -> Page[KnowledgeSource]:
        """List non-deleted (or status-filtered) sources visible to ``actor_user_id``."""
        _validate_scope_filter(scope)
        _validate_status_filter(status)
        if source_type is not None and source_type not in SOURCE_TYPE_VALUES:
            raise ValidationError(
                "Unsupported source_type.",
                details={"field": "source_type"},
            )

        filters: list[AnyClause] = [
            _visibility_clause(KnowledgeSource, actor_user_id=actor_user_id)
        ]
        if scope is not None:
            filters.append(KnowledgeSource.scope == scope)
        if status is not None:
            filters.append(KnowledgeSource.status == status)
        else:
            filters.append(KnowledgeSource.status != "deleted")
        if source_type is not None:
            filters.append(KnowledgeSource.source_type == source_type)

        base_stmt = select(KnowledgeSource).where(*filters)
        count_stmt = select(func.count()).select_from(base_stmt.subquery())
        total = int(self._session.scalar(count_stmt) or 0)
        items_stmt = (
            base_stmt.order_by(KnowledgeSource.updated_at.desc(), KnowledgeSource.id.asc())
            .limit(page.limit)
            .offset(page.offset)
        )
        items = tuple(self._session.scalars(items_stmt).all())
        return Page(items=items, total=total, limit=page.limit, offset=page.offset)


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
            KnowledgeRelation.status == "active",
            _visibility_clause(KnowledgeRelation, actor_user_id=actor_user_id),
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
            .join(KnowledgeRelation, KnowledgeFact.relation_id == KnowledgeRelation.id)
            .join(subject_ent, KnowledgeFact.subject_entity_id == subject_ent.id)
            .outerjoin(object_ent, KnowledgeFact.object_entity_id == object_ent.id)
            .options(selectinload(KnowledgeFact.evidence_links))
            .where(*filters)
            .order_by(KnowledgeFact.created_at.asc(), KnowledgeFact.id.asc())
            .limit(limit)
        )
        return tuple(self._session.scalars(stmt).all())

    def has_active_facts_for_relation(self, relation_id: uuid.UUID) -> bool:
        """Return True if any active fact currently references ``relation_id``."""
        stmt = (
            select(KnowledgeFact.id)
            .where(
                KnowledgeFact.relation_id == relation_id,
                KnowledgeFact.status == "active",
            )
            .limit(1)
        )
        return self._session.scalars(stmt).first() is not None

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

    def list_ids_for_source(self, source_id: uuid.UUID) -> tuple[uuid.UUID, ...]:
        """Return ordered segment UUIDs for ``source_id`` regardless of source status."""
        stmt = (
            select(KnowledgeDocumentSegment.id)
            .where(KnowledgeDocumentSegment.source_id == source_id)
            .order_by(KnowledgeDocumentSegment.segment_index.asc())
        )
        return tuple(self._session.scalars(stmt).all())

    def get_active_visible_by_ids(
        self,
        segment_ids: Sequence[uuid.UUID],
        *,
        actor_user_id: uuid.UUID | None,
        include_system: bool = True,
        source_id: uuid.UUID | None = None,
    ) -> dict[uuid.UUID, tuple[KnowledgeDocumentSegment, KnowledgeSource]]:
        """Authoritatively fetch active, visible segments and their active sources."""
        if actor_user_id is None and not include_system:
            return {}
        unique_ids = list(dict.fromkeys(segment_ids))
        if not unique_ids:
            return {}
        filters: list[AnyClause] = [
            KnowledgeDocumentSegment.id.in_(unique_ids),
            KnowledgeSource.status == "active",
        ]
        if include_system:
            filters.append(
                _visibility_clause(KnowledgeDocumentSegment, actor_user_id=actor_user_id)
            )
            filters.append(_visibility_clause(KnowledgeSource, actor_user_id=actor_user_id))
        else:
            filters.extend(
                [
                    KnowledgeDocumentSegment.scope == "user",
                    KnowledgeDocumentSegment.owner_id == actor_user_id,
                    KnowledgeSource.scope == "user",
                    KnowledgeSource.owner_id == actor_user_id,
                ]
            )
        if source_id is not None:
            filters.extend(
                [
                    KnowledgeDocumentSegment.source_id == source_id,
                    KnowledgeSource.id == source_id,
                ]
            )
        stmt = (
            select(KnowledgeDocumentSegment, KnowledgeSource)
            .join(KnowledgeSource, KnowledgeDocumentSegment.source_id == KnowledgeSource.id)
            .where(*filters)
        )
        rows = self._session.execute(stmt).all()
        return {seg.id: (seg, src) for seg, src in rows}


class KnowledgeSemanticOutboxRepository:
    """Transactional data access methods for ``KnowledgeSemanticOutbox`` jobs."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def enqueue(
        self,
        *,
        operation: OutboxOperation,
        source_id: uuid.UUID,
        scope: KnowledgeScope,
        owner_id: uuid.UUID | None,
        embedding_model: str,
        embedding_dimensions: int,
        collection_name: str,
        point_ids: Sequence[uuid.UUID | str] = (),
        max_attempts: int = 5,
        next_attempt_at: datetime | None = None,
    ) -> tuple[KnowledgeSemanticOutbox, bool]:
        """Enqueue a semantic-index job, deduplicating matching pending jobs."""
        if operation not in OUTBOX_OPERATION_VALUES:
            raise ValidationError(
                "Unsupported outbox operation.",
                details={"field": "operation"},
            )
        _validate_scope_filter(scope)
        if max_attempts < 1:
            raise ValidationError(
                "max_attempts must be >= 1.",
                details={"field": "max_attempts"},
            )
        str_point_ids = list(dict.fromkeys(str(pid) for pid in point_ids))

        existing_stmt = (
            select(KnowledgeSemanticOutbox)
            .where(
                KnowledgeSemanticOutbox.source_id == source_id,
                KnowledgeSemanticOutbox.collection_name == collection_name,
                KnowledgeSemanticOutbox.operation == operation,
                KnowledgeSemanticOutbox.status == "pending",
            )
            .with_for_update()
        )
        existing = self._session.scalars(existing_stmt).first()
        if existing is not None:
            if str_point_ids:
                merged = list(dict.fromkeys([*existing.point_ids_json, *str_point_ids]))
                if merged != existing.point_ids_json:
                    existing.point_ids_json = merged
                    self._session.flush()
            return existing, False

        job = KnowledgeSemanticOutbox(
            operation=operation,
            source_id=source_id,
            scope=scope,
            owner_id=owner_id,
            embedding_model=embedding_model,
            embedding_dimensions=embedding_dimensions,
            collection_name=collection_name,
            point_ids_json=str_point_ids,
            status="pending",
            attempt_count=0,
            max_attempts=max_attempts,
            next_attempt_at=next_attempt_at or utc_now(),
        )
        try:
            with self._session.begin_nested():
                self._session.add(job)
                self._session.flush()
            return job, True
        except IntegrityError:
            winner = self._session.scalars(existing_stmt).first()
            if winner is None:
                raise
            if str_point_ids:
                merged = list(dict.fromkeys([*winner.point_ids_json, *str_point_ids]))
                if merged != winner.point_ids_json:
                    winner.point_ids_json = merged
                    self._session.flush()
            return winner, False

    def get_by_id(
        self,
        job_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> KnowledgeSemanticOutbox | None:
        stmt = select(KnowledgeSemanticOutbox).where(KnowledgeSemanticOutbox.id == job_id)
        if for_update:
            stmt = stmt.with_for_update()
        return self._session.scalars(stmt).first()

    def list_for_source(
        self,
        source_id: uuid.UUID,
        *,
        status: OutboxStatus | None = None,
    ) -> tuple[KnowledgeSemanticOutbox, ...]:
        if status is not None and status not in OUTBOX_STATUS_VALUES:
            raise ValidationError(
                "Unsupported outbox status filter.",
                details={"field": "status"},
            )
        stmt = select(KnowledgeSemanticOutbox).where(
            KnowledgeSemanticOutbox.source_id == source_id
        )
        if status is not None:
            stmt = stmt.where(KnowledgeSemanticOutbox.status == status)
        stmt = stmt.order_by(
            KnowledgeSemanticOutbox.created_at.asc(),
            KnowledgeSemanticOutbox.id.asc(),
        )
        return tuple(self._session.scalars(stmt).all())

    def list_distinct_upsert_targets_for_source(
        self,
        source_id: uuid.UUID,
    ) -> tuple[tuple[str, str, int], ...]:
        """Return distinct ``(collection_name, embedding_model, embedding_dimensions)``
        targets for historical upsert jobs of ``source_id``.
        """
        stmt = (
            select(
                KnowledgeSemanticOutbox.collection_name,
                KnowledgeSemanticOutbox.embedding_model,
                KnowledgeSemanticOutbox.embedding_dimensions,
            )
            .where(
                KnowledgeSemanticOutbox.source_id == source_id,
                KnowledgeSemanticOutbox.operation == "upsert",
            )
            .distinct()
            .order_by(KnowledgeSemanticOutbox.collection_name.asc())
        )
        rows = self._session.execute(stmt).all()
        return tuple((str(r[0]), str(r[1]), int(r[2])) for r in rows)

    def supersede_pending_upserts(
        self,
        source_id: uuid.UUID,
        *,
        superseded_at: datetime | None = None,
    ) -> int:
        """Mark pending upsert jobs for ``source_id`` as completed/superseded."""
        stmt = (
            select(KnowledgeSemanticOutbox)
            .where(
                KnowledgeSemanticOutbox.source_id == source_id,
                KnowledgeSemanticOutbox.operation == "upsert",
                KnowledgeSemanticOutbox.status == "pending",
            )
            .order_by(KnowledgeSemanticOutbox.id.asc())
            .with_for_update()
        )
        jobs = list(self._session.scalars(stmt).all())
        ts = superseded_at or utc_now()
        for job in jobs:
            job.status = "completed"
            job.completed_at = ts
            job.lease_owner = None
            job.lease_expires_at = None
            job.last_error_code = "superseded"
            job.last_error_detail = "Superseded by source archival or deletion."
        if jobs:
            self._session.flush()
        return len(jobs)

    def count_by_status(self) -> dict[OutboxStatus, int]:
        """Return aggregate job counts keyed by outbox status."""
        counts: dict[OutboxStatus, int] = {
            "pending": 0,
            "processing": 0,
            "completed": 0,
            "dead_letter": 0,
        }
        stmt = select(
            KnowledgeSemanticOutbox.status,
            func.count(KnowledgeSemanticOutbox.id),
        ).group_by(KnowledgeSemanticOutbox.status)
        for status_val, cnt in self._session.execute(stmt).all():
            if status_val in counts:
                counts[status_val] = int(cnt)
        return counts

    def mark_completed(
        self,
        job_id: uuid.UUID,
        *,
        completed_at: datetime | None = None,
    ) -> KnowledgeSemanticOutbox | None:
        job = self.get_by_id(job_id, for_update=True)
        if job is None:
            return None
        if job.status == "completed":
            return job
        if job.status == "dead_letter":
            raise ConflictError(
                "Cannot mark a dead-letter outbox job as completed.",
                error_code="outbox_terminal_state_conflict",
            )
        job.status = "completed"
        job.completed_at = completed_at or utc_now()
        job.lease_owner = None
        job.lease_expires_at = None
        job.last_error_code = None
        job.last_error_detail = None
        self._session.flush()
        return job

    def mark_retry_or_dead_letter(
        self,
        job_id: uuid.UUID,
        *,
        next_attempt_at: datetime,
        error_code: str,
        error_detail: str | None = None,
    ) -> KnowledgeSemanticOutbox | None:
        job = self.get_by_id(job_id, for_update=True)
        if job is None:
            return None
        if job.status == "dead_letter":
            return job
        if job.status == "completed":
            raise ConflictError(
                "Cannot retry or dead-letter a completed outbox job.",
                error_code="outbox_terminal_state_conflict",
            )
        next_attempts = min(job.attempt_count + 1, job.max_attempts)
        job.attempt_count = next_attempts
        job.lease_owner = None
        job.lease_expires_at = None
        job.last_error_code = error_code[:64]
        job.last_error_detail = error_detail[:500] if error_detail else None
        if next_attempts >= job.max_attempts:
            job.status = "dead_letter"
        else:
            job.status = "pending"
            job.next_attempt_at = next_attempt_at
        self._session.flush()
        return job

    def claim_batch(
        self,
        *,
        worker_id: str,
        now: datetime | None = None,
        lease_seconds: float = 60.0,
        batch_size: int = 10,
    ) -> tuple[KnowledgeSemanticOutbox, ...]:
        """Atomically claim due pending or lease-expired processing jobs."""
        clean_worker_id = _validate_lease_owner(worker_id, field="worker_id")
        if lease_seconds <= 0.0:
            raise ValidationError(
                "lease_seconds must be positive.",
                details={"field": "lease_seconds"},
            )
        if batch_size < 1:
            raise ValidationError("batch_size must be >= 1.", details={"field": "batch_size"})

        cur_now = now or utc_now()
        lease_until = cur_now + timedelta(seconds=lease_seconds)
        stmt = (
            select(KnowledgeSemanticOutbox)
            .where(
                or_(
                    and_(
                        KnowledgeSemanticOutbox.status == "pending",
                        KnowledgeSemanticOutbox.next_attempt_at <= cur_now,
                    ),
                    and_(
                        KnowledgeSemanticOutbox.status == "processing",
                        KnowledgeSemanticOutbox.lease_expires_at.is_not(None),
                        KnowledgeSemanticOutbox.lease_expires_at <= cur_now,
                    ),
                )
            )
            .order_by(
                KnowledgeSemanticOutbox.next_attempt_at.asc(),
                KnowledgeSemanticOutbox.created_at.asc(),
                KnowledgeSemanticOutbox.id.asc(),
            )
            .limit(batch_size)
        )
        if self._session.bind is not None and self._session.bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)
        else:
            stmt = stmt.with_for_update()

        candidates = tuple(self._session.scalars(stmt).all())
        claimed: list[KnowledgeSemanticOutbox] = []
        dirty = False
        for job in candidates:
            if job.status == "processing":
                next_attempts = min(job.attempt_count + 1, job.max_attempts)
                job.attempt_count = next_attempts
                dirty = True
                if next_attempts >= job.max_attempts:
                    job.status = "dead_letter"
                    job.lease_owner = None
                    job.lease_expires_at = None
                    job.last_error_code = "lease_expired_max_attempts"
                    job.last_error_detail = (
                        "Worker lease expired after reaching max_attempts."
                    )
                    continue
            job.status = "processing"
            job.lease_owner = clean_worker_id
            job.lease_expires_at = lease_until
            claimed.append(job)
            dirty = True
        if dirty:
            self._session.flush()
        return tuple(claimed)

    def _transition_back_to_pending_or_coalesce(
        self,
        job: KnowledgeSemanticOutbox,
        *,
        next_attempt_at: datetime,
        superseded_error_code: str,
        superseded_error_detail: str,
    ) -> None:
        job.lease_owner = None
        job.lease_expires_at = None
        sibling_stmt = (
            select(KnowledgeSemanticOutbox)
            .where(
                KnowledgeSemanticOutbox.id != job.id,
                KnowledgeSemanticOutbox.source_id == job.source_id,
                KnowledgeSemanticOutbox.collection_name == job.collection_name,
                KnowledgeSemanticOutbox.operation == job.operation,
                KnowledgeSemanticOutbox.status == "pending",
            )
            .with_for_update()
        )

        def _coalesce_into(sibling: KnowledgeSemanticOutbox) -> None:
            if job.point_ids_json:
                merged = list(
                    dict.fromkeys([*sibling.point_ids_json, *job.point_ids_json])
                )
                if merged != sibling.point_ids_json:
                    sibling.point_ids_json = merged
            job.status = "completed"
            job.completed_at = utc_now()
            job.last_error_code = superseded_error_code[:64]
            job.last_error_detail = superseded_error_detail[:500]

        sibling = self._session.scalars(sibling_stmt).first()
        if sibling is not None:
            _coalesce_into(sibling)
            self._session.flush()
            return

        try:
            with self._session.begin_nested():
                job.status = "pending"
                job.next_attempt_at = next_attempt_at
                self._session.flush()
        except IntegrityError:
            winner = self._session.scalars(sibling_stmt).first()
            if winner is None:
                raise
            _coalesce_into(winner)
            self._session.flush()

    def complete_leased(
        self,
        job_id: uuid.UUID,
        *,
        lease_owner: str,
        completed_at: datetime | None = None,
    ) -> tuple[bool, KnowledgeSemanticOutbox | None]:
        """Mark a processing job completed only if ``lease_owner`` still holds its lease."""
        clean_owner = _validate_lease_owner(lease_owner, field="lease_owner")
        job = self.get_by_id(job_id, for_update=True)
        if job is None:
            return False, None
        if job.status != "processing" or job.lease_owner != clean_owner:
            return False, job
        job.status = "completed"
        job.completed_at = completed_at or utc_now()
        job.lease_owner = None
        job.lease_expires_at = None
        job.last_error_code = None
        job.last_error_detail = None
        self._session.flush()
        return True, job

    def release_leased(
        self,
        job_id: uuid.UUID,
        *,
        lease_owner: str,
    ) -> bool:
        """Return an unstarted leased job back to pending (or coalesce with a pending sibling)."""
        clean_owner = _validate_lease_owner(lease_owner, field="lease_owner")
        job = self.get_by_id(job_id, for_update=True)
        if job is None or job.status != "processing" or job.lease_owner != clean_owner:
            return False
        self._transition_back_to_pending_or_coalesce(
            job,
            next_attempt_at=job.next_attempt_at,
            superseded_error_code="superseded_on_release",
            superseded_error_detail=(
                "Coalesced into existing pending job when releasing worker lease."
            ),
        )
        return True

    def fail_leased(
        self,
        job_id: uuid.UUID,
        *,
        lease_owner: str,
        next_attempt_at: datetime,
        error_code: str,
        error_detail: str | None = None,
        force_dead_letter: bool = False,
    ) -> tuple[bool, KnowledgeSemanticOutbox | None]:
        """Retry or dead-letter a processing job only if ``lease_owner`` still holds its lease."""
        clean_owner = _validate_lease_owner(lease_owner, field="lease_owner")
        job = self.get_by_id(job_id, for_update=True)
        if job is None:
            return False, None
        if job.status != "processing" or job.lease_owner != clean_owner:
            return False, job
        next_attempts = min(job.attempt_count + 1, job.max_attempts)
        job.attempt_count = next_attempts
        job.last_error_code = error_code[:64]
        job.last_error_detail = error_detail[:500] if error_detail else None
        if force_dead_letter or next_attempts >= job.max_attempts:
            job.lease_owner = None
            job.lease_expires_at = None
            job.status = "dead_letter"
            self._session.flush()
        else:
            self._transition_back_to_pending_or_coalesce(
                job,
                next_attempt_at=next_attempt_at,
                superseded_error_code="superseded_on_retry",
                superseded_error_detail=(
                    "Coalesced into existing pending job for the same target."
                ),
            )
        return True, job

    def count_unfinished_for_collection(
        self,
        collection_name: str,
        *,
        operation: OutboxOperation | None = None,
    ) -> int:
        """Count pending, processing, or dead-letter jobs targeting ``collection_name``."""
        if operation is not None and operation not in OUTBOX_OPERATION_VALUES:
            raise ValidationError(
                "Unsupported outbox operation.",
                details={"field": "operation"},
            )
        filters: list[AnyClause] = [
            KnowledgeSemanticOutbox.collection_name == collection_name,
            KnowledgeSemanticOutbox.status.in_(("pending", "processing", "dead_letter")),
        ]
        if operation is not None:
            filters.append(KnowledgeSemanticOutbox.operation == operation)
        stmt = select(func.count(KnowledgeSemanticOutbox.id)).where(*filters)
        return int(self._session.scalar(stmt) or 0)

    def count_completed_for_collection(
        self,
        collection_name: str,
        *,
        operation: OutboxOperation | None = None,
    ) -> int:
        """Count completed jobs targeting ``collection_name``."""
        if operation is not None and operation not in OUTBOX_OPERATION_VALUES:
            raise ValidationError(
                "Unsupported outbox operation.",
                details={"field": "operation"},
            )
        filters: list[AnyClause] = [
            KnowledgeSemanticOutbox.collection_name == collection_name,
            KnowledgeSemanticOutbox.status == "completed",
        ]
        if operation is not None:
            filters.append(KnowledgeSemanticOutbox.operation == operation)
        stmt = select(func.count(KnowledgeSemanticOutbox.id)).where(*filters)
        return int(self._session.scalar(stmt) or 0)

    def has_active_document_source_missing_completed_upsert(
        self,
        collection_name: str,
    ) -> bool:
        """Return True if any segmented active document source lacks a completed upsert."""
        has_segment = (
            select(KnowledgeDocumentSegment.id)
            .where(KnowledgeDocumentSegment.source_id == KnowledgeSource.id)
            .exists()
        )
        has_completed_upsert = (
            select(KnowledgeSemanticOutbox.id)
            .where(
                KnowledgeSemanticOutbox.source_id == KnowledgeSource.id,
                KnowledgeSemanticOutbox.collection_name == collection_name,
                KnowledgeSemanticOutbox.operation == "upsert",
                KnowledgeSemanticOutbox.status == "completed",
                KnowledgeSemanticOutbox.last_error_code.is_(None),
            )
            .exists()
        )
        stmt = (
            select(KnowledgeSource.id)
            .where(
                KnowledgeSource.status == "active",
                has_segment,
                ~has_completed_upsert,
            )
            .limit(1)
        )
        return self._session.scalars(stmt).first() is not None

    def list_upsert_targets_for_collection_after(
        self,
        collection_name: str,
        *,
        after_source_id: uuid.UUID | None = None,
        limit: int = 100,
    ) -> tuple[
        tuple[uuid.UUID, KnowledgeScope, uuid.UUID | None, str, int, tuple[str, ...]],
        ...,
    ]:
        """Paginate distinct sources upserted to ``collection_name`` with unioned point IDs."""
        if limit < 1:
            raise ValidationError("limit must be >= 1.", details={"field": "limit"})
        id_filters: list[AnyClause] = [
            KnowledgeSemanticOutbox.collection_name == collection_name,
            KnowledgeSemanticOutbox.operation == "upsert",
        ]
        if after_source_id is not None:
            id_filters.append(KnowledgeSemanticOutbox.source_id > after_source_id)
        source_stmt = (
            select(KnowledgeSemanticOutbox.source_id)
            .where(*id_filters)
            .distinct()
            .order_by(KnowledgeSemanticOutbox.source_id.asc())
            .limit(limit)
        )
        source_ids = list(self._session.scalars(source_stmt).all())
        if not source_ids:
            return ()

        rows_stmt = (
            select(
                KnowledgeSemanticOutbox.source_id,
                KnowledgeSemanticOutbox.scope,
                KnowledgeSemanticOutbox.owner_id,
                KnowledgeSemanticOutbox.embedding_model,
                KnowledgeSemanticOutbox.embedding_dimensions,
                KnowledgeSemanticOutbox.point_ids_json,
            )
            .where(
                KnowledgeSemanticOutbox.collection_name == collection_name,
                KnowledgeSemanticOutbox.operation == "upsert",
                KnowledgeSemanticOutbox.source_id.in_(source_ids),
            )
            .order_by(
                KnowledgeSemanticOutbox.source_id.asc(),
                KnowledgeSemanticOutbox.created_at.asc(),
                KnowledgeSemanticOutbox.id.asc(),
            )
        )
        grouped: dict[
            uuid.UUID,
            tuple[KnowledgeScope, uuid.UUID | None, str, int, list[str]],
        ] = {}
        for src_id, scope_val, owner_id, model_id, dims, pt_ids in self._session.execute(
            rows_stmt
        ).all():
            typed_scope: KnowledgeScope = scope_val  # type: ignore[assignment]
            entry = grouped.get(src_id)
            if entry is None:
                grouped[src_id] = (
                    typed_scope,
                    owner_id,
                    str(model_id),
                    int(dims),
                    list(dict.fromkeys(str(p) for p in pt_ids)),
                )
            else:
                merged = list(dict.fromkeys([*entry[4], *(str(p) for p in pt_ids)]))
                grouped[src_id] = (
                    typed_scope,
                    owner_id,
                    str(model_id),
                    int(dims),
                    merged,
                )

        results: list[
            tuple[uuid.UUID, KnowledgeScope, uuid.UUID | None, str, int, tuple[str, ...]]
        ] = []
        for src_id in source_ids:
            data = grouped.get(src_id)
            if data is None:
                continue
            results.append(
                (src_id, data[0], data[1], data[2], data[3], tuple(data[4]))
            )
        return tuple(results)
