"""Server-Sent Events (SSE) wire formatting and cleanup-guaranteed StreamingResponse."""

import json
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any

from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from nexa_ai.api.v1.schemas import MessageResponse, TokenUsageResponse
from nexa_ai.intelligence import (
    MessageDeltaEvent,
    TurnCancelledEvent,
    TurnCompletedEvent,
    TurnErrorEvent,
    TurnHeartbeatEvent,
    TurnStartedEvent,
    TurnStreamEvent,
)

SSE_RESPONSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache, no-store, no-transform",
    "X-Accel-Buffering": "no",
}


def format_sse_event(event_name: str, data: Mapping[str, Any]) -> str:
    """Format a single JSON-encoded SSE frame terminated by a blank line."""
    encoded = json.dumps(data, ensure_ascii=False)
    return f"event: {event_name}\ndata: {encoded}\n\n"


def format_sse_heartbeat() -> str:
    """Format an RFC-compliant SSE keep-alive comment frame."""
    return ": heartbeat\n\n"


def serialize_turn_stream_event(event: TurnStreamEvent) -> str:
    """Translate a provider-agnostic ``TurnStreamEvent`` into an SSE text frame."""
    if isinstance(event, TurnHeartbeatEvent):
        return format_sse_heartbeat()

    if isinstance(event, TurnStartedEvent):
        return format_sse_event(
            "turn.started",
            {
                "turn_id": str(event.turn_id),
                "conversation_id": str(event.conversation_id),
                "user_message": MessageResponse.from_model(event.user_message).model_dump(
                    mode="json"
                ),
                "provider": event.provider,
                "model": event.model,
                "request_id": event.request_id,
            },
        )

    if isinstance(event, MessageDeltaEvent):
        return format_sse_event(
            "message.delta",
            {
                "turn_id": str(event.turn_id),
                "conversation_id": str(event.conversation_id),
                "index": event.index,
                "delta": event.delta,
            },
        )

    if isinstance(event, TurnCompletedEvent):
        result = event.result
        usage_dto = TokenUsageResponse.from_usage(result.usage)
        return format_sse_event(
            "turn.completed",
            {
                "turn_id": str(event.turn_id),
                "conversation_id": str(event.conversation_id),
                "user_message": MessageResponse.from_model(result.user_message).model_dump(
                    mode="json"
                ),
                "assistant_message": MessageResponse.from_model(
                    result.assistant_message
                ).model_dump(mode="json"),
                "provider": result.provider,
                "model": result.model,
                "finish_reason": result.finish_reason,
                "usage": usage_dto.model_dump(mode="json") if usage_dto is not None else None,
                "latency_ms": result.latency_ms,
                "request_id": event.request_id,
            },
        )

    if isinstance(event, TurnCancelledEvent):
        return format_sse_event(
            "turn.cancelled",
            {
                "turn_id": str(event.turn_id),
                "conversation_id": str(event.conversation_id),
                "user_message_id": str(event.user_message_id),
                "reason": event.reason,
                "request_id": event.request_id,
            },
        )

    if isinstance(event, TurnErrorEvent):
        return format_sse_event(
            "turn.error",
            {
                "turn_id": str(event.turn_id),
                "conversation_id": str(event.conversation_id),
                "code": event.code,
                "message": event.message,
                "retryable": event.retryable,
                "user_message_id": str(event.user_message_id),
                "details": event.details,
                "request_id": event.request_id,
            },
        )

    raise TypeError(f"Unsupported turn stream event type: {type(event).__name__}")


class TurnStreamingResponse(StreamingResponse):
    """SSE ``StreamingResponse`` that guarantees cleanup even if ASGI aborts early."""

    def __init__(
        self,
        content: AsyncIterator[str],
        *,
        on_finish: Callable[[], None] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        merged_headers = dict(SSE_RESPONSE_HEADERS)
        if headers:
            merged_headers.update(headers)
        super().__init__(
            content,
            media_type="text/event-stream; charset=utf-8",
            headers=merged_headers,
        )
        self._on_finish = on_finish

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            if self._on_finish is not None:
                self._on_finish()


__all__ = [
    "SSE_RESPONSE_HEADERS",
    "TurnStreamingResponse",
    "format_sse_event",
    "format_sse_heartbeat",
    "serialize_turn_stream_event",
]
