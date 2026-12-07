"""Unit tests for SQLAlchemy database connectivity, pooling, and lifecycle management."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

from nexa_ai.core.database import (
    MAX_CONCURRENT_HEALTH_PROBES,
    Base,
    DatabaseManager,
    build_postgres_timeout_options,
)
from nexa_ai.core.exceptions import ConfigurationError
from nexa_ai.core.unit_of_work import create_unit_of_work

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


def test_build_postgres_timeout_options_merges_existing_url_options_and_skips_sqlite() -> None:
    single_opts = build_postgres_timeout_options(
        "postgresql+psycopg://nexa:pw@127.0.0.1:5432/nexa_ai?options=endpoint%3Dep-123",
        statement_timeout_ms=12_000,
        lock_timeout_ms=4_000,
        idle_in_transaction_timeout_ms=25_000,
    )
    assert single_opts == (
        "endpoint=ep-123 -c statement_timeout=12000 "
        "-c lock_timeout=4000 -c idle_in_transaction_session_timeout=25000"
    )

    multi_opts = build_postgres_timeout_options(
        "postgresql+psycopg://nexa:pw@127.0.0.1:5432/nexa_ai"
        "?options=-c%20application_name%3DNexa%5C%20AI&options=endpoint%3Dep-9",
        statement_timeout_ms=60_000,
        lock_timeout_ms=5_000,
    )
    assert multi_opts == (
        "-c application_name=Nexa\\ AI endpoint=ep-9 "
        "-c statement_timeout=60000 -c lock_timeout=5000"
    )

    pg_manager = DatabaseManager(
        "postgresql+psycopg://nexa:pw@127.0.0.1:5432/nexa_ai?options=endpoint%3Dep-1",
        statement_timeout_ms=10_000,
        lock_timeout_ms=3_000,
        idle_in_transaction_timeout_ms=20_000,
    )
    pg_kwargs = pg_manager._build_engine_kwargs(
        "postgresql+psycopg://nexa:pw@127.0.0.1:5432/nexa_ai?options=endpoint%3Dep-1"
    )
    assert pg_kwargs["connect_args"]["options"] == (
        "endpoint=ep-1 -c statement_timeout=10000 "
        "-c lock_timeout=3000 -c idle_in_transaction_session_timeout=20000"
    )

    sqlite_manager = DatabaseManager("sqlite+pysqlite:///:memory:")
    sqlite_kwargs = sqlite_manager._build_engine_kwargs("sqlite+pysqlite:///:memory:")
    assert "connect_args" not in sqlite_kwargs


def test_unit_of_work_and_session_scope_preserve_original_error_on_rollback_failure() -> None:
    manager = DatabaseManager(database_url="sqlite+pysqlite:///:memory:")
    try:
        # 1. UnitOfWork preserves original ValueError even when rollback & close both raise.
        with (
            pytest.raises(ValueError, match="original domain failure"),
            create_unit_of_work(manager) as uow,
        ):
            assert manager.active_sessions == 1
            uow.session.rollback = MagicMock(side_effect=RuntimeError("rollback socket dead"))  # type: ignore[method-assign]
            uow.session.close = MagicMock(side_effect=RuntimeError("close socket dead"))  # type: ignore[method-assign]
            raise ValueError("original domain failure")
        assert manager.active_sessions == 0

        # 2. UnitOfWork non-exception exit: close() failure must NOT mask implicit rollback error.
        with (
            pytest.raises(RuntimeError, match="implicit rollback failed"),
            create_unit_of_work(manager) as uow2,
        ):
            uow2.session.execute(text("SELECT 1"))
            uow2.session.rollback = MagicMock(side_effect=RuntimeError("implicit rollback failed"))  # type: ignore[method-assign]
            uow2.session.close = MagicMock(side_effect=OSError("secondary close failed"))  # type: ignore[method-assign]
        assert manager.active_sessions == 0

        # 3. session_scope preserves original ValueError when rollback & close raise.
        gen = manager.session_scope()
        session = next(gen)
        assert manager.active_sessions == 1
        session.rollback = MagicMock(side_effect=RuntimeError("scope rollback dead"))  # type: ignore[method-assign]
        session.close = MagicMock(side_effect=RuntimeError("scope close dead"))  # type: ignore[method-assign]
        with pytest.raises(ValueError, match="original scope failure"):
            gen.throw(ValueError("original scope failure"))
        assert manager.active_sessions == 0
    finally:
        manager.dispose()


def test_health_probe_respects_concurrency_cap_remaining_budget_and_shutdown() -> None:
    manager = DatabaseManager(
        database_url="sqlite+pysqlite:///:memory:",
        health_check_timeout_seconds=0.5,
    )
    try:
        # Simulate saturated concurrent health probes -> fail fast cleanly.
        with manager._state_lock:
            manager._active_probes = MAX_CONCURRENT_HEALTH_PROBES
        saturated = manager.check_connection()
        assert saturated.state == "unhealthy"
        assert "timed out" in saturated.detail.lower()
        with manager._state_lock:
            manager._active_probes = 0

        # Simulate slow engine.connect() consuming entire budget -> skips SQL and returns unhealthy.
        fake_conn = MagicMock()
        fake_conn.dialect.name = "postgresql"
        fake_ctx = MagicMock()
        fake_ctx.__enter__.side_effect = lambda: (time.sleep(0.55), fake_conn)[1]
        fake_ctx.__exit__.return_value = False
        fake_engine = MagicMock()
        fake_engine.connect.return_value = fake_ctx
        with manager._state_lock:
            manager._engine = fake_engine
        expired = manager.check_connection()
        assert expired.state == "unhealthy"
        assert "timed out" in expired.detail.lower()
        fake_conn.execute.assert_not_called()
        assert manager.active_probes == 0

        # begin_shutdown() blocks new probes and lazy engine initialization.
        with manager._state_lock:
            manager._engine = None
        manager.begin_shutdown()
        down = manager.check_connection()
        assert down.state == "unhealthy"
        assert "shutting down" in down.detail.lower()
        with pytest.raises(ConfigurationError, match="shutting down"):
            manager.get_engine()
        assert manager.is_initialized is False
    finally:
        manager.allow_connections()
        manager.dispose()


async def test_dispose_async_offloads_non_sqlite_and_keeps_sqlite_on_current_thread() -> None:
    loop_thread_id = threading.get_ident()
    observed_dispose_threads: list[int] = []

    class _RecordingManager(DatabaseManager):
        def dispose(self) -> None:
            observed_dispose_threads.append(threading.get_ident())
            super().dispose()

    # 1. SQLite :memory: disposes on current thread (no sqlite3 thread-affinity error).
    sqlite_mgr = _RecordingManager("sqlite+pysqlite:///:memory:")
    with sqlite_mgr.get_engine().connect() as conn:
        conn.execute(text("SELECT 1"))
    await sqlite_mgr.dispose_async()
    assert observed_dispose_threads == [loop_thread_id]
    assert sqlite_mgr.is_initialized is False

    # 2. Non-SQLite dialect (e.g., postgresql) disposes on a worker thread via asyncio.to_thread.
    observed_dispose_threads.clear()
    pg_fake_mgr = _RecordingManager("postgresql+psycopg://nexa:pw@127.0.0.1:5432/nexa_ai")
    fake_pg_engine = MagicMock()
    fake_pg_engine.dialect.name = "postgresql"
    with pg_fake_mgr._state_lock:
        pg_fake_mgr._engine = fake_pg_engine
    await pg_fake_mgr.dispose_async()
    assert len(observed_dispose_threads) == 1
    assert observed_dispose_threads[0] != loop_thread_id
    fake_pg_engine.dispose.assert_called_once()
    assert pg_fake_mgr.is_initialized is False


def test_atomic_admission_races_against_begin_shutdown(tmp_path: Path) -> None:
    db_file = tmp_path / "atomic_admission_race.db"
    manager = DatabaseManager(f"sqlite+pysqlite:///{db_file.as_posix()}")
    manager.get_engine()

    # Pre-construct a UnitOfWork before shutdown; entering AFTER begin_shutdown must still fail.
    pre_uow = create_unit_of_work(manager)
    manager.begin_shutdown()
    with pytest.raises(ConfigurationError, match="shutting down"), pre_uow:
        pass
    assert manager.active_sessions == 0

    # Concurrent session_scope / UnitOfWork / check_connection vs begin_shutdown.
    manager.allow_connections()
    admitted_count = 0
    rejected_count = 0
    count_lock = threading.Lock()
    barrier = threading.Barrier(9)

    def _uow_worker() -> None:
        nonlocal admitted_count, rejected_count
        barrier.wait(timeout=5.0)
        for _ in range(25):
            try:
                with create_unit_of_work(manager) as uow:
                    assert manager.active_sessions >= 1
                    uow.session.execute(text("SELECT 1")).scalar_one()
                with count_lock:
                    admitted_count += 1
            except ConfigurationError:
                with count_lock:
                    rejected_count += 1

    def _scope_worker() -> None:
        nonlocal admitted_count, rejected_count
        barrier.wait(timeout=5.0)
        for _ in range(25):
            try:
                gen = manager.session_scope()
                session = next(gen)
                try:
                    assert manager.active_sessions >= 1
                    session.execute(text("SELECT 1")).scalar_one()
                finally:
                    gen.close()
                with count_lock:
                    admitted_count += 1
            except ConfigurationError:
                with count_lock:
                    rejected_count += 1

    def _probe_worker() -> None:
        barrier.wait(timeout=5.0)
        for _ in range(25):
            health = manager.check_connection()
            assert health.state in {"healthy", "unhealthy"}

    def _shutdown_worker() -> Any:
        barrier.wait(timeout=5.0)
        time.sleep(0.005)
        manager.begin_shutdown()
        return manager.wait_for_active_ops(timeout_seconds=2.0)

    try:
        with ThreadPoolExecutor(max_workers=9) as pool:
            futs = [pool.submit(_uow_worker) for _ in range(3)]
            futs += [pool.submit(_scope_worker) for _ in range(3)]
            futs += [pool.submit(_probe_worker) for _ in range(2)]
            shutdown_fut = pool.submit(_shutdown_worker)
            for fut in futs:
                fut.result(timeout=15.0)
            quiescence = shutdown_fut.result(timeout=15.0)

        assert quiescence.is_quiescent is True
        assert manager.active_sessions == 0
        assert manager.active_probes == 0
        assert admitted_count + rejected_count == 150
        assert rejected_count > 0
    finally:
        manager.dispose()
