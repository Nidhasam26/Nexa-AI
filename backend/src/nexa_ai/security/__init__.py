"""Security, identity, authentication, and authorization module for Nexa-AI."""

from nexa_ai.security.auth import AuthResult, AuthService
from nexa_ai.security.config import validate_runtime_security
from nexa_ai.security.events import (
    ALLOWED_AUDIT_ACTIONS,
    ALLOWED_AUDIT_METADATA_KEYS,
    ALLOWED_AUDIT_OUTCOMES,
    ALLOWED_AUDIT_REASONS,
    AuditAction,
    AuditMetadataValue,
    AuditOutcome,
    AuditReason,
    SecurityAuditEvent,
    UserCreatedEvent,
    UserStatusChangedEvent,
)
from nexa_ai.security.middleware import (
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
    normalize_logged_path,
)
from nexa_ai.security.models import (
    USER_ROLE_VALUES,
    USER_STATUS_VALUES,
    AuthCredential,
    AuthSession,
    User,
    UserRole,
    UserStatus,
)
from nexa_ai.security.passwords import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    PasswordService,
    validate_password_policy,
)
from nexa_ai.security.rate_limit import (
    ClientIpResolution,
    InMemoryRateLimiter,
    RateLimiterSnapshot,
    RateLimitPolicy,
    hash_rate_limit_identifier,
    parse_ip_networks,
    resolve_client_ip,
)
from nexa_ai.security.redaction import (
    REDACTED,
    SecretRedactionFilter,
    is_sensitive_key,
    redact_string,
    redact_value,
)
from nexa_ai.security.repositories import (
    AuthCredentialRepository,
    AuthSessionRepository,
    SessionStats,
    UserRepository,
)
from nexa_ai.security.secrets import (
    MIN_SECRET_KEY_LENGTH,
    evaluate_secret_strength,
    validate_secret_key,
)
from nexa_ai.security.services import UserService, normalize_display_name, normalize_email
from nexa_ai.security.tokens import (
    JWT_ALGORITHM,
    AccessTokenClaims,
    TokenService,
    generate_opaque_token,
    hash_opaque_token,
)

MODULE_STATUS = "active"

__all__ = [
    "ALLOWED_AUDIT_ACTIONS",
    "ALLOWED_AUDIT_METADATA_KEYS",
    "ALLOWED_AUDIT_OUTCOMES",
    "ALLOWED_AUDIT_REASONS",
    "MODULE_STATUS",
    "JWT_ALGORITHM",
    "MAX_PASSWORD_LENGTH",
    "MIN_PASSWORD_LENGTH",
    "MIN_SECRET_KEY_LENGTH",
    "REDACTED",
    "USER_ROLE_VALUES",
    "USER_STATUS_VALUES",
    "AccessTokenClaims",
    "AuditAction",
    "AuditMetadataValue",
    "AuditOutcome",
    "AuditReason",
    "AuthCredential",
    "AuthCredentialRepository",
    "AuthResult",
    "AuthService",
    "AuthSession",
    "AuthSessionRepository",
    "ClientIpResolution",
    "InMemoryRateLimiter",
    "PasswordService",
    "RateLimitPolicy",
    "RateLimiterSnapshot",
    "RequestSizeLimitMiddleware",
    "SecretRedactionFilter",
    "SecurityAuditEvent",
    "SecurityHeadersMiddleware",
    "SessionStats",
    "TokenService",
    "User",
    "UserCreatedEvent",
    "UserRepository",
    "UserRole",
    "UserService",
    "UserStatus",
    "UserStatusChangedEvent",
    "evaluate_secret_strength",
    "generate_opaque_token",
    "hash_opaque_token",
    "hash_rate_limit_identifier",
    "is_sensitive_key",
    "normalize_display_name",
    "normalize_email",
    "normalize_logged_path",
    "parse_ip_networks",
    "redact_string",
    "redact_value",
    "resolve_client_ip",
    "validate_password_policy",
    "validate_runtime_security",
    "validate_secret_key",
]
