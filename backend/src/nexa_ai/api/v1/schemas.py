"""Shared Pydantic v2 request/response DTOs for Nexa-AI API v1 domain & auth endpoints."""

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt

from nexa_ai.agents import (
    BUILTIN_AGENT_IDS,
    MAX_AGENT_DESCRIPTION_LENGTH,
    MAX_AGENT_INSTRUCTIONS_LENGTH,
    MAX_AGENT_MODEL_NAME_LENGTH,
    MAX_AGENT_NAME_LENGTH,
    MAX_AGENT_SLUG_LENGTH,
    Agent,
    AgentScope,
    AgentStatus,
)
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
from nexa_ai.inference import TokenUsage
from nexa_ai.intelligence import TurnResult
from nexa_ai.security.models import User, UserRole, UserStatus
from nexa_ai.security.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH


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
# Auth & User DTOs
# ------------------------------------------------------------------------------


class AuthRegisterRequest(BaseModel):
    """Credential-based user registration payload (role is always server-assigned 'user')."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


class AuthLoginRequest(BaseModel):
    """Email + password login payload."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class UpdateUserProfileRequest(BaseModel):
    """Request payload for updating the current user's display name only."""

    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=120)


class UserResponse(BaseModel):
    """Public profile DTO for a user (excludes credentials and internal DB fields)."""

    id: uuid.UUID
    email: str
    display_name: str
    role: UserRole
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
            role=cast(UserRole, user.role),
            status=cast(UserStatus, user.status),
            created_at=user.created_at,
            updated_at=user.updated_at,
        )


class AuthTokenResponse(BaseModel):
    """Response payload carrying a short-lived Bearer JWT access token and user profile."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserResponse


class LogoutResponse(BaseModel):
    """Response payload confirming session revocation."""

    status: Literal["logged_out"] = "logged_out"
    revoked_sessions: int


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
    agent_id: uuid.UUID | None = None


class UpdateConversationTitleRequest(BaseModel):
    """Request payload for renaming an owned conversation."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=MAX_CONVERSATION_TITLE_LENGTH)


class UpdateConversationAgentRequest(BaseModel):
    """Request payload for binding or unbinding an agent on an active conversation."""

    model_config = ConfigDict(extra="forbid")

    agent_id: uuid.UUID | None


class ConversationAgentSummary(BaseModel):
    """Safe, compact summary of a conversation's bound agent."""

    id: uuid.UUID
    slug: str
    name: str
    scope: AgentScope
    status: AgentStatus
    version: int
    is_default: bool
    is_builtin: bool

    @classmethod
    def from_model(cls, agent: Agent) -> "ConversationAgentSummary":
        """Build a ``ConversationAgentSummary`` from an ``Agent`` ORM instance."""
        return cls(
            id=agent.id,
            slug=agent.slug,
            name=agent.name,
            scope=cast(AgentScope, agent.scope),
            status=cast(AgentStatus, agent.status),
            version=agent.version,
            is_default=agent.is_default,
            is_builtin=agent.id in BUILTIN_AGENT_IDS,
        )


class ConversationResponse(BaseModel):
    """Public DTO representing an owner-scoped conversation."""

    id: uuid.UUID
    owner_id: uuid.UUID
    agent_id: uuid.UUID | None = None
    agent: ConversationAgentSummary | None = None
    title: str
    status: ConversationStatus
    last_message_at: datetime | None
    metadata: dict[str, Any]
    archived_at: datetime | None
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(
        cls,
        conversation: Conversation,
        *,
        agent: Agent | None = None,
    ) -> "ConversationResponse":
        """Build a ``ConversationResponse`` from a ``Conversation`` ORM instance."""
        return cls(
            id=conversation.id,
            owner_id=conversation.owner_id,
            agent_id=conversation.agent_id,
            agent=(ConversationAgentSummary.from_model(agent) if agent is not None else None),
            title=conversation.title,
            status=cast(ConversationStatus, conversation.status),
            last_message_at=conversation.last_message_at,
            metadata=dict(conversation.metadata_json),
            archived_at=conversation.archived_at,
            deleted_at=conversation.deleted_at,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
        )


# ------------------------------------------------------------------------------
# Agent DTOs
# ------------------------------------------------------------------------------


