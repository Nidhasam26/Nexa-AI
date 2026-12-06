"""Communication foundation module for Nexa-AI.

Active Phase 1.6 scope: typed in-process asynchronous event dispatcher,
bounded background task supervisor, and deterministic application lifecycle
coordination without external brokers or global mutable state.
Deferred to future phases: conversational session state, WebSockets, and
real-time streaming delivery.
"""

from nexa_ai.communication.domain_events import (
    ConversationArchivedEvent,
    ConversationCreatedEvent,
    ConversationDeletedEvent,
    ConversationUnarchivedEvent,
    MessageCreatedEvent,
)
from nexa_ai.communication.events import (
    BaseEvent,
    DispatchResult,
    EventDispatcher,
    EventHandler,
    EventPublisher,
    HandlerFailure,
    Subscription,
)
from nexa_ai.communication.lifecycle import ApplicationLifecycle, LifecycleState
from nexa_ai.communication.models import (
    CONVERSATION_STATUS_VALUES,
    MESSAGE_ROLE_VALUES,
    Conversation,
    ConversationStatus,
    Message,
    MessageRole,
)
from nexa_ai.communication.repositories import ConversationRepository, MessageRepository
from nexa_ai.communication.services import ConversationService, InternalMessageRole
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
    "CONVERSATION_STATUS_VALUES",
    "MESSAGE_ROLE_VALUES",
    "ApplicationLifecycle",
    "BackgroundTaskManager",
    "BaseEvent",
    "Conversation",
    "ConversationArchivedEvent",
    "ConversationCreatedEvent",
    "ConversationDeletedEvent",
    "ConversationRepository",
    "ConversationService",
    "ConversationStatus",
    "ConversationUnarchivedEvent",
    "DispatchResult",
    "EventDispatcher",
    "EventHandler",
    "EventPublisher",
    "HandlerFailure",
    "InternalMessageRole",
    "LifecycleState",
    "ManagedTask",
    "Message",
    "MessageCreatedEvent",
    "MessageRole",
    "MessageRepository",
    "Subscription",
    "TaskFailureRecord",
    "TaskLimitExceededError",
    "TaskManagerError",
    "TaskManagerState",
    "TaskManagerStateError",
    "TaskShutdownReport",
]
