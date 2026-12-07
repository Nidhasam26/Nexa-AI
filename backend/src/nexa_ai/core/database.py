"""SQLAlchemy 2.0 database connectivity, pooling, and lifecycle management."""

import logging
import time
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ConfigurationError
from nexa_ai.core.orm import NAMING_CONVENTION, Base

logger = logging.getLogger("nexa_ai.core.database")

DatabaseHealthState = Literal["not_configured", "healthy", "unhealthy"]


@dataclass(frozen=True, slots=True)
class DatabaseHealth:
    """Sanitized result of a live database connectivity probe."""

    state: DatabaseHealthState
    detail: str
    latency_ms: float | None = None


@dataclass(frozen=True, slots=True)
class DatabasePoolStatus:
    """Read-only, sanitized SQLAlchemy connection pool telemetry snapshot."""

    is_configured: bool
    is_initialized: bool
    pool_class: str | None = None
    pool_size: int | None = None
    checked_in: int | None = None
    checked_out: int | None = None
    overflow: int | None = None
    max_overflow: int | None = None


class DatabaseManager:
    """Manages SQLAlchemy Engine, pooling, health checks, and Session lifecycle."""

    def __init__(
        self,
        database_url: str | None,
        *,
        pool_size: int = 5,
        max_overflow: int = 5,
        pool_timeout: int = 10,
        pool_recycle: int = 1800,
        connect_timeout: int = 3,
        echo: bool = False,
    ) -> None:
        self._database_url = database_url
        self._pool_size = pool_size
        self._max_overflow = max_overflow
        self._pool_timeout = pool_timeout
        self._pool_recycle = pool_recycle
        self._connect_timeout = connect_timeout
        self._echo = echo
        self._engine: Engine | None = None
        self._session_factory: sessionmaker[Session] | None = None

    @property
    def is_configured(self) -> bool:
        """Return True if a non-empty database URL was supplied."""
        return bool(self._database_url and self._database_url.strip())

    @property
    def is_initialized(self) -> bool:
        """Return True when the underlying SQLAlchemy Engine has been created."""
        return self._engine is not None

    def _build_engine_kwargs(self, raw_url: str) -> dict[str, Any]:
        """Build dialect-appropriate SQLAlchemy engine options without leaking credentials."""
        try:
            backend_name = make_url(raw_url).get_backend_name()
        except Exception as exc:
            raise ConfigurationError(
                "Configured NEXA_DATABASE_URL is malformed."
            ) from exc

        kwargs: dict[str, Any] = {
            "pool_pre_ping": True,
            "echo": self._echo,
            "future": True,
        }
        if backend_name == "postgresql":
            kwargs.update(
                {
                    "pool_size": self._pool_size,
                    "max_overflow": self._max_overflow,
                    "pool_timeout": self._pool_timeout,
                    "pool_recycle": self._pool_recycle,
                    "connect_args": {"connect_timeout": self._connect_timeout},
                }
            )
        return kwargs

    def get_engine(self) -> Engine:
        """Lazily create and return the SQLAlchemy Engine."""
        if not self.is_configured or self._database_url is None:
            raise ConfigurationError(
                "Database URL is not configured. Set NEXA_DATABASE_URL in your environment."
            )
        if self._engine is None:
            engine_kwargs = self._build_engine_kwargs(self._database_url)
            self._engine = create_engine(self._database_url, **engine_kwargs)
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
        """Yield a managed database session, rolling back on error and closing safely."""
        session = self.get_session_factory()()
        try:
            yield session
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def check_connection(self) -> DatabaseHealth:
        """Execute a live SELECT 1 probe and return a sanitized health result."""
        if not self.is_configured:
            return DatabaseHealth(
                state="not_configured",
                detail="Database is not configured.",
                latency_ms=None,
            )

        started = time.perf_counter()
        try:
            engine = self.get_engine()
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            return DatabaseHealth(
                state="healthy",
                detail="Database connection verified.",
                latency_ms=latency_ms,
            )
        except (SQLAlchemyError, OSError, ConfigurationError) as exc:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            # Log error type only so credentials or connection strings are never leaked.
            logger.warning(
                "Database connectivity check failed",
                extra={"error_type": type(exc).__name__, "latency_ms": latency_ms},
            )
            return DatabaseHealth(
                state="unhealthy",
                detail="Database connectivity check failed.",
                latency_ms=latency_ms,
            )

    def get_pool_status(self) -> DatabasePoolStatus:
        """Return a sanitized read-only pool snapshot without initializing an idle engine."""
        if not self.is_configured or self._engine is None:
            return DatabasePoolStatus(
                is_configured=self.is_configured,
                is_initialized=self._engine is not None,
            )

        pool = self._engine.pool
        pool_class = type(pool).__name__

        def _safe_int_call(attr: str) -> int | None:
            fn = getattr(pool, attr, None)
            if not callable(fn):
                return None
            try:
                value = fn()
            except Exception:
                return None
            return int(value) if isinstance(value, int) and not isinstance(value, bool) else None

        max_overflow_raw = getattr(pool, "_max_overflow", None)
        max_overflow = (
            int(max_overflow_raw)
            if isinstance(max_overflow_raw, int) and not isinstance(max_overflow_raw, bool)
            else None
        )
        return DatabasePoolStatus(
            is_configured=True,
            is_initialized=True,
            pool_class=pool_class,
            pool_size=_safe_int_call("size"),
            checked_in=_safe_int_call("checkedin"),
            checked_out=_safe_int_call("checkedout"),
            overflow=_safe_int_call("overflow"),
            max_overflow=max_overflow,
        )

    def dispose(self) -> None:
        """Dispose of connection pools cleanly during application shutdown."""
        if self._engine is not None:
            self._engine.dispose()
            self._engine = None
            self._session_factory = None
            logger.info("Database connection pool disposed")


def create_database_manager(settings: Settings) -> DatabaseManager:
    """Create a DatabaseManager from application settings."""
    raw_url = settings.database_url.get_secret_value() if settings.database_url else None
    return DatabaseManager(
        raw_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=settings.db_pool_recycle,
        connect_timeout=settings.db_connect_timeout,
        echo=settings.db_echo,
    )


__all__ = [
    "Base",
    "NAMING_CONVENTION",
    "DatabaseHealth",
    "DatabaseHealthState",
    "DatabaseManager",
    "DatabasePoolStatus",
    "create_database_manager",
]
