"""REST API v1 endpoints for Declarative Knowledge Rules & Deterministic Reasoning."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import uuid
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status

from nexa_ai.api.dependencies import (
    ActorContext,
    enforce_knowledge_mutation_rate_limit,
    enforce_knowledge_query_rate_limit,
    get_actor_context,
    get_event_dispatcher,
    get_knowledge_inference_service,
    get_knowledge_rule_service,
    get_rate_limiter,
    get_settings_dep,
    require_admin,
    run_blocking_db_call,
)
from nexa_ai.api.v1.knowledge_rules_schemas import (
    ArchiveKnowledgeRuleRequest,
    BackwardChainResponse,
    BackwardReasoningRequest,
    CreateKnowledgeRuleRequest,
    ForwardChainResponse,
    ForwardReasoningRequest,
    KnowledgeRuleResponse,
    SystemForwardReasoningRequest,
    UpdateKnowledgeRuleRequest,
)
from nexa_ai.api.v1.knowledge_schemas import ListableKnowledgeStatus
from nexa_ai.api.v1.schemas import PageResponse
from nexa_ai.communication import EventDispatcher
from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ValidationError
from nexa_ai.core.repository import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT
from nexa_ai.knowledge import (
    UNSET,
    KnowledgeInferenceService,
    KnowledgeRuleService,
    KnowledgeScope,
)
from nexa_ai.monitoring import publish_audit_event
from nexa_ai.security import (
    AuditAction,
    AuditMetadataValue,
    InMemoryRateLimiter,
    SecurityAuditEvent,
)

router = APIRouter(prefix="/knowledge", tags=["knowledge-rules", "knowledge-reasoning"])
logger = logging.getLogger(__name__)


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


async def _run_cancellable_reasoning[ResultT](
    request: Request,
    func: Callable[..., ResultT],
    **kwargs: object,
) -> ResultT:
    """Run blocking reasoning off the event loop while propagating client disconnects."""
    cancel_event = threading.Event()

    async def _watch_disconnect() -> None:
        try:
            while not cancel_event.is_set():
                if await request.is_disconnected():
                    cancel_event.set()
                    return
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            return
        except Exception:
            logger.warning(
                "Disconnect watcher failed during reasoning request",
                exc_info=True,
            )
            return

    watcher = asyncio.create_task(_watch_disconnect())
    try:
        return await run_blocking_db_call(func, cancel_check=cancel_event.is_set, **kwargs)
    finally:
        cancel_event.set()
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher


# ------------------------------------------------------------------------------
# Admin System-Rule & System-Reasoning Routes (registered before user routes)
# ------------------------------------------------------------------------------


@router.get(
    "/system/rules",
    response_model=PageResponse[KnowledgeRuleResponse],
    summary="List system-scoped declarative rules (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_query_rate_limit)],
)
async def list_system_rules(
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
    rule_status: Annotated[ListableKnowledgeStatus | None, Query(alias="status")] = None,
    is_enabled: Annotated[bool | None, Query()] = None,
    q: Annotated[str, Query(max_length=200)] = "",
    service: KnowledgeRuleService = Depends(get_knowledge_rule_service),  # noqa: B008
) -> PageResponse[KnowledgeRuleResponse]:
    """List non-deleted system-scoped rules strictly without exposing private user rules."""
    page = await run_blocking_db_call(
        service.list_rules,
        actor_user_id=None,
        limit=limit,
        offset=offset,
        scope="system",
        status=rule_status,
        is_enabled=is_enabled,
        query=q,
    )
    return _page_response(page, KnowledgeRuleResponse.from_spec)


@router.get(
    "/system/rules/{rule_id}",
    response_model=KnowledgeRuleResponse,
    summary="Retrieve a system-scoped declarative rule (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_query_rate_limit)],
)
async def get_system_rule(
    rule_id: uuid.UUID,
    service: KnowledgeRuleService = Depends(get_knowledge_rule_service),  # noqa: B008
) -> KnowledgeRuleResponse:
    """Retrieve a single system-scoped rule; returns 404 for private user rules."""
    rule = await run_blocking_db_call(
        service.get_rule,
        rule_id,
        actor_user_id=None,
    )
    return KnowledgeRuleResponse.from_spec(rule)


@router.post(
    "/system/rules",
    response_model=KnowledgeRuleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a system-scoped declarative rule (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def create_system_rule(
    payload: CreateKnowledgeRuleRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeRuleService = Depends(get_knowledge_rule_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeRuleResponse:
    """Create a shared system-scoped declarative knowledge rule."""
    created = await run_blocking_db_call(
        service.create_rule,
        slug=payload.slug,
        name=payload.name,
        description=payload.description,
        condition=payload.condition,
        conclusions=payload.conclusions,
        is_enabled=payload.is_enabled,
        priority=payload.priority,
        source_id=payload.source_id,
        source_locator=payload.source_locator,
        metadata=payload.metadata,
        scope="system",
        actor_user_id=None,
        is_admin=True,
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_rule_created",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(created.id)),
            ("knowledge_scope", "system"),
            ("knowledge_version", created.version),
        ),
    )
    return KnowledgeRuleResponse.from_spec(created)


@router.patch(
    "/system/rules/{rule_id}",
    response_model=KnowledgeRuleResponse,
    summary="Update a system-scoped declarative rule (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def update_system_rule(
    rule_id: uuid.UUID,
    payload: UpdateKnowledgeRuleRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeRuleService = Depends(get_knowledge_rule_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeRuleResponse:
    """Update a system rule with ``expected_version`` optimistic concurrency control."""
    updated = await run_blocking_db_call(
        service.update_rule,
        rule_id,
        expected_version=payload.expected_version,
        name=_required_patch_arg(payload, "name"),
        description=_required_patch_arg(payload, "description"),
        condition=_required_patch_arg(payload, "condition"),
        conclusions=_required_patch_arg(payload, "conclusions"),
        is_enabled=_required_patch_arg(payload, "is_enabled"),
        priority=_required_patch_arg(payload, "priority"),
        source_id=_nullable_patch_arg(payload, "source_id"),
        source_locator=_nullable_patch_arg(payload, "source_locator"),
        metadata=_required_patch_arg(payload, "metadata"),
        actor_user_id=None,
        is_admin=True,
        required_scope="system",
    )
    if updated.version != payload.expected_version:
        await _emit_audit(
            dispatcher,
            action="admin.knowledge_rule_updated",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(updated.id)),
                ("knowledge_scope", "system"),
                ("knowledge_version", updated.version),
            ),
        )
    return KnowledgeRuleResponse.from_spec(updated)


@router.post(
    "/system/rules/{rule_id}/archive",
    response_model=KnowledgeRuleResponse,
    summary="Archive a system-scoped declarative rule (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def archive_system_rule(
    rule_id: uuid.UUID,
    payload: ArchiveKnowledgeRuleRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeRuleService = Depends(get_knowledge_rule_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeRuleResponse:
    """Archive a system rule, forcing ``is_enabled=False`` (idempotent if already archived)."""
    archived = await run_blocking_db_call(
        service.archive_rule,
        rule_id,
        expected_version=payload.expected_version,
        actor_user_id=None,
        is_admin=True,
        required_scope="system",
    )
    if archived.version != payload.expected_version:
        await _emit_audit(
            dispatcher,
            action="admin.knowledge_rule_archived",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(archived.id)),
                ("knowledge_scope", "system"),
                ("knowledge_version", archived.version),
            ),
        )
    return KnowledgeRuleResponse.from_spec(archived)


@router.delete(
    "/system/rules/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete a system-scoped declarative rule (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_mutation_rate_limit)],
)
async def delete_system_rule(
    rule_id: uuid.UUID,
    expected_version: Annotated[int, Query(ge=1)],
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    service: KnowledgeRuleService = Depends(get_knowledge_rule_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> Response:
    """Soft-delete a system rule with ``expected_version`` concurrency control."""
    deleted = await run_blocking_db_call(
        service.delete_rule,
        rule_id,
        expected_version=expected_version,
        actor_user_id=None,
        is_admin=True,
        required_scope="system",
    )
    await _emit_audit(
        dispatcher,
        action="admin.knowledge_rule_deleted",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(deleted.id)),
            ("knowledge_scope", "system"),
            ("knowledge_version", deleted.version),
        ),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/system/reasoning/forward",
    response_model=ForwardChainResponse,
    summary="Run system-only deterministic forward chaining (admin only)",
    dependencies=[Depends(require_admin), Depends(enforce_knowledge_query_rate_limit)],
)
async def run_system_forward_reasoning(
    request: Request,
    payload: SystemForwardReasoningRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    inference_service: KnowledgeInferenceService = Depends(get_knowledge_inference_service),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> ForwardChainResponse:
    """Execute deterministic forward chaining strictly over system-scoped knowledge.

    Passes ``actor_user_id=None`` so private user entities, relations, facts, and
    rules never enter the snapshot or influence system-scoped derivations.
    """
    if payload.persist_derived:
        await enforce_knowledge_mutation_rate_limit(
            actor=actor,
            settings=settings,
            rate_limiter=rate_limiter,
            dispatcher=dispatcher,
        )

    limits = payload.limits.to_limits() if payload.limits is not None else None
    result = await _run_cancellable_reasoning(
        request,
        inference_service.run_forward,
        actor_user_id=None,
        is_admin=True,
        include_system=True,
        as_of=payload.as_of,
        rule_ids=tuple(payload.rule_ids) if payload.rule_ids is not None else None,
        conflict_policy=payload.conflict_policy,
        persist_derived=payload.persist_derived,
        persist_scope="system",
        limits=limits,
    )
    if payload.persist_derived and result.derived_facts:
        await _emit_audit(
            dispatcher,
            action="admin.knowledge_reasoning_persisted",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_scope", "system"),
                ("conflict_policy", payload.conflict_policy),
                ("facts_derived", len(result.derived_facts)),
                ("conflicts_detected", len(result.conflicts)),
                ("termination_reason", result.termination_reason),
            ),
        )
    return ForwardChainResponse.from_result(result)


# ------------------------------------------------------------------------------
# Authenticated User & Shared-Read Rule Routes
# ------------------------------------------------------------------------------


@router.get(
    "/rules",
    response_model=PageResponse[KnowledgeRuleResponse],
    summary="List visible declarative rules",
    dependencies=[Depends(enforce_knowledge_query_rate_limit)],
)
async def list_visible_rules(
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
    scope: Annotated[KnowledgeScope | None, Query()] = None,
    rule_status: Annotated[ListableKnowledgeStatus | None, Query(alias="status")] = None,
    is_enabled: Annotated[bool | None, Query()] = None,
    q: Annotated[str, Query(max_length=200)] = "",
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeRuleService = Depends(get_knowledge_rule_service),  # noqa: B008
) -> PageResponse[KnowledgeRuleResponse]:
    """List non-deleted system and owned user rules visible to the authenticated user."""
    page = await run_blocking_db_call(
        service.list_rules,
        actor_user_id=actor.user_id,
        limit=limit,
        offset=offset,
        scope=scope,
        status=rule_status,
        is_enabled=is_enabled,
        query=q,
    )
    return _page_response(page, KnowledgeRuleResponse.from_spec)


@router.get(
    "/rules/{rule_id}",
    response_model=KnowledgeRuleResponse,
    summary="Retrieve a visible declarative rule",
    dependencies=[Depends(enforce_knowledge_query_rate_limit)],
)
async def get_visible_rule(
    rule_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeRuleService = Depends(get_knowledge_rule_service),  # noqa: B008
) -> KnowledgeRuleResponse:
    """Retrieve a single visible system or owned user rule (404 anti-enumeration)."""
    rule = await run_blocking_db_call(
        service.get_rule,
        rule_id,
        actor_user_id=actor.user_id,
    )
    return KnowledgeRuleResponse.from_spec(rule)


@router.post(
    "/rules",
    response_model=KnowledgeRuleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a user-owned declarative rule",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def create_user_rule(
    payload: CreateKnowledgeRuleRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeRuleService = Depends(get_knowledge_rule_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeRuleResponse:
    """Create a private declarative rule owned by the authenticated user."""
    created = await run_blocking_db_call(
        service.create_rule,
        slug=payload.slug,
        name=payload.name,
        description=payload.description,
        condition=payload.condition,
        conclusions=payload.conclusions,
        is_enabled=payload.is_enabled,
        priority=payload.priority,
        source_id=payload.source_id,
        source_locator=payload.source_locator,
        metadata=payload.metadata,
        scope="user",
        actor_user_id=actor.user_id,
        is_admin=False,
    )
    await _emit_audit(
        dispatcher,
        action="knowledge.rule_created",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(created.id)),
            ("knowledge_scope", "user"),
            ("knowledge_version", created.version),
        ),
    )
    return KnowledgeRuleResponse.from_spec(created)


@router.patch(
    "/rules/{rule_id}",
    response_model=KnowledgeRuleResponse,
    summary="Update a user-owned declarative rule",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def update_user_rule(
    rule_id: uuid.UUID,
    payload: UpdateKnowledgeRuleRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeRuleService = Depends(get_knowledge_rule_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeRuleResponse:
    """Update a user-owned rule with ``expected_version`` concurrency control."""
    updated = await run_blocking_db_call(
        service.update_rule,
        rule_id,
        expected_version=payload.expected_version,
        name=_required_patch_arg(payload, "name"),
        description=_required_patch_arg(payload, "description"),
        condition=_required_patch_arg(payload, "condition"),
        conclusions=_required_patch_arg(payload, "conclusions"),
        is_enabled=_required_patch_arg(payload, "is_enabled"),
        priority=_required_patch_arg(payload, "priority"),
        source_id=_nullable_patch_arg(payload, "source_id"),
        source_locator=_nullable_patch_arg(payload, "source_locator"),
        metadata=_required_patch_arg(payload, "metadata"),
        actor_user_id=actor.user_id,
        is_admin=False,
        required_scope="user",
    )
    if updated.version != payload.expected_version:
        await _emit_audit(
            dispatcher,
            action="knowledge.rule_updated",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(updated.id)),
                ("knowledge_scope", "user"),
                ("knowledge_version", updated.version),
            ),
        )
    return KnowledgeRuleResponse.from_spec(updated)


@router.post(
    "/rules/{rule_id}/archive",
    response_model=KnowledgeRuleResponse,
    summary="Archive a user-owned declarative rule",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def archive_user_rule(
    rule_id: uuid.UUID,
    payload: ArchiveKnowledgeRuleRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeRuleService = Depends(get_knowledge_rule_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> KnowledgeRuleResponse:
    """Archive a user-owned rule, forcing ``is_enabled=False``."""
    archived = await run_blocking_db_call(
        service.archive_rule,
        rule_id,
        expected_version=payload.expected_version,
        actor_user_id=actor.user_id,
        is_admin=False,
        required_scope="user",
    )
    if archived.version != payload.expected_version:
        await _emit_audit(
            dispatcher,
            action="knowledge.rule_archived",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_resource_id", str(archived.id)),
                ("knowledge_scope", "user"),
                ("knowledge_version", archived.version),
            ),
        )
    return KnowledgeRuleResponse.from_spec(archived)


@router.delete(
    "/rules/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete a user-owned declarative rule",
    dependencies=[Depends(enforce_knowledge_mutation_rate_limit)],
)
async def delete_user_rule(
    rule_id: uuid.UUID,
    expected_version: Annotated[int, Query(ge=1)],
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    service: KnowledgeRuleService = Depends(get_knowledge_rule_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> Response:
    """Soft-delete a user-owned rule with ``expected_version`` concurrency control."""
    deleted = await run_blocking_db_call(
        service.delete_rule,
        rule_id,
        expected_version=expected_version,
        actor_user_id=actor.user_id,
        is_admin=False,
        required_scope="user",
    )
    await _emit_audit(
        dispatcher,
        action="knowledge.rule_deleted",
        actor_user_id=actor.user_id,
        metadata=(
            ("knowledge_resource_id", str(deleted.id)),
            ("knowledge_scope", "user"),
            ("knowledge_version", deleted.version),
        ),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------------------
# Authenticated User Deterministic Reasoning Routes
# ------------------------------------------------------------------------------


@router.post(
    "/reasoning/forward",
    response_model=ForwardChainResponse,
    summary="Run bounded deterministic forward chaining over visible knowledge",
    dependencies=[Depends(enforce_knowledge_query_rate_limit)],
)
async def run_user_forward_reasoning(
    request: Request,
    payload: ForwardReasoningRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    inference_service: KnowledgeInferenceService = Depends(get_knowledge_inference_service),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> ForwardChainResponse:
    """Execute deterministic forward chaining with ``persist_derived=False`` default."""
    if payload.persist_derived:
        await enforce_knowledge_mutation_rate_limit(
            actor=actor,
            settings=settings,
            rate_limiter=rate_limiter,
            dispatcher=dispatcher,
        )

    limits = payload.limits.to_limits() if payload.limits is not None else None
    result = await _run_cancellable_reasoning(
        request,
        inference_service.run_forward,
        actor_user_id=actor.user_id,
        is_admin=False,
        include_system=payload.include_system,
        as_of=payload.as_of,
        rule_ids=tuple(payload.rule_ids) if payload.rule_ids is not None else None,
        conflict_policy=payload.conflict_policy,
        persist_derived=payload.persist_derived,
        persist_scope="user",
        limits=limits,
    )
    if payload.persist_derived and result.derived_facts:
        await _emit_audit(
            dispatcher,
            action="knowledge.reasoning_persisted",
            actor_user_id=actor.user_id,
            metadata=(
                ("knowledge_scope", "user"),
                ("conflict_policy", payload.conflict_policy),
                ("facts_derived", len(result.derived_facts)),
                ("conflicts_detected", len(result.conflicts)),
                ("termination_reason", result.termination_reason),
            ),
        )
    return ForwardChainResponse.from_result(result)


@router.post(
    "/reasoning/backward",
    response_model=BackwardChainResponse,
    summary="Run bounded deterministic backward-chaining proof search",
    dependencies=[Depends(enforce_knowledge_query_rate_limit)],
)
async def run_user_backward_reasoning(
    request: Request,
    payload: BackwardReasoningRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    inference_service: KnowledgeInferenceService = Depends(get_knowledge_inference_service),  # noqa: B008
) -> BackwardChainResponse:
    """Prove whether a target fact follows from visible knowledge and enabled rules."""
    query = payload.to_query()
    limits = payload.limits.to_limits() if payload.limits is not None else None
    result = await _run_cancellable_reasoning(
        request,
        inference_service.prove_fact,
        query=query,
        actor_user_id=actor.user_id,
        include_system=payload.include_system,
        rule_ids=tuple(payload.rule_ids) if payload.rule_ids is not None else None,
        limits=limits,
    )
    return BackwardChainResponse.from_result(result)
