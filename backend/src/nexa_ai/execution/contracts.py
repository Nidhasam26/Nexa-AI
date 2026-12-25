"""Immutable contracts for controlled tool execution and observability.

Execution Boundary Note:
    Python ``asyncio`` timeouts, cooperative cancellation events, and worker
    threads provide an **application-level execution boundary** (strict schema
    validation, fail-closed authorization, bounded concurrency/queueing,
    read-only service delegation, and sanitized result envelopes). They do NOT
    constitute a hardened OS-level process or container sandbox: a Python
    timeout cannot forcibly terminate a blocked OS thread until the underlying
    operation yields or observes ``ctx.is_cancelled()``.
"""

from __future__ import annotations

import asyncio
import functools
import math
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal, Protocol, TypeVar, runtime_checkable

from nexa_ai.execution.errors import ToolCancelledError
from nexa_ai.tools.contracts import (
    MAX_TIMEOUT_SECONDS_CEILING,
    MIN_TIMEOUT_SECONDS,
    ToolExecutionClassification,
    ToolResult,
)
from nexa_ai.tools.errors import ToolValidationError

_T = TypeVar("_T")

ToolExecutionStatus = Literal[
    "succeeded",
    "failed",
    "denied",
    "timed_out",
    "cancelled",
    "rejected_capacity",
]

TOOL_EXECUTION_STATUS_VALUES: Final[tuple[ToolExecutionStatus, ...]] = (
    "succeeded",
    "failed",
    "denied",
    "timed_out",
    "cancelled",
    "rejected_capacity",
)

MAX_REQUEST_ID_LENGTH: Final[int] = 128


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


@dataclass(frozen=True, slots=True)
class ToolExecutionRequest:
    """Validated request to execute a registered NEXA-AI tool.

    ``timeout_override_seconds`` can only *narrow* the tool's configured
    ``ToolExecutionLimits.timeout_seconds`` ceiling; it can never extend it.
    """

    tool_name: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    request_id: str | None = None
    timeout_override_seconds: float | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.tool_name, str)
            or not self.tool_name.strip()
            or len(self.tool_name) > 128
            or _has_control_chars(self.tool_name)
        ):
            raise ToolValidationError(
                "tool_name must be a non-empty string without control characters.",
                details={"field": "tool_name"},
            )
        if not isinstance(self.arguments, Mapping):
            raise ToolValidationError(
                "arguments must be a mapping.",
                details={"field": "arguments"},
            )
        if self.request_id is not None and (
            not isinstance(self.request_id, str)
            or not self.request_id.strip()
            or len(self.request_id) > MAX_REQUEST_ID_LENGTH
            or _has_control_chars(self.request_id)
        ):
            raise ToolValidationError(
                f"request_id must be a non-empty string up to {MAX_REQUEST_ID_LENGTH} chars.",
                details={"field": "request_id"},
            )
        if self.timeout_override_seconds is not None:
            if (
                isinstance(self.timeout_override_seconds, bool)
                or not isinstance(self.timeout_override_seconds, (int, float))
                or not math.isfinite(self.timeout_override_seconds)
                or not (
                    MIN_TIMEOUT_SECONDS
                    <= self.timeout_override_seconds
                    <= MAX_TIMEOUT_SECONDS_CEILING
                )
            ):
                raise ToolValidationError(
                    f"timeout_override_seconds must be between {MIN_TIMEOUT_SECONDS} and "
                    f"{MAX_TIMEOUT_SECONDS_CEILING}.",
                    details={"field": "timeout_override_seconds"},
                )
            object.__setattr__(
                self,
                "timeout_override_seconds",
                float(self.timeout_override_seconds),
            )


@dataclass(frozen=True, slots=True)
class ToolHandlerContext:
    """Scoped runtime context passed to a registered tool handler.

    Exposes only caller identity, effective timeout, and cooperative
    cancellation primitives. Never exposes internal registries or other tenants.
    """

    execution_id: uuid.UUID
    tool_name: str
    tool_version: str
    classification: ToolExecutionClassification
    actor_user_id: uuid.UUID | None
    is_admin: bool
    request_id: str | None
    timeout_seconds: float
    cancel_event: asyncio.Event
    _executor: ThreadPoolExecutor | None = field(default=None, repr=False, compare=False)

    def is_cancelled(self) -> bool:
        """Return True once cancellation or timeout has been signalled."""
        return self.cancel_event.is_set()

    async def run_blocking(
        self,
        func: Callable[..., _T],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> _T:
        """Execute a synchronous callable inside the engine's bounded worker pool.

        Checks ``is_cancelled()`` before scheduling so queued work does not
        start after timeout or cancellation.
        """
        if self.is_cancelled():
            raise ToolCancelledError(self.tool_name)
        call = functools.partial(func, *args, **kwargs)
        if self._executor is None:
            return await asyncio.to_thread(call)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, call)


@runtime_checkable
class ToolHandler(Protocol):
    """Typed asynchronous handler contract for an executable tool."""

    async def __call__(
        self,
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        """Execute the tool with validated immutable input and return an output mapping."""
        ...


@dataclass(frozen=True, slots=True)
class ToolExecutionRecord:
    """Sanitized observability record for a single tool execution attempt.

    Intentionally excludes raw tool inputs, raw outputs, credentials, and stack
    traces so it can be logged or forwarded to telemetry safely.
    """

    execution_id: uuid.UUID
    tool_name: str
    tool_version: str | None
    classification: ToolExecutionClassification | None
    status: ToolExecutionStatus
    started_at: datetime
    ended_at: datetime
    duration_ms: float
    error_category: str | None = None
    timed_out: bool = False
    cancelled: bool = False
    truncated: bool = False
    request_id: str | None = None
    actor_user_id: uuid.UUID | None = None

    def to_log_dict(self) -> dict[str, Any]:
        """Return a safe structured dictionary suitable for application logging."""
        return {
            "execution_id": str(self.execution_id),
            "tool_name": self.tool_name,
            "tool_version": self.tool_version,
            "classification": self.classification.value if self.classification else None,
            "status": self.status,
            "started_at": self.started_at.isoformat(),
            "ended_at": self.ended_at.isoformat(),
            "duration_ms": round(self.duration_ms, 3),
            "error_category": self.error_category,
            "timed_out": self.timed_out,
            "cancelled": self.cancelled,
            "truncated": self.truncated,
            "request_id": self.request_id,
            "actor_user_id": str(self.actor_user_id) if self.actor_user_id else None,
        }


@dataclass(frozen=True, slots=True)
class ToolExecutionOutcome:
    """Combined structured tool result and sanitized execution telemetry record."""

    result: ToolResult
    record: ToolExecutionRecord


ExecutionRecordCallback = Callable[[ToolExecutionRecord], None]
