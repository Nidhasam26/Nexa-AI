"""Unit tests for Phase 1.5 security policies, secret validation, and log redaction."""

import io
import json
import logging
import secrets
from typing import Any

import pytest
from pydantic import SecretStr

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ConfigurationError
from nexa_ai.core.logging import ConsoleLogFormatter, JsonLogFormatter
from nexa_ai.security import (
    REDACTED,
    AuthService,
    SecretRedactionFilter,
    evaluate_secret_strength,
    redact_string,
    redact_value,
    validate_runtime_security,
)

pytestmark = pytest.mark.unit


def _strong_test_secret() -> SecretStr:
    return SecretStr(secrets.token_urlsafe(48))


def _prod_base_kwargs() -> dict[str, Any]:
    return {
        "_env_file": None,
        "env": "production",
        "debug": False,
        "db_echo": False,
        "database_url": "postgresql+psycopg://nexa:secret@127.0.0.1:5432/nexa_ai",
        "security_hsts_enabled": True,
        "cors_origins": "https://app.nexa.example",
        "allowed_hosts": "api.nexa.example",
    }


def test_production_rejects_missing_placeholder_short_and_weak_secrets() -> None:
    base_prod_kwargs = _prod_base_kwargs()

    # Missing secret_key
    with pytest.raises(ConfigurationError, match="NEXA_SECRET_KEY"):
        validate_runtime_security(Settings(**base_prod_kwargs, secret_key=None))

    weak_candidates = [
        "CHANGE_ME_GENERATE_A_RANDOM_SECRET_KEY_123456",
        "short_secret_98765",
        "a" * 48,
        "0123456789" * 4,
        "0123456789" * 3 + "01",
        "abcdefghij" * 4,
        "0123456789abcdef" * 2,
        "abcdefghijklmnopqrstuvwxyz012345",
        "zyxwvutsrqponmlkjihgfedcba987654",
        "qwertyuiopasdfghjklzxcvbnm123456",
        "1" * 24 + "234567890a",
        "dev-secret-value-that-is-32-chars-long",
        "my_secret_for_prod_1234567890abcdef",
    ]
    for candidate in weak_candidates:
        with pytest.raises(ConfigurationError) as exc_info:
            validate_runtime_security(
                Settings(**base_prod_kwargs, secret_key=SecretStr(candidate))
            )
        assert candidate not in str(exc_info.value)


def test_valid_randomly_generated_secrets_are_accepted() -> None:
    for _ in range(10):
        assert evaluate_secret_strength(secrets.token_urlsafe(24)) is None
        assert evaluate_secret_strength(secrets.token_hex(16)) is None
        assert evaluate_secret_strength(secrets.token_urlsafe(48)) is None


