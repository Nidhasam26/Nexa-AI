"""Conversation turn orchestration bridging persistence and provider-agnostic inference."""

import asyncio
import contextlib
import logging
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from nexa_ai.agents import (
    MAX_AGENT_INSTRUCTIONS_LENGTH,
    AgentExecutionSnapshot,
    AgentPolicyResolver,
    AgentRepository,
    AgentSpec,
)
from nexa_ai.agents.contracts import validate_turn_generation_params
from nexa_ai.communication.models import Conversation, Message
from nexa_ai.communication.services import (
    MAX_MESSAGE_CONTENT_LENGTH,
    ConversationService,
    validate_message_content,
    validate_metadata,
)
from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import (
    ConflictError,
    NexaError,
    NotFoundError,
    RateLimitError,
    ServiceUnavailableError,
)
from nexa_ai.core.logging import request_id_var
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.inference import (
    GenerationConfig,
    InferenceError,
    InferenceMessage,
    InferenceProvider,
    InferenceRequest,
    InferenceResponseError,
    InferenceStreamDelta,
    InferenceTimeoutError,
    StreamingInferenceProvider,
    TokenUsage,
)

logger = logging.getLogger("nexa_ai.intelligence.orchestration")

CancelReason = Literal["user_cancelled", "client_disconnected", "server_shutdown"]
DisconnectChecker = Callable[[], Awaitable[bool]]


class ActiveTurnHandle:
    """Thread-safe in-process runtime control handle for one active conversational turn."""

    def __init__(
        self,
        *,
        owner_id: uuid.UUID,
        conversation_id: uuid.UUID,
        turn_id: uuid.UUID | None = None,
    ) -> None:
        self.turn_id = turn_id or uuid.uuid4()
        self.owner_id = owner_id
        self.conversation_id = conversation_id
        self.cancel_event = asyncio.Event()
        self.finished_event = asyncio.Event()
        self._state_lock = threading.Lock()
        self._cancelled = False
        self._cancel_reason: CancelReason | None = None
        self._persisting = False
        self._provider_task: asyncio.Task[Any] | None = None
        try:
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
            self._loop_thread_id: int | None = threading.get_ident()
        except RuntimeError:
            self._loop = None
            self._loop_thread_id = None

    @property
    def cancel_reason(self) -> CancelReason | None:
        """Return the reason cancellation was requested, if any."""
        with self._state_lock:
            return self._cancel_reason

    @property
    def is_cancelled(self) -> bool:
        """Return True if cancellation has been requested for this turn."""
        with self._state_lock:
            return self._cancelled

    @property
    def is_persisting(self) -> bool:
        """Return True once generation succeeded and Transaction B has begun."""
        with self._state_lock:
            return self._persisting

    def _dispatch_cancel_on_owning_loop(
        self,
        task_to_cancel: asyncio.Task[Any] | None,
    ) -> None:
        """Signal ``cancel_event`` and cancel ``task_to_cancel`` safely on the owning loop."""

        def _apply() -> None:
            self.cancel_event.set()
            if task_to_cancel is not None and not task_to_cancel.done():
                task_to_cancel.cancel()

        loop = self._loop
        if loop is None:
            _apply()
            return
        if loop.is_closed():
            return
        if threading.get_ident() == self._loop_thread_id:
            _apply()
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(_apply)

    def try_begin_persisting(self) -> bool:
        """Atomically enter Phase 3 persistence if cancellation has not already won.

        Returns False if cancellation was requested first, guaranteeing a cancelled
        turn can never persist an assistant reply.
        """
        with self._state_lock:
            if self._cancelled:
                return False
            self._persisting = True
            return True

    def mark_persisting(self) -> None:
        """Mark the atomic point of no return before Transaction B persists the reply.

        Raises ``RuntimeError`` if cancellation has already won the race so the
        ``_cancelled`` / ``_persisting`` mutual-exclusion invariant can never be broken.
        """
        if not self.try_begin_persisting():
            raise RuntimeError("Cannot mark a cancelled turn handle as persisting.")

    def attach_provider_task(self, task: asyncio.Task[Any]) -> None:
        """Bind the upstream provider task so cancellation propagates immediately."""
        with self._state_lock:
            self._provider_task = task
            already_cancelled = self._cancelled
        if already_cancelled and not task.done():
            self._dispatch_cancel_on_owning_loop(task)

    def request_cancel(self, reason: CancelReason = "user_cancelled") -> bool:
        """Atomically request cancellation of this active turn if not yet persisting.

        Returns False if generation already completed and Transaction B has begun
        committing (preventing DB/client split-brain). Safe to invoke from any thread.
        """
        with self._state_lock:
            if self._persisting:
                return False
            self._cancelled = True
            if self._cancel_reason is None:
                self._cancel_reason = reason
            task = self._provider_task
        self._dispatch_cancel_on_owning_loop(task)
        return True

    def mark_finished(self) -> None:
        """Signal that this turn has completed cleanup and released its guard."""
        loop = self._loop
        if loop is None or threading.get_ident() == self._loop_thread_id:
            if loop is None or not loop.is_closed():
                self.finished_event.set()
            return
        if not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self.finished_event.set)


