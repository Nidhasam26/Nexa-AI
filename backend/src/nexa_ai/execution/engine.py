"""Centralized, fail-closed ToolExecutionEngine and server handler registry.

All tool executions MUST pass through ``ToolExecutionEngine.execute()``:
1. Resolve the tool contract exclusively through ``ToolRegistry``.
2. Re-evaluate ``ToolPolicyEvaluator`` execution authorization immediately
   before execution (permissions, classification, admin guard, agent narrowing,
   explicit approval for ``REQUIRES_APPROVAL`` tools).
3. Verify ``spec.supports_execution is True`` and a server-registered async
   handler exists (fail-closed otherwise).
4. Strictly validate inputs against ``spec.input_schema`` and byte limits.
5. Enforce bounded concurrency and bounded queue capacity (fail-fast when
   saturated).
6. Run the handler under an application-level timeout and cooperative
   cancellation boundary without leaking secrets or stack traces.
7. Strictly validate handler output against ``spec.output_schema`` and byte
   limits before returning a frozen ``ToolResult``.
8. Emit a sanitized ``ToolExecutionRecord`` for observability.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import re
import time
import uuid
import weakref
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any, Final, Literal

from nexa_ai.core.exceptions import (
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from nexa_ai.execution.contracts import (
    ExecutionRecordCallback,
    ToolExecutionOutcome,
    ToolExecutionRecord,
    ToolExecutionRequest,
    ToolExecutionStatus,
    ToolHandler,
    ToolHandlerContext,
)
from nexa_ai.execution.errors import (
    DuplicateToolHandlerError,
    ToolCancelledError,
    ToolNotExecutableError,
    ToolTimeoutError,
)
from nexa_ai.tools.contracts import (
    ToolCategory,
    ToolExecutionClassification,
    ToolPublicDescriptor,
    ToolResult,
    ToolSpec,
)
from nexa_ai.tools.errors import (
    ToolApprovalRequiredError,
    ToolDisabledError,
    ToolNotFoundError,
    ToolPermissionDeniedError,
    ToolValidationError,
)
from nexa_ai.tools.policy import ToolAuthorizationContext
from nexa_ai.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

DEFAULT_MAX_CONCURRENT_EXECUTIONS: Final[int] = 8
MAX_CONCURRENT_EXECUTIONS_CEILING: Final[int] = 64
DEFAULT_MAX_QUEUED_EXECUTIONS: Final[int] = 16
MAX_QUEUED_EXECUTIONS_CEILING: Final[int] = 256

_SAFE_TOOL_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_.-]{1,79}$")
_FALLBACK_TOOL_NAME: Final[str] = "invalid.tool"
_FALLBACK_TOOL_VERSION: Final[str] = "0.0.0"


def _is_async_handler(handler: Any) -> bool:
    if not callable(handler):
        return False
    if inspect.iscoroutinefunction(handler):
        return True
    # Support callable objects whose __call__ method is async.
    return inspect.iscoroutinefunction(type(handler).__call__)


def _safe_envelope_tool_name(raw_name: str) -> str:
    if isinstance(raw_name, str) and _SAFE_TOOL_NAME_RE.match(raw_name):
        return raw_name
    return _FALLBACK_TOOL_NAME


def _consume_background_exception(task: asyncio.Task[Any]) -> None:
    """Suppress 'Task exception was never retrieved' for timed-out/cancelled tasks."""
    if task.cancelled():
        return
    with contextlib.suppress(Exception):
        task.exception()


def _shutdown_executor_quietly(executor: ThreadPoolExecutor) -> None:
    """Best-effort non-blocking cleanup for garbage-collected engine pools."""
    with contextlib.suppress(Exception):
        executor.shutdown(wait=False, cancel_futures=True)


class ToolHandlerRegistry:
    """Server-controlled mapping from registered tool names to async handlers.

    Never exposes handler callables or mutable internal dictionaries to callers
    or agent discovery surfaces.
    """

    def __init__(self, registry: ToolRegistry) -> None:
        if not isinstance(registry, ToolRegistry):
            raise ToolValidationError("registry must be a ToolRegistry instance.")
        self._registry = registry
        self._handlers: dict[str, ToolHandler] = {}

    def register_handler(self, tool_name: str, handler: ToolHandler) -> None:
        """Bind a server-side async handler to a registered executable tool."""
        spec = self._registry.get(tool_name)
        if not spec.supports_execution:
            raise ToolNotExecutableError(spec.name)
        if spec.name in self._handlers:
            raise DuplicateToolHandlerError(spec.name)
        if not _is_async_handler(handler):
            raise ToolValidationError(
                f"Handler for tool '{spec.name}' must be an async callable.",
                details={"tool_name": spec.name},
            )
        self._handlers[spec.name] = handler

    def has_handler(self, tool_name: str) -> bool:
        """Return True iff a handler is registered for ``tool_name``."""
        return isinstance(tool_name, str) and tool_name in self._handlers

    def registered_handler_names(self) -> tuple[str, ...]:
        """Return sorted tool names that have bound handlers (never callables)."""
        return tuple(sorted(self._handlers.keys()))

    def _resolve_handler(self, tool_name: str) -> ToolHandler | None:
        """Internal lookup used exclusively by ``ToolExecutionEngine``."""
        return self._handlers.get(tool_name)


class ToolExecutionEngine:
    """Centralized, fail-closed application-level tool execution engine."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        handler_registry: ToolHandlerRegistry | None = None,
        max_concurrent_executions: int = DEFAULT_MAX_CONCURRENT_EXECUTIONS,
        max_queued_executions: int = DEFAULT_MAX_QUEUED_EXECUTIONS,
        on_execution_record: ExecutionRecordCallback | None = None,
    ) -> None:
        if not isinstance(registry, ToolRegistry):
            raise ToolValidationError("registry must be a ToolRegistry instance.")
        if handler_registry is not None:
            if not isinstance(handler_registry, ToolHandlerRegistry):
                raise ToolValidationError(
                    "handler_registry must be a ToolHandlerRegistry instance."
                )
            if handler_registry._registry is not registry:
                raise ToolValidationError(
                    "handler_registry must be bound to the same ToolRegistry instance."
                )
        if (
            isinstance(max_concurrent_executions, bool)
            or not isinstance(max_concurrent_executions, int)
            or not (1 <= max_concurrent_executions <= MAX_CONCURRENT_EXECUTIONS_CEILING)
        ):
            raise ToolValidationError(
                f"max_concurrent_executions must be between 1 and "
                f"{MAX_CONCURRENT_EXECUTIONS_CEILING}.",
                details={"field": "max_concurrent_executions"},
            )
        if (
            isinstance(max_queued_executions, bool)
            or not isinstance(max_queued_executions, int)
            or not (0 <= max_queued_executions <= MAX_QUEUED_EXECUTIONS_CEILING)
        ):
            raise ToolValidationError(
                f"max_queued_executions must be between 0 and {MAX_QUEUED_EXECUTIONS_CEILING}.",
                details={"field": "max_queued_executions"},
            )
        if on_execution_record is not None and not callable(on_execution_record):
            raise ToolValidationError("on_execution_record must be callable.")

        self._registry = registry
        self._handler_registry = handler_registry or ToolHandlerRegistry(registry)
        self._max_concurrent = max_concurrent_executions
        self._max_queued = max_queued_executions
        self._on_execution_record = on_execution_record

        # Concurrency & bounded queue state (event-loop single-threaded invariants).
        self._semaphore = asyncio.Semaphore(max_concurrent_executions)
        self._active_count = 0
        self._queued_count = 0
        self._executor = ThreadPoolExecutor(
            max_workers=max_concurrent_executions,
            thread_name_prefix="nexa-tool-exec",
        )
        self._executor_closed = False
        self._finalizer = weakref.finalize(
            self,
            _shutdown_executor_quietly,
            self._executor,
        )

    def shutdown(self, *, wait: bool = False) -> None:
        """Release the bounded worker pool used for blocking tool handlers."""
        if self._executor_closed:
            return
        self._executor_closed = True
        self._executor.shutdown(wait=wait, cancel_futures=True)
        self._finalizer.detach()

    @property
    def registry(self) -> ToolRegistry:
        """Return the immutable tool contract registry backing this engine."""
        return self._registry

    @property
    def max_concurrent_executions(self) -> int:
        """Maximum simultaneously running tool executions."""
        return self._max_concurrent

    @property
    def max_queued_executions(self) -> int:
        """Maximum queued tool executions waiting for a concurrency slot."""
        return self._max_queued

    @property
    def active_executions(self) -> int:
        """Current count of actively executing tools."""
        return self._active_count

    @property
    def queued_executions(self) -> int:
        """Current count of tool executions waiting in the bounded queue."""
        return self._queued_count

    def register_handler(self, tool_name: str, handler: ToolHandler) -> None:
        """Register a server-side handler for an executable tool in the registry."""
        self._handler_registry.register_handler(tool_name, handler)

    def has_handler(self, tool_name: str) -> bool:
        """Return True iff a handler is bound for ``tool_name``."""
        return self._handler_registry.has_handler(tool_name)

    def discover_for_agent(
        self,
        context: ToolAuthorizationContext,
        *,
        category: ToolCategory | None = None,
        classification: ToolExecutionClassification | None = None,
    ) -> tuple[ToolPublicDescriptor, ...]:
        """Return safe public descriptors authorized for discovery (never handlers)."""
        return self._registry.discover_for_agent(
            context,
            category=category,
            classification=classification,
        )

    def _emit_record(self, record: ToolExecutionRecord) -> None:
        log_payload = record.to_log_dict()
        if record.status == "succeeded":
            logger.info("Tool execution succeeded", extra={"tool_execution": log_payload})
        else:
            logger.warning("Tool execution did not succeed", extra={"tool_execution": log_payload})

        if self._on_execution_record is not None:
            try:
                self._on_execution_record(record)
            except Exception:
                logger.warning(
                    "Tool execution telemetry callback failed",
                    extra={"execution_id": str(record.execution_id)},
                )

    def _finalize_failure(
        self,
        *,
        execution_id: uuid.UUID,
        spec: ToolSpec | None,
        requested_tool_name: str,
        status: ToolExecutionStatus,
        error_code: str,
        error_message: str,
        started_at: datetime,
        started_mono: float,
        request_id: str | None,
        actor_user_id: uuid.UUID | None,
        timed_out: bool = False,
        cancelled: bool = False,
    ) -> ToolExecutionOutcome:
        ended_at = datetime.now(UTC)
        duration_ms = max(0.0, (time.monotonic() - started_mono) * 1000.0)
        if spec is not None:
            result = ToolResult.failure(
                spec,
                error_code=error_code,
                error_message=error_message,
                duration_ms=duration_ms,
            )
            rec_tool_name = spec.name
            rec_tool_version: str | None = spec.version
            rec_classification: ToolExecutionClassification | None = spec.classification
        else:
            result = ToolResult(
                tool_name=_safe_envelope_tool_name(requested_tool_name),
                tool_version=_FALLBACK_TOOL_VERSION,
                ok=False,
                data=None,
                error_code=error_code,
                error_message=error_message,
                duration_ms=duration_ms,
            )
            rec_tool_name = _safe_envelope_tool_name(requested_tool_name)
            rec_tool_version = None
            rec_classification = None

        record = ToolExecutionRecord(
            execution_id=execution_id,
            tool_name=rec_tool_name,
            tool_version=rec_tool_version,
            classification=rec_classification,
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            duration_ms=duration_ms,
            error_category=error_code,
            timed_out=timed_out,
            cancelled=cancelled,
            truncated=False,
            request_id=request_id,
            actor_user_id=actor_user_id,
        )
        self._emit_record(record)
        return ToolExecutionOutcome(result=result, record=record)

    async def _acquire_slot(
        self,
        *,
        timeout_seconds: float,
        cancel_event: asyncio.Event | None,
    ) -> Literal["acquired", "rejected_capacity", "cancelled", "timed_out"]:
        """Acquire a concurrency slot under bounded queue limits without leaking permits."""
        if (self._active_count + self._queued_count) >= (self._max_concurrent + self._max_queued):
            return "rejected_capacity"

        if self._active_count < self._max_concurrent and self._queued_count == 0:
            # Fast path: slot immediately available.
            await self._semaphore.acquire()
            self._active_count += 1
            return "acquired"

        self._queued_count += 1
        acquire_task: asyncio.Task[bool] = asyncio.create_task(self._semaphore.acquire())
        cancel_task: asyncio.Task[bool] | None = (
            asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
        )
        acquired = False

        def _release_if_unclaimed(task: asyncio.Task[bool]) -> None:
            if not task.cancelled() and task.exception() is None:
                self._semaphore.release()

        try:
            wait_set: set[asyncio.Task[bool]] = {acquire_task}
            if cancel_task is not None:
                wait_set.add(cancel_task)

            done, _pending = await asyncio.wait(
                wait_set,
                timeout=timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )

            if (
                acquire_task in done
                and not acquire_task.cancelled()
                and acquire_task.exception() is None
            ):
                if cancel_event is not None and cancel_event.is_set():
                    # Leave acquired=False so finally performs the single release.
                    return "cancelled"
                acquired = True
                self._active_count += 1
                return "acquired"

            if cancel_task is not None and cancel_task in done:
                return "cancelled"

            return "timed_out"
        finally:
            try:
                if cancel_task is not None and not cancel_task.done():
                    cancel_task.cancel()
                    cancel_task.add_done_callback(_consume_background_exception)
                if not acquired:
                    if acquire_task.done():
                        _release_if_unclaimed(acquire_task)
                    else:
                        acquire_task.cancel()
                        try:
                            await acquire_task
                        except asyncio.CancelledError:
                            if acquire_task.done():
                                _release_if_unclaimed(acquire_task)
                            else:
                                acquire_task.add_done_callback(_release_if_unclaimed)
                            cur_task = asyncio.current_task()
                            if not acquire_task.cancelled() or (
                                cur_task is not None and cur_task.cancelling() > 0
                            ):
                                raise
                        else:
                            self._semaphore.release()
            finally:
                self._queued_count -= 1

    async def execute(
        self,
        request: ToolExecutionRequest,
        *,
        context: ToolAuthorizationContext,
        cancel_event: asyncio.Event | None = None,
    ) -> ToolExecutionOutcome:
        """Execute a registered tool through full authorization, validation, and limits."""
        if not isinstance(request, ToolExecutionRequest):
            raise ToolValidationError("request must be a ToolExecutionRequest instance.")
        if not isinstance(context, ToolAuthorizationContext):
            raise ToolValidationError("context must be a ToolAuthorizationContext instance.")
        if cancel_event is not None and not isinstance(cancel_event, asyncio.Event):
            raise ToolValidationError("cancel_event must be an asyncio.Event or None.")

        execution_id = uuid.uuid4()
        started_at = datetime.now(UTC)
        started_mono = time.monotonic()

        # 1. Resolve tool strictly through ToolRegistry.
        try:
            spec = self._registry.get(request.tool_name)
        except ToolNotFoundError:
            return self._finalize_failure(
                execution_id=execution_id,
                spec=None,
                requested_tool_name=request.tool_name,
                status="failed",
                error_code="tool_not_found",
                error_message="Requested tool is not registered.",
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
            )

        # 2. Re-evaluate execution policy immediately prior to execution.
        try:
            self._registry.authorize_execution(spec.name, context)
        except ToolDisabledError:
            return self._finalize_failure(
                execution_id=execution_id,
                spec=spec,
                requested_tool_name=spec.name,
                status="denied",
                error_code="tool_disabled",
                error_message=f"Tool '{spec.name}' is currently disabled or unavailable.",
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
            )
        except ToolApprovalRequiredError:
            return self._finalize_failure(
                execution_id=execution_id,
                spec=spec,
                requested_tool_name=spec.name,
                status="denied",
                error_code="tool_approval_required",
                error_message=f"Tool '{spec.name}' requires explicit approval before execution.",
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
            )
        except ToolPermissionDeniedError:
            return self._finalize_failure(
                execution_id=execution_id,
                spec=spec,
                requested_tool_name=spec.name,
                status="denied",
                error_code="tool_permission_denied",
                error_message=f"Execution of tool '{spec.name}' is not authorized.",
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
            )

        # 3. Verify supports_execution=True and registered handler (fail-closed).
        if not spec.supports_execution:
            return self._finalize_failure(
                execution_id=execution_id,
                spec=spec,
                requested_tool_name=spec.name,
                status="failed",
                error_code="tool_not_executable",
                error_message=f"Tool '{spec.name}' does not support execution.",
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
            )

        handler = self._handler_registry._resolve_handler(spec.name)
        if handler is None:
            return self._finalize_failure(
                execution_id=execution_id,
                spec=spec,
                requested_tool_name=spec.name,
                status="failed",
                error_code="tool_handler_not_found",
                error_message=f"No execution handler is available for tool '{spec.name}'.",
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
            )

        # 4. Validate inputs strictly before acquiring capacity or invoking handler.
        try:
            validated_input = spec.validate_input(request.arguments)
        except ToolValidationError as exc:
            return self._finalize_failure(
                execution_id=execution_id,
                spec=spec,
                requested_tool_name=spec.name,
                status="failed",
                error_code="tool_input_validation_error",
                error_message=exc.message,
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
            )

        # 5. Pre-flight cancellation check.
        if cancel_event is not None and cancel_event.is_set():
            return self._finalize_failure(
                execution_id=execution_id,
                spec=spec,
                requested_tool_name=spec.name,
                status="cancelled",
                error_code="tool_cancelled",
                error_message=f"Execution of tool '{spec.name}' was cancelled.",
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
                cancelled=True,
            )

        # Narrow effective timeout: request override can only reduce, never exceed spec limit.
        effective_timeout = spec.limits.timeout_seconds
        if request.timeout_override_seconds is not None:
            effective_timeout = min(effective_timeout, request.timeout_override_seconds)

        # 6. Acquire bounded concurrency slot.
        slot_state = await self._acquire_slot(
            timeout_seconds=effective_timeout,
            cancel_event=cancel_event,
        )
        if slot_state == "rejected_capacity":
            return self._finalize_failure(
                execution_id=execution_id,
                spec=spec,
                requested_tool_name=spec.name,
                status="rejected_capacity",
                error_code="tool_capacity_exceeded",
                error_message="Tool execution capacity exceeded. Please retry later.",
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
            )
        if slot_state == "cancelled":
            return self._finalize_failure(
                execution_id=execution_id,
                spec=spec,
                requested_tool_name=spec.name,
                status="cancelled",
                error_code="tool_cancelled",
                error_message=f"Execution of tool '{spec.name}' was cancelled while queued.",
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
                cancelled=True,
            )
        if slot_state == "timed_out":
            return self._finalize_failure(
                execution_id=execution_id,
                spec=spec,
                requested_tool_name=spec.name,
                status="timed_out",
                error_code="tool_timeout",
                error_message=f"Tool '{spec.name}' timed out waiting for an execution slot.",
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
                timed_out=True,
            )

        # 7. Run handler under timeout & cooperative cancellation boundary.
        handler_cancel_event = asyncio.Event()
        handler_ctx = ToolHandlerContext(
            execution_id=execution_id,
            tool_name=spec.name,
            tool_version=spec.version,
            classification=spec.classification,
            actor_user_id=context.actor_user_id,
            is_admin=context.is_admin,
            request_id=request.request_id,
            timeout_seconds=effective_timeout,
            cancel_event=handler_cancel_event,
            _executor=None if self._executor_closed else self._executor,
        )

        # Compute remaining timeout budget after any queue wait.
        elapsed_so_far = time.monotonic() - started_mono
        remaining_timeout = effective_timeout - elapsed_so_far

        raw_output: Any = None
        bridge_task: asyncio.Task[None] | None = None
        handler_task: asyncio.Task[Mapping[str, Any]] | None = None

        try:
            if remaining_timeout <= 0.0:
                return self._finalize_failure(
                    execution_id=execution_id,
                    spec=spec,
                    requested_tool_name=spec.name,
                    status="timed_out",
                    error_code="tool_timeout",
                    error_message=(
                        f"Tool '{spec.name}' exceeded its execution timeout of "
                        f"{effective_timeout:.2f}s while waiting for an execution slot."
                    ),
                    started_at=started_at,
                    started_mono=started_mono,
                    request_id=request.request_id,
                    actor_user_id=context.actor_user_id,
                    timed_out=True,
                )

            if cancel_event is not None:
                async def _bridge_cancel(
                    src: asyncio.Event,
                    dst: asyncio.Event,
                ) -> None:
                    await src.wait()
                    dst.set()

                bridge_task = asyncio.create_task(
                    _bridge_cancel(cancel_event, handler_cancel_event)
                )

            handler_task = asyncio.create_task(handler(validated_input, handler_ctx))
            cancel_wait_task = asyncio.create_task(handler_cancel_event.wait())
            try:
                done, _pending = await asyncio.wait(
                    {handler_task, cancel_wait_task},
                    timeout=remaining_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                if not cancel_wait_task.done():
                    cancel_wait_task.cancel()
                    cancel_wait_task.add_done_callback(_consume_background_exception)

            if handler_task not in done:
                handler_cancel_event.set()
                handler_task.cancel()
                handler_task.add_done_callback(_consume_background_exception)

                if cancel_event is not None and cancel_event.is_set():
                    return self._finalize_failure(
                        execution_id=execution_id,
                        spec=spec,
                        requested_tool_name=spec.name,
                        status="cancelled",
                        error_code="tool_cancelled",
                        error_message=f"Execution of tool '{spec.name}' was cancelled.",
                        started_at=started_at,
                        started_mono=started_mono,
                        request_id=request.request_id,
                        actor_user_id=context.actor_user_id,
                        cancelled=True,
                    )
                return self._finalize_failure(
                    execution_id=execution_id,
                    spec=spec,
                    requested_tool_name=spec.name,
                    status="timed_out",
                    error_code="tool_timeout",
                    error_message=(
                        f"Tool '{spec.name}' exceeded its execution timeout of "
                        f"{effective_timeout:.2f}s."
                    ),
                    started_at=started_at,
                    started_mono=started_mono,
                    request_id=request.request_id,
                    actor_user_id=context.actor_user_id,
                    timed_out=True,
                )

            try:
                raw_output = handler_task.result()
            except asyncio.CancelledError:
                if cancel_event is not None and cancel_event.is_set():
                    return self._finalize_failure(
                        execution_id=execution_id,
                        spec=spec,
                        requested_tool_name=spec.name,
                        status="cancelled",
                        error_code="tool_cancelled",
                        error_message=f"Execution of tool '{spec.name}' was cancelled.",
                        started_at=started_at,
                        started_mono=started_mono,
                        request_id=request.request_id,
                        actor_user_id=context.actor_user_id,
                        cancelled=True,
                    )
                raise
            except ToolCancelledError:
                return self._finalize_failure(
                    execution_id=execution_id,
                    spec=spec,
                    requested_tool_name=spec.name,
                    status="cancelled",
                    error_code="tool_cancelled",
                    error_message=f"Execution of tool '{spec.name}' was cancelled.",
                    started_at=started_at,
                    started_mono=started_mono,
                    request_id=request.request_id,
                    actor_user_id=context.actor_user_id,
                    cancelled=True,
                )
            except ToolTimeoutError:
                return self._finalize_failure(
                    execution_id=execution_id,
                    spec=spec,
                    requested_tool_name=spec.name,
                    status="timed_out",
                    error_code="tool_timeout",
                    error_message=(
                        f"Tool '{spec.name}' exceeded its execution timeout of "
                        f"{effective_timeout:.2f}s."
                    ),
                    started_at=started_at,
                    started_mono=started_mono,
                    request_id=request.request_id,
                    actor_user_id=context.actor_user_id,
                    timed_out=True,
                )
            except ToolDisabledError:
                return self._finalize_failure(
                    execution_id=execution_id,
                    spec=spec,
                    requested_tool_name=spec.name,
                    status="denied",
                    error_code="tool_disabled",
                    error_message=f"Tool '{spec.name}' is currently disabled or unavailable.",
                    started_at=started_at,
                    started_mono=started_mono,
                    request_id=request.request_id,
                    actor_user_id=context.actor_user_id,
                )
            except NotFoundError:
                return self._finalize_failure(
                    execution_id=execution_id,
                    spec=spec,
                    requested_tool_name=spec.name,
                    status="failed",
                    error_code="tool_record_not_found",
                    error_message="Requested resource was not found.",
                    started_at=started_at,
                    started_mono=started_mono,
                    request_id=request.request_id,
                    actor_user_id=context.actor_user_id,
                )
            except PermissionDeniedError:
                return self._finalize_failure(
                    execution_id=execution_id,
                    spec=spec,
                    requested_tool_name=spec.name,
                    status="denied",
                    error_code="tool_permission_denied",
                    error_message="Access to the requested resource was denied.",
                    started_at=started_at,
                    started_mono=started_mono,
                    request_id=request.request_id,
                    actor_user_id=context.actor_user_id,
                )
            except ValidationError:
                return self._finalize_failure(
                    execution_id=execution_id,
                    spec=spec,
                    requested_tool_name=spec.name,
                    status="failed",
                    error_code="tool_validation_error",
                    error_message="Tool execution rejected invalid parameters.",
                    started_at=started_at,
                    started_mono=started_mono,
                    request_id=request.request_id,
                    actor_user_id=context.actor_user_id,
                )
            except Exception as exc:
                # Never expose raw exception messages, credentials, or stack traces.
                logger.warning(
                    "Tool handler raised unexpected error",
                    extra={
                        "execution_id": str(execution_id),
                        "tool_name": spec.name,
                        "exception_type": type(exc).__name__,
                    },
                )
                return self._finalize_failure(
                    execution_id=execution_id,
                    spec=spec,
                    requested_tool_name=spec.name,
                    status="failed",
                    error_code="tool_execution_error",
                    error_message="Tool execution failed due to an internal error.",
                    started_at=started_at,
                    started_mono=started_mono,
                    request_id=request.request_id,
                    actor_user_id=context.actor_user_id,
                )
        finally:
            try:
                if handler_task is not None and not handler_task.done():
                    handler_cancel_event.set()
                    handler_task.cancel()
                    handler_task.add_done_callback(_consume_background_exception)
                if bridge_task is not None and not bridge_task.done():
                    bridge_task.cancel()
                    bridge_task.add_done_callback(_consume_background_exception)
            finally:
                self._active_count -= 1
                self._semaphore.release()

        # 8. Strictly validate output against spec.output_schema and max_output_bytes.
        ended_at = datetime.now(UTC)
        duration_ms = max(0.0, (time.monotonic() - started_mono) * 1000.0)
        if not isinstance(raw_output, Mapping):
            return self._finalize_failure(
                execution_id=execution_id,
                spec=spec,
                requested_tool_name=spec.name,
                status="failed",
                error_code="tool_output_validation_error",
                error_message="Tool output failed contract validation.",
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
            )

        truncated_flag = raw_output.get("truncated")
        is_truncated = truncated_flag if isinstance(truncated_flag, bool) else False

        try:
            result = ToolResult.success(
                spec,
                raw_output,
                duration_ms=duration_ms,
                truncated=is_truncated,
            )
        except ToolValidationError:
            logger.warning(
                "Tool output failed contract validation",
                extra={"execution_id": str(execution_id), "tool_name": spec.name},
            )
            return self._finalize_failure(
                execution_id=execution_id,
                spec=spec,
                requested_tool_name=spec.name,
                status="failed",
                error_code="tool_output_validation_error",
                error_message="Tool output failed contract validation.",
                started_at=started_at,
                started_mono=started_mono,
                request_id=request.request_id,
                actor_user_id=context.actor_user_id,
            )

        record = ToolExecutionRecord(
            execution_id=execution_id,
            tool_name=spec.name,
            tool_version=spec.version,
            classification=spec.classification,
            status="succeeded",
            started_at=started_at,
            ended_at=ended_at,
            duration_ms=duration_ms,
            error_category=None,
            timed_out=False,
            cancelled=False,
            truncated=is_truncated,
            request_id=request.request_id,
            actor_user_id=context.actor_user_id,
        )
        self._emit_record(record)
        return ToolExecutionOutcome(result=result, record=record)
