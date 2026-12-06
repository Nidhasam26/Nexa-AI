"""Shared Pydantic v2 request/response DTOs for Nexa-AI API v1 domain endpoints."""

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field

from nexa_ai.communication.models import (
    Conversation,
    ConversationStatus,
    Message,
    MessageRole,
)
from nexa_ai.communication.services import (
    DEFAULT_CONVERSATION_TITLE,
    MAX_CONVERSATION_TITLE_LENGTH,
    MAX_MESSAGE_CONTENT_LENGTH,
)
from nexa_ai.core.repository import Page
from nexa_ai.security.models import User, UserStatus


class PageResponse[ItemT](BaseModel):
    """Standardized bounded pagination response envelope."""

    items: list[ItemT]
    total: int
    limit: int
    offset: int
    has_more: bool

    @classmethod
    def from_page(
        cls,
        page: Page[Any],
        mapper: Callable[[Any], ItemT],
    ) -> "PageResponse[ItemT]":
        """Convert a domain ``Page`` into a serialized ``PageResponse``."""
        return cls(
            items=[mapper(item) for item in page.items],
            total=page.total,
            limit=page.limit,
            offset=page.offset,
            has_more=page.has_more,
        )


# ------------------------------------------------------------------------------
# User DTOs
# ------------------------------------------------------------------------------


class RegisterUserRequest(BaseModel):
    """Request payload for registering a new active user."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    display_name: str = Field(min_length=1, max_length=120)


class UpdateUserProfileRequest(BaseModel):
    """Request payload for updating the current user's display name only."""

    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=120)


class UserResponse(BaseModel):
    """Public profile DTO for a user (excludes internal or sensitive fields)."""

    id: uuid.UUID
    email: str
    display_name: str
    status: UserStatus
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, user: User) -> "UserResponse":
        """Build a ``UserResponse`` from a ``User`` ORM instance."""
        return cls(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            status=cast(UserStatus, user.status),
            created_at=user.created_at,
            updated_at=user.updated_at,
        )


# ------------------------------------------------------------------------------
# Conversation & Message DTOs
# ------------------------------------------------------------------------------


class CreateConversationRequest(BaseModel):
    """Request payload for creating an owned conversation."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        default=DEFAULT_CONVERSATION_TITLE,
        min_length=1,
        max_length=MAX_CONVERSATION_TITLE_LENGTH,
    )
    metadata: dict[str, Any] | None = None


class UpdateConversationTitleRequest(BaseModel):
    """Request payload for renaming an owned conversation."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=MAX_CONVERSATION_TITLE_LENGTH)


class ConversationResponse(BaseModel):
    """Public DTO representing an owner-scoped conversation."""

    id: uuid.UUID
    owner_id: uuid.UUID
    title: str
    status: ConversationStatus
    last_message_at: datetime | None
    metadata: dict[str, Any]
    archived_at: datetime | None
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, conversation: Conversation) -> "ConversationResponse":
        """Build a ``ConversationResponse`` from a ``Conversation`` ORM instance."""
        return cls(
            id=conversation.id,
            owner_id=conversation.owner_id,
            title=conversation.title,
            status=cast(ConversationStatus, conversation.status),
            last_message_at=conversation.last_message_at,
            metadata=dict(conversation.metadata_json),
            archived_at=conversation.archived_at,
            deleted_at=conversation.deleted_at,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
        )


class CreateUserMessageRequest(BaseModel):
    """User-facing payload for appending a user message (role is never caller-selectable)."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CONTENT_LENGTH)
    metadata: dict[str, Any] | None = None


class MessageResponse(BaseModel):
    """Public DTO representing an ordered message inside a conversation."""

    id: uuid.UUID
    conversation_id: uuid.UUID
    sender_user_id: uuid.UUID | None
    role: MessageRole
    content: str
    sequence_number: int
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, message: Message) -> "MessageResponse":
        """Build a ``MessageResponse`` from a ``Message`` ORM instance."""
        return cls(
            id=message.id,
            conversation_id=message.conversation_id,
            sender_user_id=message.sender_user_id,
            role=cast(MessageRole, message.role),
            content=message.content,
            sequence_number=message.sequence_number,
            metadata=dict(message.metadata_json),
            created_at=message.created_at,
            updated_at=message.updated_at,
        )


__all__ = [
    "ConversationResponse",
    "CreateConversationRequest",
    "CreateUserMessageRequest",
    "MessageResponse",
    "PageResponse",
    "RegisterUserRequest",
    "UpdateConversationTitleRequest",
    "UpdateUserProfileRequest",
    "UserResponse",
]