def test_production_and_staging_security_invariants() -> None:
    strong = _strong_test_secret()
    pg_url = "postgresql+psycopg://nexa:secret@127.0.0.1:5432/nexa_ai"

    valid_prod = Settings(
        **_prod_base_kwargs(),
        secret_key=strong,
    )
    validate_runtime_security(valid_prod)
    assert valid_prod.is_docs_enabled is False

    # Staging accepts PostgreSQL without requiring HSTS enabled.
    valid_staging = Settings(
        _env_file=None,
        env="staging",
        debug=False,
        db_echo=False,
        database_url=pg_url,
        security_hsts_enabled=False,
        secret_key=strong,
        cors_origins="https://staging.nexa.example",
        allowed_hosts="staging-api.nexa.example",
    )
    validate_runtime_security(valid_staging)

    # Missing database_url forbidden in staging/production.
    for strict_env in ("staging", "production"):
        with pytest.raises(ConfigurationError, match="NEXA_DATABASE_URL"):
            validate_runtime_security(
                Settings(
                    _env_file=None,
                    env=strict_env,
                    database_url=None,
                    security_hsts_enabled=True,
                    secret_key=strong,
                    cors_origins="https://app.nexa.example",
                    allowed_hosts="api.nexa.example",
                )
            )

    # SQLite forbidden in staging/production.
    for strict_env in ("staging", "production"):
        with pytest.raises(ConfigurationError, match="sqlite"):
            validate_runtime_security(
                Settings(
                    _env_file=None,
                    env=strict_env,
                    database_url="sqlite+pysqlite:///tmp/test.db",
                    security_hsts_enabled=True,
                    secret_key=strong,
                    cors_origins="https://app.nexa.example",
                    allowed_hosts="api.nexa.example",
                )
            )

    # HSTS is mandatory in production and must have a strictly positive max-age.
    with pytest.raises(ConfigurationError, match="NEXA_SECURITY_HSTS_ENABLED"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="production",
                database_url=pg_url,
                security_hsts_enabled=False,
                secret_key=strong,
                cors_origins="https://app.nexa.example",
                allowed_hosts="api.nexa.example",
            )
        )
    with pytest.raises(ConfigurationError, match="NEXA_SECURITY_HSTS_MAX_AGE"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="production",
                database_url=pg_url,
                security_hsts_enabled=True,
                security_hsts_max_age=0,
                secret_key=strong,
                cors_origins="https://app.nexa.example",
                allowed_hosts="api.nexa.example",
            )
        )
    # Positive HSTS max-age succeeds in production; zero remains permitted in development.
    validate_runtime_security(
        Settings(
            _env_file=None,
            env="production",
            database_url=pg_url,
            security_hsts_enabled=True,
            security_hsts_max_age=31_536_000,
            secret_key=strong,
            cors_origins="https://app.nexa.example",
            allowed_hosts="api.nexa.example",
        )
    )
    validate_runtime_security(
        Settings(
            _env_file=None,
            env="development",
            security_hsts_enabled=False,
            security_hsts_max_age=0,
        )
    )

    # Cookie paths must start with '/' in every environment.
    with pytest.raises(ConfigurationError, match="NEXA_AUTH_REFRESH_COOKIE_PATH"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="development",
                auth_refresh_cookie_path="api/v1/auth",
            )
        )
    with pytest.raises(ConfigurationError, match="NEXA_AUTH_CSRF_COOKIE_PATH"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="development",
                auth_csrf_cookie_path="relative",
            )
        )

    # Invalid proxy CIDR lists fail startup validation in every environment.
    with pytest.raises(ConfigurationError, match="NEXA_SECURITY_TRUSTED_PROXIES"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="development",
                security_trusted_proxies="127.0.0.1,not-a-cidr",
            )
        )
    with pytest.raises(ConfigurationError, match="NEXA_SECURITY_SHARED_BFF_PROXIES"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="development",
                security_shared_bff_proxies="bad-ip",
            )
        )

    # debug=True forbidden in production
    with pytest.raises(ConfigurationError, match="NEXA_DEBUG"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="production",
                debug=True,
                database_url=pg_url,
                security_hsts_enabled=True,
                secret_key=strong,
                cors_origins="https://app.nexa.example",
                allowed_hosts="api.nexa.example",
            )
        )

    # db_echo=True forbidden in staging/production
    with pytest.raises(ConfigurationError, match="NEXA_DB_ECHO"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="staging",
                db_echo=True,
                database_url=pg_url,
                secret_key=strong,
                cors_origins="https://staging.nexa.example",
                allowed_hosts="staging-api.nexa.example",
            )
        )

    # Wildcard allowed_hosts forbidden in production
    with pytest.raises(ConfigurationError, match="NEXA_ALLOWED_HOSTS"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="production",
                database_url=pg_url,
                security_hsts_enabled=True,
                secret_key=strong,
                cors_origins="https://app.nexa.example",
                allowed_hosts="*",
            )
        )

    # Wildcard CORS origin forbidden in all environments
    with pytest.raises(ConfigurationError, match="NEXA_CORS_ORIGINS"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="development",
                cors_origins="*",
            )
        )

    # Plain HTTP CORS origin forbidden in production
    with pytest.raises(ConfigurationError, match="https://"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="production",
                database_url=pg_url,
                security_hsts_enabled=True,
                secret_key=strong,
                cors_origins="http://app.nexa.example",
                allowed_hosts="api.nexa.example",
            )
        )

    # Disabling Secure auth cookies is forbidden in production/staging
    with pytest.raises(ConfigurationError, match="Secure=true"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="production",
                database_url=pg_url,
                security_hsts_enabled=True,
                secret_key=strong,
                cors_origins="https://app.nexa.example",
                allowed_hosts="api.nexa.example",
                auth_refresh_cookie_secure=False,
            )
        )

    # SameSite='none' requires Secure cookies in all environments
    with pytest.raises(ConfigurationError, match="requires Secure cookies"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="development",
                auth_refresh_cookie_samesite="none",
                auth_refresh_cookie_secure=False,
            )
        )

    # Mock inference provider is strictly forbidden in production and staging
    for strict_env in ("production", "staging"):
        with pytest.raises(ConfigurationError, match="NEXA_INFERENCE_PROVIDER='mock'"):
            validate_runtime_security(
                Settings(
                    _env_file=None,
                    env=strict_env,
                    database_url=pg_url,
                    security_hsts_enabled=True,
                    secret_key=strong,
                    cors_origins="https://app.nexa.example",
                    allowed_hosts="api.nexa.example",
                    inference_provider="mock",
                )
            )

    # Gemini provider requires a non-empty, non-placeholder API key in every environment
    with pytest.raises(ConfigurationError, match="NEXA_GEMINI_API_KEY"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="development",
                inference_provider="gemini",
                gemini_api_key=None,
            )
        )
    with pytest.raises(ConfigurationError, match="placeholder"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="development",
                inference_provider="gemini",
                gemini_api_key=SecretStr("CHANGE_ME_GEMINI_KEY"),
            )
        )

    # Gemini base URL must use HTTPS in production
    with pytest.raises(ConfigurationError, match="NEXA_GEMINI_BASE_URL"):
        validate_runtime_security(
            Settings(
                _env_file=None,
                env="production",
                database_url=pg_url,
                security_hsts_enabled=True,
                secret_key=strong,
                cors_origins="https://app.nexa.example",
                allowed_hosts="api.nexa.example",
                inference_provider="gemini",
                gemini_api_key=SecretStr("AIzaSyRealLookingTestKey9876543210"),
                gemini_base_url="http://insecure.gemini.example",
            )
        )


