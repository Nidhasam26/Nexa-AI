"""REST API v1 endpoints for controlled tool discovery and approval-gated execution."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from nexa_ai.api.dependencies import (
    ActorContext,
    enforce_tool_execution_rate_limit,
    get_actor_context,
    get_event_dispatcher,
    get_tool_execution_engine,
)
from nexa_ai.communication import EventDispatcher
from nexa_ai.core.exceptions import PermissionDeniedError, ServiceUnavailableError
from nexa_ai.core.logging import request_id_var
from nexa_ai.execution import ToolExecutionEngine, ToolExecutionRequest
from nexa_ai.monitoring import publish_audit_event
from nexa_ai.security import SecurityAuditEvent
from nexa_ai.tools import (
    ToolAuthorizationContext,
    ToolExecutionClassification,
    ToolPermission,
)

router = APIRouter(prefix="/tools", tags=["tools"])


class ToolDescriptorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    version: str
    title: str
    description: str
    category: str
    classification: str
    availability: str
    supports_execution: bool


class ToolListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tools: list[ToolDescriptorResponse]
    total: int


class ToolExecuteApiRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_name: str = Field(min_length=2, max_length=80)
    arguments: dict[str, Any] = Field(default_factory=dict)
    approved: bool = False


class ToolExecuteApiResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_name: str
    status: str
    ok: bool
    duration_ms: float
    data: dict[str, Any] | None = None
    error_category: str | None = None


def _build_user_tool_context(
    actor: ActorContext,
    *,
    approved_tool_name: str | None = None,
) -> ToolAuthorizationContext:
    perms: set[ToolPermission] = {
        ToolPermission.KNOWLEDGE_READ,
        ToolPermission.KNOWLEDGE_GRAPH_READ,
        ToolPermission.KNOWLEDGE_REASON_READ,
        ToolPermission.KNOWLEDGE_DOCUMENT_READ,
    }
    classifications: set[ToolExecutionClassification] = {
        ToolExecutionClassification.READ_ONLY,
    }
    approved_names: set[str] = set()
    if approved_tool_name:
        classifications.add(ToolExecutionClassification.REQUIRES_APPROVAL)
        approved_names.add(approved_tool_name)
        if approved_tool_name == "memory.propose_save":
            perms.add(ToolPermission.KNOWLEDGE_WRITE)
    return ToolAuthorizationContext(
        actor_user_id=actor.user_id,
        granted_permissions=frozenset(perms),
        allowed_classifications=frozenset(classifications),
        approved_tool_names=frozenset(approved_names),
        is_admin=False,
    )


@router.get(
    "",
    response_model=ToolListResponse,
    summary="List authorized controlled tools available to the authenticated user",
)
async def list_available_tools(
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    engine: ToolExecutionEngine | None = Depends(get_tool_execution_engine),  # noqa: B008
) -> ToolListResponse:
    if engine is None:
        return ToolListResponse(tools=[], total=0)
    ctx = ToolAuthorizationContext(
        actor_user_id=actor.user_id,
        granted_permissions=frozenset(
            {
                ToolPermission.KNOWLEDGE_READ,
                ToolPermission.KNOWLEDGE_GRAPH_READ,
                ToolPermission.KNOWLEDGE_REASON_READ,
                ToolPermission.KNOWLEDGE_DOCUMENT_READ,
                ToolPermission.KNOWLEDGE_WRITE,
            }
        ),
        allowed_classifications=frozenset(
            {
                ToolExecutionClassification.READ_ONLY,
                ToolExecutionClassification.REQUIRES_APPROVAL,
            }
        ),
        is_admin=False,
    )
    visible = engine.discover_for_agent(ctx)
    serialized = [
        ToolDescriptorResponse(
            name=desc.name,
            version=desc.version,
            title=desc.title,
            description=desc.description,
            category=desc.category.value,
            classification=desc.classification.value,
            availability=desc.availability.value,
            supports_execution=desc.supports_execution,
        )
        for desc in visible
    ]
    return ToolListResponse(tools=serialized, total=len(serialized))


@router.post(
    "/execute",
    response_model=ToolExecuteApiResponse,
    dependencies=[Depends(enforce_tool_execution_rate_limit)],
    summary="Execute a single sandboxed tool with explicit approval gating",
)
async def execute_tool_endpoint(
    payload: ToolExecuteApiRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    engine: ToolExecutionEngine | None = Depends(get_tool_execution_engine),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> ToolExecuteApiResponse:
    if engine is None:
        raise ServiceUnavailableError("Controlled tool execution engine is not available.")

    auth_ctx = _build_user_tool_context(
        actor,
        approved_tool_name=payload.tool_name if payload.approved else None,
    )
    req = ToolExecutionRequest(
        tool_name=payload.tool_name,
        arguments=payload.arguments,
        request_id=request_id_var.get(),
    )
    outcome = await engine.execute(req, context=auth_ctx)
    await publish_audit_event(
        dispatcher,
        SecurityAuditEvent(
            action="tools.executed",
            outcome="success" if outcome.result.ok else "denied",
            actor_user_id=actor.user_id,
            source="api",
        ),
    )
    if outcome.record.status == "denied":
        raise PermissionDeniedError(
            "Tool execution was denied by authorization or approval policy.",
            error_code=outcome.record.error_category or "tool_denied",
            details={
                "tool_name": payload.tool_name,
                "error_category": outcome.record.error_category,
            },
        )
    return ToolExecuteApiResponse(
        tool_name=outcome.record.tool_name,
        status=outcome.record.status,
        ok=outcome.result.ok,
        duration_ms=round(outcome.record.duration_ms, 2),
        data=dict(outcome.result.data) if outcome.result.data is not None else None,
        error_category=outcome.record.error_category,
    )


__all__ = ["router"]
