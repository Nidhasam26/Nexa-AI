"""Centralized runtime security policy validation."""

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ConfigurationError
from nexa_ai.security.secrets import validate_secret_key


def validate_runtime_security(settings: Settings) -> None:
    """Validate security-critical settings before starting the FastAPI application."""
    validate_secret_key(settings.secret_key, env=settings.env)

    # CORS is configured with allow_credentials=True; wildcard origin is unsafe and invalid.
    if "*" in settings.cors_origin_list:
        raise ConfigurationError(
            "NEXA_CORS_ORIGINS must not contain wildcard '*' when credentials are enabled."
        )

    allowed_hosts = settings.allowed_host_list
    if not allowed_hosts:
        raise ConfigurationError("NEXA_ALLOWED_HOSTS must include at least one allowed host.")

    if settings.auth_refresh_cookie_samesite == "none" and not settings.is_refresh_cookie_secure:
        raise ConfigurationError(
            "NEXA_AUTH_REFRESH_COOKIE_SAMESITE='none' requires Secure cookies."
        )

    is_strict_env = settings.env in {"production", "staging"}
    if not is_strict_env:
        return

    if not settings.is_refresh_cookie_secure:
        raise ConfigurationError(
            f"Auth refresh cookies must set Secure=true when NEXA_ENV is '{settings.env}'."
        )

    if settings.debug:
        raise ConfigurationError(
            f"NEXA_DEBUG must be false when NEXA_ENV is '{settings.env}'."
        )

    if settings.db_echo:
        raise ConfigurationError(
            f"NEXA_DB_ECHO must be false when NEXA_ENV is '{settings.env}'."
        )

    if "*" in allowed_hosts:
        raise ConfigurationError(
            f"NEXA_ALLOWED_HOSTS must not contain wildcard '*' when NEXA_ENV is '{settings.env}'."
        )

    if settings.env == "production":
        for origin in settings.cors_origin_list:
            if not origin.startswith("https://"):
                raise ConfigurationError(
                    "All NEXA_CORS_ORIGINS entries must use 'https://' in production."
                )