def test_development_remains_convenient_without_secret_key() -> None:
    dev = Settings(_env_file=None, env="development", secret_key=None)
    validate_runtime_security(dev)
    assert dev.is_docs_enabled is True
    assert dev.auth_session_prune_retention_seconds == 86_400
    assert (
        AuthService.__init__.__kwdefaults__["session_prune_retention_seconds"]  # type: ignore[index]
        == 86_400
    )


def test_log_redaction_scrubs_nested_args_formatted_messages_and_exceptions() -> None:
    db_url = "postgresql+psycopg://nexa:TOP_SECRET_DB_PASS@127.0.0.1:5433/nexa_ai"
    scrubbed_url = redact_string(
        f"Connecting to {db_url} with Bearer eyJhbGciOiJIUzI1NiJ9.abc "
        "api_key=INLINE_API_KEY_999 x-goog-api-key: GEMINI_HEADER_SECRET_777"
    )
    assert "TOP_SECRET_DB_PASS" not in scrubbed_url
    assert "eyJhbGciOiJIUzI1NiJ9.abc" not in scrubbed_url
    assert "INLINE_API_KEY_999" not in scrubbed_url
    assert "GEMINI_HEADER_SECRET_777" not in scrubbed_url
    assert REDACTED in scrubbed_url

    nested = redact_value(
        {
            "user": "alice",
            "password": "plain_password_123",
            "x-goog-api-key": "GEMINI_MAP_SECRET",
            "nested": {
                "api_key": "sk-test-secret",
                "secret_obj": SecretStr("wrapped-secret"),
                "url": db_url,
                "items": [{"token": "list-item-token", "safe": 42}],
            },
        }
    )
    assert nested["user"] == "alice"
    assert nested["password"] == REDACTED
    assert nested["x-goog-api-key"] == REDACTED
    assert nested["nested"]["api_key"] == REDACTED
    assert nested["nested"]["secret_obj"] == REDACTED
    assert nested["nested"]["items"][0]["token"] == REDACTED
    assert nested["nested"]["items"][0]["safe"] == 42
    assert "TOP_SECRET_DB_PASS" not in nested["nested"]["url"]

    # Cyclic structures must not raise RecursionError or break redaction.
    cyclic: dict[str, Any] = {"password": "cyclic-secret"}
    cyclic["self"] = cyclic
    redacted_cyclic = redact_value(cyclic)
    assert redacted_cyclic["password"] == REDACTED
    assert redacted_cyclic["self"] == "[CIRCULAR]"

    # End-to-end logging capture with JsonLogFormatter + ConsoleLogFormatter + SecretRedactionFilter
    json_stream = io.StringIO()
    console_stream = io.StringIO()

    json_handler = logging.StreamHandler(json_stream)
    json_handler.setFormatter(JsonLogFormatter())
    json_handler.addFilter(SecretRedactionFilter())

    console_handler = logging.StreamHandler(console_stream)
    console_handler.setFormatter(ConsoleLogFormatter())
    console_handler.addFilter(SecretRedactionFilter())

    test_logger = logging.getLogger("nexa_ai.security.redaction.test")
    test_logger.handlers.clear()
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False
    test_logger.addHandler(json_handler)
    test_logger.addHandler(console_handler)

    try:
        # 1. Split template + positional arg ("Bearer %s") and numeric formatting
        test_logger.info(
            "Count=%d ratio=%.2f auth=Bearer %s url=postgresql://nexa:%s@127.0.0.1/db",
            7,
            0.5,
            "SPLIT_BEARER_SECRET",
            "SPLIT_DB_PASS",
            extra={"authorization": "Bearer EXTRA_SECRET", "safe_field": "visible"},
        )
        # 2. Dict formatting args
        test_logger.info(
            "Actor %(actor)s secret=%(password)s",
            {"actor": "bob", "password": "DICT_ARG_PASSWORD"},
        )
        # 3. Exception with embedded URL credentials, Bearer token, and inline secret
        try:
            raise RuntimeError(
                f"Connect failed for {db_url} with Bearer EXC_BEARER_SECRET password=EXC_INLINE_PW"
            )
        except RuntimeError:
            test_logger.exception("Unhandled error during operation")
    finally:
        test_logger.handlers.clear()

    json_output = json_stream.getvalue()
    console_output = console_stream.getvalue()

    for secret_value in (
        "SPLIT_BEARER_SECRET",
        "SPLIT_DB_PASS",
        "EXTRA_SECRET",
        "DICT_ARG_PASSWORD",
        "TOP_SECRET_DB_PASS",
        "EXC_BEARER_SECRET",
        "EXC_INLINE_PW",
    ):
        assert secret_value not in json_output
        assert secret_value not in console_output

    lines = [json.loads(line) for line in json_output.strip().splitlines()]
    assert len(lines) == 3
    assert "Count=7 ratio=0.50" in lines[0]["message"]
    assert lines[0]["context"]["authorization"] == REDACTED
    assert lines[0]["context"]["safe_field"] == "visible"
    assert "Actor bob" in lines[1]["message"]
    assert "exception" in lines[2]
    assert REDACTED in lines[2]["exception"]


