"""Core foundation module for Nexa-AI.

Provides configuration management, structured logging, typed domain exceptions,
database foundation, and architectural module metadata.
"""

from nexa_ai.core.config import Settings, get_settings
from nexa_ai.core.exceptions import (
    ConfigurationError,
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

MODULE_STATUS = "active"

__all__ = [
    "MODULE_STATUS",
    "Settings",
    "get_settings",
    "NexaError",
    "ConfigurationError",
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
]