class ActiveTurnGuard:
    """In-process per-conversation active-turn guard and cancellation registry.

    Keyed by ``(owner_id, conversation_id)`` so:
      - Overlapping turns by the same owner on the same conversation fail fast
        with ``ConflictError`` (HTTP 409) without holding any DB connection.
      - Another user probing an active ``conversation_id`` does not collide with
        the owner's key and proceeds to standard ownership validation (HTTP 404).

    Important concurrency boundary:
        This guard is strictly **in-process** and does **not** provide
        cross-worker serialization or cross-worker cancellation in multi-process
        or multi-replica deployments. Database-level sequence integrity across
        workers remains enforced by PostgreSQL ``SELECT ... FOR UPDATE`` on
        ``conversations`` and ``UNIQUE(conversation_id, sequence_number)`` on
        ``messages``.
    """

    def __init__(
        self,
        *,
        max_concurrent_turns_per_user: int = 2,
        max_concurrent_turns_global: int = 20,
    ) -> None:
        if max_concurrent_turns_per_user < 1:
            raise ValueError("max_concurrent_turns_per_user must be >= 1.")
        if max_concurrent_turns_global < 1:
            raise ValueError("max_concurrent_turns_global must be >= 1.")
        self._max_per_user = max_concurrent_turns_per_user
        self._max_global = max_concurrent_turns_global
        self._guard_lock = threading.Lock()
        self._shutting_down = False
        self._active: dict[tuple[uuid.UUID, uuid.UUID], ActiveTurnHandle] = {}

    @property
    def active_count(self) -> int:
        """Return the number of currently active in-process turns."""
        with self._guard_lock:
            return len(self._active)

    @property
    def is_shutting_down(self) -> bool:
        """Return True once shutdown has closed turn admission."""
        with self._guard_lock:
            return self._shutting_down

    @property
    def persisting_count(self) -> int:
        """Return the count of active turns currently executing Phase 3 persistence."""
        with self._guard_lock:
            return sum(
                1
                for handle in self._active.values()
                if handle.is_persisting and not handle.finished_event.is_set()
            )

    def allow_turns(self) -> None:
        """Re-open turn admission (used on lifecycle startup/retry)."""
        with self._guard_lock:
            self._shutting_down = False

    @property
    def max_concurrent_turns_per_user(self) -> int:
        """Return the configured per-user concurrent turn cap."""
        return self._max_per_user

    @property
    def max_concurrent_turns_global(self) -> int:
        """Return the configured process-wide concurrent turn cap."""
        return self._max_global

    def active_count_for_user(self, owner_id: uuid.UUID) -> int:
        """Return the number of active in-process turns currently held by ``owner_id``."""
        with self._guard_lock:
            return sum(1 for (uid, _) in self._active if uid == owner_id)

    def is_active(
        self,
        conversation_id: uuid.UUID,
        *,
        owner_id: uuid.UUID | None = None,
    ) -> bool:
        """Return True if a turn is currently in flight for ``conversation_id``."""
        with self._guard_lock:
            if owner_id is not None:
                return (owner_id, conversation_id) in self._active
            return any(cid == conversation_id for (_, cid) in self._active)

    def acquire(
        self,
        owner_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> ActiveTurnHandle:
        """Mark ``(owner_id, conversation_id)`` active or raise 409/429/503."""
        key = (owner_id, conversation_id)
        with self._guard_lock:
            if self._shutting_down:
                raise ServiceUnavailableError("Server is shutting down.")
            if key in self._active:
                raise ConflictError(
                    "A turn is already in progress for this conversation.",
                    details={"conversation_id": str(conversation_id)},
                )
            user_count = sum(1 for (uid, _) in self._active if uid == owner_id)
            if user_count >= self._max_per_user:
                raise RateLimitError(
                    "Maximum concurrent active turns reached for your account.",
                    error_code="concurrent_turn_limit_exceeded",
                    retry_after_seconds=5,
                    details={"max_concurrent_turns_per_user": self._max_per_user},
                )
            if len(self._active) >= self._max_global:
                raise RateLimitError(
                    "AI turn capacity is temporarily saturated. Please retry shortly.",
                    error_code="global_turn_capacity_exceeded",
                    retry_after_seconds=5,
                )
            handle = ActiveTurnHandle(owner_id=owner_id, conversation_id=conversation_id)
            self._active[key] = handle
            return handle

    def release(
        self,
        owner_id: uuid.UUID,
        conversation_id: uuid.UUID,
        *,
        turn_id: uuid.UUID | None = None,
    ) -> None:
        """Release ``(owner_id, conversation_id)`` safely (idempotent & turn-scoped)."""
        key = (owner_id, conversation_id)
        with self._guard_lock:
            current = self._active.get(key)
            if current is None:
                return
            if turn_id is not None and current.turn_id != turn_id:
                return
            self._active.pop(key, None)
        current.mark_finished()

    def request_cancel(
        self,
        owner_id: uuid.UUID,
        conversation_id: uuid.UUID,
        *,
        reason: CancelReason = "user_cancelled",
    ) -> ActiveTurnHandle | None:
        """Request cancellation for an active turn owned by ``owner_id``."""
        with self._guard_lock:
            handle = self._active.get((owner_id, conversation_id))
        if handle is None:
            return None
        if not handle.request_cancel(reason):
            return None
        return handle

    async def cancel_all_for_shutdown(self, *, timeout_seconds: float = 3.0) -> int:
        """Stop admitting turns, cancel non-persisting turns, and await bounded finish.

        Unfinished handles are retained in ``_active`` so lifecycle quiescence checks
        accurately observe any persisting Tx B or unresponsive turn.
        """
        with self._guard_lock:
            self._shutting_down = True
            handles = tuple(self._active.values())
        if not handles:
            return 0

        cancelled = 0
        for handle in handles:
            if handle.request_cancel("server_shutdown"):
                cancelled += 1

        wait_tasks = [asyncio.create_task(h.finished_event.wait()) for h in handles]
        try:
            done, pending = await asyncio.wait(wait_tasks, timeout=max(0.0, timeout_seconds))
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            del done
        except asyncio.CancelledError:
            for task in wait_tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*wait_tasks, return_exceptions=True)
            raise

        unfinished = sum(1 for h in handles if not h.finished_event.is_set())
        unfinished_persisting = sum(
            1 for h in handles if h.is_persisting and not h.finished_event.is_set()
        )
        logger.info(
            "Shutdown cancelled active inference turns",
            extra={
                "cancelled_turns": cancelled,
                "total_tracked": len(handles),
                "unfinished_turns": unfinished,
                "unfinished_persisting_turns": unfinished_persisting,
            },
        )
        return cancelled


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
    agent_id: uuid.UUID | None = None
    agent_version: int | None = None


@dataclass(frozen=True, slots=True)
class TurnStartedEvent:
    """Emitted once an SSE streaming turn starts after Tx A commits."""

    turn_id: uuid.UUID
    conversation_id: uuid.UUID
    user_message: Message
    provider: str
    model: str
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class MessageDeltaEvent:
    """Emitted for each incremental non-empty text delta streamed by the provider."""

    turn_id: uuid.UUID
    conversation_id: uuid.UUID
    index: int
    delta: str


@dataclass(frozen=True, slots=True)
class TurnHeartbeatEvent:
    """Internal keep-alive marker serialized as an SSE comment line."""