def test_log_redaction_scrubs_bare_jwts_csrf_and_cookie_headers() -> None:
    bare_jwt = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJzdWIiOiJ1c2VyLTEyMyIsInJvbGUiOiJhZG1pbiJ9."
        "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    )
    sample = (
        f"token={bare_jwt} "
        "x-csrf-token: CSRF_HDR_SECRET_888 "
        "nexa_refresh_token=REFRESH_COOKIE_SECRET_999 "
        "nexa_csrf_token=CSRF_COOKIE_SECRET_777\n"
        "Cookie: nexa_refresh_token=INLINE_COOKIE_VAL; nexa_csrf_token=INLINE_CSRF_VAL\n"
        "Set-Cookie: nexa_refresh_token=SET_COOKIE_VAL; HttpOnly; Path=/api/v1/auth"
    )
    scrubbed = redact_string(sample)
    for secret_val in (
        "eyJzdWIiOiJ1c2VyLTEyMyIsInJvbGUiOiJhZG1pbiJ9",
        "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
        "CSRF_HDR_SECRET_888",
        "REFRESH_COOKIE_SECRET_999",
        "CSRF_COOKIE_SECRET_777",
        "INLINE_COOKIE_VAL",
        "INLINE_CSRF_VAL",
        "SET_COOKIE_VAL",
    ):
        assert secret_val not in scrubbed
    assert REDACTED in scrubbed

    redacted_map = redact_value(
        {
            "x-csrf-token": "CSRF_MAP_VAL",
            "set-cookie": "nexa_refresh_token=SECRET",
            "safe": "hello",
        }
    )
    assert redacted_map["x-csrf-token"] == REDACTED
    assert redacted_map["set-cookie"] == REDACTED
    assert redacted_map["safe"] == "hello"

    # Bare JWT ending in base64url hyphen '-' must be fully redacted without trailing '-'.
    jwt_trailing_hyphen = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJzdWIiOiJ1c2VyLTEyMyIsInJvbGUiOiJ1c2VyIn0."
        "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5-"
    )
    assert redact_string(f"raw {jwt_trailing_hyphen} end") == f"raw {REDACTED} end"


