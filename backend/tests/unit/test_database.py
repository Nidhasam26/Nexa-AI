"""Unit tests for lazy SQLAlchemy database foundation."""

import pytest

from nexa_ai.core.database import Base, DatabaseManager
from nexa_ai.core.exceptions import ConfigurationError

pytestmark = pytest.mark.unit


def test_database_manager_raises_when_unconfigured() -> None:
    manager = DatabaseManager(database_url=None)
    assert manager.is_configured is False
    with pytest.raises(ConfigurationError):
        manager.get_engine()


def test_database_manager_lazy_initialization_and_dispose() -> None:
    manager = DatabaseManager(database_url="sqlite+pysqlite:///:memory:")
    assert manager.is_configured is True
    engine = manager.get_engine()
    assert engine is not None

    with next(manager.session_scope()) as session:
        assert session is not None

    manager.dispose()
    assert Base.metadata.naming_convention
