"""REST API v1 endpoints for owner-scoped conversations and user messages."""

import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, status

from nexa_ai.api.dependencies import (
    ActorContext,
    enforce_turn_rate_limit,
    get_active_turn_guard,
    get_actor_context,
    get_conversation_service,
    get_event_dispatcher,
    get_turn_orchestrator,
    run_async_db_call,
    run_blocking_db_call,
)
from nexa_ai.api.v1.schemas import (
    CancelTurnResponse,
    ConversationResponse,
    CreateConversationRequest,
    CreateTurnRequest,
    CreateUserMessageRequest,
    MessageResponse,
    PageResponse,
    TurnResponse,
    UpdateConversationTitleRequest,
)
from nexa_ai.api.v1.sse import TurnStreamingResponse, serialize_turn_stream_event
from nexa_ai.communication import ConversationService, EventDispatcher
from nexa_ai.core.exceptions import NotFoundError, RateLimitError
from nexa_ai.core.repository import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, PageRequest
from nexa_ai.intelligence import ActiveTurnGuard, TurnOrchestrator
from nexa_ai.monitoring import publish_audit_event
from nexa_ai.security import AuditReason, SecurityAuditEvent

router = APIRouter(prefix="/conversations", tags=["conversations"])

ListableConversationStatus = Literal["active", "archived"]


@router.post(
    "",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new conversation for the current user",
)
async def create_conversation(
    payload: CreateConversationRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    convo_service: ConversationService = Depends(get_conversation_service),  # noqa: B008
) -> ConversationResponse:
    """Create an active conversation owned by the verified acting user."""
    conversation = await run_async_db_call(
        convo_service.create_conversation(
            owner_id=actor.user_id,
            title=payload.title,
            metadata=payload.metadata,
        )
    )
    return ConversationResponse.from_model(conversation)


