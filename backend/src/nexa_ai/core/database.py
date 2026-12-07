"""SQLAlchemy 2.0 database connectivity, pooling, timeouts, and lifecycle management."""

import asyncio
import logging
import threading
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
MAX_CONCURRENT_HEALTH_PROBES: int = 4


def build_postgres_timeout_options(
    raw_url: str,
    *,
    statement_timeout_ms: int,
    lock_timeout_ms: int,
    idle_in_transaction_timeout_ms: int | None = None,
) -> str:
    """Build PostgreSQL startup ``options`` merging any pre-existing URL options verbatim.

    SQLAlchemy overrides URL query keys when ``connect_args`` supplies the same key.
    Merging existing ``options`` from ``raw_url`` preserves provider-specific parameters
    (such as endpoint IDs, search paths, or space-containing values) while appending
    validated integer timeout flags last so PostgreSQL enforces our configured bounds.
    """
    if statement_timeout_ms <= 0 or lock_timeout_ms <= 0:
        raise ValueError("PostgreSQL statement_timeout_ms and lock_timeout_ms must be positive.")
    if idle_in_transaction_timeout_ms is not None and idle_in_transaction_timeout_ms <= 0:
        raise ValueError("PostgreSQL idle_in_transaction_timeout_ms must be positive.")

    try:
        parsed_url = make_url(raw_url)
    except Exception as exc:
        raise ConfigurationError("Configured NEXA_DATABASE_URL is malformed.") from exc

    existing = parsed_url.query.get("options")
    parts: list[str] = []
    if isinstance(existing, str):
        stripped = existing.strip()
        if stripped:
            parts.append(stripped)
    elif isinstance(existing, tuple):
        for item in existing:
            stripped = item.strip()
            if stripped:
                parts.append(stripped)

    parts.append(f"-c statement_timeout={int(statement_timeout_ms)}")
    parts.append(f"-c lock_timeout={int(lock_timeout_ms)}")
    if idle_in_transaction_timeout_ms is not None:
        parts.append(
            f"-c idle_in_transaction_session_timeout={int(idle_in_transaction_timeout_ms)}"
        )
    return " ".join(parts)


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


@dataclass(frozen=True, slots=True)
class DatabaseQuiescenceStatus:
    """Snapshot of active tracked DB operations and checked-out pool connections."""

    active_sessions: int
    active_probes: int
    checked_out: int

    @property
    def is_quiescent(self) -> bool:
        """Return True only when zero tracked sessions, probes, or pool checkouts remain."""
        return (
            self.active_sessions == 0
            and self.active_probes == 0
            and self.checked_out == 0
        )


