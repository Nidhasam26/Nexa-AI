"""SQLAlchemy 2.0 database foundation with lazy engine initialization."""

from collections.abc import Generator

from sqlalchemy import Engine, MetaData, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ConfigurationError

# Naming convention ensures predictable Alembic migration constraint names.
NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base declarative model for all SQLAlchemy ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class DatabaseManager:
    """Manages SQLAlchemy Engine and Session lifecycle without eager network I/O."""

    def __init__(self, database_url: str | None) -> None:
        self._database_url = database_url
        self._engine: Engine | None = None
        self._session_factory: sessionmaker[Session] | None = None

    @property
    def is_configured(self) -> bool:
        """Return True if a database URL was supplied."""
        return bool(self._database_url and self._database_url.strip())

    def get_engine(self) -> Engine:
        """Lazily create and return the SQLAlchemy Engine."""
        if not self.is_configured or self._database_url is None:
            raise ConfigurationError(
                "Database URL is not configured. Set NEXA_DATABASE_URL in your environment."
            )
        if self._engine is None:
            self._engine = create_engine(
                self._database_url,
                pool_pre_ping=True,
                future=True,
            )
            self._session_factory = sessionmaker(
                bind=self._engine,
                autoflush=False,
                autocommit=False,
                expire_on_commit=False,
            )
        return self._engine

    def get_session_factory(self) -> sessionmaker[Session]:
        """Return the configured sessionmaker, initializing the engine if needed."""
        if self._session_factory is None:
            self.get_engine()
        assert self._session_factory is not None
        return self._session_factory

    def session_scope(self) -> Generator[Session, None, None]:
        """Yield a managed database session and close it safely."""
        session = self.get_session_factory()()
        try:
            yield session
        finally:
            session.close()

    def dispose(self) -> None:
        """Dispose of connection pools when the application shuts down."""
        if self._engine is not None:
            self._engine.dispose()
            self._engine = None
            self._session_factory = None


def create_database_manager(settings: Settings) -> DatabaseManager:
    """Create a DatabaseManager from application settings."""
    raw_url = settings.database_url.get_secret_value() if settings.database_url else None
    return DatabaseManager(raw_url)
