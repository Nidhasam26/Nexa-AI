# Nexa-AI Communication Foundation Architecture

## Overview

Phase 1.6 establishes Nexa-AI's internal communication and application lifecycle foundation inside `backend/src/nexa_ai/communication/` with zero external brokers and zero global mutable state:

- [backend/src/nexa_ai/communication/events.py](../../backend/src/nexa_ai/communication/events.py) — `BaseEvent`, `EventDispatcher`, `Subscription`, `DispatchResult`, `HandlerFailure`.
- [backend/src/nexa_ai/communication/tasks.py](../../backend/src/nexa_ai/communication/tasks.py) — `BackgroundTaskManager`, `ManagedTask`, `TaskFailureRecord`, `TaskShutdownReport`, `TaskLimitExceededError`, `TaskManagerStateError`.
- [backend/src/nexa_ai/communication/lifecycle.py](../../backend/src/nexa_ai/communication/lifecycle.py) — `ApplicationLifecycle` coordinating startup and reverse-order cleanup inside FastAPI's `lifespan`.

> **Scope Note**: Phase 1.6 provides in-process event decoupling, supervised background tasks, and deterministic application lifecycle management. Conversational sessions, WebSockets, real-time frontend streaming, external brokers (Redis/Kafka/RabbitMQ), and distributed workers are intentionally deferred to later phases.

---

## Core Design Principles

1. **No Global Mutable State**: `EventDispatcher`, `BackgroundTaskManager`, and `ApplicationLifecycle` are instantiated per application inside `create_app()`, stored on `application.state`, and exposed to routes via FastAPI dependencies (`get_event_dispatcher`, `get_task_manager`).
2. **Typed Event Contracts**: Domain modules define frozen dataclasses inheriting `BaseEvent` (which automatically attaches `event_id`, UTC `occurred_at`, and the active request `correlation_id` from `request_id_var`).
3. **Deterministic, Observable Dispatch**:
   - Handlers execute sequentially in registration order by default (`concurrent=False`), or in parallel when `concurrent=True`.
   - Handler exceptions are always logged (`logger.exception`) and returned in `DispatchResult.failures` (or raised when `fail_fast=True`) — never silently swallowed.
   - `asyncio.CancelledError` always propagates; in concurrent dispatch, cancelling any handler (or the dispatch call) cancels and settles remaining sibling handlers before re-raising so no orphaned handler tasks remain.
4. **Bounded Background Tasks**:
   - `BackgroundTaskManager` enforces `NEXA_MAX_BACKGROUND_TASKS` (default `16`), preventing unbounded task spawning on memory-constrained hosts (~3.77 GB Docker RAM).
   - Rejected submissions and pre-start cancellations close coroutines cleanly and release concurrency slots immediately so neither slots nor coroutine warnings leak.
   - Unhandled task exceptions are logged (subject to `SecretRedactionFilter`) and recorded in a bounded `recent_failures` history.
   - `shutdown()` is serialized via an internal lock, bounds both graceful draining and cancellation cleanup, logs/reports unresponsive tasks (`unresponsive_count`) rather than silently dropping them, and remains safe when called repeatedly.
5. **Deterministic Lifespan Order**:
   - **Startup**: `BackgroundTaskManager.start()` → non-fatal PostgreSQL verification. If an unexpected startup error occurs, already-started resources are rolled back in reverse order and state transitions to `"failed"` so startup can be safely retried.
   - **Shutdown**: Drain/cancel `BackgroundTaskManager` (while the DB pool is still open) → clear `EventDispatcher` subscriptions → dispose `DatabaseManager` pool. Each step is isolated so database disposal and state transition to `"stopped"` always execute even if individual steps fail; multiple failures surface via `ExceptionGroup`. Both `startup()` and `shutdown()` are idempotent.

---

## Publishing & Consuming Events in Future Modules

Modules communicate indirectly through typed event contracts without importing sibling module internals:

```python
from dataclasses import dataclass
from typing import ClassVar

from nexa_ai.communication import BaseEvent, EventDispatcher


@dataclass(frozen=True, slots=True, kw_only=True)
class ExampleCompletedEvent(BaseEvent):
    event_type: ClassVar[str] = "example.completed"
    record_id: str


async def on_example_completed(event: ExampleCompletedEvent) -> None:
    ...


def register_handlers(dispatcher: EventDispatcher) -> None:
    dispatcher.subscribe(ExampleCompletedEvent, on_example_completed)
```

Publishing from a service or route receiving `dispatcher` via dependency injection:

```python
result = await dispatcher.publish(
    ExampleCompletedEvent(record_id="abc", source="example_module")
)
```
