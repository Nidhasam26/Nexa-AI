"""Unit tests for SQLAlchemy database connectivity, pooling, and lifecycle management."""

import pytest
from sqlalchemy import text

from nexa_ai.core.database import Base, DatabaseManager
from nexa_ai.core.exceptions import ConfigurationError

pytestmark = pytest.mark.unit


def test_database_manager_raises_when_unconfigured() -> None:
    manager = DatabaseManager(database_url=None)
    assert manager.is_configured is False
    assert manager.is_initialized is False
    with pytest.raises(ConfigurationError):
        manager.get_engine()


def test_database_manager_lazy_initialization_and_dispose() -> None:
    manager = DatabaseManager(database_url="sqlite+pysqlite:///:memory:")
    assert manager.is_configured is True
    assert manager.is_initialized is False

    engine = manager.get_engine()
    assert engine is not None
    assert manager.is_initialized is True

    health = manager.check_connection()
    assert health.state == "healthy"
    assert health.latency_ms is not None
    assert health.latency_ms >= 0.0

    manager.dispose()
    assert manager.is_initialized is False
    assert Base.metadata.naming_convention


def test_database_manager_check_connection_not_configured() -> None:
    manager = DatabaseManager(database_url=None)
    health = manager.check_connection()
    assert health.state == "not_configured"
    assert health.latency_ms is None


def test_database_manager_malformed_url_does_not_leak_secrets() -> None:
    sentinel = "SUPER_SECRET_PASSWORD_12345"
    manager = DatabaseManager(database_url=f"not-a-valid-url://{sentinel}@bad")
    health = manager.check_connection()
    assert health.state == "unhealthy"
    assert sentinel not in health.detail


def test_database_manager_session_scope_rolls_back_on_error() -> None:
    manager = DatabaseManager(database_url="sqlite+pysqlite:///:memory:")
    with manager.get_engine().begin() as conn:
        conn.execute(text("CREATE TABLE sample_items (id INTEGER PRIMARY KEY, label TEXT)"))

    gen = manager.session_scope()
    session = next(gen)
    session.execute(text("INSERT INTO sample_items (id, label) VALUES (1, 'rolled_back')"))
    with pytest.raises(RuntimeError, match="forced failure"):
        gen.throw(RuntimeError("forced failure"))

    with manager.get_engine().connect() as conn:
        count = conn.execute(text("SELECT COUNT(*) FROM sample_items")).scalar_one()
    assert count == 0
    manager.dispose()