class AgentResponse(BaseModel):
    """Public DTO representing an accessible agent definition (never leaks server policy)."""

    id: uuid.UUID
    slug: str
    name: str
    description: str
    scope: AgentScope
    owner_id: uuid.UUID | None
    is_default: bool
    is_builtin: bool
    status: AgentStatus
    version: int
    system_instructions: str
    model_override: str | None
    temperature: float | None
    max_output_tokens: int | None
    top_p: float | None
    metadata: dict[str, Any]
    disabled_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, agent: Agent) -> "AgentResponse":
        """Build an ``AgentResponse`` from an ``Agent`` ORM instance."""
        return cls(
            id=agent.id,
            slug=agent.slug,
            name=agent.name,
            description=agent.description,
            scope=cast(AgentScope, agent.scope),
            owner_id=agent.owner_id,
            is_default=agent.is_default,
            is_builtin=agent.id in BUILTIN_AGENT_IDS,
            status=cast(AgentStatus, agent.status),
            version=agent.version,
            system_instructions=agent.system_instructions,
            model_override=agent.model_override if agent.scope == "system" else None,
            temperature=agent.temperature,
            max_output_tokens=agent.max_output_tokens,
            top_p=agent.top_p,
            metadata=dict(agent.metadata_json),
            disabled_at=agent.disabled_at,
            created_at=agent.created_at,
            updated_at=agent.updated_at,
        )


class CreatePrivateAgentRequest(BaseModel):
    """Request payload for creating an owned private agent (model/scope/default forbidden)."""

    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=MAX_AGENT_SLUG_LENGTH)
    name: str = Field(min_length=1, max_length=MAX_AGENT_NAME_LENGTH)
    description: str = Field(default="", max_length=MAX_AGENT_DESCRIPTION_LENGTH)
    system_instructions: str = Field(default="", max_length=MAX_AGENT_INSTRUCTIONS_LENGTH)
    temperature: StrictFloat | StrictInt | None = Field(default=None, ge=0.0, le=2.0)
    max_output_tokens: StrictInt | None = Field(default=None, ge=1, le=8192)
    top_p: StrictFloat | StrictInt | None = Field(default=None, gt=0.0, le=1.0)
    metadata: dict[str, Any] | None = None


class UpdatePrivateAgentRequest(BaseModel):
    """Request payload for updating an owned private agent (slug is immutable)."""

    model_config = ConfigDict(extra="forbid")

    expected_version: StrictInt = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=MAX_AGENT_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_AGENT_DESCRIPTION_LENGTH)
    system_instructions: str | None = Field(default=None, max_length=MAX_AGENT_INSTRUCTIONS_LENGTH)
    temperature: StrictFloat | StrictInt | None = Field(default=None, ge=0.0, le=2.0)
    max_output_tokens: StrictInt | None = Field(default=None, ge=1, le=8192)
    top_p: StrictFloat | StrictInt | None = Field(default=None, gt=0.0, le=1.0)
    metadata: dict[str, Any] | None = None
    status: Literal["active", "disabled"] | None = None


class CreateSystemAgentRequest(BaseModel):
    """Admin-only payload for creating a system-scoped agent."""

    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=MAX_AGENT_SLUG_LENGTH)
    name: str = Field(min_length=1, max_length=MAX_AGENT_NAME_LENGTH)
    description: str = Field(default="", max_length=MAX_AGENT_DESCRIPTION_LENGTH)
    system_instructions: str = Field(default="", max_length=MAX_AGENT_INSTRUCTIONS_LENGTH)
    model_override: str | None = Field(default=None, max_length=MAX_AGENT_MODEL_NAME_LENGTH)
    temperature: StrictFloat | StrictInt | None = Field(default=None, ge=0.0, le=2.0)
    max_output_tokens: StrictInt | None = Field(default=None, ge=1, le=8192)
    top_p: StrictFloat | StrictInt | None = Field(default=None, gt=0.0, le=1.0)
    metadata: dict[str, Any] | None = None
    is_default: StrictBool = False


class UpdateSystemAgentRequest(BaseModel):
    """Admin-only payload for updating a system agent (requires expected_version)."""

    model_config = ConfigDict(extra="forbid")

    expected_version: StrictInt = Field(ge=1)
    slug: str | None = Field(default=None, min_length=1, max_length=MAX_AGENT_SLUG_LENGTH)
    name: str | None = Field(default=None, min_length=1, max_length=MAX_AGENT_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_AGENT_DESCRIPTION_LENGTH)
    system_instructions: str | None = Field(default=None, max_length=MAX_AGENT_INSTRUCTIONS_LENGTH)
    model_override: str | None = Field(default=None, max_length=MAX_AGENT_MODEL_NAME_LENGTH)
    temperature: StrictFloat | StrictInt | None = Field(default=None, ge=0.0, le=2.0)
    max_output_tokens: StrictInt | None = Field(default=None, ge=1, le=8192)
    top_p: StrictFloat | StrictInt | None = Field(default=None, gt=0.0, le=1.0)
    metadata: dict[str, Any] | None = None
    status: Literal["active", "disabled"] | None = None


