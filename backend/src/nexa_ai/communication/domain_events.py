"""Privacy-safe domain events for Nexa-AI conversations and messages.

Events contain identifiers, lifecycle states, roles, and sequence numbers only —
never raw message content or user-entered titles.
"""

import uuid
from dataclasses import dataclass
from typing import ClassVar

from nexa_ai.communication.models import MessageRole
from nexa_ai.core.events import BaseEvent


@dataclass(frozen=True, slots=True, kw_only=True)
class ConversationCreatedEvent(BaseEvent):
    """Emitted after a new ``Conversation`` has been committed."""

    event_type: ClassVar[str] = "communication.conversation.created"

    conversation_id: uuid.UUID
    owner_id: uuid.UUID


@dataclass(frozen=True, slots=True, kw_only=True)
class ConversationArchivedEvent(BaseEvent):
    """Emitted after a ``Conversation`` transitions to ``archived``."""

    event_type: ClassVar[str] = "communication.conversation.archived"

    conversation_id: uuid.UUID
    owner_id: uuid.UUID


@dataclass(frozen=True, slots=True, kw_only=True)
class ConversationUnarchivedEvent(BaseEvent):
    """Emitted after an archived ``Conversation`` transitions back to ``active``."""

    event_type: ClassVar[str] = "communication.conversation.unarchived"

    conversation_id: uuid.UUID
    owner_id: uuid.UUID


@dataclass(frozen=True, slots=True, kw_only=True)
class ConversationDeletedEvent(BaseEvent):
    """Emitted after a ``Conversation`` is soft-deleted."""

    event_type: ClassVar[str] = "communication.conversation.deleted"

    conversation_id: uuid.UUID
    owner_id: uuid.UUID


@dataclass(frozen=True, slots=True, kw_only=True)
class MessageCreatedEvent(BaseEvent):
    """Emitted after a ``Message`` has been committed to a conversation."""

    event_type: ClassVar[str] = "communication.message.created"

    message_id: uuid.UUID
    conversation_id: uuid.UUID
    owner_id: uuid.UUID
    role: MessageRole
    sequence_number: int


__all__ = [
    "ConversationArchivedEvent",
    "ConversationCreatedEvent",
    "ConversationDeletedEvent",
    "ConversationUnarchivedEvent",
    "MessageCreatedEvent",
]
