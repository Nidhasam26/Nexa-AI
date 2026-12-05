"""Unit tests for environment-driven application settings."""

import pytest

from nexa_ai.core.config import Settings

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
