"""REST API v1 endpoints for authenticated user and admin Knowledge Management."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status

from nexa_ai.api.dependencies import (
    ActorContext,
    enforce_knowledge_ingestion_rate_limit,
    enforce_knowledge_mutation_rate_limit,
    enforce_knowledge_query_rate_limit,
    get_actor_context,
    get_db_manager,
    get_event_dispatcher,
    get_knowledge_acquisition_service,
    get_knowledge_graph_service,
    get_knowledge_service,
    get_semantic_indexing_policy,
    get_semantic_search_service,
    require_admin,
    run_async_db_call,
    run_blocking_db_call,
)
from nexa_ai.api.v1.knowledge_schemas import (
    AcquisitionResponse,
    AdminHistoricalCleanupRequest,
    AdminSemanticReindexRequest,
    CreateKnowledgeEntityRequest,
    CreateKnowledgeFactRequest,
    CreateKnowledgeRelationRequest,
    CreateKnowledgeSourceRequest,
    EvidenceCreateRequest,
    GraphPathResponse,
    GraphShortestPathRequest,
    GraphSubgraphResponse,
    GraphTraverseRequest,
    HistoricalCleanupSummaryResponse,
    IngestCsvTriplesRequest,
    IngestDocumentRequest,
    IngestJsonBundleRequest,
    KnowledgeDocumentSegmentResponse,
    KnowledgeEntityResponse,
    KnowledgeFactResponse,
    KnowledgeRelationResponse,
    KnowledgeSourceResponse,
    ListableKnowledgeStatus,
    ReindexSummaryResponse,
    SemanticSearchRequest,
    SemanticSearchResponse,
    UpdateKnowledgeEntityRequest,
    UpdateKnowledgeFactRequest,
    UpdateKnowledgeRelationRequest,
)
from nexa_ai.api.v1.schemas import PageResponse
from nexa_ai.communication import EventDispatcher
from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.exceptions import ServiceUnavailableError, ValidationError
from nexa_ai.core.repository import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.knowledge import (
    UNSET,
    DocumentIngestionInput,
    GraphPathQuery,
    GraphTraversalQuery,
    KnowledgeAcquisitionService,
    KnowledgeGraphService,
    KnowledgeScope,
    KnowledgeService,
    SemanticIndexingPolicy,
    SemanticSearchService,
    SourceType,
    VerificationStatus,
    enqueue_historical_collection_cleanup,
    enqueue_reindex_from_postgres,
)
from nexa_ai.monitoring import publish_audit_event
from nexa_ai.security import AuditAction, AuditMetadataValue, SecurityAuditEvent

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


def _required_patch_arg(payload: Any, field: str) -> Any:
    if field not in payload.model_fields_set:
        return None
    value = getattr(payload, field)
    if value is None:
        raise ValidationError(f"{field} cannot be null.", details={"field": field})
    return value


def _nullable_patch_arg(payload: Any, field: str) -> Any:
    if field not in payload.model_fields_set:
        return UNSET
    return getattr(payload, field)


def _page_response[SpecT, ResponseT](
    page: Any,
    mapper: Callable[[SpecT], ResponseT],
) -> PageResponse[ResponseT]:
    items = [mapper(item) for item in page.items]
    return PageResponse(
        items=items,
        total=page.total,
        limit=page.limit,
        offset=page.offset,
        has_more=(page.offset + len(items)) < page.total,
    )


async def _emit_audit(
    dispatcher: EventDispatcher,
    *,
    action: AuditAction,
    actor_user_id: uuid.UUID,
    metadata: tuple[tuple[str, AuditMetadataValue], ...],
) -> None:
    await publish_audit_event(
        dispatcher,
        SecurityAuditEvent(
            action=action,
            outcome="success",
            actor_user_id=actor_user_id,
            metadata=metadata,
            source="api",
        ),
    )


# ------------------------------------------------------------------------------
# Admin System-Knowledge Routes (registered before parameterized user routes)
# ------------------------------------------------------------------------------


@router.post(
    "/system/entities",
    response_model=KnowledgeEntityResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a system-scoped knowledge entity (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def create_system_entity(
    payload: CreateKnowledgeEntityRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeEntityResponse:
    """Create a shared system-scoped knowledge entity."""
    created = await run_blocking_db_call(
        service.create_entity,
        slug=payload.slug,
        name=payload.name,
        entity_type=payload.entity_type,
        description=payload.description,
        aliases=payload.aliases,
        metadata=payload.metadata,
        scope="system",
        actor_user_id=actor.user_id,
        is_admin=True,
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_entity_created",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(created.id)),
            ("knowledge_scope", "system"),
            ("knowledge_version", created.version),
        ),
    )
    return KnowledgeEntityResponse.from_spec(created)


@router.patch(
    "/system/entities/{entity_id}",
    response_model=KnowledgeEntityResponse,
    summary="Update a system-scoped knowledge entity (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def update_system_entity(
    entity_id: uuid.UUID,
    payload: UpdateKnowledgeEntityRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeEntityResponse:
    """Update a system entity with ``expected_version`` concurrency control."""
    updated = await run_blocking_db_call(
        service.update_entity,
        entity_id,
        expected_version=payload.expected_version,
        name=_required_patch_arg(payload, "name"),
        description=_required_patch_arg(payload, "description"),
        aliases=_required_patch_arg(payload, "aliases"),
        metadata=_required_patch_arg(payload, "metadata"),
        actor_user_id=actor.user_id,
        is_admin=True,
        required_scope="system",
    )
    if updated.version != payload.expected_version:
        await _emit_audit(
            dispatcher,
            action="admin.knowledge_entity_updated",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(updated.id)),
                ("knowledge_scope", "system"),
                ("knowledge_version", updated.version),
            ),
        )
    return KnowledgeEntityResponse.from_spec(updated)


@router.delete(
    "/system/entities/{entity_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete a system-scoped knowledge entity (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def delete_system_entity(
    entity_id: uuid.UUID,
    expected_version: Annotated[int, Query(ge=1)],
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> Response:
    """Soft-delete a system entity with ``expected_version`` concurrency control."""
    deleted = await run_blocking_db_call(
        service.delete_entity,
        entity_id,
        expected_version=expected_version,
        actor_user_id=actor.user_id,
        is_admin=True,
        required_scope="system",
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_entity_deleted",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(deleted.id)),
            ("knowledge_scope", "system"),
            ("knowledge_version", deleted.version),
        ),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/system/relations",
    response_model=KnowledgeRelationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a system-scoped knowledge relation (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def create_system_relation(
    payload: CreateKnowledgeRelationRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeRelationResponse:
    """Create a shared system-scoped semantic relation definition."""
    created = await run_blocking_db_call(
        service.create_relation,
        slug=payload.slug,
        name=payload.name,
        description=payload.description,
        is_symmetric=payload.is_symmetric,
        is_transitive=payload.is_transitive,
        is_functional=payload.is_functional,
        allows_cycles=payload.allows_cycles,
        allows_self_loop=payload.allows_self_loop,
        metadata=payload.metadata,
        scope="system",
        actor_user_id=actor.user_id,
        is_admin=True,
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_relation_created",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(created.id)),
            ("knowledge_scope", "system"),
            ("knowledge_version", created.version),
        ),
    )
    return KnowledgeRelationResponse.from_spec(created)


@router.patch(
    "/system/relations/{relation_id}",
    response_model=KnowledgeRelationResponse,
    summary="Update descriptive fields on a system relation (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def update_system_relation(
    relation_id: uuid.UUID,
    payload: UpdateKnowledgeRelationRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeRelationResponse:
    """Update descriptive metadata/name on a system relation with ``expected_version``."""
    updated = await run_blocking_db_call(
        service.update_relation,
        relation_id,
        expected_version=payload.expected_version,
        name=_required_patch_arg(payload, "name"),
        description=_required_patch_arg(payload, "description"),
        metadata=_required_patch_arg(payload, "metadata"),
        actor_user_id=actor.user_id,
        is_admin=True,
        required_scope="system",
    )
    if updated.version != payload.expected_version:
        await _emit_audit(
            dispatcher,
            action="admin.knowledge_relation_updated",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(updated.id)),
                ("knowledge_scope", "system"),
                ("knowledge_version", updated.version),
            ),
        )
    return KnowledgeRelationResponse.from_spec(updated)


@router.delete(
    "/system/relations/{relation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete an unused system knowledge relation (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def delete_system_relation(
    relation_id: uuid.UUID,
    expected_version: Annotated[int, Query(ge=1)],
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> Response:
    """Soft-delete a system relation unless active facts still reference it."""
    deleted = await run_blocking_db_call(
        service.delete_relation,
        relation_id,
        expected_version=expected_version,
        actor_user_id=actor.user_id,
        is_admin=True,
        required_scope="system",
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_relation_deleted",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(deleted.id)),
            ("knowledge_scope", "system"),
            ("knowledge_version", deleted.version),
        ),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/system/sources",
    response_model=KnowledgeSourceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a system-scoped knowledge source (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def create_system_source(
    payload: CreateKnowledgeSourceRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeSourceResponse:
    """Register a system-scoped provenance source."""
    created = await run_blocking_db_call(
        service.create_source,
        source_type=payload.source_type,
        title=payload.title,
        uri=payload.uri,
        content_hash=payload.content_hash,
        metadata=payload.metadata,
        scope="system",
        actor_user_id=actor.user_id,
        is_admin=True,
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_source_created",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(created.id)),
            ("knowledge_scope", "system"),
        ),
    )
    return KnowledgeSourceResponse.from_spec(created)


@router.post(
    "/system/sources/{source_id}/archive",
    response_model=KnowledgeSourceResponse,
    summary="Archive a system knowledge source and schedule vector cleanup (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def archive_system_source(
    source_id: uuid.UUID,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeSourceResponse:
    """Idempotently archive a system knowledge source while preserving fact provenance."""
    archived, changed = await run_blocking_db_call(
        service.archive_source_with_change,
        source_id,
        actor_user_id=actor.user_id,
        is_admin=True,
        required_scope="system",
    )
    if changed:
        await _emit_audit(
            dispatcher,
            action="admin.knowledge_source_archived",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(archived.id)),
                ("knowledge_scope", "system"),
            ),
        )
    return KnowledgeSourceResponse.from_spec(archived)


@router.delete(
    "/system/sources/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete a system knowledge source and schedule vector cleanup (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def delete_system_source(
    source_id: uuid.UUID,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> Response:
    """Soft-delete a system knowledge source while preserving fact provenance."""
    deleted = await run_blocking_db_call(
        service.delete_source,
        source_id,
        actor_user_id=actor.user_id,
        is_admin=True,
        required_scope="system",
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_source_deleted",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(deleted.id)),
            ("knowledge_scope", "system"),
        ),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/system/facts",
    response_model=KnowledgeFactResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a system-scoped SPO knowledge fact with evidence (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def create_system_fact(
    payload: CreateKnowledgeFactRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeFactResponse:
    """Create a system-scoped SPO fact backed by system-scoped evidence."""
    created = await run_blocking_db_call(
        service.create_fact,
        subject_entity_id=payload.subject_entity_id,
        relation_id=payload.relation_id,
        evidence=[item.to_domain() for item in payload.evidence],
        object_entity_id=payload.object_entity_id,
        object_value=payload.object_value,
        object_datatype=payload.object_datatype,
        polarity=payload.polarity,
        confidence=float(payload.confidence),
        verification_status=payload.verification_status,
        valid_from=payload.valid_from,
        valid_until=payload.valid_until,
        metadata=payload.metadata,
        scope="system",
        actor_user_id=actor.user_id,
        is_admin=True,
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_fact_created",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(created.id)),
            ("knowledge_scope", "system"),
            ("knowledge_version", created.version),
        ),
    )
    return KnowledgeFactResponse.from_spec(created)


@router.patch(
    "/system/facts/{fact_id}",
    response_model=KnowledgeFactResponse,
    summary="Update verification, confidence, or temporal bounds on a system fact (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def update_system_fact(
    fact_id: uuid.UUID,
    payload: UpdateKnowledgeFactRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeFactResponse:
    """Update a system fact with ``expected_version`` optimistic concurrency."""
    confidence_arg = _required_patch_arg(payload, "confidence")
    updated = await run_blocking_db_call(
        service.update_fact,
        fact_id,
        expected_version=payload.expected_version,
        confidence=float(confidence_arg) if confidence_arg is not None else None,
        verification_status=_required_patch_arg(payload, "verification_status"),
        valid_from=_nullable_patch_arg(payload, "valid_from"),
        valid_until=_nullable_patch_arg(payload, "valid_until"),
        metadata=_required_patch_arg(payload, "metadata"),
        actor_user_id=actor.user_id,
        is_admin=True,
        required_scope="system",
    )
    if updated.version != payload.expected_version:
        await _emit_audit(
            dispatcher,
            action="admin.knowledge_fact_updated",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(updated.id)),
                ("knowledge_scope", "system"),
                ("knowledge_version", updated.version),
            ),
        )
    return KnowledgeFactResponse.from_spec(updated)


@router.post(
    "/system/facts/{fact_id}/evidence",
    response_model=KnowledgeFactResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Attach provenance evidence to a system fact (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def add_system_fact_evidence(
    fact_id: uuid.UUID,
    payload: EvidenceCreateRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeFactResponse:
    """Attach a system-scoped provenance link to an active system fact."""
    updated = await run_blocking_db_call(
        service.add_fact_evidence,
        fact_id,
        evidence=payload.to_domain(),
        actor_user_id=actor.user_id,
        is_admin=True,
        required_scope="system",
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_fact_evidence_added",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(updated.id)),
            ("knowledge_scope", "system"),
        ),
    )
    return KnowledgeFactResponse.from_spec(updated)


@router.delete(
    "/system/facts/{fact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete a system knowledge fact (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def delete_system_fact(
    fact_id: uuid.UUID,
    expected_version: Annotated[int, Query(ge=1)],
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> Response:
    """Soft-delete a system fact with ``expected_version`` optimistic concurrency."""
    deleted = await run_blocking_db_call(
        service.delete_fact,
        fact_id,
        expected_version=expected_version,
        actor_user_id=actor.user_id,
        is_admin=True,
        required_scope="system",
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_fact_deleted",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(deleted.id)),
            ("knowledge_scope", "system"),
            ("knowledge_version", deleted.version),
        ),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/system/acquire/json-bundle",
    response_model=AcquisitionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Atomically ingest a structured JSON bundle into system knowledge (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_ingestion_rate_limit)],
)
async def acquire_system_json_bundle(
    payload: IngestJsonBundleRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    acquisition: KnowledgeAcquisitionService = Depends(get_knowledge_acquisition_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AcquisitionResponse:
    """Ingest structured JSON entities, relations, and facts into shared system knowledge."""
    result = await run_blocking_db_call(
        acquisition.ingest_json_bundle,
        title=payload.title,
        raw_json=payload.raw_json,
        uri=payload.uri,
        metadata=payload.metadata,
        scope="system",
        actor_user_id=actor.user_id,
        is_admin=True,
    )
    if not result.deduplicated:
        await _emit_audit(
            dispatcher,
            action="admin.knowledge_ingested",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(result.source.id)),
                ("knowledge_scope", "system"),
                ("acquisition_format", "json_bundle"),
                ("deduplicated", result.deduplicated),
                ("facts_created", result.facts_created),
            ),
        )
    return AcquisitionResponse.from_result(result)


@router.post(
    "/system/acquire/csv-triples",
    response_model=AcquisitionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Atomically ingest strict CSV SPO triples into system knowledge (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_ingestion_rate_limit)],
)
async def acquire_system_csv_triples(
    payload: IngestCsvTriplesRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    acquisition: KnowledgeAcquisitionService = Depends(get_knowledge_acquisition_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AcquisitionResponse:
    """Ingest strict CSV triples into shared system knowledge."""
    result = await run_blocking_db_call(
        acquisition.ingest_csv,
        title=payload.title,
        raw_csv=payload.raw_csv,
        uri=payload.uri,
        metadata=payload.metadata,
        scope="system",
        actor_user_id=actor.user_id,
        is_admin=True,
    )
    if not result.deduplicated:
        await _emit_audit(
            dispatcher,
            action="admin.knowledge_ingested",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(result.source.id)),
                ("knowledge_scope", "system"),
                ("acquisition_format", "csv_triples"),
                ("deduplicated", result.deduplicated),
                ("facts_created", result.facts_created),
            ),
        )
    return AcquisitionResponse.from_result(result)


@router.post(
    "/system/acquire/document",
    response_model=AcquisitionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ingest and segment a system plain-text/Markdown document (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_ingestion_rate_limit)],
)
async def acquire_system_document(
    payload: IngestDocumentRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    acquisition: KnowledgeAcquisitionService = Depends(get_knowledge_acquisition_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AcquisitionResponse:
    """Persist and segment a document source in shared system knowledge."""
    result = await run_blocking_db_call(
        acquisition.ingest_document,
        DocumentIngestionInput(
            title=payload.title,
            format=payload.format,
            content=payload.content,
            uri=payload.uri,
            source_type=payload.source_type,
            metadata=payload.metadata or {},
            max_segment_chars=payload.max_segment_chars,
        ),
        scope="system",
        actor_user_id=actor.user_id,
        is_admin=True,
    )
    if not result.deduplicated:
        await _emit_audit(
            dispatcher,
            action="admin.knowledge_ingested",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(result.source.id)),
                ("knowledge_scope", "system"),
                ("acquisition_format", payload.format),
                ("deduplicated", result.deduplicated),
                ("segments_created", result.segments_created),
            ),
        )
    return AcquisitionResponse.from_result(result)


@router.post(
    "/system/semantic/reindex",
    response_model=ReindexSummaryResponse,
    summary="Enqueue resumable semantic reindexing from PostgreSQL (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_ingestion_rate_limit)],
)
async def enqueue_admin_semantic_reindex(
    payload: AdminSemanticReindexRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    policy: SemanticIndexingPolicy = Depends(get_semantic_indexing_policy),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> ReindexSummaryResponse:
    """Enqueue outbox upsert jobs targeting the active configured embedding collection."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    if not policy.enabled or policy.collection_name is None:
        raise ServiceUnavailableError("Semantic indexing is not configured or enabled.")

    summary = await run_blocking_db_call(
        enqueue_reindex_from_postgres,
        lambda: create_unit_of_work(db_manager),
        policy=policy,
        scope=payload.scope,
        batch_size=payload.batch_size,
        after_id=payload.after_id,
        max_sources=payload.max_sources,
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_reindex_enqueued",
        actor_user_id=actor.user_id,
        metadata=(
            ("collection_name", summary.collection_name),
            ("jobs_enqueued", summary.jobs_enqueued),
        ),
    )
    return ReindexSummaryResponse.from_summary(summary)


