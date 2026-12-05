"""Communication foundation module for Nexa-AI.

Active Phase 1.6 scope: typed in-process asynchronous event dispatcher,
bounded background task supervisor, and deterministic application lifecycle
coordination without external brokers or global mutable state.
Deferred to future phases: conversational session state, WebSockets, and
real-time streaming delivery.
"""

from nexa_ai.communication.events import (
    BaseEvent,
    DispatchResult,
    EventDispatcher,
    EventHandler,
    HandlerFailure,
    Subscription,
)
from nexa_ai.communication.lifecycle import ApplicationLifecycle, LifecycleState
from nexa_ai.communication.tasks import (
    BackgroundTaskManager,
    ManagedTask,
    TaskFailureRecord,
    TaskLimitExceededError,
    TaskManagerError,
    TaskManagerState,
    TaskManagerStateError,
    TaskShutdownReport,
)

MODULE_STATUS = "active"

__all__ = [
    "MODULE_STATUS",
    "ApplicationLifecycle",
    "BackgroundTaskManager",
    "BaseEvent",
    "DispatchResult",
    "EventDispatcher",
    "EventHandler",
    "HandlerFailure",
    "LifecycleState",
    "ManagedTask",
    "Subscription",
    "TaskFailureRecord",
    "TaskLimitExceededError",
    "TaskManagerError",
    "TaskManagerState",
    "TaskManagerStateError",
    "TaskShutdownReport",
]