def test_production_hardening_qdrant_workers_docs_and_rate_limiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strong = _strong_test_secret()
    qdrant_secret = _strong_test_secret()

    staging_kwargs: dict[str, Any] = {
        "_env_file": None,
        "env": "staging",
        "database_url": "postgresql+psycopg://nexa:secret@127.0.0.1:5432/nexa_ai",
        "secret_key": strong,
        "cors_origins": "https://staging.nexa.example",
        "allowed_hosts": "staging-api.nexa.example",
    }

    # Multi-worker WEB_CONCURRENCY must fail closed in production/staging.
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    with pytest.raises(ConfigurationError, match="WEB_CONCURRENCY=2"):
        validate_runtime_security(Settings(**_prod_base_kwargs(), secret_key=strong))
    with pytest.raises(ConfigurationError, match="WEB_CONCURRENCY=2"):
        validate_runtime_security(Settings(**staging_kwargs))

    monkeypatch.setenv("WEB_CONCURRENCY", "abc")
    with pytest.raises(ConfigurationError, match="WEB_CONCURRENCY must be set to '1'"):
        validate_runtime_security(Settings(**_prod_base_kwargs(), secret_key=strong))

    monkeypatch.setenv("WEB_CONCURRENCY", "1")
    validate_runtime_security(Settings(**_prod_base_kwargs(), secret_key=strong))
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)

    # Disabling rate limiting or enabling OpenAPI docs in production must fail.
    with pytest.raises(ConfigurationError, match="NEXA_RATE_LIMIT_ENABLED"):
        validate_runtime_security(
            Settings(**_prod_base_kwargs(), secret_key=strong, rate_limit_enabled=False)
        )
    with pytest.raises(ConfigurationError, match="NEXA_DOCS_ENABLED"):
        validate_runtime_security(
            Settings(**_prod_base_kwargs(), secret_key=strong, docs_enabled=True)
        )

    # Qdrant security validation when NEXA_QDRANT_URL is configured.
    with pytest.raises(ConfigurationError, match="NEXA_QDRANT_API_KEY is required"):
        validate_runtime_security(
            Settings(**_prod_base_kwargs(), secret_key=strong, qdrant_url="http://qdrant:6333")
        )
    with pytest.raises(ConfigurationError, match="placeholder"):
        validate_runtime_security(
            Settings(
                **_prod_base_kwargs(),
                secret_key=strong,
                qdrant_url="http://qdrant:6333",
                qdrant_api_key=SecretStr("CHANGE_ME_QDRANT_KEY"),
            )
        )
    with pytest.raises(ConfigurationError, match="valid HTTP/HTTPS URL"):
        validate_runtime_security(
            Settings(
                **_prod_base_kwargs(),
                secret_key=strong,
                qdrant_url="ftp://qdrant:6333",
                qdrant_api_key=qdrant_secret,
            )
        )
    with pytest.raises(ConfigurationError, match="Remote NEXA_QDRANT_URL"):
        validate_runtime_security(
            Settings(
                **_prod_base_kwargs(),
                secret_key=strong,
                qdrant_url="http://qdrant.internal.example:6333",
                qdrant_api_key=qdrant_secret,
            )
        )
    with pytest.raises(ConfigurationError, match="high-entropy random secret"):
        validate_runtime_security(
            Settings(
                **_prod_base_kwargs(),
                secret_key=strong,
                qdrant_url="http://qdrant:6333",
                qdrant_api_key=SecretStr("short-weak-key"),
            )
        )
    with pytest.raises(ConfigurationError, match="embedded credentials"):
        validate_runtime_security(
            Settings(
                **_prod_base_kwargs(),
                secret_key=strong,
                qdrant_url="https://user:pass@qdrant.nexa.example:6333",
                qdrant_api_key=qdrant_secret,
            )
        )
    with pytest.raises(ConfigurationError, match="query strings"):
        validate_runtime_security(
            Settings(
                **_prod_base_kwargs(),
                secret_key=strong,
                qdrant_url="https://qdrant.nexa.example:6333?token=foo",
                qdrant_api_key=qdrant_secret,
            )
        )
    with pytest.raises(ConfigurationError, match="fragments"):
        validate_runtime_security(
            Settings(
                **_prod_base_kwargs(),
                secret_key=strong,
                qdrant_url="https://qdrant.nexa.example:6333#frag",
                qdrant_api_key=qdrant_secret,
            )
        )
    # Local development continues working without Qdrant API key or TLS.
    validate_runtime_security(
        Settings(
            _env_file=None,
            env="development",
            qdrant_url="http://127.0.0.1:6333",
            qdrant_api_key=None,
        )
    )

    # Internal compose DNS (`http://qdrant:6333`) and remote HTTPS pass with strong key.
    validate_runtime_security(
        Settings(
            **_prod_base_kwargs(),
            secret_key=strong,
            qdrant_url="http://qdrant:6333",
            qdrant_api_key=qdrant_secret,
        )
    )
    validate_runtime_security(
        Settings(
            **_prod_base_kwargs(),
            secret_key=strong,
            qdrant_url="https://qdrant.nexa.example:6333",
            qdrant_api_key=qdrant_secret,
        )
    )
