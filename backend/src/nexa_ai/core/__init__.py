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
]
