"""Centralized runtime security policy validation."""

from sqlalchemy.engine import make_url

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ConfigurationError
from nexa_ai.security.rate_limit import parse_ip_networks
from nexa_ai.security.secrets import validate_secret_key

_PLACEHOLDER_API_KEY_MARKERS: tuple[str, ...] = (
    "change_me",
    "changeme",
    "replace_me",
    "replaceme",
    "your_api_key",
    "your-api-key",
    "placeholder",
    "dummy",
)


def _validate_provider_api_key(api_key: str, *, env_var: str) -> None:
    cleaned = api_key.strip()
    if not cleaned:
        raise ConfigurationError(f"{env_var} must be configured with a non-empty API key.")
    lowered = cleaned.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_API_KEY_MARKERS):
        raise ConfigurationError(
            f"{env_var} appears to be a placeholder value and cannot be used."
        )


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

    if not settings.auth_refresh_cookie_path.startswith("/"):
        raise ConfigurationError("NEXA_AUTH_REFRESH_COOKIE_PATH must start with '/'.")

    if not settings.auth_csrf_cookie_path.startswith("/"):
        raise ConfigurationError("NEXA_AUTH_CSRF_COOKIE_PATH must start with '/'.")

    parse_ip_networks(
        settings.trusted_proxy_list,
        setting_name="NEXA_SECURITY_TRUSTED_PROXIES",
    )
    parse_ip_networks(
        settings.shared_bff_proxy_list,
        setting_name="NEXA_SECURITY_SHARED_BFF_PROXIES",
    )

    if settings.inference_provider == "gemini":
        if settings.gemini_api_key is None:
            raise ConfigurationError(
                "NEXA_GEMINI_API_KEY is required when NEXA_INFERENCE_PROVIDER='gemini'."
            )
        _validate_provider_api_key(
            settings.gemini_api_key.get_secret_value(),
            env_var="NEXA_GEMINI_API_KEY",
        )

    is_strict_env = settings.env in {"production", "staging"}
    if not is_strict_env:
        return

    if settings.inference_provider == "mock":
        raise ConfigurationError(
            f"NEXA_INFERENCE_PROVIDER='mock' is forbidden when NEXA_ENV is '{settings.env}'."
        )

    if not settings.is_database_configured or settings.database_url is None:
        raise ConfigurationError(
            f"NEXA_DATABASE_URL must be configured with PostgreSQL when NEXA_ENV is "
            f"'{settings.env}'."
        )
    try:
        db_backend = make_url(settings.database_url.get_secret_value().strip()).get_backend_name()
    except Exception as exc:
        raise ConfigurationError(
            f"NEXA_DATABASE_URL is malformed when NEXA_ENV is '{settings.env}'."
        ) from exc
    if db_backend != "postgresql":
        raise ConfigurationError(
            f"PostgreSQL is required when NEXA_ENV is '{settings.env}'; "
            f"'{db_backend}' is not permitted."
        )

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

    if settings.db_health_check_timeout_seconds > float(settings.db_pool_timeout):
        raise ConfigurationError(
            f"NEXA_DB_HEALTH_CHECK_TIMEOUT_SECONDS ({settings.db_health_check_timeout_seconds}s) "
            f"must not exceed NEXA_DB_POOL_TIMEOUT ({settings.db_pool_timeout}s) when NEXA_ENV is "
            f"'{settings.env}'."
        )

    max_lifespan_budget = settings.max_lifespan_shutdown_budget_seconds
    if max_lifespan_budget > 60.0:
        raise ConfigurationError(
            f"Configured lifespan shutdown waiting budget ({max_lifespan_budget:.1f}s) exceeds "
            f"the 60.0s maximum permitted when NEXA_ENV is '{settings.env}'."
        )

    if settings.env == "production":
        if not settings.security_hsts_enabled:
            raise ConfigurationError(
                "NEXA_SECURITY_HSTS_ENABLED must be true when NEXA_ENV is 'production'."
            )
        if settings.security_hsts_max_age <= 0:
            raise ConfigurationError(
                "NEXA_SECURITY_HSTS_MAX_AGE must be greater than 0 when NEXA_ENV is 'production'."
            )
        for origin in settings.cors_origin_list:
            if not origin.startswith("https://"):
                raise ConfigurationError(
                    "All NEXA_CORS_ORIGINS entries must use 'https://' in production."
                )
        if settings.inference_provider == "gemini" and not settings.gemini_base_url.startswith(
            "https://"
        ):
            raise ConfigurationError(
                "NEXA_GEMINI_BASE_URL must use 'https://' in production."
            )
