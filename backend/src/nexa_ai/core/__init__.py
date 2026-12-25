"""Core foundation module for Nexa-AI.

Provides configuration management, structured logging, typed domain exceptions,
database foundation, and architectural module metadata.
"""

from nexa_ai.core.config import Settings, get_settings
from nexa_ai.core.events import (
    BaseEvent,
    DispatchResult,
    EventHandler,
    EventPublisher,
    HandlerFailure,
    Subscription,
)
from nexa_ai.core.exceptions import (
    AuthenticationError,
    ConfigurationError,
    ConflictError,
    NexaError,
    NotFoundError,
    PermissionDeniedError,
    ServiceUnavailableError,
    ValidationError,
)
from nexa_ai.core.models import discover_models
from nexa_ai.core.orm import (
    NAMING_CONVENTION,
    Base,
    EntityBase,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)
from nexa_ai.core.repository import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    BaseRepository,
    Page,
    PageRequest,
)
from nexa_ai.core.text import extract_perception_terms, sanitize_prompt_text
from nexa_ai.core.unit_of_work import UnitOfWork, create_unit_of_work

MODULE_STATUS = "active"

__all__ = [
    "MODULE_STATUS",
    "Settings",
    "get_settings",
    "BaseEvent",
    "DispatchResult",
    "EventHandler",
    "EventPublisher",
    "HandlerFailure",
    "Subscription",
    "NexaError",
    "AuthenticationError",
    "ConfigurationError",
    "ConflictError",
    "ValidationError",
    "NotFoundError",
    "PermissionDeniedError",
    "ServiceUnavailableError",
    "Base",
    "EntityBase",
    "NAMING_CONVENTION",
    "TimestampMixin",
    "UUIDPrimaryKeyMixin",
    "discover_models",
    "DEFAULT_PAGE_LIMIT",
    "MAX_PAGE_LIMIT",
    "BaseRepository",
    "Page",
    "PageRequest",
    "UnitOfWork",
    "create_unit_of_work",
    "extract_perception_terms",
    "sanitize_prompt_text",
]