class DatabaseManager:
    """Manages SQLAlchemy Engine, pooling, timeouts, atomic tracking, and Session lifecycle."""

    def __init__(
        self,
        database_url: str | None,
        *,
        pool_size: int = 5,
        max_overflow: int = 5,
        pool_timeout: int = 10,
        pool_recycle: int = 1800,
        connect_timeout: int = 3,
        statement_timeout_ms: int = 15_000,
        lock_timeout_ms: int = 5_000,
        idle_in_transaction_timeout_ms: int = 30_000,
        health_check_timeout_seconds: float = 3.0,
        echo: bool = False,
    ) -> None:
        self._database_url = database_url
        self._pool_size = pool_size
        self._max_overflow = max_overflow
        self._pool_timeout = pool_timeout
        self._pool_recycle = pool_recycle
        self._connect_timeout = connect_timeout
        self._statement_timeout_ms = statement_timeout_ms
        self._lock_timeout_ms = lock_timeout_ms
        self._idle_in_transaction_timeout_ms = idle_in_transaction_timeout_ms
        self._health_check_timeout_seconds = max(0.5, float(health_check_timeout_seconds))
        self._echo = echo

        # Single reentrant lock protecting engine lifecycle, shutdown flag, and active op counts.
        self._state_lock = threading.RLock()
        self._ops_drained = threading.Condition(self._state_lock)
        self._shutting_down = False
        self._active_sessions = 0
        self._active_probes = 0
        self._engine: Engine | None = None
        self._session_factory: sessionmaker[Session] | None = None

    @property
    def is_configured(self) -> bool:
        """Return True if a non-empty database URL was supplied."""
        return bool(self._database_url and self._database_url.strip())

    @property
    def is_initialized(self) -> bool:
        """Return True when the underlying SQLAlchemy Engine has been created."""
        with self._state_lock:
            return self._engine is not None

    @property
    def is_shutting_down(self) -> bool:
        """Return True once ``begin_shutdown()`` has blocked new database admission."""
        with self._state_lock:
            return self._shutting_down

    @property
    def active_sessions(self) -> int:
        """Return the number of currently tracked active sessions (UoW + session_scope)."""
        with self._state_lock:
            return self._active_sessions

    @property
    def active_probes(self) -> int:
        """Return the number of currently executing health-check probes."""
        with self._state_lock:
            return self._active_probes

    @property
    def health_check_timeout_seconds(self) -> float:
        """Return the configured wall-clock and query timeout for DB health probes."""
        return self._health_check_timeout_seconds

    def allow_connections(self) -> None:
        """Re-enable database admission (used when retrying startup after transient failure)."""
        with self._state_lock:
            self._shutting_down = False

    def begin_shutdown(self) -> None:
        """Atomically block all new session, probe, and lazy engine admission."""
        with self._state_lock:
            self._shutting_down = True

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
            options = build_postgres_timeout_options(
                raw_url,
                statement_timeout_ms=self._statement_timeout_ms,
                lock_timeout_ms=self._lock_timeout_ms,
                idle_in_transaction_timeout_ms=self._idle_in_transaction_timeout_ms,
            )
            kwargs.update(
                {
                    "pool_size": self._pool_size,
                    "max_overflow": self._max_overflow,
                    "pool_timeout": self._pool_timeout,
                    "pool_recycle": self._pool_recycle,
                    "connect_args": {
                        "connect_timeout": self._connect_timeout,
                        "options": options,
                    },
                }
            )
        return kwargs

    def get_engine(self) -> Engine:
        """Lazily create and return the SQLAlchemy Engine under ``_state_lock``."""
        with self._state_lock:
            if self._shutting_down:
                raise ConfigurationError("Database is shutting down.")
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
        with self._state_lock:
            if self._shutting_down:
                raise ConfigurationError("Database is shutting down.")
            if self._session_factory is None:
                self.get_engine()
            assert self._session_factory is not None
            return self._session_factory

    def open_tracked_session(self) -> Session:
        """Atomically verify admission, register an active session, and return a Session."""
        with self._state_lock:
            if self._shutting_down:
                raise ConfigurationError("Database is shutting down.")
            factory = self.get_session_factory()
            self._active_sessions += 1
        try:
            return factory()
        except BaseException:
            self.finish_tracked_session()
            raise

    def finish_tracked_session(self) -> None:
        """Unregister one completed tracked session and wake shutdown waiters if drained."""
        with self._state_lock:
            self._active_sessions = max(0, self._active_sessions - 1)
            if self._active_sessions == 0 and self._active_probes == 0:
                self._ops_drained.notify_all()

    def session_scope(self) -> Generator[Session, None, None]:
        """Yield a tracked database session, protecting original errors on rollback failure."""
        session = self.open_tracked_session()
        prior_exc: BaseException | None = None
        try:
            yield session
        except BaseException as exc:
            prior_exc = exc
            try:
                session.rollback()
            except Exception as rb_exc:
                logger.warning(
                    "Database session rollback failed while handling prior exception",
                    extra={
                        "error_type": type(rb_exc).__name__,
                        "original_error_type": type(exc).__name__,
                    },
                )
            raise
        finally:
            try:
                if prior_exc is not None:
                    try:
                        session.close()
                    except Exception as close_exc:
                        logger.warning(
                            "Database session close failed while handling prior exception",
                            extra={
                                "error_type": type(close_exc).__name__,
                                "original_error_type": type(prior_exc).__name__,
                            },
                        )
                else:
                    session.close()
            finally:
                self.finish_tracked_session()

    def check_connection(self) -> DatabaseHealth:
        """Execute a bounded live SELECT 1 probe with atomic admission and probe tracking."""
        if not self.is_configured:
            return DatabaseHealth(
                state="not_configured",
                detail="Database is not configured.",
                latency_ms=None,
            )

        started = time.perf_counter()
        deadline = time.monotonic() + self._health_check_timeout_seconds

        try:
            with self._state_lock:
                if self._shutting_down:
                    return DatabaseHealth(
                        state="unhealthy",
                        detail="Database is shutting down.",
                        latency_ms=0.0,
                    )
                if self._active_probes >= MAX_CONCURRENT_HEALTH_PROBES:
                    logger.warning(
                        "Database health probe rejected: concurrent probe limit reached",
                        extra={"max_concurrent_probes": MAX_CONCURRENT_HEALTH_PROBES},
                    )
                    return DatabaseHealth(
                        state="unhealthy",
                        detail="Database connectivity check timed out.",
                        latency_ms=0.0,
                    )
                engine = self.get_engine()
                self._active_probes += 1
        except (SQLAlchemyError, OSError, ConfigurationError) as exc:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            logger.warning(
                "Database connectivity check failed",
                extra={"error_type": type(exc).__name__, "latency_ms": latency_ms},
            )
            return DatabaseHealth(
                state="unhealthy",
                detail="Database connectivity check failed.",
                latency_ms=latency_ms,
            )

        try:
            with engine.connect() as connection:
                remaining_seconds = deadline - time.monotonic()
                if remaining_seconds <= 0.0:
                    latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
                    logger.warning(
                        "Database connectivity check exceeded timeout budget during checkout",
                        extra={"latency_ms": latency_ms},
                    )
                    return DatabaseHealth(
                        state="unhealthy",
                        detail="Database connectivity check timed out.",
                        latency_ms=latency_ms,
                    )
                if connection.dialect.name == "postgresql":
                    probe_ms = max(100, int(remaining_seconds * 1000.0))
                    connection.execute(text(f"SET LOCAL statement_timeout = {probe_ms}"))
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
        finally:
            with self._state_lock:
                self._active_probes = max(0, self._active_probes - 1)
                if self._active_sessions == 0 and self._active_probes == 0:
                    self._ops_drained.notify_all()

    def get_pool_status(self) -> DatabasePoolStatus:
        """Return a sanitized read-only pool snapshot without initializing an idle engine."""
        with self._state_lock:
            engine = self._engine
        if not self.is_configured or engine is None:
            return DatabasePoolStatus(
                is_configured=self.is_configured,
                is_initialized=engine is not None,
            )

        pool = engine.pool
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

    def wait_for_active_ops(self, timeout_seconds: float) -> DatabaseQuiescenceStatus:
        """Wait up to ``timeout_seconds`` for tracked sessions and probes to drain."""
        wait_budget = max(0.0, float(timeout_seconds))
        with self._state_lock:
            if self._active_sessions > 0 or self._active_probes > 0:
                self._ops_drained.wait_for(
                    lambda: self._active_sessions == 0 and self._active_probes == 0,
                    timeout=wait_budget,
                )
            active_sessions = self._active_sessions
            active_probes = self._active_probes
        pool_status = self.get_pool_status()
        checked_out = pool_status.checked_out or 0
        return DatabaseQuiescenceStatus(
            active_sessions=active_sessions,
            active_probes=active_probes,
            checked_out=checked_out,
        )

    def dispose(self) -> None:
        """Dispose of connection pools cleanly during application shutdown."""
        with self._state_lock:
            engine = self._engine
            self._engine = None
            self._session_factory = None
        if engine is not None:
            engine.dispose()
            logger.info("Database connection pool disposed")

    async def dispose_async(self) -> None:
        """Dispose pools off the event loop for network dialects and on-thread for SQLite."""
        with self._state_lock:
            engine = self._engine
            is_sqlite = engine is not None and engine.dialect.name == "sqlite"
        if engine is None or is_sqlite:
            self.dispose()
            return
        await asyncio.to_thread(self.dispose)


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
        statement_timeout_ms=settings.db_statement_timeout_ms,
        lock_timeout_ms=settings.db_lock_timeout_ms,
        idle_in_transaction_timeout_ms=settings.db_idle_in_transaction_timeout_ms,
        health_check_timeout_seconds=settings.db_health_check_timeout_seconds,
        echo=settings.db_echo,
    )


__all__ = [
    "Base",
    "MAX_CONCURRENT_HEALTH_PROBES",
    "NAMING_CONVENTION",
    "DatabaseHealth",
    "DatabaseHealthState",
    "DatabaseManager",
    "DatabasePoolStatus",
    "DatabaseQuiescenceStatus",
    "build_postgres_timeout_options",
    "create_database_manager",
]