@dataclass(frozen=True, slots=True)
class TurnCompletedEvent:
    """Terminal SSE event emitted only after Transaction B commits the assistant reply."""

    turn_id: uuid.UUID
    conversation_id: uuid.UUID
    result: TurnResult
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class TurnCancelledEvent:
    """Terminal SSE event emitted when an active turn is cancelled while connected."""

    turn_id: uuid.UUID
    conversation_id: uuid.UUID
    user_message_id: uuid.UUID
    reason: CancelReason
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class TurnErrorEvent:
    """Terminal SSE event emitted on provider, validation, or post-stream persistence error."""

    turn_id: uuid.UUID
    conversation_id: uuid.UUID
    code: str
    message: str
    retryable: bool
    user_message_id: uuid.UUID
    details: dict[str, Any] = field(default_factory=dict)
    request_id: str | None = None


TurnStreamEvent = (
    TurnStartedEvent
    | MessageDeltaEvent
    | TurnHeartbeatEvent
    | TurnCompletedEvent
    | TurnCancelledEvent
    | TurnErrorEvent
)


@dataclass(slots=True)
class PreparedStreamTurn:
    """State handed from pre-stream validation/Tx A into the SSE async generator."""

    handle: ActiveTurnHandle
    guard: ActiveTurnGuard
    conversation_id: uuid.UUID
    owner_id: uuid.UUID
    user_message: Message
    inference_request: InferenceRequest
    provider: StreamingInferenceProvider
    request_id: str | None
    started_at: float
    agent_snapshot: AgentExecutionSnapshot | None = None
    _released: bool = False

    def release(self) -> None:
        """Release the active-turn guard exactly once (idempotent)."""
        if self._released:
            return
        self._released = True
        self.guard.release(
            self.owner_id,
            self.conversation_id,
            turn_id=self.handle.turn_id,
        )