@router.get(
    "",
    response_model=PageResponse[ConversationResponse],
    summary="List the current user's conversations",
)
async def list_conversations(
    conversation_status: Annotated[
        ListableConversationStatus | None,
        Query(alias="status"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    convo_service: ConversationService = Depends(get_conversation_service),  # noqa: B008
) -> PageResponse[ConversationResponse]:
    """Return a bounded page of non-deleted conversations owned by the acting user."""
    page = await run_blocking_db_call(
        convo_service.list_conversations,
        owner_id=actor.user_id,
        status=conversation_status,
        page=PageRequest(limit=limit, offset=offset),
    )
    return PageResponse.from_page(page, ConversationResponse.from_model)


@router.get(
    "/{conversation_id}",
    response_model=ConversationResponse,
    summary="Retrieve an owned conversation",
)
async def get_conversation(
    conversation_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    convo_service: ConversationService = Depends(get_conversation_service),  # noqa: B008
) -> ConversationResponse:
    """Fetch a non-deleted conversation owned by the acting user (404 otherwise)."""
    conversation = await run_blocking_db_call(
        convo_service.get_conversation,
        conversation_id=conversation_id,
        owner_id=actor.user_id,
    )
    return ConversationResponse.from_model(conversation)


@router.patch(
    "/{conversation_id}",
    response_model=ConversationResponse,
    summary="Update an owned conversation's title",
)
async def update_conversation_title(
    conversation_id: uuid.UUID,
    payload: UpdateConversationTitleRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    convo_service: ConversationService = Depends(get_conversation_service),  # noqa: B008
) -> ConversationResponse:
    """Rename a non-deleted conversation owned by the acting user."""
    conversation = await run_async_db_call(
        convo_service.update_conversation_title(
            conversation_id=conversation_id,
            owner_id=actor.user_id,
            title=payload.title,
        )
    )
    return ConversationResponse.from_model(conversation)


@router.post(
    "/{conversation_id}/archive",
    response_model=ConversationResponse,
    summary="Archive an owned active conversation",
)
async def archive_conversation(
    conversation_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    convo_service: ConversationService = Depends(get_conversation_service),  # noqa: B008
) -> ConversationResponse:
    """Transition an owned active conversation to ``archived``."""
    conversation = await run_async_db_call(
        convo_service.archive_conversation(
            conversation_id=conversation_id,
            owner_id=actor.user_id,
        )
    )
    return ConversationResponse.from_model(conversation)


@router.post(
    "/{conversation_id}/unarchive",
    response_model=ConversationResponse,
    summary="Unarchive an owned archived conversation",
)
async def unarchive_conversation(
    conversation_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    convo_service: ConversationService = Depends(get_conversation_service),  # noqa: B008
) -> ConversationResponse:
    """Restore an owned archived conversation back to ``active``."""
    conversation = await run_async_db_call(
        convo_service.unarchive_conversation(
            conversation_id=conversation_id,
            owner_id=actor.user_id,
        )
    )
    return ConversationResponse.from_model(conversation)


@router.delete(
    "/{conversation_id}",
    response_model=ConversationResponse,
    summary="Soft-delete an owned conversation",
)
async def soft_delete_conversation(
    conversation_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    convo_service: ConversationService = Depends(get_conversation_service),  # noqa: B008
) -> ConversationResponse:
    """Soft-delete an owned conversation and return the updated resource DTO."""
    conversation = await run_async_db_call(
        convo_service.soft_delete_conversation(
            conversation_id=conversation_id,
            owner_id=actor.user_id,
        )
    )
    return ConversationResponse.from_model(conversation)


@router.get(
    "/{conversation_id}/messages",
    response_model=PageResponse[MessageResponse],
    summary="List ordered messages in an owned conversation",
)
async def list_conversation_messages(
    conversation_id: uuid.UUID,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    convo_service: ConversationService = Depends(get_conversation_service),  # noqa: B008
) -> PageResponse[MessageResponse]:
    """Return bounded pages of messages ordered deterministically by ``sequence_number``."""
    page = await run_blocking_db_call(
        convo_service.list_messages,
        conversation_id=conversation_id,
        owner_id=actor.user_id,
        page=PageRequest(limit=limit, offset=offset),
    )
    return PageResponse.from_page(page, MessageResponse.from_model)


@router.post(
    "/{conversation_id}/messages",
    response_model=MessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a user message to an owned active conversation",
)
async def create_user_message(
    conversation_id: uuid.UUID,
    payload: CreateUserMessageRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    convo_service: ConversationService = Depends(get_conversation_service),  # noqa: B008
) -> MessageResponse:
    """Append a user-authored message (never allows assistant/system/tool roles over HTTP)."""
    message = await run_async_db_call(
        convo_service.append_user_message(
            conversation_id=conversation_id,
            owner_id=actor.user_id,
            content=payload.content,
            metadata=payload.metadata,
        )
    )
    return MessageResponse.from_model(message)


async def _audit_concurrency_rejection(
    dispatcher: EventDispatcher,
    *,
    actor_user_id: uuid.UUID,
    exc: RateLimitError,
) -> None:
    reason: AuditReason = (
        "concurrent_turn_limit_global"
        if exc.error_code == "global_turn_capacity_exceeded"
        else "concurrent_turn_limit_per_user"
    )
    meta = (
        (("retry_after_seconds", exc.retry_after_seconds),)
        if exc.retry_after_seconds is not None
        else ()
    )
    await publish_audit_event(
        dispatcher,
        SecurityAuditEvent(
            action="security.concurrency_limit",
            outcome="throttled",
            actor_user_id=actor_user_id,
            reason=reason,
            metadata=meta,
            source="api",
        ),
    )


@router.post(
    "/{conversation_id}/turns",
    response_model=TurnResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Execute a non-streaming AI turn in an owned active conversation",
    dependencies=[Depends(enforce_turn_rate_limit)],
)
async def create_conversation_turn(
    conversation_id: uuid.UUID,
    payload: CreateTurnRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    orchestrator: TurnOrchestrator = Depends(get_turn_orchestrator),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> TurnResponse:
    """Persist a user message, invoke the configured AI provider, and persist the reply."""
    try:
        result = await run_async_db_call(
            orchestrator.execute_turn(
                conversation_id=conversation_id,
                owner_id=actor.user_id,
                content=payload.content,
                metadata=payload.metadata,
                temperature=payload.temperature,
                max_output_tokens=payload.max_output_tokens,
                top_p=payload.top_p,
            )
        )
    except RateLimitError as exc:
        await _audit_concurrency_rejection(
            dispatcher,
            actor_user_id=actor.user_id,
            exc=exc,
        )
        raise
    return TurnResponse.from_result(result)


@router.post(
    "/{conversation_id}/turns/stream",
    summary="Stream an AI turn over Server-Sent Events (SSE) in an owned active conversation",
    dependencies=[Depends(enforce_turn_rate_limit)],
)
async def stream_conversation_turn(
    conversation_id: uuid.UUID,
    payload: CreateTurnRequest,
    request: Request,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    orchestrator: TurnOrchestrator = Depends(get_turn_orchestrator),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> TurnStreamingResponse:
    """Validate and commit the user message first, then stream deltas over SSE."""
    try:
        prepared = await run_async_db_call(
            orchestrator.prepare_streaming_turn(
                conversation_id=conversation_id,
                owner_id=actor.user_id,
                content=payload.content,
                metadata=payload.metadata,
                temperature=payload.temperature,
                max_output_tokens=payload.max_output_tokens,
                top_p=payload.top_p,
            )
        )
    except RateLimitError as exc:
        await _audit_concurrency_rejection(
            dispatcher,
            actor_user_id=actor.user_id,
            exc=exc,
        )
        raise

    async def _sse_generator() -> AsyncIterator[str]:
        async for event in orchestrator.stream_prepared_turn(
            prepared,
            is_disconnected=request.is_disconnected,
        ):
            yield serialize_turn_stream_event(event)

    return TurnStreamingResponse(_sse_generator(), on_finish=prepared.release)


@router.post(
    "/{conversation_id}/turns/cancel",
    response_model=CancelTurnResponse,
    summary="Cancel an active in-process streaming turn for an owned conversation",
)
async def cancel_conversation_turn(
    conversation_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    active_turn_guard: ActiveTurnGuard = Depends(get_active_turn_guard),  # noqa: B008
) -> CancelTurnResponse:
    """Request cancellation of the active in-process turn owned by ``actor``."""
    handle = active_turn_guard.request_cancel(
        actor.user_id,
        conversation_id,
        reason="user_cancelled",
    )
    if handle is None:
        raise NotFoundError(
            "No cancellable active turn was found for this conversation.",
            details={"entity": "Turn"},
        )
    return CancelTurnResponse(
        conversation_id=conversation_id,
        turn_id=handle.turn_id,
    )
