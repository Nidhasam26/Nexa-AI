"""Centralized runtime security policy validation."""

import os
from typing import Final
from urllib.parse import urlparse

from sqlalchemy.engine import make_url

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ConfigurationError
from nexa_ai.security.rate_limit import parse_ip_networks
from nexa_ai.security.secrets import evaluate_secret_strength, validate_secret_key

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

_LOCAL_QDRANT_HOSTS: Final[frozenset[str]] = frozenset({"localhost", "127.0.0.1", "::1", "qdrant"})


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

    if settings.inference_provider == "gemini" or settings.embedding_provider == "gemini":
        if settings.gemini_api_key is None:
            raise ConfigurationError(
                "NEXA_GEMINI_API_KEY is required when Gemini inference or embeddings are enabled."
            )
        _validate_provider_api_key(
            settings.gemini_api_key.get_secret_value(),
            env_var="NEXA_GEMINI_API_KEY",
        )

    if settings.research_enabled and settings.research_search_provider in {"tavily", "brave"}:
        if settings.research_search_api_key is None:
            raise ConfigurationError(
                "NEXA_RESEARCH_SEARCH_API_KEY is required when "
                "NEXA_RESEARCH_ENABLED=true and an API-key search provider is configured."
            )
        _validate_provider_api_key(
            settings.research_search_api_key.get_secret_value(),
            env_var="NEXA_RESEARCH_SEARCH_API_KEY",
        )

    is_strict_env = settings.env in {"production", "staging"}
    if not is_strict_env:
        return

    if settings.inference_provider == "mock":
        raise ConfigurationError(
            f"NEXA_INFERENCE_PROVIDER='mock' is forbidden when NEXA_ENV is '{settings.env}'."
        )
    if settings.embedding_provider == "mock":
        raise ConfigurationError(
            f"NEXA_EMBEDDING_PROVIDER='mock' is forbidden when NEXA_ENV is '{settings.env}'."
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

    raw_concurrency = os.environ.get("WEB_CONCURRENCY")
    if raw_concurrency is not None and raw_concurrency.strip():
        try:
            workers = int(raw_concurrency.strip())
        except ValueError as exc:
            raise ConfigurationError(
                "WEB_CONCURRENCY must be set to '1' when configured; Nexa-AI requires a "
                "single backend worker because rate limiting, turn concurrency caps, and "
                "lifespan semantic indexing state are process-local."
            ) from exc
        if workers != 1:
            raise ConfigurationError(
                f"WEB_CONCURRENCY={workers} is unsupported when NEXA_ENV is '{settings.env}'; "
                "Nexa-AI requires a single backend worker (WEB_CONCURRENCY=1) because rate "
                "limiting, turn concurrency caps, and lifespan semantic indexing state are "
                "process-local."
            )

    if settings.is_qdrant_configured and settings.qdrant_url is not None:
        raw_qdrant_url = settings.qdrant_url.strip()
        parsed_qdrant = urlparse(raw_qdrant_url)
        if parsed_qdrant.scheme not in {"http", "https"} or not parsed_qdrant.hostname:
            raise ConfigurationError(
                f"NEXA_QDRANT_URL must be a valid HTTP/HTTPS URL when NEXA_ENV is '{settings.env}'."
            )
        if (
            parsed_qdrant.username is not None
            or parsed_qdrant.password is not None
            or parsed_qdrant.query
            or parsed_qdrant.fragment
        ):
            raise ConfigurationError(
                f"NEXA_QDRANT_URL must not contain embedded credentials, query strings, "
                f"or fragments when NEXA_ENV is '{settings.env}'."
            )
        if settings.qdrant_api_key is None:
            raise ConfigurationError(
                f"NEXA_QDRANT_API_KEY is required when NEXA_QDRANT_URL is configured and "
                f"NEXA_ENV is '{settings.env}'."
            )
        raw_qdrant_key = settings.qdrant_api_key.get_secret_value()
        _validate_provider_api_key(
            raw_qdrant_key,
            env_var="NEXA_QDRANT_API_KEY",
        )
        if evaluate_secret_strength(raw_qdrant_key) is not None:
            raise ConfigurationError(
                f"NEXA_QDRANT_API_KEY must be a high-entropy random secret (>= 32 chars) "
                f"when NEXA_ENV is '{settings.env}'."
            )
        if (
            settings.env == "production"
            and parsed_qdrant.scheme != "https"
            and parsed_qdrant.hostname.lower() not in _LOCAL_QDRANT_HOSTS
        ):
            raise ConfigurationError(
                "Remote NEXA_QDRANT_URL endpoints must use 'https://' in production."
            )

    if settings.env == "production":
        if not settings.rate_limit_enabled:
            raise ConfigurationError(
                "NEXA_RATE_LIMIT_ENABLED must be true when NEXA_ENV is 'production'."
            )
        if settings.is_docs_enabled:
            raise ConfigurationError(
                "OpenAPI documentation (NEXA_DOCS_ENABLED) must remain disabled when "
                "NEXA_ENV is 'production'."
            )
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
        if (
            settings.inference_provider == "gemini" or settings.embedding_provider == "gemini"
        ) and not settings.gemini_base_url.startswith("https://"):
            raise ConfigurationError(
                "NEXA_GEMINI_BASE_URL must use 'https://' in production."
            )
        if (
            settings.research_enabled
            and settings.research_search_provider in {"tavily", "brave", "public_web"}
            and settings.research_search_base_url
            and settings.research_search_base_url.strip()
            and not settings.research_search_base_url.strip().startswith("https://")
        ):
            raise ConfigurationError(
                "NEXA_RESEARCH_SEARCH_BASE_URL must use 'https://' in production."
            )

    if (
        settings.env == "staging"
        and settings.research_enabled
        and settings.research_search_provider in {"tavily", "brave", "public_web"}
        and settings.research_search_base_url
        and settings.research_search_base_url.strip()
        and not settings.research_search_base_url.strip().startswith("https://")
    ):
        raise ConfigurationError(
            "NEXA_RESEARCH_SEARCH_BASE_URL must use 'https://' in staging."
        )