class SetDefaultAgentRequest(BaseModel):
    """Admin-only payload for promoting a system agent to default."""

    model_config = ConfigDict(extra="forbid")

    expected_version: StrictInt = Field(ge=1)


class SystemAgentOptionsResponse(BaseModel):
    """Admin-only sanitized runtime configuration limits and model allowlist."""

    default_model: str
    allowed_models: list[str]
    max_output_tokens: int
    max_instructions_length: int
    max_agents_per_user: int


class CreateUserMessageRequest(BaseModel):
    """User-facing payload for appending a user message (role is never caller-selectable)."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CONTENT_LENGTH)
    metadata: dict[str, Any] | None = None


class UpdateUserMessageRequest(BaseModel):
    """Request payload for editing an owned user message."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CONTENT_LENGTH)


class UpdateMessageFeedbackRequest(BaseModel):
    """Request payload for recording or clearing feedback on an assistant response."""

    model_config = ConfigDict(extra="forbid")

    rating: Literal["like", "dislike"] | None
    reason: str | None = Field(default=None, max_length=500)


class DeleteMessageResponse(BaseModel):
    """Public DTO confirming owner-scoped deletion of a message or turn branch."""

    conversation_id: uuid.UUID
    deleted_message_id: uuid.UUID
    deleted_count: int


class CreateTurnRequest(BaseModel):
    """Request payload for executing a non-streaming AI conversation turn.

    Model selection is strictly server-controlled in Phase 2.2 (``extra='forbid'``
    rejects client-supplied ``model`` or ``role`` overrides with HTTP 422).
    """

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CONTENT_LENGTH)
    metadata: dict[str, Any] | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_output_tokens: int | None = Field(default=None, ge=1, le=8192)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)


class TokenUsageResponse(BaseModel):
    """Normalized token usage counts reported by the backing inference provider."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None

    @classmethod
    def from_usage(cls, usage: TokenUsage | None) -> "TokenUsageResponse | None":
        """Build a ``TokenUsageResponse`` when provider usage data is available."""
        if usage is None:
            return None
        return cls(
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
        )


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


class TurnResponse(BaseModel):
    """Public DTO representing a completed user -> assistant conversational turn."""

    conversation_id: uuid.UUID
    user_message: MessageResponse
    assistant_message: MessageResponse
    provider: str
    model: str
    finish_reason: str | None = None
    usage: TokenUsageResponse | None = None
    latency_ms: float | None = None

    @classmethod
    def from_result(cls, result: TurnResult) -> "TurnResponse":
        """Build a ``TurnResponse`` from a ``TurnResult`` domain object."""
        return cls(
            conversation_id=result.conversation_id,
            user_message=MessageResponse.from_model(result.user_message),
            assistant_message=MessageResponse.from_model(result.assistant_message),
            provider=result.provider,
            model=result.model,
            finish_reason=result.finish_reason,
            usage=TokenUsageResponse.from_usage(result.usage),
            latency_ms=result.latency_ms,
        )


class CancelTurnResponse(BaseModel):
    """Public DTO confirming explicit cancellation of an active in-process turn."""

    status: Literal["cancellation_requested"] = "cancellation_requested"
    conversation_id: uuid.UUID
    turn_id: uuid.UUID


__all__ = [
    "AgentResponse",
    "AuthLoginRequest",
    "AuthRegisterRequest",
    "AuthTokenResponse",
    "CancelTurnResponse",
    "ConversationAgentSummary",
    "ConversationResponse",
    "CreateConversationRequest",
    "CreatePrivateAgentRequest",
    "CreateSystemAgentRequest",
    "CreateTurnRequest",
    "CreateUserMessageRequest",
    "DeleteMessageResponse",
    "LogoutResponse",
    "MessageResponse",
    "PageResponse",
    "SetDefaultAgentRequest",
    "SystemAgentOptionsResponse",
    "TokenUsageResponse",
    "TurnResponse",
    "UpdateConversationAgentRequest",
    "UpdateConversationTitleRequest",
    "UpdateMessageFeedbackRequest",
    "UpdatePrivateAgentRequest",
    "UpdateSystemAgentRequest",
    "UpdateUserMessageRequest",
    "UpdateUserProfileRequest",
    "UserResponse",
]