@router.post(
    "/system/semantic/cleanup-historical",
    response_model=HistoricalCleanupSummaryResponse,
    summary="Enqueue delete cleanup for a historical Qdrant collection (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_ingestion_rate_limit)],
)
async def enqueue_admin_historical_cleanup(
    payload: AdminHistoricalCleanupRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    policy: SemanticIndexingPolicy = Depends(get_semantic_indexing_policy),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> HistoricalCleanupSummaryResponse:
    """Schedule cleanup of an obsolete collection only after replacement indexing finishes."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    if not policy.enabled or policy.collection_name is None:
        raise ServiceUnavailableError("Semantic indexing is not configured or enabled.")

    summary = await run_blocking_db_call(
        enqueue_historical_collection_cleanup,
        lambda: create_unit_of_work(db_manager),
        historical_collection_name=payload.historical_collection_name,
        replacement_collection_name=policy.collection_name,
        batch_size=payload.batch_size,
        after_source_id=payload.after_source_id,
        max_sources=payload.max_sources,
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_cleanup_enqueued",
        actor_user_id=actor.user_id,
        metadata=(
            ("collection_name", summary.historical_collection_name),
            ("jobs_enqueued", summary.delete_jobs_enqueued),
        ),
    )
    return HistoricalCleanupSummaryResponse.from_summary(summary)


# ------------------------------------------------------------------------------
# Authenticated User Routes (Shared System Read + User-Owned CRUD/Query)
# ------------------------------------------------------------------------------


@router.get(
    "/entities",
    response_model=PageResponse[KnowledgeEntityResponse],
    summary="List visible active/archived knowledge entities",
)
async def list_entities(
    scope: Annotated[KnowledgeScope | None, Query()] = None,
    entity_status: Annotated[ListableKnowledgeStatus | None, Query(alias="status")] = None,
    entity_type: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    query: Annotated[str, Query(max_length=200)] = "",
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
) -> PageResponse[KnowledgeEntityResponse]:
    """List bounded pages of shared system entities and owned user entities."""
    page = await run_blocking_db_call(
        service.list_entities,
        actor_user_id=actor.user_id,
        limit=limit,
        offset=offset,
        scope=scope,
        status=entity_status,
        entity_type=entity_type,
        query=query,
    )
    return _page_response(page, KnowledgeEntityResponse.from_spec)


@router.post(
    "/entities",
    response_model=KnowledgeEntityResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a user-owned knowledge entity",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def create_user_entity(
    payload: CreateKnowledgeEntityRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeEntityResponse:
    """Create a private user-scoped knowledge entity."""
    created = await run_blocking_db_call(
        service.create_entity,
        slug=payload.slug,
        name=payload.name,
        entity_type=payload.entity_type,
        description=payload.description,
        aliases=payload.aliases,
        metadata=payload.metadata,
        scope="user",
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    await _emit_audit(
        dispatcher,
        action="knowledge.entity_created",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(created.id)),
            ("knowledge_scope", "user"),
            ("knowledge_version", created.version),
        ),
    )
    return KnowledgeEntityResponse.from_spec(created)


@router.get(
    "/entities/{entity_id}",
    response_model=KnowledgeEntityResponse,
    summary="Retrieve a visible knowledge entity",
)
async def get_entity(
    entity_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
) -> KnowledgeEntityResponse:
    """Retrieve one visible entity (returns 404 for another user's private entity)."""
    entity = await run_blocking_db_call(
        service.get_entity,
        entity_id,
        actor_user_id=actor.user_id,
    )
    return KnowledgeEntityResponse.from_spec(entity)


@router.patch(
    "/entities/{entity_id}",
    response_model=KnowledgeEntityResponse,
    summary="Update an owned user knowledge entity",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def update_user_entity(
    entity_id: uuid.UUID,
    payload: UpdateKnowledgeEntityRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeEntityResponse:
    """Update an owned user entity with mandatory ``expected_version``."""
    updated = await run_blocking_db_call(
        service.update_entity,
        entity_id,
        expected_version=payload.expected_version,
        name=_required_patch_arg(payload, "name"),
        description=_required_patch_arg(payload, "description"),
        aliases=_required_patch_arg(payload, "aliases"),
        metadata=_required_patch_arg(payload, "metadata"),
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    if updated.version != payload.expected_version:
        await _emit_audit(
            dispatcher,
            action="knowledge.entity_updated",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(updated.id)),
                ("knowledge_scope", "user"),
                ("knowledge_version", updated.version),
            ),
        )
    return KnowledgeEntityResponse.from_spec(updated)


@router.delete(
    "/entities/{entity_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete an owned user knowledge entity",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def delete_user_entity(
    entity_id: uuid.UUID,
    expected_version: Annotated[int, Query(ge=1)],
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> Response:
    """Soft-delete an owned user entity with mandatory ``expected_version``."""
    deleted = await run_blocking_db_call(
        service.delete_entity,
        entity_id,
        expected_version=expected_version,
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    await _emit_audit(
        dispatcher,
        action="knowledge.entity_deleted",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(deleted.id)),
            ("knowledge_scope", "user"),
            ("knowledge_version", deleted.version),
        ),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/relations",
    response_model=PageResponse[KnowledgeRelationResponse],
    summary="List visible knowledge relations",
)
async def list_relations(
    scope: Annotated[KnowledgeScope | None, Query()] = None,
    relation_status: Annotated[ListableKnowledgeStatus | None, Query(alias="status")] = None,
    query: Annotated[str, Query(max_length=200)] = "",
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
) -> PageResponse[KnowledgeRelationResponse]:
    """List bounded pages of shared system relations and owned user relations."""
    page = await run_blocking_db_call(
        service.list_relations,
        actor_user_id=actor.user_id,
        limit=limit,
        offset=offset,
        scope=scope,
        status=relation_status,
        query=query,
    )
    return _page_response(page, KnowledgeRelationResponse.from_spec)


@router.post(
    "/relations",
    response_model=KnowledgeRelationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a user-owned knowledge relation",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def create_user_relation(
    payload: CreateKnowledgeRelationRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeRelationResponse:
    """Create a user-owned semantic relation definition."""
    created = await run_blocking_db_call(
        service.create_relation,
        slug=payload.slug,
        name=payload.name,
        description=payload.description,
        is_symmetric=payload.is_symmetric,
        is_transitive=payload.is_transitive,
        is_functional=payload.is_functional,
        allows_cycles=payload.allows_cycles,
        allows_self_loop=payload.allows_self_loop,
        metadata=payload.metadata,
        scope="user",
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    await _emit_audit(
        dispatcher,
        action="knowledge.relation_created",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(created.id)),
            ("knowledge_scope", "user"),
            ("knowledge_version", created.version),
        ),
    )
    return KnowledgeRelationResponse.from_spec(created)


@router.get(
    "/relations/{relation_id}",
    response_model=KnowledgeRelationResponse,
    summary="Retrieve a visible knowledge relation",
)
async def get_relation(
    relation_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
) -> KnowledgeRelationResponse:
    """Retrieve one visible knowledge relation."""
    relation = await run_blocking_db_call(
        service.get_relation,
        relation_id,
        actor_user_id=actor.user_id,
    )
    return KnowledgeRelationResponse.from_spec(relation)


@router.patch(
    "/relations/{relation_id}",
    response_model=KnowledgeRelationResponse,
    summary="Update mutable descriptive fields on an owned user relation",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def update_user_relation(
    relation_id: uuid.UUID,
    payload: UpdateKnowledgeRelationRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeRelationResponse:
    """Update mutable descriptive fields on an owned user relation."""
    updated = await run_blocking_db_call(
        service.update_relation,
        relation_id,
        expected_version=payload.expected_version,
        name=_required_patch_arg(payload, "name"),
        description=_required_patch_arg(payload, "description"),
        metadata=_required_patch_arg(payload, "metadata"),
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    if updated.version != payload.expected_version:
        await _emit_audit(
            dispatcher,
            action="knowledge.relation_updated",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(updated.id)),
                ("knowledge_scope", "user"),
                ("knowledge_version", updated.version),
            ),
        )
    return KnowledgeRelationResponse.from_spec(updated)


@router.delete(
    "/relations/{relation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete an unused owned user relation",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def delete_user_relation(
    relation_id: uuid.UUID,
    expected_version: Annotated[int, Query(ge=1)],
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> Response:
    """Soft-delete an owned relation unless active facts still reference it."""
    deleted = await run_blocking_db_call(
        service.delete_relation,
        relation_id,
        expected_version=expected_version,
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    await _emit_audit(
        dispatcher,
        action="knowledge.relation_deleted",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(deleted.id)),
            ("knowledge_scope", "user"),
            ("knowledge_version", deleted.version),
        ),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/sources",
    response_model=PageResponse[KnowledgeSourceResponse],
    summary="List visible knowledge provenance sources",
)
async def list_sources(
    scope: Annotated[KnowledgeScope | None, Query()] = None,
    source_status: Annotated[ListableKnowledgeStatus | None, Query(alias="status")] = None,
    source_type: Annotated[SourceType | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
) -> PageResponse[KnowledgeSourceResponse]:
    """List bounded pages of shared system sources and owned user sources."""
    page = await run_blocking_db_call(
        service.list_sources,
        actor_user_id=actor.user_id,
        limit=limit,
        offset=offset,
        scope=scope,
        status=source_status,
        source_type=source_type,
    )
    return _page_response(page, KnowledgeSourceResponse.from_spec)


@router.post(
    "/sources",
    response_model=KnowledgeSourceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a user-owned knowledge provenance source",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def create_user_source(
    payload: CreateKnowledgeSourceRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeSourceResponse:
    """Register a user-owned provenance source."""
    created = await run_blocking_db_call(
        service.create_source,
        source_type=payload.source_type,
        title=payload.title,
        uri=payload.uri,
        content_hash=payload.content_hash,
        metadata=payload.metadata,
        scope="user",
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    await _emit_audit(
        dispatcher,
        action="knowledge.source_created",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(created.id)),
            ("knowledge_scope", "user"),
        ),
    )
    return KnowledgeSourceResponse.from_spec(created)


@router.get(
    "/sources/{source_id}",
    response_model=KnowledgeSourceResponse,
    summary="Retrieve a visible knowledge source",
)
async def get_source(
    source_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
) -> KnowledgeSourceResponse:
    """Retrieve one visible knowledge source (active or archived provenance)."""
    source = await run_blocking_db_call(
        service.get_source,
        source_id,
        actor_user_id=actor.user_id,
    )
    return KnowledgeSourceResponse.from_spec(source)


@router.get(
    "/sources/{source_id}/segments",
    response_model=list[KnowledgeDocumentSegmentResponse],
    summary="List ordered document segments for an active visible source",
)
async def list_source_segments(
    source_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    acquisition: KnowledgeAcquisitionService = Depends(get_knowledge_acquisition_service),  # noqa: B008
) -> list[KnowledgeDocumentSegmentResponse]:
    """Return ordered segments for an active visible source (404 if archived/deleted)."""
    segments = await run_blocking_db_call(
        acquisition.list_document_segments,
        source_id,
        actor_user_id=actor.user_id,
    )
    return [KnowledgeDocumentSegmentResponse.from_spec(seg) for seg in segments]


@router.post(
    "/sources/{source_id}/archive",
    response_model=KnowledgeSourceResponse,
    summary="Archive an owned user knowledge source",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def archive_user_source(
    source_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeSourceResponse:
    """Idempotently archive an owned source and schedule vector cleanup."""
    archived, changed = await run_blocking_db_call(
        service.archive_source_with_change,
        source_id,
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    if changed:
        await _emit_audit(
            dispatcher,
            action="knowledge.source_archived",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(archived.id)),
                ("knowledge_scope", "user"),
            ),
        )
    return KnowledgeSourceResponse.from_spec(archived)


@router.delete(
    "/sources/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete an owned user knowledge source",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def delete_user_source(
    source_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> Response:
    """Soft-delete an owned source and schedule vector cleanup."""
    deleted = await run_blocking_db_call(
        service.delete_source,
        source_id,
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    await _emit_audit(
        dispatcher,
        action="knowledge.source_deleted",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(deleted.id)),
            ("knowledge_scope", "user"),
        ),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/facts",
    response_model=PageResponse[KnowledgeFactResponse],
    summary="List visible knowledge facts with attached provenance",
)
async def list_facts(
    subject_entity_id: Annotated[uuid.UUID | None, Query()] = None,
    object_entity_id: Annotated[uuid.UUID | None, Query()] = None,
    relation_id: Annotated[uuid.UUID | None, Query()] = None,
    scope: Annotated[KnowledgeScope | None, Query()] = None,
    verification_status: Annotated[VerificationStatus | None, Query()] = None,
    as_of: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
) -> PageResponse[KnowledgeFactResponse]:
    """List bounded pages of active visible SPO facts."""
    page = await run_blocking_db_call(
        service.list_facts,
        actor_user_id=actor.user_id,
        limit=limit,
        offset=offset,
        subject_entity_id=subject_entity_id,
        object_entity_id=object_entity_id,
        relation_id=relation_id,
        scope=scope,
        verification_status=verification_status,
        as_of=as_of,
    )
    return _page_response(page, KnowledgeFactResponse.from_spec)


@router.post(
    "/facts",
    response_model=KnowledgeFactResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a user-owned SPO knowledge fact with evidence",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def create_user_fact(
    payload: CreateKnowledgeFactRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeFactResponse:
    """Create a user-scoped SPO fact backed by >=1 visible source evidence link."""
    created = await run_blocking_db_call(
        service.create_fact,
        subject_entity_id=payload.subject_entity_id,
        relation_id=payload.relation_id,
        evidence=[item.to_domain() for item in payload.evidence],
        object_entity_id=payload.object_entity_id,
        object_value=payload.object_value,
        object_datatype=payload.object_datatype,
        polarity=payload.polarity,
        confidence=float(payload.confidence),
        verification_status=payload.verification_status,
        valid_from=payload.valid_from,
        valid_until=payload.valid_until,
        metadata=payload.metadata,
        scope="user",
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    await _emit_audit(
        dispatcher,
        action="knowledge.fact_created",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(created.id)),
            ("knowledge_scope", "user"),
            ("knowledge_version", created.version),
        ),
    )
    return KnowledgeFactResponse.from_spec(created)


@router.get(
    "/facts/{fact_id}",
    response_model=KnowledgeFactResponse,
    summary="Retrieve a visible knowledge fact and its provenance evidence",
)
async def get_fact(
    fact_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
) -> KnowledgeFactResponse:
    """Retrieve one visible fact with full attached evidence."""
    fact = await run_blocking_db_call(
        service.get_fact,
        fact_id,
        actor_user_id=actor.user_id,
    )
    return KnowledgeFactResponse.from_spec(fact)


@router.patch(
    "/facts/{fact_id}",
    response_model=KnowledgeFactResponse,
    summary="Update confidence, verification status, or temporal bounds on an owned fact",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def update_user_fact(
    fact_id: uuid.UUID,
    payload: UpdateKnowledgeFactRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeFactResponse:
    """Update an owned fact with mandatory ``expected_version`` optimistic concurrency."""
    confidence_arg = _required_patch_arg(payload, "confidence")
    updated = await run_blocking_db_call(
        service.update_fact,
        fact_id,
        expected_version=payload.expected_version,
        confidence=float(confidence_arg) if confidence_arg is not None else None,
        verification_status=_required_patch_arg(payload, "verification_status"),
        valid_from=_nullable_patch_arg(payload, "valid_from"),
        valid_until=_nullable_patch_arg(payload, "valid_until"),
        metadata=_required_patch_arg(payload, "metadata"),
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    if updated.version != payload.expected_version:
        await _emit_audit(
            dispatcher,
            action="knowledge.fact_updated",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(updated.id)),
                ("knowledge_scope", "user"),
                ("knowledge_version", updated.version),
            ),
        )
    return KnowledgeFactResponse.from_spec(updated)


@router.post(
    "/facts/{fact_id}/evidence",
    response_model=KnowledgeFactResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Attach additional provenance evidence to an owned user fact",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def add_user_fact_evidence(
    fact_id: uuid.UUID,
    payload: EvidenceCreateRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeFactResponse:
    """Attach a provenance evidence link to an owned active fact."""
    updated = await run_blocking_db_call(
        service.add_fact_evidence,
        fact_id,
        evidence=payload.to_domain(),
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    await _emit_audit(
        dispatcher,
        action="knowledge.fact_evidence_added",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(updated.id)),
            ("knowledge_scope", "user"),
        ),
    )
    return KnowledgeFactResponse.from_spec(updated)


@router.delete(
    "/facts/{fact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete an owned user knowledge fact",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def delete_user_fact(
    fact_id: uuid.UUID,
    expected_version: Annotated[int, Query(ge=1)],
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> Response:
    """Soft-delete an owned fact with mandatory ``expected_version``."""
    deleted = await run_blocking_db_call(
        service.delete_fact,
        fact_id,
        expected_version=expected_version,
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    await _emit_audit(
        dispatcher,
        action="knowledge.fact_deleted",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(deleted.id)),
            ("knowledge_scope", "user"),
            ("knowledge_version", deleted.version),
        ),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/acquire/json-bundle",
    response_model=AcquisitionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Atomically ingest a structured JSON bundle into user knowledge",
    dependencies=[Depends(enforce_knowledge_ingestion_rate_limit)],
)
async def acquire_user_json_bundle(
    payload: IngestJsonBundleRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    acquisition: KnowledgeAcquisitionService = Depends(get_knowledge_acquisition_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AcquisitionResponse:
    """Ingest structured JSON entities, relations, and facts into owned user knowledge."""
    result = await run_blocking_db_call(
        acquisition.ingest_json_bundle,
        title=payload.title,
        raw_json=payload.raw_json,
        uri=payload.uri,
        metadata=payload.metadata,
        scope="user",
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    if not result.deduplicated:
        await _emit_audit(
            dispatcher,
            action="knowledge.ingested",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(result.source.id)),
                ("knowledge_scope", "user"),
                ("acquisition_format", "json_bundle"),
                ("deduplicated", result.deduplicated),
                ("facts_created", result.facts_created),
            ),
        )
    return AcquisitionResponse.from_result(result)


@router.post(
    "/acquire/csv-triples",
    response_model=AcquisitionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Atomically ingest strict CSV SPO triples into user knowledge",
    dependencies=[Depends(enforce_knowledge_ingestion_rate_limit)],
)
async def acquire_user_csv_triples(
    payload: IngestCsvTriplesRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    acquisition: KnowledgeAcquisitionService = Depends(get_knowledge_acquisition_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AcquisitionResponse:
    """Ingest strict CSV triples into owned user knowledge."""
    result = await run_blocking_db_call(
        acquisition.ingest_csv,
        title=payload.title,
        raw_csv=payload.raw_csv,
        uri=payload.uri,
        metadata=payload.metadata,
        scope="user",
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    if not result.deduplicated:
        await _emit_audit(
            dispatcher,
            action="knowledge.ingested",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(result.source.id)),
                ("knowledge_scope", "user"),
                ("acquisition_format", "csv_triples"),
                ("deduplicated", result.deduplicated),
                ("facts_created", result.facts_created),
            ),
        )
    return AcquisitionResponse.from_result(result)


@router.post(
    "/acquire/document",
    response_model=AcquisitionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ingest and segment a user plain-text/Markdown document",
    dependencies=[Depends(enforce_knowledge_ingestion_rate_limit)],
)
async def acquire_user_document(
    payload: IngestDocumentRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    acquisition: KnowledgeAcquisitionService = Depends(get_knowledge_acquisition_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AcquisitionResponse:
    """Persist and segment a user-owned document source."""
    result = await run_blocking_db_call(
        acquisition.ingest_document,
        DocumentIngestionInput(
            title=payload.title,
            format=payload.format,
            content=payload.content,
            uri=payload.uri,
            source_type=payload.source_type,
            metadata=payload.metadata or {},
            max_segment_chars=payload.max_segment_chars,
        ),
        scope="user",
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    if not result.deduplicated:
        await _emit_audit(
            dispatcher,
            action="knowledge.ingested",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(result.source.id)),
                ("knowledge_scope", "user"),
                ("acquisition_format", payload.format),
                ("deduplicated", result.deduplicated),
                ("segments_created", result.segments_created),
            ),
        )
    return AcquisitionResponse.from_result(result)


@router.post(
    "/graph/traverse",
    response_model=GraphSubgraphResponse,
    summary="Traverse a bounded visible k-hop subgraph",
    dependencies=[Depends(enforce_knowledge_query_rate_limit)],
)
async def traverse_knowledge_graph(
    payload: GraphTraverseRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    graph_service: KnowledgeGraphService = Depends(get_knowledge_graph_service),  # noqa: B008
) -> GraphSubgraphResponse:
    """Run bounded BFS traversal restricted to visible system + owned knowledge."""
    query = GraphTraversalQuery(
        root_entity_id=payload.root_entity_id,
        max_depth=payload.max_depth,
        max_nodes=payload.max_nodes,
        max_edges=payload.max_edges,
        direction=payload.direction,
        relation_ids=(
            tuple(payload.relation_ids) if payload.relation_ids is not None else None
        ),
        polarity=payload.polarity,
        verification_statuses=(
            tuple(payload.verification_statuses)
            if payload.verification_statuses is not None
            else None
        ),
        min_confidence=(
            float(payload.min_confidence) if payload.min_confidence is not None else None
        ),
        as_of=payload.as_of,
        include_literals=payload.include_literals,
    )
    subgraph = await run_blocking_db_call(
        graph_service.traverse_subgraph,
        query,
        actor_user_id=actor.user_id,
    )
    return GraphSubgraphResponse.from_subgraph(subgraph)


@router.post(
    "/graph/shortest-path",
    response_model=GraphPathResponse,
    summary="Find a bounded shortest path between two visible entities",
    dependencies=[Depends(enforce_knowledge_query_rate_limit)],
)
async def find_knowledge_shortest_path(
    payload: GraphShortestPathRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    graph_service: KnowledgeGraphService = Depends(get_knowledge_graph_service),  # noqa: B008
) -> GraphPathResponse:
    """Find a bounded shortest path restricted to visible system + owned knowledge."""
    query = GraphPathQuery(
        source_entity_id=payload.source_entity_id,
        target_entity_id=payload.target_entity_id,
        max_depth=payload.max_depth,
        max_nodes=payload.max_nodes,
        max_edges=payload.max_edges,
        direction=payload.direction,
        relation_ids=(
            tuple(payload.relation_ids) if payload.relation_ids is not None else None
        ),
        polarity=payload.polarity,
        verification_statuses=(
            tuple(payload.verification_statuses)
            if payload.verification_statuses is not None
            else None
        ),
        min_confidence=(
            float(payload.min_confidence) if payload.min_confidence is not None else None
        ),
        as_of=payload.as_of,
    )
    result = await run_blocking_db_call(
        graph_service.find_shortest_path,
        query,
        actor_user_id=actor.user_id,
    )
    return GraphPathResponse.from_result(result)


@router.post(
    "/search/semantic",
    response_model=SemanticSearchResponse,
    summary="Run optional PostgreSQL-revalidated semantic document search",
    dependencies=[Depends(enforce_knowledge_query_rate_limit)],
)
async def semantic_search_knowledge(
    payload: SemanticSearchRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    search_service: SemanticSearchService = Depends(get_semantic_search_service),  # noqa: B008
) -> SemanticSearchResponse:
    """Search document segments via optional Qdrant and revalidate every hit in PostgreSQL."""
    result = await run_async_db_call(
        search_service.search(
            payload.query,
            actor_user_id=actor.user_id,
            include_system=payload.include_system,
            source_id=payload.source_id,
            limit=payload.limit,
            score_threshold=(
                float(payload.score_threshold) if payload.score_threshold is not None else None
            ),
        )
    )
    return SemanticSearchResponse.from_result(result)
