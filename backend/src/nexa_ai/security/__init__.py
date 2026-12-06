"""Security foundation module for Nexa-AI.

Active Phase 1.5 scope: secret strength validation, runtime security policy checks,
HTTP security headers, request payload size limits, and structured log redaction.
Deferred to future phases: authentication, JWT, RBAC, and autonomy enforcement gates.
"""

from nexa_ai.security.config import validate_runtime_security
from nexa_ai.security.events import UserCreatedEvent, UserStatusChangedEvent
from nexa_ai.security.middleware import RequestSizeLimitMiddleware, SecurityHeadersMiddleware
from nexa_ai.security.models import USER_STATUS_VALUES, User, UserStatus
from nexa_ai.security.redaction import (
    REDACTED,
    SecretRedactionFilter,
    is_sensitive_key,
    redact_string,
    redact_value,
)
from nexa_ai.security.repositories import UserRepository
from nexa_ai.security.secrets import (
    MIN_SECRET_KEY_LENGTH,
    evaluate_secret_strength,
    validate_secret_key,
)
from nexa_ai.security.services import UserService, normalize_display_name, normalize_email

MODULE_STATUS = "active"

__all__ = [
    "MODULE_STATUS",
    "MIN_SECRET_KEY_LENGTH",
    "REDACTED",
    "RequestSizeLimitMiddleware",
    "SecretRedactionFilter",
    "SecurityHeadersMiddleware",
    "USER_STATUS_VALUES",
    "User",
    "UserCreatedEvent",
    "UserRepository",
    "UserService",
    "UserStatus",
    "UserStatusChangedEvent",
    "evaluate_secret_strength",
    "is_sensitive_key",
    "normalize_display_name",
    "normalize_email",
    "redact_string",
    "redact_value",
    "validate_runtime_security",
    "validate_secret_key",
]
