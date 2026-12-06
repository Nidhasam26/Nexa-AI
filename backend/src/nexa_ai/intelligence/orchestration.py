"""Conversation turn orchestration bridging persistence and provider-agnostic inference."""

import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from nexa_ai.communication.models import Message
from nexa_ai.communication.services import (
    MAX_MESSAGE_CONTENT_LENGTH,
    ConversationService,
)
from nexa_ai.core.exceptions import ConflictError, ValidationError
from nexa_ai.core.logging import request_id_var
from nexa_ai.inference import (
    GenerationConfig,
    InferenceError,
    InferenceMessage,
    InferenceProvider,
    InferenceRequest,
    InferenceResponseError,
    TokenUsage,
)

logger = logging.getLogger("nexa_ai.intelligence.orchestration")


class ActiveTurnGuard:
    """In-process per-conversation active-turn guard.

    Rejects overlapping turns on the same ``conversation_id`` within a single
    worker process with ``ConflictError`` (HTTP 409) without holding any
    database connection or lock during external inference.

    Important concurrency boundary:
        This guard is strictly **in-process** and does **not** provide
        cross-worker serialization in multi-process or multi-replica deployments.
        Database-level sequence integrity across workers remains enforced by
        PostgreSQL ``SELECT ... FOR UPDATE`` on ``conversations`` and the
        ``UNIQUE(conversation_id, sequence_number)`` constraint on ``messages``.
    """

    def __init__(self) -> None:
        self._active_conversations: set[uuid.UUID] = set()

    def is_active(self, conversation_id: uuid.UUID) -> bool:
        """Return True if a turn is currently in flight for ``conversation_id``."""
        return conversation_id in self._active_conversations

    def acquire(self, conversation_id: uuid.UUID) -> None:
        """Mark ``conversation_id`` active or raise ``ConflictError`` if already running."""
        if conversation_id in self._active_conversations:
            raise ConflictError(
                "A turn is already in progress for this conversation.",
                details={"conversation_id": str(conversation_id)},
            )
        self._active_conversations.add(conversation_id)

    def release(self, conversation_id: uuid.UUID) -> None:
        """Release ``conversation_id`` safely (idempotent)."""
        self._active_conversations.discard(conversation_id)


@dataclass(frozen=True, slots=True)
class TurnResult:
    """Complete result of a persisted user -> assistant conversational turn."""

    conversation_id: uuid.UUID
    user_message: Message
    assistant_message: Message
    provider: str
    model: str
    finish_reason: str | None
    usage: TokenUsage | None
    latency_ms: float | None


def build_inference_messages(
    history: Sequence[Message],
    *,
    conversation_id: uuid.UUID,
) -> tuple[InferenceMessage, ...]:
    """Convert persisted ``Message`` history into provider-agnostic ``InferenceMessage``s.

    Explicit Phase 2.2 history role policy:
      - ``user`` -> included chronologically as ``InferenceMessage(role='user')``.
      - ``assistant`` -> included chronologically as ``InferenceMessage(role='assistant')``.
      - ``system`` -> included chronologically as ``InferenceMessage(role='system')``;
        provider adapters (such as Gemini) merge these after server-configured system
        instructions in chronological order.
      - ``tool`` -> explicitly skipped in Phase 2.2 (tool execution is not yet enabled);
        only the skipped message count is logged at DEBUG level, never message content.
    """
    converted: list[InferenceMessage] = []
    skipped_tool_count = 0

    for msg in history:
        if msg.role == "tool":
            skipped_tool_count += 1
            continue
        if msg.role in {"user", "assistant", "system"}:
            converted.append(
                InferenceMessage(
                    role=msg.role,  # type: ignore[arg-type]
                    content=msg.content,
                )
            )

    if skipped_tool_count > 0:
        logger.debug(
            "Skipped historical tool messages during Phase 2.2 inference assembly",
            extra={
                "conversation_id": str(conversation_id),
                "skipped_tool_messages": skipped_tool_count,
            },
        )

    return tuple(converted)


