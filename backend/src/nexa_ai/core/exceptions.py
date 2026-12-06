"""Typed domain and application exception hierarchy."""

from typing import Any


class NexaError(Exception):
    """Base exception for all controlled Nexa-AI application errors."""

    status_code: int = 500
    error_code: str = "internal_error"

    def __init__(
        self,
        message: str,
        *,
        error_code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if error_code is not None:
            self.error_code = error_code
        if status_code is not None:
            self.status_code = status_code
        self.details = details or {}


class ConfigurationError(NexaError):
    """Raised when required runtime configuration is missing or invalid."""

    status_code = 500
    error_code = "configuration_error"


class ValidationError(NexaError):
    """Raised when domain or input validation fails."""

    status_code = 422
    error_code = "validation_error"


class NotFoundError(NexaError):
    """Raised when a requested resource does not exist."""

    status_code = 404
    error_code = "not_found"


class ConflictError(NexaError):
    """Raised when an operation conflicts with existing resource state or uniqueness."""

    status_code = 409
    error_code = "conflict"


class AuthenticationError(NexaError):
    """Raised when credentials, tokens, or authentication state are missing or invalid."""

    status_code = 401
    error_code = "authentication_failed"


class PermissionDeniedError(NexaError):
    """Raised when an action violates autonomy or authorization policies."""

    status_code = 403
    error_code = "permission_denied"


class ServiceUnavailableError(NexaError):
    """Raised when a required backing service is unavailable or not ready."""

    status_code = 503
    error_code = "service_unavailable"
