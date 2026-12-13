"""REST API v1 endpoints for private user agents and admin-managed system agents."""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status

from nexa_ai.agents import AgentScope, AgentService
from nexa_ai.agents.services import UNSET
from nexa_ai.api.dependencies import (
    ActorContext,
    enforce_agent_mutation_rate_limit,
    get_actor_context,
    get_agent_service,
    get_event_dispatcher,
    require_admin,
    run_async_db_call,
    run_blocking_db_call,
)
from nexa_ai.api.v1.schemas import (
    AgentResponse,
    CreatePrivateAgentRequest,
    CreateSystemAgentRequest,
    PageResponse,
    SetDefaultAgentRequest,
    SystemAgentOptionsResponse,
    UpdatePrivateAgentRequest,
    UpdateSystemAgentRequest,
)
from nexa_ai.communication import EventDispatcher
from nexa_ai.core.exceptions import ConflictError
from nexa_ai.core.repository import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, PageRequest
from nexa_ai.monitoring import publish_audit_event
from nexa_ai.security import AuditMetadataValue, SecurityAuditEvent

router = APIRouter(prefix="/agents", tags=["agents"])

ListableAgentStatus = Literal["active", "disabled"]


def _patch_arg(payload: Any, field: str) -> Any:
    if field in payload.model_fields_set:
        return getattr(payload, field)
    return UNSET


# ------------------------------------------------------------------------------
# Admin System-Agent Routes (registered before /{agent_id})
# ------------------------------------------------------------------------------


@router.get(
    "/system/options",
    response_model=SystemAgentOptionsResponse,
    summary="Retrieve sanitized inference limits and allowlisted models (admin only)",
)
async def get_system_agent_options(
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    agent_service: AgentService = Depends(get_agent_service),  # noqa: B008
) -> SystemAgentOptionsResponse:
    """Return server-enforced model allowlist and bounds without exposing secrets or prompts."""
    del actor
    options = agent_service.get_system_options()
    return SystemAgentOptionsResponse(**options)


@router.post(
    "/system",
    response_model=AgentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a system-scoped AI agent (admin only)",
    dependencies=[Depends(enforce_agent_mutation_rate_limit)],
)
async def create_system_agent(
    payload: CreateSystemAgentRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    agent_service: AgentService = Depends(get_agent_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AgentResponse:
    """Create a system agent, enforcing model allowlists and serialized default promotion."""
    result = await run_async_db_call(
        agent_service.create_system_agent(
            slug=payload.slug,
            name=payload.name,
            description=payload.description,
            system_instructions=payload.system_instructions,
            model_override=payload.model_override,
            temperature=payload.temperature,
            max_output_tokens=payload.max_output_tokens,
            top_p=payload.top_p,
            metadata=payload.metadata,
            is_default=payload.is_default,
        )
    )
    created = result.agent
    await publish_audit_event(
        dispatcher,
        SecurityAuditEvent(
            action="admin.agent_created",
            outcome="success",
            actor_user_id=actor.user_id,
            metadata=(
                ("agent_id", str(created.id)),
                ("agent_scope", "system"),
                ("agent_version", created.version),
            ),
            source="api",
        ),
    )
    if created.is_default:
        default_meta: list[tuple[str, AuditMetadataValue]] = [
            ("agent_id", str(created.id)),
            ("agent_scope", "system"),
            ("agent_version", created.version),
        ]
        if result.previous_default_agent_id is not None:
            default_meta.append(
                ("previous_default_agent_id", str(result.previous_default_agent_id))
            )
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="admin.agent_default_changed",
                outcome="success",
                actor_user_id=actor.user_id,
                metadata=tuple(default_meta),
                source="api",
            ),
        )
    return AgentResponse.from_model(created)


