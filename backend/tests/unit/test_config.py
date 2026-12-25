"""Unit tests for environment-driven application settings."""

import secrets

import pytest
from pydantic import SecretStr, ValidationError

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ConfigurationError
from nexa_ai.security.config import validate_runtime_security

pytestmark = pytest.mark.unit


def test_default_settings_do_not_expose_secrets() -> None:
    settings = Settings(_env_file=None)
    assert settings.app_name == "Nexa-AI"
    assert settings.env == "development"
    assert settings.secret_key is None
    assert settings.is_database_configured is False
    assert settings.is_qdrant_configured is False


def test_cors_origin_list_parsing() -> None:
    settings = Settings(
        _env_file=None,
        cors_origins=" http://localhost:3000 , https://nexa.example.com , ",
    )
    assert settings.cors_origin_list == [
        "http://localhost:3000",
        "https://nexa.example.com",
    ]


def test_configuration_detection_flags() -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://nexa:secret@127.0.0.1:5432/nexa_ai",
        qdrant_url="http://127.0.0.1:6333",
    )
    assert settings.is_database_configured is True
    assert settings.is_qdrant_configured is True
    # Ensure secret URL does not leak in plain repr/str
    assert "secret" not in str(settings.database_url)


def test_database_and_shutdown_timeout_defaults_and_budget_formula() -> None:
    settings = Settings(_env_file=None)
    assert settings.db_statement_timeout_ms == 15_000
    assert settings.db_lock_timeout_ms == 5_000
    assert settings.db_idle_in_transaction_timeout_ms == 30_000
    assert settings.db_health_check_timeout_seconds == 3.0
    assert settings.db_migration_lock_timeout_ms == 5_000
    assert settings.db_migration_statement_timeout_ms == 60_000
    assert settings.active_turn_shutdown_timeout_seconds == 3.0
    assert settings.provider_shutdown_timeout_seconds == 3.0
    # (3.0+0.5+1.0) + (2*5.0) + (3.0+1.0) + (2.0+1.0) = 21.5s max waiting budget.
    assert settings.max_lifespan_shutdown_budget_seconds == 21.5


def test_timeout_cross_field_validation_rejects_inconsistent_bounds() -> None:
    with pytest.raises(ValidationError, match="NEXA_DB_LOCK_TIMEOUT_MS"):
        Settings(
            _env_file=None,
            db_statement_timeout_ms=5_000,
            db_lock_timeout_ms=6_000,
        )

    with pytest.raises(ValidationError, match="NEXA_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS"):
        Settings(
            _env_file=None,
            db_statement_timeout_ms=20_000,
            db_idle_in_transaction_timeout_ms=10_000,
        )

    with pytest.raises(ValidationError, match="NEXA_DB_MIGRATION_LOCK_TIMEOUT_MS"):
        Settings(
            _env_file=None,
            db_migration_statement_timeout_ms=10_000,
            db_migration_lock_timeout_ms=20_000,
        )


@pytest.mark.parametrize("strict_env", ["staging", "production"])
def test_strict_env_validation_enforces_shutdown_budget_and_probe_vs_pool_timeout(
    strict_env: str,
) -> None:
    base_kwargs: dict[str, object] = {
        "_env_file": None,
        "env": strict_env,
        "secret_key": SecretStr(f"ProdKey_{secrets.token_urlsafe(40)}"),
        "database_url": SecretStr("postgresql+psycopg://nexa:pw@db.internal:5432/nexa_ai"),
        "cors_origins": "https://app.example.com",
        "allowed_hosts": "api.example.com",
        "security_hsts_enabled": True,
        "security_hsts_max_age": 31_536_000,
    }
    valid_settings = Settings(**base_kwargs)  # type: ignore[arg-type]
    validate_runtime_security(valid_settings)

    too_slow_probe = Settings(
        **base_kwargs,  # type: ignore[arg-type]
        db_pool_timeout=5,
        db_health_check_timeout_seconds=6.0,
    )
    with pytest.raises(ConfigurationError, match="NEXA_DB_HEALTH_CHECK_TIMEOUT_SECONDS"):
        validate_runtime_security(too_slow_probe)

    oversized_budget = Settings(
        **base_kwargs,  # type: ignore[arg-type]
        task_shutdown_timeout_seconds=30.0,
    )
    with pytest.raises(ConfigurationError, match="lifespan shutdown waiting budget"):
        validate_runtime_security(oversized_budget)


def test_embedding_provider_runtime_security_validation() -> None:
    strong_secret = SecretStr(f"DevKey_{secrets.token_urlsafe(40)}")
    with pytest.raises(ConfigurationError, match="NEXA_GEMINI_API_KEY"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="development",
                secret_key=strong_secret,
                embedding_provider="gemini",
                gemini_api_key=None,
            )
        )

    with pytest.raises(ConfigurationError, match="placeholder"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="development",
                secret_key=strong_secret,
                embedding_provider="gemini",
                gemini_api_key=SecretStr("CHANGE_ME_placeholder"),
            )
        )

    with pytest.raises(ConfigurationError, match="NEXA_EMBEDDING_PROVIDER='mock'"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="production",
                secret_key=SecretStr(f"ProdKey_{secrets.token_urlsafe(40)}"),
                database_url=SecretStr("postgresql+psycopg://nexa:pw@db.internal:5432/nexa_ai"),
                cors_origins="https://app.example.com",
                allowed_hosts="api.example.com",
                security_hsts_enabled=True,
                security_hsts_max_age=31_536_000,
                embedding_provider="mock",
            )
        )

    with pytest.raises(ConfigurationError, match="NEXA_GEMINI_BASE_URL"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="production",
                secret_key=SecretStr(f"ProdKey_{secrets.token_urlsafe(40)}"),
                database_url=SecretStr("postgresql+psycopg://nexa:pw@db.internal:5432/nexa_ai"),
                cors_origins="https://app.example.com",
                allowed_hosts="api.example.com",
                security_hsts_enabled=True,
                security_hsts_max_age=31_536_000,
                embedding_provider="gemini",
                gemini_api_key=SecretStr("AIzaSyValidRuntimeKey_99887766"),
                gemini_base_url="http://insecure.example.com/v1beta",
            )
        )

    blank_thresh = Settings(
        _env_file=None,
        knowledge_grounding_semantic_score_threshold="",  # type: ignore[arg-type]
    )
    assert blank_thresh.knowledge_grounding_semantic_score_threshold is None
