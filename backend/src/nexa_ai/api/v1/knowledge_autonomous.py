"""REST API v1 endpoints for Autonomous Knowledge Acquisition & Lifecycle Management."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from nexa_ai.api.dependencies import (
    ActorContext,
    enforce_knowledge_ingestion_rate_limit,
    enforce_knowledge_mutation_rate_limit,
    enforce_knowledge_query_rate_limit,
    get_actor_context,
    get_autonomous_knowledge_service,
    get_event_dispatcher,
    get_optional_inference_provider,
    run_blocking_db_call,
)
from nexa_ai.api.v1.knowledge_autonomous_schemas import (
    AutonomousIngestFileRequest,
    AutonomousIngestTextRequest,
    AutonomousProposalResponse,
    ResolveAutonomousProposalRequest,
)
from nexa_ai.api.v1.schemas import PageResponse
from nexa_ai.communication import EventDispatcher
from nexa_ai.core.repository import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, PageRequest
from nexa_ai.inference import InferenceProvider
from nexa_ai.intelligence.autonomous_turn import build_llm_text_assist
from nexa_ai.knowledge import (
    AcquisitionLifecycleStage,
    AutonomousKnowledgeService,
)
from nexa_ai.monitoring import publish_audit_event
from nexa_ai.security import AuditAction, AuditMetadataValue, SecurityAuditEvent

router = APIRouter(prefix="/knowledge/autonomous", tags=["knowledge-autonomous"])


async def _emit_autonomous_audit(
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


@router.post(
    "/ingest-file",
    response_model=AutonomousProposalResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ingest uploaded document or dataset autonomously",
    dependencies=[Depends(enforce_knowledge_ingestion_rate_limit)],
)
async def ingest_autonomous_file(
    payload: AutonomousIngestFileRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: AutonomousKnowledgeService = Depends(get_autonomous_knowledge_service),  # noqa: B008
    inference_provider: InferenceProvider | None = Depends(get_optional_inference_provider),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AutonomousProposalResponse:
    spec = await service.ingest_uploaded_file_async(
        actor_user_id=actor.user_id,
        filename=payload.filename,
        declared_format=payload.declared_format,
        content_text=payload.content_text,
        content_base64=payload.content_base64,
        title=payload.title,
        conversation_id=payload.conversation_id,
        compare_only=payload.compare_only,
        auto_persist=payload.auto_persist,
        llm_assist=build_llm_text_assist(inference_provider),
    )
    await _emit_autonomous_audit(
        dispatcher,
        action="knowledge.autonomous_ingested",
        actor_user_id=actor.user_id,
        metadata=(
            ("proposal_id", str(spec.id)),
            ("acquisition_format", spec.original_format),
            ("deduplicated", spec.deduplicated),
            ("facts_created", len(spec.persisted_fact_ids)),
            ("rules_created", len(spec.persisted_rule_ids)),
            ("conflicts_detected", len(spec.candidates.get("conflicts", []))),
        ),
    )
    return AutonomousProposalResponse.from_spec(spec)


@router.post(
    "/ingest-text",
    response_model=AutonomousProposalResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ingest natural language text or policy autonomously",
    dependencies=[Depends(enforce_knowledge_ingestion_rate_limit)],
)
async def ingest_autonomous_text(
    payload: AutonomousIngestTextRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: AutonomousKnowledgeService = Depends(get_autonomous_knowledge_service),  # noqa: B008
    inference_provider: InferenceProvider | None = Depends(get_optional_inference_provider),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AutonomousProposalResponse:
    spec = await service.ingest_natural_text_async(
        actor_user_id=actor.user_id,
        content=payload.content,
        title=payload.title,
        conversation_id=payload.conversation_id,
        compare_only=payload.compare_only,
        auto_persist=payload.auto_persist,
        epistemic_default="user_confirmed",
        llm_assist=build_llm_text_assist(inference_provider),
    )
    await _emit_autonomous_audit(
        dispatcher,
        action="knowledge.autonomous_ingested",
        actor_user_id=actor.user_id,
        metadata=(
            ("proposal_id", str(spec.id)),
            ("acquisition_format", spec.original_format),
            ("deduplicated", spec.deduplicated),
            ("facts_created", len(spec.persisted_fact_ids)),
            ("rules_created", len(spec.persisted_rule_ids)),
            ("conflicts_detected", len(spec.candidates.get("conflicts", []))),
        ),
    )
    return AutonomousProposalResponse.from_spec(spec)


@router.get(
    "/proposals",
    response_model=PageResponse[AutonomousProposalResponse],
    summary="List owner-scoped autonomous knowledge acquisition proposals",
    dependencies=[Depends(enforce_knowledge_query_rate_limit)],
)
async def list_autonomous_proposals(
    conversation_id: Annotated[uuid.UUID | None, Query()] = None,
    lifecycle_stage: Annotated[AcquisitionLifecycleStage | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: AutonomousKnowledgeService = Depends(get_autonomous_knowledge_service),  # noqa: B008
) -> PageResponse[AutonomousProposalResponse]:
    page = await run_blocking_db_call(
        service.list_proposals,
        actor_user_id=actor.user_id,
        conversation_id=conversation_id,
        lifecycle_stage=lifecycle_stage,
        page=PageRequest(limit=limit, offset=offset),
    )
    items = [AutonomousProposalResponse.from_spec(item) for item in page.items]
    return PageResponse(
        items=items,
        total=page.total,
        limit=page.limit,
        offset=page.offset,
        has_more=(page.offset + len(items)) < page.total,
    )


@router.get(
    "/proposals/{proposal_id}",
    response_model=AutonomousProposalResponse,
    summary="Get an autonomous knowledge acquisition proposal",
    dependencies=[Depends(enforce_knowledge_query_rate_limit)],
)
async def get_autonomous_proposal(
    proposal_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: AutonomousKnowledgeService = Depends(get_autonomous_knowledge_service),  # noqa: B008
) -> AutonomousProposalResponse:
    spec = await run_blocking_db_call(
        service.get_proposal,
        proposal_id=proposal_id,
        actor_user_id=actor.user_id,
    )
    return AutonomousProposalResponse.from_spec(spec)


@router.post(
    "/proposals/{proposal_id}/resolve",
    response_model=AutonomousProposalResponse,
    summary="Confirm, verify, reject, or resolve conflicts for an autonomous proposal",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def resolve_autonomous_proposal(
    proposal_id: uuid.UUID,
    payload: ResolveAutonomousProposalRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: AutonomousKnowledgeService = Depends(get_autonomous_knowledge_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AutonomousProposalResponse:
    spec = await run_blocking_db_call(
        service.resolve_proposal,
        proposal_id=proposal_id,
        actor_user_id=actor.user_id,
        action=payload.action,
        expected_version=payload.expected_version,
    )
    action_audit: AuditAction = (
        "knowledge.autonomous_rejected"
        if payload.action in {"reject", "keep_existing"}
        else (
            "knowledge.autonomous_conflict_resolved"
            if payload.action in {"replace_existing", "keep_both_disputed"}
            else "knowledge.autonomous_confirmed"
        )
    )
    await _emit_autonomous_audit(
        dispatcher,
        action=action_audit,
        actor_user_id=actor.user_id,
        metadata=(
            ("proposal_id", str(spec.id)),
            ("facts_created", len(spec.persisted_fact_ids)),
            ("rules_created", len(spec.persisted_rule_ids)),
        ),
    )
    return AutonomousProposalResponse.from_spec(spec)


@router.post(
    "/proposals/{proposal_id}/cancel",
    response_model=AutonomousProposalResponse,
    summary="Cancel a pending autonomous knowledge proposal",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def cancel_autonomous_proposal(
    proposal_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: AutonomousKnowledgeService = Depends(get_autonomous_knowledge_service),  # noqa: B008
) -> AutonomousProposalResponse:
    spec = await run_blocking_db_call(
        service.cancel_proposal,
        proposal_id=proposal_id,
        actor_user_id=actor.user_id,
    )
    return AutonomousProposalResponse.from_spec(spec)


@router.post(
    "/proposals/{proposal_id}/retry",
    response_model=AutonomousProposalResponse,
    summary="Retry a cancelled or failed autonomous knowledge proposal",
    dependencies=[Depends(enforce_knowledge_ingestion_rate_limit)],
)
async def retry_autonomous_proposal(
    proposal_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: AutonomousKnowledgeService = Depends(get_autonomous_knowledge_service),  # noqa: B008
    inference_provider: InferenceProvider | None = Depends(get_optional_inference_provider),  # noqa: B008
) -> AutonomousProposalResponse:
    spec = await service.retry_proposal_async(
        proposal_id=proposal_id,
        actor_user_id=actor.user_id,
        llm_assist=build_llm_text_assist(inference_provider),
    )
    return AutonomousProposalResponse.from_spec(spec)
