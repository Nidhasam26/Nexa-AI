"""Shared typed internal event contracts and publisher protocol.

Placed in ``nexa_ai.core`` so all domain modules (such as ``security`` and
``communication``) can define and publish typed events without creating
cross-module circular dependencies.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, ClassVar, Protocol, runtime_checkable

from nexa_ai.core.logging import request_id_var


def _utc_now() -> datetime:
    return datetime.now(tz=UTC)


def _current_correlation_id() -> str | None:
    return request_id_var.get()


@dataclass(frozen=True, slots=True, kw_only=True)
class BaseEvent:
    """Base contract for all typed internal Nexa-AI events."""

    event_type: ClassVar[str] = "base_event"

    event_id: uuid.UUID = field(default_factory=uuid.uuid4)
    occurred_at: datetime = field(default_factory=_utc_now)
    correlation_id: str | None = field(default_factory=_current_correlation_id)
    source: str = "nexa_ai"

    @property
    def name(self) -> str:
        """Return the symbolic event type name."""
        return self.event_type


type EventHandler[EventT: BaseEvent] = Callable[[EventT], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class HandlerFailure:
    """Observable record of a handler exception raised during event dispatch."""

    handler_name: str
    error_type: str
    error: Exception


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """Deterministic summary of an event dispatch cycle."""

    event_id: uuid.UUID
    event_type: str
    handlers_invoked: int
    succeeded: int
    failures: tuple[HandlerFailure, ...]

    @property
    def has_failures(self) -> bool:
        """Return True when one or more handlers failed."""
        return len(self.failures) > 0


@dataclass(frozen=True, slots=True)
class Subscription:
    """Handle returned by ``EventDispatcher.subscribe`` to unregister cleanly."""

    event_type: type[BaseEvent]
    handler: EventHandler[Any]
    _unsubscribe_fn: Callable[[], bool]

    def unsubscribe(self) -> bool:
        """Remove this handler subscription; returns True if it was active."""
        return self._unsubscribe_fn()


@runtime_checkable
class EventPublisher(Protocol):
    """Protocol satisfied by in-process or future event dispatchers."""

    async def publish(
        self,
        event: BaseEvent,
        *,
        fail_fast: bool = False,
        concurrent: bool = False,
    ) -> DispatchResult:
        """Publish ``event`` to subscribed handlers and return a dispatch summary."""
        ...


__all__ = [
    "BaseEvent",
    "DispatchResult",
    "EventHandler",
    "EventPublisher",
    "HandlerFailure",
    "Subscription",
]
