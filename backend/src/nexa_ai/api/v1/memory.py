"""REST API v1 endpoints for owner-isolated persistent assistant memory controls."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field

from nexa_ai.api.dependencies import (
    ActorContext,
    enforce_knowledge_query_rate_limit,
    enforce_memory_mutation_rate_limit,
    get_actor_context,
    get_event_dispatcher,
    get_memory_service,
    run_blocking_db_call,
)
from nexa_ai.communication import EventDispatcher
from nexa_ai.memory import (
    MEMORY_CATEGORY_VALUES,
    MemoryCategory,
    MemoryService,
    UserMemoryItem,
)
from nexa_ai.monitoring import publish_audit_event
from nexa_ai.security import SecurityAuditEvent

router = APIRouter(prefix="/memory", tags=["memory"])


class MemoryItemResponse(BaseModel):
    """Typed public serialization of an owner-scoped ``UserMemoryItem``."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    category: str
    memory_key: str
    content: str
    status: str
    provenance: str
    confidence: float
    source_conversation_id: uuid.UUID | None
    version: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, item: UserMemoryItem) -> MemoryItemResponse:
        return cls(
            id=item.id,
            category=item.category,
            memory_key=item.memory_key,
            content=item.content,
            status=item.status,
            provenance=item.provenance,
            confidence=item.confidence,
            source_conversation_id=item.source_conversation_id,
            version=item.version,
            created_at=item.created_at,
            updated_at=item.updated_at,
        )


class MemoryListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[MemoryItemResponse]
    total: int


class MemoryWriteResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item: MemoryItemResponse
    deduplicated: bool
    superseded_id: uuid.UUID | None = None


class CreateMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: MemoryCategory = "preference"
    memory_key: str = Field(min_length=1, max_length=80)
    content: str = Field(min_length=1, max_length=1000)
    provenance: Literal["user_explicit", "assistant_proposed_approved"] = "user_explicit"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source_conversation_id: uuid.UUID | None = None
    overwrite_existing: bool = False


class UpdateMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    category: MemoryCategory | None = None
    content: str | None = Field(default=None, min_length=1, max_length=1000)


class ClearMemoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cleared_count: int


@router.get(
    "",
    response_model=MemoryListResponse,
    dependencies=[Depends(enforce_knowledge_query_rate_limit)],
    summary="List the authenticated user's saved persistent memories",
)
async def list_user_memories(
    category: Annotated[MemoryCategory | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    include_superseded: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    memory_service: MemoryService = Depends(get_memory_service),  # noqa: B008
) -> MemoryListResponse:
    items = await run_blocking_db_call(
        memory_service.list_memories,
        actor.user_id,
        category=category,
        query=q,
        include_superseded=include_superseded,
        limit=limit,
    )
    serialized = [MemoryItemResponse.from_model(item) for item in items]
    return MemoryListResponse(items=serialized, total=len(serialized))


@router.post(
    "",
    response_model=MemoryWriteResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(enforce_memory_mutation_rate_limit)],
    summary="Save an explicitly user-approved persistent memory entry",
)
async def create_user_memory(
    payload: CreateMemoryRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    memory_service: MemoryService = Depends(get_memory_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> MemoryWriteResponse:
    result = await run_blocking_db_call(
        memory_service.create_memory,
        actor.user_id,
        category=payload.category,
        memory_key=payload.memory_key,
        content=payload.content,
        provenance=payload.provenance,
        confidence=payload.confidence,
        source_conversation_id=payload.source_conversation_id,
        overwrite_existing=payload.overwrite_existing,
    )
    await publish_audit_event(
        dispatcher,
        SecurityAuditEvent(
            action="memory.created",
            outcome="success",
            actor_user_id=actor.user_id,
            source="api",
        ),
    )
    return MemoryWriteResponse(
        item=MemoryItemResponse.from_model(result.item),
        deduplicated=result.deduplicated,
        superseded_id=result.superseded_id,
    )


@router.patch(
    "/{memory_id}",
    response_model=MemoryItemResponse,
    dependencies=[Depends(enforce_memory_mutation_rate_limit)],
    summary="Update an existing active memory item belonging to the authenticated user",
)
async def update_user_memory(
    memory_id: uuid.UUID,
    payload: UpdateMemoryRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    memory_service: MemoryService = Depends(get_memory_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> MemoryItemResponse:
    updated = await run_blocking_db_call(
        memory_service.update_memory,
        actor.user_id,
        memory_id,
        expected_version=payload.expected_version,
        category=payload.category,
        content=payload.content,
    )
    await publish_audit_event(
        dispatcher,
        SecurityAuditEvent(
            action="memory.updated",
            outcome="success",
            actor_user_id=actor.user_id,
            source="api",
        ),
    )
    return MemoryItemResponse.from_model(updated)


@router.delete(
    "/{memory_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(enforce_memory_mutation_rate_limit)],
    summary="Delete (forget) a specific memory item belonging to the authenticated user",
)
async def delete_user_memory(
    memory_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    memory_service: MemoryService = Depends(get_memory_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> None:
    await run_blocking_db_call(
        memory_service.delete_memory,
        actor.user_id,
        memory_id,
    )
    await publish_audit_event(
        dispatcher,
        SecurityAuditEvent(
            action="memory.deleted",
            outcome="success",
            actor_user_id=actor.user_id,
            source="api",
        ),
    )


@router.delete(
    "",
    response_model=ClearMemoryResponse,
    dependencies=[Depends(enforce_memory_mutation_rate_limit)],
    summary="Clear all saved persistent memory items belonging to the authenticated user",
)
async def clear_user_memories(
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    memory_service: MemoryService = Depends(get_memory_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> ClearMemoryResponse:
    cleared = await run_blocking_db_call(
        memory_service.clear_all_memories,
        actor.user_id,
    )
    await publish_audit_event(
        dispatcher,
        SecurityAuditEvent(
            action="memory.cleared",
            outcome="success",
            actor_user_id=actor.user_id,
            source="api",
        ),
    )
    return ClearMemoryResponse(cleared_count=cleared)


__all__ = ["MEMORY_CATEGORY_VALUES", "router"]