def build_inference_messages(
    history: Sequence[Message],
    *,
    conversation_id: uuid.UUID,
) -> tuple[InferenceMessage, ...]:
    """Convert persisted ``Message`` history into provider-agnostic ``InferenceMessage``s.

    Explicit Phase 2.2/2.3 history role policy:
      - ``user`` -> included chronologically as ``InferenceMessage(role='user')``.
      - ``assistant`` -> included chronologically as ``InferenceMessage(role='assistant')``.
      - ``system`` -> included chronologically as ``InferenceMessage(role='system')``;
        provider adapters (such as Gemini) merge these after server-configured system
        instructions in chronological order.
      - ``tool`` -> explicitly skipped until tool execution is implemented; only the
        skipped message count is logged at DEBUG level, never message content.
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
            "Skipped historical tool messages during inference assembly",
            extra={
                "conversation_id": str(conversation_id),
                "skipped_tool_messages": skipped_tool_count,
            },
        )

    return tuple(converted)


class TurnOrchestrator:
    """Coordinates split-transaction persistence and provider-agnostic AI inference.

    Transaction boundary guarantee (non-streaming and streaming):
      - Transaction A persists the user message and loads bounded history, then
        commits and releases the database connection **before** inference begins.
      - External inference/streaming runs asynchronously with **zero** DB connections held.
      - Transaction B revalidates user status, conversation ownership, and active
        conversation status before persisting the completed assistant reply.
      - Provider failures, timeouts, and cancellations preserve the user message
        and never persist empty or incomplete assistant rows.
    """

    def __init__(
        self,
        *,
        conversation_service: ConversationService,
        inference_provider: InferenceProvider,
        active_turn_guard: ActiveTurnGuard | None = None,
        max_history_messages: int = 50,
        max_output_tokens: int | None = None,
        timeout_seconds: float = 30.0,
        stream_heartbeat_seconds: float = 15.0,
        stream_idle_timeout_seconds: float = 30.0,
        stream_max_duration_seconds: float = 180.0,
        default_system_prompt: str | None = None,
        agent_policy_resolver: AgentPolicyResolver | None = None,
        provider_cancel_grace_seconds: float = 2.0,
        on_turn_outcome: (
            Callable[[Literal["turn", "stream"], Literal["completed", "failed", "cancelled"]], None]
            | None
        ) = None,
    ) -> None:
        self._conversation_service = conversation_service
        self._inference_provider = inference_provider
        self._active_turn_guard = active_turn_guard or ActiveTurnGuard()
        self._max_history_messages = max_history_messages
        if max_output_tokens is None:
            resolved_max_output_tokens = (
                agent_policy_resolver.settings.inference_max_output_tokens
                if agent_policy_resolver is not None
                else 2048
            )
        elif agent_policy_resolver is not None:
            resolved_max_output_tokens = min(
                max_output_tokens,
                agent_policy_resolver.settings.inference_max_output_tokens,
            )
        else:
            resolved_max_output_tokens = max_output_tokens
        self._max_output_tokens = resolved_max_output_tokens
        self._timeout_seconds = timeout_seconds
        self._stream_heartbeat_seconds = stream_heartbeat_seconds
        self._stream_idle_timeout_seconds = stream_idle_timeout_seconds
        self._stream_max_duration_seconds = stream_max_duration_seconds
        self._provider_cancel_grace_seconds = max(0.05, float(provider_cancel_grace_seconds))
        self._default_system_prompt = (
            default_system_prompt.strip()
            if default_system_prompt and default_system_prompt.strip()
            else None
        )
        # Construct an isolated policy settings instance without reading .env or os.environ
        # so legacy TurnOrchestrator callers never inherit live secrets or unrelated env errors.
        self._agent_policy_resolver = agent_policy_resolver or AgentPolicyResolver(
            Settings.model_construct(
                env="testing",
                inference_provider="mock",
                inference_default_model=inference_provider.default_model,
                inference_allowed_models="",
                inference_max_output_tokens=self._max_output_tokens,
                inference_system_prompt=self._default_system_prompt,
                agent_max_instructions_length=MAX_AGENT_INSTRUCTIONS_LENGTH,
            )
        )
        self._on_turn_outcome = on_turn_outcome

    def _record_outcome(
        self,
        kind: Literal["turn", "stream"],
        outcome: Literal["completed", "failed", "cancelled"],
    ) -> None:
        if self._on_turn_outcome is not None:
            with contextlib.suppress(Exception):
                self._on_turn_outcome(kind, outcome)

    def _build_generation_config(
        self,
        *,
        temperature: float | None,
        max_output_tokens: int | None,
        top_p: float | None,
    ) -> GenerationConfig:
        norm_temp, norm_max_tokens, norm_top_p = validate_turn_generation_params(
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            top_p=top_p,
            max_output_tokens_ceiling=self._max_output_tokens,
        )
        effective_max_tokens = (
            self._max_output_tokens if norm_max_tokens is None else norm_max_tokens
        )

        # Always enforce the server-configured default model (no client overrides).
        return GenerationConfig(
            model=self._inference_provider.default_model,
            temperature=norm_temp,
            max_output_tokens=effective_max_tokens,
            top_p=norm_top_p,
            system_instruction=self._default_system_prompt,
        )

    @staticmethod
    def _build_assistant_metadata(
        *,
        provider: str,
        model: str,
        user_message_id: uuid.UUID,
        finish_reason: str | None,
        latency_ms: float | None,
        usage: TokenUsage | None,
        streamed: bool = False,
        agent_snapshot: AgentExecutionSnapshot | None = None,
    ) -> dict[str, Any]:
        assistant_metadata: dict[str, Any] = {
            "provider": provider,
            "model": model,
            "in_reply_to_message_id": str(user_message_id),
        }
        if streamed:
            assistant_metadata["streamed"] = True
        if finish_reason is not None:
            assistant_metadata["finish_reason"] = finish_reason
        if latency_ms is not None:
            assistant_metadata["latency_ms"] = latency_ms
        if usage is not None:
            usage_dict = usage.to_metadata()
            if usage_dict:
                assistant_metadata["usage"] = usage_dict
        if agent_snapshot is not None:
            assistant_metadata["agent_id"] = str(agent_snapshot.agent_id)
            assistant_metadata["agent_slug"] = agent_snapshot.agent_slug
            assistant_metadata["agent_version"] = agent_snapshot.agent_version
            assistant_metadata["agent_scope"] = agent_snapshot.agent_scope
        return assistant_metadata

    def _resolve_agent_execution_in_tx(
        self,
        session: Session,
        *,
        conversation: Conversation,
        owner_id: uuid.UUID,
        temperature: float | None,
        max_output_tokens: int | None,
        top_p: float | None,
    ) -> tuple[GenerationConfig, AgentExecutionSnapshot | None]:
        """Resolve effective inference controls inside Tx A prior to user message append."""
        if conversation.agent_id is None:
            legacy_config = self._build_generation_config(
                temperature=temperature,
                max_output_tokens=max_output_tokens,
                top_p=top_p,
            )
            return legacy_config, None

        agent = AgentRepository(session).get_by_id_fresh(conversation.agent_id)
        is_visible = agent is not None and (
            agent.scope == "system"
            or (agent.scope == "user" and agent.owner_id == owner_id)
        )
        if not is_visible:
            raise NotFoundError(
                "Agent was not found.",
                details={"entity": "Agent"},
            )
        assert agent is not None
        if agent.status != "active":
            raise ConflictError(
                "Agent is not active and cannot be executed.",
                error_code="agent_unavailable",
                details={"agent_id": str(agent.id), "status": agent.status},
            )

        spec = AgentSpec.from_orm_model(agent)
        snapshot = self._agent_policy_resolver.resolve_execution_snapshot(
            spec,
            provider_default_model=self._inference_provider.default_model,
            temperature_override=temperature,
            max_output_tokens_override=max_output_tokens,
            top_p_override=top_p,
        )
        return snapshot.generation_config, snapshot

    async def _prepare_turn_tx_a(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        validated_content: str,
        validated_metadata: dict[str, Any],
        temperature: float | None,
        max_output_tokens: int | None,
        top_p: float | None,
    ) -> tuple[Message, tuple[Message, ...], GenerationConfig, AgentExecutionSnapshot | None]:
        """Lock conversation, validate/resolve bound agent, persist user msg, load history."""

        def _tx_a() -> tuple[
            Message,
            tuple[Message, ...],
            GenerationConfig,
            AgentExecutionSnapshot | None,
        ]:
            try:
                with create_unit_of_work(self._conversation_service.db_manager) as uow:
                    conversation = self._conversation_service.lock_active_conversation_in_session(
                        uow.session,
                        conversation_id=conversation_id,
                        owner_id=owner_id,
                    )
                    effective_config, agent_snapshot = self._resolve_agent_execution_in_tx(
                        uow.session,
                        conversation=conversation,
                        owner_id=owner_id,
                        temperature=temperature,
                        max_output_tokens=max_output_tokens,
                        top_p=top_p,
                    )
                    (
                        user_message,
                        history,
                    ) = self._conversation_service.append_user_message_and_load_history_in_session(
                        uow.session,
                        conversation=conversation,
                        owner_id=owner_id,
                        validated_content=validated_content,
                        validated_metadata=validated_metadata,
                        history_limit=self._max_history_messages,
                    )
                    uow.commit()
                    return user_message, history, effective_config, agent_snapshot
            except IntegrityError as exc:
                raise ConflictError(
                    "Message could not be persisted due to a state conflict."
                ) from exc

        (
            user_message,
            history,
            effective_config,
            agent_snapshot,
        ) = await asyncio.to_thread(_tx_a)
        await self._conversation_service.publish_message_created(
            message=user_message,
            owner_id=owner_id,
        )
        return user_message, history, effective_config, agent_snapshot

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
        self._build_generation_config(
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            top_p=top_p,
        )
        validated_content = validate_message_content(content)
        validated_metadata = validate_metadata(metadata)

        handle = self._active_turn_guard.acquire(owner_id, conversation_id)
        outcome_recorded = False
        gen_task: asyncio.Task[Any] | None = None
        gen_task_cleanup_attempted = False

        def _record_turn_outcome(outcome: Literal["completed", "failed", "cancelled"]) -> None:
            nonlocal outcome_recorded
            if outcome_recorded:
                return
            outcome_recorded = True
            self._record_outcome("turn", outcome)

        def _consume_abandoned_gen_task(done_task: asyncio.Task[Any]) -> None:
            if done_task.cancelled():
                return
            with contextlib.suppress(Exception):
                exc = done_task.exception()
                if exc is not None:
                    logger.warning(
                        "Abandoned non-streaming provider task terminated with error",
                        extra={
                            "turn_id": str(handle.turn_id),
                            "error_type": type(exc).__name__,
                        },
                    )

        async def _cancel_and_settle_gen_task() -> None:
            nonlocal gen_task_cleanup_attempted
            if gen_task_cleanup_attempted or gen_task is None:
                return
            gen_task_cleanup_attempted = True
            if gen_task.done():
                _consume_abandoned_gen_task(gen_task)
                return
            gen_task.cancel()
            gen_task.add_done_callback(_consume_abandoned_gen_task)
            _done, pending = await asyncio.wait(
                (gen_task,),
                timeout=self._provider_cancel_grace_seconds,
            )
            if pending:
                logger.warning(
                    "Non-streaming provider task did not terminate within cancellation grace",
                    extra={
                        "turn_id": str(handle.turn_id),
                        "conversation_id": str(conversation_id),
                        "grace_seconds": self._provider_cancel_grace_seconds,
                    },
                )

        try:
            # Phase 1 (Short DB Tx A): Validate owner & conversation, resolve/validate any
            # bound agent snapshot, persist user message, load history, and release DB pool.
            user_message, history, gen_config, agent_snapshot = await self._prepare_turn_tx_a(
                conversation_id=conversation_id,
                owner_id=owner_id,
                validated_content=validated_content,
                validated_metadata=validated_metadata,
                temperature=temperature,
                max_output_tokens=max_output_tokens,
                top_p=top_p,
            )

            if handle.is_cancelled:
                cancel_reason = handle.cancel_reason or "server_shutdown"
                _record_turn_outcome("cancelled")
                logger.info(
                    "Non-streaming turn cancelled before inference started",
                    extra={
                        "turn_id": str(handle.turn_id),
                        "conversation_id": str(conversation_id),
                        "user_message_id": str(user_message.id),
                        "reason": cancel_reason,
                    },
                )
                raise ServiceUnavailableError(
                    "AI turn was cancelled before completion.",
                    details={
                        "user_message_id": str(user_message.id),
                        "reason": cancel_reason,
                    },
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

            try:
                # Phase 2 (External Inference — ZERO database connections held).
                gen_task = asyncio.create_task(
                    self._inference_provider.generate(inference_request),
                    name=f"nexa-turn:{handle.turn_id.hex[:8]}",
                )
                handle.attach_provider_task(gen_task)
                cancel_wait_task: asyncio.Task[bool] = asyncio.create_task(
                    handle.cancel_event.wait(),
                    name=f"nexa-turn-cancel:{handle.turn_id.hex[:8]}",
                )
                try:
                    try:
                        done, _pending = await asyncio.wait(
                            (gen_task, cancel_wait_task),
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                    finally:
                        if not cancel_wait_task.done():
                            cancel_wait_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await cancel_wait_task

                    if gen_task not in done or handle.is_cancelled:
                        await _cancel_and_settle_gen_task()
                        _record_turn_outcome("cancelled")
                        cancel_reason = handle.cancel_reason or "server_shutdown"
                        logger.info(
                            "Non-streaming turn cancelled during inference; draft discarded",
                            extra={
                                "turn_id": str(handle.turn_id),
                                "conversation_id": str(conversation_id),
                                "user_message_id": str(user_message.id),
                                "reason": cancel_reason,
                            },
                        )
                        raise ServiceUnavailableError(
                            "AI turn was cancelled before completion.",
                            details={
                                "user_message_id": str(user_message.id),
                                "reason": cancel_reason,
                            },
                        )

                    gen_task_cleanup_attempted = True
                    response = gen_task.result()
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
                except asyncio.CancelledError:
                    current_task = asyncio.current_task()
                    outer_cancelled = (
                        current_task is not None and current_task.cancelling() > 0
                    ) or not handle.is_cancelled
                    _record_turn_outcome("cancelled")
                    await _cancel_and_settle_gen_task()
                    if outer_cancelled:
                        raise
                    cancel_reason = handle.cancel_reason or "server_shutdown"
                    logger.info(
                        "Non-streaming turn cancelled during inference; draft discarded",
                        extra={
                            "turn_id": str(handle.turn_id),
                            "conversation_id": str(conversation_id),
                            "user_message_id": str(user_message.id),
                            "reason": cancel_reason,
                        },
                    )
                    raise ServiceUnavailableError(
                        "AI turn was cancelled before completion.",
                        details={
                            "user_message_id": str(user_message.id),
                            "reason": cancel_reason,
                        },
                    ) from None
                except InferenceError as exc:
                    _record_turn_outcome("failed")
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

                # Phase 3 (Short DB Tx B): Atomic persistence barrier — if cancellation
                # won before this point, discard the draft and skip assistant persistence.
                if not handle.try_begin_persisting():
                    cancel_reason = handle.cancel_reason or "server_shutdown"
                    _record_turn_outcome("cancelled")
                    logger.info(
                        "Non-streaming turn cancelled before assistant persistence; "
                        "draft discarded",
                        extra={
                            "turn_id": str(handle.turn_id),
                            "conversation_id": str(conversation_id),
                            "user_message_id": str(user_message.id),
                            "reason": cancel_reason,
                        },
                    )
                    raise ServiceUnavailableError(
                        "AI turn was cancelled before completion.",
                        details={
                            "user_message_id": str(user_message.id),
                            "reason": cancel_reason,
                        },
                    )

                assistant_metadata = self._build_assistant_metadata(
                    provider=response.provider,
                    model=response.model,
                    user_message_id=user_message.id,
                    finish_reason=response.finish_reason,
                    latency_ms=response.latency_ms,
                    usage=response.usage,
                    agent_snapshot=agent_snapshot,
                )

                assistant_message = await self._conversation_service.append_generated_message(
                    conversation_id=conversation_id,
                    owner_id=owner_id,
                    role="assistant",
                    content=response.content,
                    metadata=assistant_metadata,
                )

                turn_log_extra: dict[str, Any] = {
                    "conversation_id": str(conversation_id),
                    "user_message_id": str(user_message.id),
                    "assistant_message_id": str(assistant_message.id),
                    "provider": response.provider,
                    "model": response.model,
                    "finish_reason": response.finish_reason,
                    "latency_ms": response.latency_ms,
                }
                if agent_snapshot is not None:
                    turn_log_extra["agent_id"] = str(agent_snapshot.agent_id)
                    turn_log_extra["agent_version"] = agent_snapshot.agent_version

                logger.info("Conversation turn completed", extra=turn_log_extra)

                _record_turn_outcome("completed")
                return TurnResult(
                    conversation_id=conversation_id,
                    user_message=user_message,
                    assistant_message=assistant_message,
                    provider=response.provider,
                    model=response.model,
                    finish_reason=response.finish_reason,
                    usage=response.usage,
                    latency_ms=response.latency_ms,
                    agent_id=agent_snapshot.agent_id if agent_snapshot is not None else None,
                    agent_version=(
                        agent_snapshot.agent_version if agent_snapshot is not None else None
                    ),
                )
            except asyncio.CancelledError:
                _record_turn_outcome("cancelled")
                raise
            except Exception:
                _record_turn_outcome("failed")
                raise
        finally:
            try:
                await _cancel_and_settle_gen_task()
            finally:
                self._active_turn_guard.release(
                    owner_id,
                    conversation_id,
                    turn_id=handle.turn_id,
                )

    async def prepare_streaming_turn(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        content: str,
        metadata: Mapping[str, Any] | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
        top_p: float | None = None,
    ) -> PreparedStreamTurn:
        """Run pre-stream validation, acquire ActiveTurnGuard, and commit Transaction A.

        Executed before HTTP streaming headers are sent so validation, auth,
        ownership (404), archived/concurrent conflict (409), and pre-stream DB
        errors (503) return standard HTTP JSON error responses.
        """
        if not isinstance(self._inference_provider, StreamingInferenceProvider):
            raise ServiceUnavailableError(
                "Configured AI inference provider does not support streaming."
            )

        self._build_generation_config(
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            top_p=top_p,
        )
        validated_content = validate_message_content(content)
        validated_metadata = validate_metadata(metadata)

        handle = self._active_turn_guard.acquire(owner_id, conversation_id)
        try:
            user_message, history, gen_config, agent_snapshot = await self._prepare_turn_tx_a(
                conversation_id=conversation_id,
                owner_id=owner_id,
                validated_content=validated_content,
                validated_metadata=validated_metadata,
                temperature=temperature,
                max_output_tokens=max_output_tokens,
                top_p=top_p,
            )
            inference_messages = build_inference_messages(
                history,
                conversation_id=conversation_id,
            )
            req_id = request_id_var.get()
            inference_request = InferenceRequest(
                messages=inference_messages,
                config=gen_config,
                request_id=req_id,
                timeout_seconds=self._stream_idle_timeout_seconds,
            )
            return PreparedStreamTurn(
                handle=handle,
                guard=self._active_turn_guard,
                conversation_id=conversation_id,
                owner_id=owner_id,
                user_message=user_message,
                inference_request=inference_request,
                provider=self._inference_provider,
                request_id=req_id,
                started_at=time.perf_counter(),
                agent_snapshot=agent_snapshot,
            )
        except BaseException:
            self._active_turn_guard.release(
                owner_id,
                conversation_id,
                turn_id=handle.turn_id,
            )
            raise

    async def stream_prepared_turn(
        self,
        prepared: PreparedStreamTurn,
        *,
        is_disconnected: DisconnectChecker | None = None,
    ) -> AsyncIterator[TurnStreamEvent]:
        """Stream deltas with zero DB connections held, then persist via Transaction B."""
        handle = prepared.handle
        provider = prepared.provider
        model = prepared.inference_request.config.model or provider.default_model
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=4)
        producer_task: asyncio.Task[None] | None = None

        async def _check_disconnected() -> bool:
            if is_disconnected is None:
                return False
            try:
                return await is_disconnected()
            except Exception:
                return False

        async def _produce() -> None:
            try:
                async for delta in provider.stream(prepared.inference_request):
                    await queue.put(("delta", delta))
                await queue.put(("done", None))
            except asyncio.CancelledError:
                raise
            except InferenceError as exc:
                await queue.put(("inference_error", exc))
            except Exception as exc:
                await queue.put(("unexpected_error", exc))

        async def _stop_producer() -> None:
            if producer_task is not None and not producer_task.done():
                producer_task.cancel()
            if producer_task is not None:
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(
                        asyncio.gather(producer_task, return_exceptions=True),
                        timeout=2.0,
                    )

        outcome_recorded = False

        def _record_stream_outcome(
            outcome: Literal["completed", "failed", "cancelled"],
        ) -> None:
            nonlocal outcome_recorded
            if outcome_recorded:
                return
            outcome_recorded = True
            self._record_outcome("stream", outcome)

        try:
            yield TurnStartedEvent(
                turn_id=handle.turn_id,
                conversation_id=prepared.conversation_id,
                user_message=prepared.user_message,
                provider=provider.provider_name,
                model=model,
                request_id=prepared.request_id,
            )

            producer_task = asyncio.create_task(
                _produce(),
                name=f"nexa-stream:{handle.turn_id.hex[:8]}",
            )
            handle.attach_provider_task(producer_task)

            chunks: list[str] = []
            total_chars = 0
            chunk_index = 0
            last_finish_reason: str | None = None
            last_usage: TokenUsage | None = None
            deadline = time.monotonic() + self._stream_max_duration_seconds

            while True:
                if handle.is_cancelled:
                    await _stop_producer()
                    reason = handle.cancel_reason or "user_cancelled"
                    logger.info(
                        "Streaming turn cancelled; incomplete draft discarded",
                        extra={
                            "turn_id": str(handle.turn_id),
                            "conversation_id": str(prepared.conversation_id),
                            "user_message_id": str(prepared.user_message.id),
                            "reason": reason,
                            "chunk_count": chunk_index,
                        },
                    )
                    _record_stream_outcome("cancelled")
                    if reason != "client_disconnected" and not await _check_disconnected():
                        yield TurnCancelledEvent(
                            turn_id=handle.turn_id,
                            conversation_id=prepared.conversation_id,
                            user_message_id=prepared.user_message.id,
                            reason=reason,
                            request_id=prepared.request_id,
                        )
                    return

                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    await _stop_producer()
                    timeout_exc = InferenceTimeoutError(provider=provider.provider_name)
                    timeout_exc.details["user_message_id"] = str(prepared.user_message.id)
                    logger.warning(
                        "Streaming turn exceeded max duration; draft discarded",
                        extra={
                            "turn_id": str(handle.turn_id),
                            "conversation_id": str(prepared.conversation_id),
                            "user_message_id": str(prepared.user_message.id),
                            "provider": provider.provider_name,
                            "chunk_count": chunk_index,
                        },
                    )
                    _record_stream_outcome("failed")
                    yield TurnErrorEvent(
                        turn_id=handle.turn_id,
                        conversation_id=prepared.conversation_id,
                        code=timeout_exc.error_code,
                        message=timeout_exc.message,
                        retryable=timeout_exc.retryable,
                        user_message_id=prepared.user_message.id,
                        details=dict(timeout_exc.details),
                        request_id=prepared.request_id,
                    )
                    return

                wait_slice = min(self._stream_heartbeat_seconds, remaining)
                get_task: asyncio.Task[tuple[str, Any]] = asyncio.create_task(queue.get())
                cancel_task: asyncio.Task[bool] = asyncio.create_task(handle.cancel_event.wait())
                try:
                    done, pending = await asyncio.wait(
                        (get_task, cancel_task),
                        timeout=wait_slice,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for pending_task in pending:
                        pending_task.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)
                except BaseException:
                    for t in (get_task, cancel_task):
                        if not t.done():
                            t.cancel()
                    await asyncio.gather(get_task, cancel_task, return_exceptions=True)
                    raise

                if cancel_task in done or handle.is_cancelled:
                    continue

                if get_task not in done:
                    if await _check_disconnected():
                        handle.request_cancel("client_disconnected")
                        continue
                    yield TurnHeartbeatEvent()
                    continue

                kind, payload = get_task.result()
                if kind == "done":
                    break

                if kind == "inference_error":
                    await _stop_producer()
                    inf_exc: InferenceError = payload
                    inf_exc.details["user_message_id"] = str(prepared.user_message.id)
                    logger.warning(
                        "Streaming inference failed; user message preserved, draft discarded",
                        extra={
                            "turn_id": str(handle.turn_id),
                            "conversation_id": str(prepared.conversation_id),
                            "user_message_id": str(prepared.user_message.id),
                            "provider": inf_exc.provider,
                            "error_code": inf_exc.error_code,
                            "retryable": inf_exc.retryable,
                            "chunk_count": chunk_index,
                        },
                    )
                    _record_stream_outcome("failed")
                    yield TurnErrorEvent(
                        turn_id=handle.turn_id,
                        conversation_id=prepared.conversation_id,
                        code=inf_exc.error_code,
                        message=inf_exc.message,
                        retryable=inf_exc.retryable,
                        user_message_id=prepared.user_message.id,
                        details=dict(inf_exc.details),
                        request_id=prepared.request_id,
                    )
                    return

                if kind == "unexpected_error":
                    await _stop_producer()
                    unexpected_exc: Exception = payload
                    logger.error(
                        "Unexpected error during streaming inference; draft discarded",
                        extra={
                            "turn_id": str(handle.turn_id),
                            "conversation_id": str(prepared.conversation_id),
                            "user_message_id": str(prepared.user_message.id),
                            "provider": provider.provider_name,
                            "error_type": type(unexpected_exc).__name__,
                        },
                    )
                    _record_stream_outcome("failed")
                    yield TurnErrorEvent(
                        turn_id=handle.turn_id,
                        conversation_id=prepared.conversation_id,
                        code="inference_error",
                        message="An unexpected error occurred during AI generation.",
                        retryable=False,
                        user_message_id=prepared.user_message.id,
                        details={
                            "provider": provider.provider_name,
                            "retryable": False,
                            "user_message_id": str(prepared.user_message.id),
                        },
                        request_id=prepared.request_id,
                    )
                    return

                delta: InferenceStreamDelta = payload
                if delta.finish_reason is not None:
                    last_finish_reason = delta.finish_reason
                if delta.usage is not None:
                    last_usage = delta.usage
                if delta.text:
                    total_chars += len(delta.text)
                    if total_chars > MAX_MESSAGE_CONTENT_LENGTH:
                        await _stop_producer()
                        size_exc = InferenceResponseError(
                            provider=provider.provider_name,
                            reason="output_too_large",
                            details={"user_message_id": str(prepared.user_message.id)},
                        )
                        logger.warning(
                            "Streaming output exceeded max message length; draft discarded",
                            extra={
                                "turn_id": str(handle.turn_id),
                                "conversation_id": str(prepared.conversation_id),
                                "user_message_id": str(prepared.user_message.id),
                                "provider": provider.provider_name,
                                "chunk_count": chunk_index,
                            },
                        )
                        _record_stream_outcome("failed")
                        yield TurnErrorEvent(
                            turn_id=handle.turn_id,
                            conversation_id=prepared.conversation_id,
                            code=size_exc.error_code,
                            message=size_exc.message,
                            retryable=False,
                            user_message_id=prepared.user_message.id,
                            details=dict(size_exc.details),
                            request_id=prepared.request_id,
                        )
                        return

                    chunks.append(delta.text)
                    yield MessageDeltaEvent(
                        turn_id=handle.turn_id,
                        conversation_id=prepared.conversation_id,
                        index=chunk_index,
                        delta=delta.text,
                    )
                    chunk_index += 1

            # Cancellation vs completion race check BEFORE entering Transaction B.
            if handle.is_cancelled or await _check_disconnected():
                if not handle.is_cancelled:
                    handle.request_cancel("client_disconnected")
                reason = handle.cancel_reason or "user_cancelled"
                _record_stream_outcome("cancelled")
                if reason != "client_disconnected" and not await _check_disconnected():
                    yield TurnCancelledEvent(
                        turn_id=handle.turn_id,
                        conversation_id=prepared.conversation_id,
                        user_message_id=prepared.user_message.id,
                        reason=reason,
                        request_id=prepared.request_id,
                    )
                return

            combined_text = "".join(chunks)
            if not combined_text or not combined_text.strip():
                _record_stream_outcome("failed")
                empty_exc = InferenceResponseError(
                    provider=provider.provider_name,
                    reason="empty_or_blocked_content",
                    details={"user_message_id": str(prepared.user_message.id)},
                )
                logger.warning(
                    "Streaming inference yielded empty response; nothing persisted",
                    extra={
                        "turn_id": str(handle.turn_id),
                        "conversation_id": str(prepared.conversation_id),
                        "user_message_id": str(prepared.user_message.id),
                        "provider": provider.provider_name,
                    },
                )
                yield TurnErrorEvent(
                    turn_id=handle.turn_id,
                    conversation_id=prepared.conversation_id,
                    code=empty_exc.error_code,
                    message=empty_exc.message,
                    retryable=False,
                    user_message_id=prepared.user_message.id,
                    details=dict(empty_exc.details),
                    request_id=prepared.request_id,
                )
                return

            # Phase 3 (Short DB Tx B): Atomic persistence barrier — if cancellation won
            # (including during `await _check_disconnected()`), discard draft cleanly.
            if not handle.try_begin_persisting():
                reason = handle.cancel_reason or "user_cancelled"
                _record_stream_outcome("cancelled")
                if reason != "client_disconnected" and not await _check_disconnected():
                    yield TurnCancelledEvent(
                        turn_id=handle.turn_id,
                        conversation_id=prepared.conversation_id,
                        user_message_id=prepared.user_message.id,
                        reason=reason,
                        request_id=prepared.request_id,
                    )
                return
            latency_ms = round((time.perf_counter() - prepared.started_at) * 1000.0, 2)
            assistant_metadata = self._build_assistant_metadata(
                provider=provider.provider_name,
                model=model,
                user_message_id=prepared.user_message.id,
                finish_reason=last_finish_reason,
                latency_ms=latency_ms,
                usage=last_usage,
                streamed=True,
                agent_snapshot=prepared.agent_snapshot,
            )

            try:
                assistant_message = await self._conversation_service.append_generated_message(
                    conversation_id=prepared.conversation_id,
                    owner_id=prepared.owner_id,
                    role="assistant",
                    content=combined_text,
                    metadata=assistant_metadata,
                )
            except NexaError as exc:
                logger.warning(
                    "Post-stream persistence rejected due to conversation or user state",
                    extra={
                        "turn_id": str(handle.turn_id),
                        "conversation_id": str(prepared.conversation_id),
                        "user_message_id": str(prepared.user_message.id),
                        "error_code": exc.error_code,
                    },
                )
                details = dict(exc.details)
                details["user_message_id"] = str(prepared.user_message.id)
                _record_stream_outcome("failed")
                yield TurnErrorEvent(
                    turn_id=handle.turn_id,
                    conversation_id=prepared.conversation_id,
                    code=exc.error_code,
                    message=exc.message,
                    retryable=False,
                    user_message_id=prepared.user_message.id,
                    details=details,
                    request_id=prepared.request_id,
                )
                return
            except SQLAlchemyError as exc:
                logger.error(
                    "Database error persisting streamed assistant message",
                    extra={
                        "turn_id": str(handle.turn_id),
                        "conversation_id": str(prepared.conversation_id),
                        "user_message_id": str(prepared.user_message.id),
                        "error_type": type(exc).__name__,
                    },
                )
                _record_stream_outcome("failed")
                yield TurnErrorEvent(
                    turn_id=handle.turn_id,
                    conversation_id=prepared.conversation_id,
                    code="service_unavailable",
                    message="Database is currently unavailable.",
                    retryable=True,
                    user_message_id=prepared.user_message.id,
                    details={"user_message_id": str(prepared.user_message.id)},
                    request_id=prepared.request_id,
                )
                return

            turn_result = TurnResult(
                conversation_id=prepared.conversation_id,
                user_message=prepared.user_message,
                assistant_message=assistant_message,
                provider=provider.provider_name,
                model=model,
                finish_reason=last_finish_reason,
                usage=last_usage,
                latency_ms=latency_ms,
                agent_id=(
                    prepared.agent_snapshot.agent_id
                    if prepared.agent_snapshot is not None
                    else None
                ),
                agent_version=(
                    prepared.agent_snapshot.agent_version
                    if prepared.agent_snapshot is not None
                    else None
                ),
            )
            stream_log_extra: dict[str, Any] = {
                "turn_id": str(handle.turn_id),
                "conversation_id": str(prepared.conversation_id),
                "user_message_id": str(prepared.user_message.id),
                "assistant_message_id": str(assistant_message.id),
                "provider": provider.provider_name,
                "model": model,
                "finish_reason": last_finish_reason,
                "chunk_count": chunk_index,
                "latency_ms": latency_ms,
            }
            if prepared.agent_snapshot is not None:
                stream_log_extra["agent_id"] = str(prepared.agent_snapshot.agent_id)
                stream_log_extra["agent_version"] = prepared.agent_snapshot.agent_version
            logger.info("Streaming conversation turn completed", extra=stream_log_extra)
            _record_stream_outcome("completed")
            yield TurnCompletedEvent(
                turn_id=handle.turn_id,
                conversation_id=prepared.conversation_id,
                result=turn_result,
                request_id=prepared.request_id,
            )
        except asyncio.CancelledError:
            _record_stream_outcome("cancelled")
            if not handle.is_cancelled and not handle.is_persisting:
                handle.request_cancel("client_disconnected")
            raise
        except GeneratorExit:
            _record_stream_outcome("cancelled")
            if not handle.is_cancelled and not handle.is_persisting:
                handle.request_cancel("client_disconnected")
            raise
        except Exception:
            _record_stream_outcome("failed")
            raise
        finally:
            await _stop_producer()
            prepared.release()


__all__ = [
    "ActiveTurnGuard",
    "ActiveTurnHandle",
    "CancelReason",
    "DisconnectChecker",
    "MessageDeltaEvent",
    "PreparedStreamTurn",
    "TurnCancelledEvent",
    "TurnCompletedEvent",
    "TurnErrorEvent",
    "TurnHeartbeatEvent",
    "TurnOrchestrator",
    "TurnResult",
    "TurnStartedEvent",
    "TurnStreamEvent",
    "build_inference_messages",
]
