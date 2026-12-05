"""Shared function-scoped fixtures and helpers for Phase 1.7 integration tests."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.main import create_app


class _MemoryFormattedLogHandler(logging.Handler):
    """Collects formatted log lines using the active root formatter and filters."""

    def __init__(self) -> None:
        super().__init__(level=logging.NOTSET)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


@dataclass
class CapturedLogs:
    """In-memory buffer of formatted log lines from the configured root logger."""

    lines: list[str]

    def json_entries(self) -> list[dict[str, Any]]:
        """Parse JSON-formatted log lines into structured dictionaries."""
        parsed: list[dict[str, Any]] = []
        for line in self.lines:
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                parsed.append(payload)
        return parsed


@pytest.fixture
def capture_logs() -> Callable[[], Any]:
    """Return a context manager capturing formatted root log output without leaking handlers."""

    @contextmanager
    def _capture() -> Generator[CapturedLogs, None, None]:
        root_logger = logging.getLogger()
        capture_handler = _MemoryFormattedLogHandler()

        if root_logger.handlers:
            primary = root_logger.handlers[0]
            if primary.formatter is not None:
                capture_handler.setFormatter(primary.formatter)
            for log_filter in primary.filters:
                capture_handler.addFilter(log_filter)

        root_logger.addHandler(capture_handler)
        try:
            yield CapturedLogs(lines=capture_handler.lines)
        finally:
            root_logger.removeHandler(capture_handler)

    return _capture


@pytest.fixture
def sqlite_database_url(tmp_path: Path) -> str:
    """Provide a threadpool-safe file-backed SQLite database URL scoped to one test."""
    db_file = tmp_path / "nexa_integration.db"
    return f"sqlite+pysqlite:///{db_file.as_posix()}"


@pytest.fixture
def open_integration_app() -> Callable[..., Any]:
    """Return an async context manager factory creating an isolated lifespan-managed app."""

    @asynccontextmanager
    async def _open(
        *,
        settings: Settings | None = None,
        base_url: str = "http://testserver",
        raise_app_exceptions: bool = True,
        configure_app: Callable[[FastAPI], None] | None = None,
    ) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
        root_logger = logging.getLogger()
        previous_handlers = list(root_logger.handlers)
        previous_level = root_logger.level

        runtime_settings = settings or Settings(
            _env_file=None,
            app_name="Nexa-AI-Integration",
            env="testing",
            debug=False,
            log_level="INFO",
            log_format="json",
            cors_origins="http://localhost:3000",
            allowed_hosts="testserver,localhost,127.0.0.1",
            database_url=None,
            qdrant_url=None,
        )

        try:
            application = create_app(settings=runtime_settings)
            if configure_app is not None:
                configure_app(application)

            async with (
                application.router.lifespan_context(application),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(
                        app=application,
                        raise_app_exceptions=raise_app_exceptions,
                    ),
                    base_url=base_url,
                ) as client,
            ):
                yield application, client
        finally:
            root_logger.handlers.clear()
            for handler in previous_handlers:
                root_logger.addHandler(handler)
            root_logger.setLevel(previous_level)

    return _open


@pytest.fixture
def live_postgres_settings() -> Settings:
    """Load live PostgreSQL settings or skip cleanly when PostgreSQL is unavailable."""
    settings = Settings()
    if not settings.is_database_configured or settings.database_url is None:
        pytest.skip("NEXA_DATABASE_URL is not configured for PostgreSQL integration tests.")

    raw_url = settings.database_url.get_secret_value()
    if not raw_url.startswith("postgresql"):
        pytest.skip("NEXA_DATABASE_URL does not point to a PostgreSQL database.")

    probe_manager = create_database_manager(settings)
    try:
        health = probe_manager.check_connection()
        if health.state != "healthy":
            pytest.skip(f"Live PostgreSQL is unavailable (state={health.state}).")
    finally:
        probe_manager.dispose()

    return settings


@pytest.fixture
def isolated_postgres_schema(
    live_postgres_settings: Settings,
) -> Generator[tuple[Settings, str], None, None]:
    """Create a unique per-test PostgreSQL schema and unconditionally drop it on teardown."""
    schema_name = f"nexa_it_{uuid.uuid4().hex[:10]}"
    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()

    with engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema_name}"))

    try:
        yield live_postgres_settings, schema_name
    finally:
        try:
            with engine.begin() as conn:
                conn.execute(text(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE"))
            with engine.connect() as conn:
                remaining_schemas = int(
                    conn.execute(
                        text(
                            """
                            SELECT COUNT(*)
                            FROM information_schema.schemata
                            WHERE schema_name = :schema_name
                            """
                        ),
                        {"schema_name": schema_name},
                    ).scalar_one()
                )
            assert remaining_schemas == 0
        finally:
            manager.dispose()
            assert manager.is_initialized is False
