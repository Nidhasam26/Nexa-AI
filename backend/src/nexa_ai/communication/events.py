"""Typed in-process asynchronous event dispatcher.

Avoids global mutable state: each application instance owns its own
``EventDispatcher`` wired via FastAPI state and dependency injection.
Shared event contract types are defined in ``nexa_ai.core.events`` and
re-exported here for backward compatibility.
"""

import asyncio
import logging
from typing import Any

from nexa_ai.core.events import (
    BaseEvent,
    DispatchResult,
    EventHandler,
    EventPublisher,
    HandlerFailure,
    Subscription,
)

logger = logging.getLogger("nexa_ai.communication.events")


def _handler_display_name(handler: EventHandler[Any]) -> str:
    return getattr(handler, "__qualname__", repr(handler))


class EventDispatcher:
    """Instance-scoped asynchronous in-process event dispatcher."""

    def __init__(self) -> None:
        self._handlers: dict[type[BaseEvent], list[EventHandler[Any]]] = {}

    def subscribe[EventT: BaseEvent](
        self,
        event_type: type[EventT],
        handler: EventHandler[EventT],
    ) -> Subscription:
        """Register an async handler for ``event_type`` without duplicating entries."""
        if not issubclass(event_type, BaseEvent):
            raise TypeError(
                f"Event type must inherit from BaseEvent, got {event_type!r}."
            )
        handlers = self._handlers.setdefault(event_type, [])
        if handler not in handlers:
            handlers.append(handler)
        return Subscription(
            event_type=event_type,
            handler=handler,
            _unsubscribe_fn=lambda: self.unsubscribe(event_type, handler),
        )

    def unsubscribe[EventT: BaseEvent](
        self,
        event_type: type[EventT],
        handler: EventHandler[EventT],
    ) -> bool:
        """Unregister ``handler`` from ``event_type``; returns True if removed."""
        handlers = self._handlers.get(event_type)
        if not handlers or handler not in handlers:
            return False
        handlers.remove(handler)
        if not handlers:
            self._handlers.pop(event_type, None)
        return True

    def handler_count(self, event_type: type[BaseEvent] | None = None) -> int:
        """Return registered handler count for one event type or across all types."""
        if event_type is not None:
            return len(self._handlers.get(event_type, ()))
        return sum(len(handlers) for handlers in self._handlers.values())

    def clear(self) -> None:
        """Remove all registered event subscriptions."""
        self._handlers.clear()

    async def _invoke_handler(
        self,
        event: BaseEvent,
        handler: EventHandler[Any],
    ) -> HandlerFailure | None:
        handler_name = _handler_display_name(handler)
        try:
            await handler(event)
            return None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception(
                "Event handler failed",
                extra={
                    "event_type": event.name,
                    "event_id": str(event.event_id),
                    "handler": handler_name,
                    "error_type": type(exc).__name__,
                },
            )
            return HandlerFailure(
                handler_name=handler_name,
                error_type=type(exc).__name__,
                error=exc,
            )

    async def publish(
        self,
        event: BaseEvent,
        *,
        fail_fast: bool = False,
        concurrent: bool = False,
    ) -> DispatchResult:
        """Dispatch ``event`` to all handlers registered for its exact event class.

        By default, handlers run sequentially in deterministic registration order.
        Handler failures are always logged and returned in ``DispatchResult.failures``
        (never silently hidden). When ``fail_fast=True``, exceptions propagate.
        When ``concurrent=True``, cancellation of any handler or the dispatch call
        cancels and settles remaining sibling handlers before propagating
        ``asyncio.CancelledError``.
        """
        handlers = tuple(self._handlers.get(type(event), ()))
        if not handlers:
            return DispatchResult(
                event_id=event.event_id,
                event_type=event.name,
                handlers_invoked=0,
                succeeded=0,
                failures=(),
            )

        failures: list[HandlerFailure] = []
        invoked = 0

        if concurrent:
            tasks = [
                asyncio.create_task(self._invoke_handler(event, handler))
                for handler in handlers
            ]
            try:
                results = await asyncio.gather(*tasks)
            except BaseException:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
            invoked = len(handlers)
            failures = [failure for failure in results if failure is not None]
            if fail_fast and failures:
                raise ExceptionGroup(
                    f"{len(failures)} handler(s) failed while dispatching '{event.name}'.",
                    [failure.error for failure in failures],
                )
        else:
            for handler in handlers:
                invoked += 1
                failure = await self._invoke_handler(event, handler)
                if failure is not None:
                    failures.append(failure)
                    if fail_fast:
                        raise failure.error

        return DispatchResult(
            event_id=event.event_id,
            event_type=event.name,
            handlers_invoked=invoked,
            succeeded=invoked - len(failures),
            failures=tuple(failures),
        )


__all__ = [
    "BaseEvent",
    "DispatchResult",
    "EventDispatcher",
    "EventHandler",
    "EventPublisher",
    "HandlerFailure",
    "Subscription",
]