@router.patch(
    "/system/{agent_id}",
    response_model=AgentResponse,
    summary="Update a system-scoped AI agent (admin only)",
    dependencies=[Depends(enforce_agent_mutation_rate_limit)],
)
async def update_system_agent(
    agent_id: uuid.UUID,
    payload: UpdateSystemAgentRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    agent_service: AgentService = Depends(get_agent_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AgentResponse:
    """Update system agent configuration or status with mandatory ``expected_version``."""
    result = await run_async_db_call(
        agent_service.update_system_agent(
            agent_id=agent_id,
            expected_version=payload.expected_version,
            slug=_patch_arg(payload, "slug"),
            name=_patch_arg(payload, "name"),
            description=_patch_arg(payload, "description"),
            system_instructions=_patch_arg(payload, "system_instructions"),
            model_override=_patch_arg(payload, "model_override"),
            temperature=_patch_arg(payload, "temperature"),
            max_output_tokens=_patch_arg(payload, "max_output_tokens"),
            top_p=_patch_arg(payload, "top_p"),
            metadata=_patch_arg(payload, "metadata"),
            status=_patch_arg(payload, "status"),
        )
    )
    updated = result.agent
    if result.status_changed:
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="admin.agent_status_changed",
                outcome="success",
                actor_user_id=actor.user_id,
                metadata=(
                    ("agent_id", str(updated.id)),
                    ("agent_scope", "system"),
                    ("agent_version", updated.version),
                    ("previous_status", result.previous_status),
                    ("new_status", result.new_status),
                ),
                source="api",
            ),
        )
    if result.config_changed:
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="admin.agent_updated",
                outcome="success",
                actor_user_id=actor.user_id,
                metadata=(
                    ("agent_id", str(updated.id)),
                    ("agent_scope", "system"),
                    ("agent_version", updated.version),
                ),
                source="api",
            ),
        )
    return AgentResponse.from_model(updated)


@router.post(
    "/system/{agent_id}/set-default",
    response_model=AgentResponse,
    summary="Promote an active system agent to default (admin only)",
    dependencies=[Depends(enforce_agent_mutation_rate_limit)],
)
async def set_default_system_agent(
    agent_id: uuid.UUID,
    payload: SetDefaultAgentRequest,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    agent_service: AgentService = Depends(get_agent_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AgentResponse:
    """Promote ``agent_id`` to default system agent, or return unchanged if already default."""
    result = await run_async_db_call(
        agent_service.set_default_system_agent(
            agent_id=agent_id,
            expected_version=payload.expected_version,
        )
    )
    if result.changed:
        meta: list[tuple[str, AuditMetadataValue]] = [
            ("agent_id", str(result.agent.id)),
            ("agent_scope", "system"),
            ("agent_version", result.agent.version),
        ]
        if result.previous_default_agent_id is not None:
            meta.append(("previous_default_agent_id", str(result.previous_default_agent_id)))
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="admin.agent_default_changed",
                outcome="success",
                actor_user_id=actor.user_id,
                metadata=tuple(meta),
                source="api",
            ),
        )
    return AgentResponse.from_model(result.agent)