class TurnOrchestrator:
    """Coordinates split-transaction persistence and provider-agnostic AI inference.

    Transaction boundary guarantee:
      - Transaction A persists the user message and loads bounded history, then
        commits and releases the database connection **before** inference begins.
      - External inference runs asynchronously with **zero** DB connections held.
      - Transaction B revalidates user status, conversation ownership, and active
        conversation status before persisting the assistant reply.
      - Provider failures preserve the user message and never persist empty or
        partial assistant rows.
    """

    def __init__(
        self,
        *,
        conversation_service: ConversationService,
        inference_provider: InferenceProvider,
        active_turn_guard: ActiveTurnGuard | None = None,
        max_history_messages: int = 50,
        max_output_tokens: int = 2048,
        timeout_seconds: float = 30.0,
        default_system_prompt: str | None = None,
    ) -> None:
        self._conversation_service = conversation_service
        self._inference_provider = inference_provider
        self._active_turn_guard = active_turn_guard or ActiveTurnGuard()
        self._max_history_messages = max_history_messages
        self._max_output_tokens = max_output_tokens
        self._timeout_seconds = timeout_seconds
        self._default_system_prompt = (
            default_system_prompt.strip()
            if default_system_prompt and default_system_prompt.strip()
            else None
        )

    async def execute_turn(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        content: str,
        metadata: Mapping[str, Any] | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
        top_p: float | None = None,
    ) -> TurnResult:
        """Execute one non-streaming conversational turn with split DB transactions."""
        effective_max_tokens = (
            self._max_output_tokens if max_output_tokens is None else max_output_tokens
        )
        if effective_max_tokens < 1 or effective_max_tokens > self._max_output_tokens:
            raise ValidationError(
                f"max_output_tokens must be between 1 and {self._max_output_tokens}.",
                details={
                    "field": "max_output_tokens",
                    "max_output_tokens": self._max_output_tokens,
                },
            )

        # Always enforce the server-configured default model in Phase 2.2
        # (no client-supplied model overrides permitted).
        gen_config = GenerationConfig(
            model=self._inference_provider.default_model,
            temperature=temperature,
            max_output_tokens=effective_max_tokens,
            top_p=top_p,
            system_instruction=self._default_system_prompt,
        )

        self._active_turn_guard.acquire(conversation_id)
        try:
            # Phase 1 (Short DB Tx A): Validate owner & conversation, persist user
            # message, load bounded recent history, commit and release DB connection.
            user_message, history = (
                await self._conversation_service.append_user_message_and_load_history(
                    conversation_id=conversation_id,
                    owner_id=owner_id,
                    content=content,
                    metadata=metadata,
                    history_limit=self._max_history_messages,
                )
            )

            inference_messages = build_inference_messages(
                history,
                conversation_id=conversation_id,
            )
            inference_request = InferenceRequest(
                messages=inference_messages,
                config=gen_config,
                request_id=request_id_var.get(),
                timeout_seconds=self._timeout_seconds,
            )

            # Phase 2 (External Inference — ZERO database connections held).
            try:
                response = await self._inference_provider.generate(inference_request)
                if not response.content or not response.content.strip():
                    raise InferenceResponseError(
                        provider=self._inference_provider.provider_name,
                        reason="empty_or_blocked_content",
                    )
                if len(response.content) > MAX_MESSAGE_CONTENT_LENGTH:
                    raise InferenceResponseError(
                        provider=self._inference_provider.provider_name,
                        reason="output_too_large",
                    )
            except InferenceError as exc:
                exc.details["user_message_id"] = str(user_message.id)
                logger.warning(
                    "Inference failed after user message persisted; user message preserved",
                    extra={
                        "conversation_id": str(conversation_id),
                        "user_message_id": str(user_message.id),
                        "provider": exc.provider,
                        "error_code": exc.error_code,
                        "retryable": exc.retryable,
                    },
                )
                raise

            # Phase 3 (Short DB Tx B): Revalidate user status, ownership, and active
            # conversation status under FOR UPDATE before persisting assistant reply.
            assistant_metadata: dict[str, Any] = {
                "provider": response.provider,
                "model": response.model,
                "in_reply_to_message_id": str(user_message.id),
            }
            if response.finish_reason is not None:
                assistant_metadata["finish_reason"] = response.finish_reason
            if response.latency_ms is not None:
                assistant_metadata["latency_ms"] = response.latency_ms
            if response.usage is not None:
                usage_dict = response.usage.to_metadata()
                if usage_dict:
                    assistant_metadata["usage"] = usage_dict

            assistant_message = await self._conversation_service.append_generated_message(
                conversation_id=conversation_id,
                owner_id=owner_id,
                role="assistant",
                content=response.content,
                metadata=assistant_metadata,
            )

            logger.info(
                "Conversation turn completed",
                extra={
                    "conversation_id": str(conversation_id),
                    "user_message_id": str(user_message.id),
                    "assistant_message_id": str(assistant_message.id),
                    "provider": response.provider,
                    "model": response.model,
                    "finish_reason": response.finish_reason,
                    "latency_ms": response.latency_ms,
                },
            )

            return TurnResult(
                conversation_id=conversation_id,
                user_message=user_message,
                assistant_message=assistant_message,
                provider=response.provider,
                model=response.model,
                finish_reason=response.finish_reason,
                usage=response.usage,
                latency_ms=response.latency_ms,
            )
        finally:
            self._active_turn_guard.release(conversation_id)


__all__ = [
    "ActiveTurnGuard",
    "TurnOrchestrator",
    "TurnResult",
    "build_inference_messages",
]