@router.delete(
    "/system/{agent_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete a non-built-in, non-default system agent (admin only)",
    dependencies=[Depends(enforce_agent_mutation_rate_limit)],
)
async def delete_system_agent(
    agent_id: uuid.UUID,
    actor: ActorContext = Depends(require_admin),  # noqa: B008
    agent_service: AgentService = Depends(get_agent_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> Response:
    """Soft-delete a replaceable non-default system agent."""
    deleted = await run_async_db_call(
        agent_service.delete_system_agent(agent_id=agent_id)
    )
    await publish_audit_event(
        dispatcher,
        SecurityAuditEvent(
            action="admin.agent_deleted",
            outcome="success",
            actor_user_id=actor.user_id,
            metadata=(
                ("agent_id", str(deleted.id)),
                ("agent_scope", "system"),
                ("agent_version", deleted.version),
            ),
            source="api",
        ),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------------------
# Authenticated User Routes (System Read + Private Agent CRUD)
# ------------------------------------------------------------------------------


@router.get(
    "",
    response_model=PageResponse[AgentResponse],
    summary="List accessible active system agents and owned private agents",
)
async def list_agents(
    scope: Annotated[AgentScope | None, Query()] = None,
    agent_status: Annotated[ListableAgentStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    agent_service: AgentService = Depends(get_agent_service),  # noqa: B008
) -> PageResponse[AgentResponse]:
    """Return bounded pages of non-deleted agents accessible to the acting user."""
    page = await run_blocking_db_call(
        agent_service.list_agents,
        actor_id=actor.user_id,
        is_admin=actor.role == "admin",
        scope=scope,
        status=agent_status,
        page=PageRequest(limit=limit, offset=offset),
    )
    return PageResponse.from_page(page, AgentResponse.from_model)


@router.post(
    "",
    response_model=AgentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a private AI agent owned by the current user",
    dependencies=[Depends(enforce_agent_mutation_rate_limit)],
)
async def create_private_agent(
    payload: CreatePrivateAgentRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    agent_service: AgentService = Depends(get_agent_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AgentResponse:
    """Create a private agent strictly owned by ``actor.user_id`` within quota limits."""
    try:
        created = await run_async_db_call(
            agent_service.create_private_agent(
                owner_id=actor.user_id,
                slug=payload.slug,
                name=payload.name,
                description=payload.description,
                system_instructions=payload.system_instructions,
                temperature=payload.temperature,
                max_output_tokens=payload.max_output_tokens,
                top_p=payload.top_p,
                metadata=payload.metadata,
            )
        )
    except ConflictError as exc:
        if exc.error_code == "agent_quota_exceeded":
            await publish_audit_event(
                dispatcher,
                SecurityAuditEvent(
                    action="agent.created",
                    outcome="denied",
                    actor_user_id=actor.user_id,
                    reason="agent_quota_exceeded",
                    source="api",
                ),
            )
        raise

    await publish_audit_event(
        dispatcher,
        SecurityAuditEvent(
            action="agent.created",
            outcome="success",
            actor_user_id=actor.user_id,
            metadata=(
                ("agent_id", str(created.id)),
                ("agent_scope", "user"),
                ("agent_version", created.version),
            ),
            source="api",
        ),
    )
    return AgentResponse.from_model(created)


@router.get(
    "/{agent_id}",
    response_model=AgentResponse,
    summary="Retrieve an accessible AI agent",
)
async def get_agent(
    agent_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    agent_service: AgentService = Depends(get_agent_service),  # noqa: B008
) -> AgentResponse:
    """Retrieve one accessible non-deleted agent (404 anti-enumeration otherwise)."""
    agent = await run_blocking_db_call(
        agent_service.get_agent,
        agent_id=agent_id,
        actor_id=actor.user_id,
        is_admin=actor.role == "admin",
    )
    return AgentResponse.from_model(agent)


@router.patch(
    "/{agent_id}",
    response_model=AgentResponse,
    summary="Update an owned private AI agent (slug is immutable)",
    dependencies=[Depends(enforce_agent_mutation_rate_limit)],
)
async def update_private_agent(
    agent_id: uuid.UUID,
    payload: UpdatePrivateAgentRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    agent_service: AgentService = Depends(get_agent_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AgentResponse:
    """Update an owned non-deleted private agent with mandatory ``expected_version``."""
    result = await run_async_db_call(
        agent_service.update_private_agent(
            agent_id=agent_id,
            owner_id=actor.user_id,
            expected_version=payload.expected_version,
            name=_patch_arg(payload, "name"),
            description=_patch_arg(payload, "description"),
            system_instructions=_patch_arg(payload, "system_instructions"),
            temperature=_patch_arg(payload, "temperature"),
            max_output_tokens=_patch_arg(payload, "max_output_tokens"),
            top_p=_patch_arg(payload, "top_p"),
            metadata=_patch_arg(payload, "metadata"),
            status=_patch_arg(payload, "status"),
        )
    )
    updated = result.agent
    if result.config_changed or result.status_changed:
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="agent.updated",
                outcome="success",
                actor_user_id=actor.user_id,
                metadata=(
                    ("agent_id", str(updated.id)),
                    ("agent_scope", "user"),
                    ("agent_version", updated.version),
                ),
                source="api",
            ),
        )
    return AgentResponse.from_model(updated)


@router.delete(
    "/{agent_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete an owned private AI agent",
    dependencies=[Depends(enforce_agent_mutation_rate_limit)],
)
async def delete_private_agent(
    agent_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    agent_service: AgentService = Depends(get_agent_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> Response:
    """Soft-delete a private agent owned by ``actor.user_id``."""
    deleted = await run_async_db_call(
        agent_service.delete_private_agent(
            agent_id=agent_id,
            owner_id=actor.user_id,
        )
    )
    await publish_audit_event(
        dispatcher,
        SecurityAuditEvent(
            action="agent.deleted",
            outcome="success",
            actor_user_id=actor.user_id,
            metadata=(
                ("agent_id", str(deleted.id)),
                ("agent_scope", "user"),
                ("agent_version", deleted.version),
            ),
            source="api",
        ),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
