"""Real PostgreSQL database integration tests for Phase 1.1."""

import httpx
import pytest
from fastapi import Depends
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.orm import Session

from nexa_ai.api.dependencies import get_db_session
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseManager, create_database_manager
from nexa_ai.main import create_app

pytestmark = pytest.mark.integration


def _load_live_postgres_settings() -> Settings:
    settings = Settings()
    if not settings.is_database_configured or settings.database_url is None:
        pytest.skip("NEXA_DATABASE_URL is not configured for PostgreSQL integration tests.")
    raw_url = settings.database_url.get_secret_value()
    if not raw_url.startswith("postgresql"):
        pytest.skip("NEXA_DATABASE_URL does not point to a PostgreSQL database.")
    return settings


def test_postgres_live_connection_and_select_one() -> None:
    settings = _load_live_postgres_settings()
    manager = create_database_manager(settings)
    try:
        health = manager.check_connection()
        assert health.state == "healthy"
        assert health.latency_ms is not None
        assert health.latency_ms >= 0.0

        gen = manager.session_scope()
        session = next(gen)
        try:
            one = session.execute(text("SELECT 1")).scalar_one()
            pg_version = session.execute(text("SELECT version()")).scalar_one()
            assert one == 1
            assert "PostgreSQL" in str(pg_version)
        finally:
            gen.close()
    finally:
        manager.dispose()
        assert manager.is_initialized is False


def test_postgres_session_lifecycle_rollback_and_dispose() -> None:
    settings = _load_live_postgres_settings()
    manager = create_database_manager(settings)
    try:
        gen = manager.session_scope()
        session = next(gen)
        session.execute(
            text("CREATE TEMP TABLE nexa_phase1_rollback_test (id INT PRIMARY KEY, note TEXT)")
        )
        session.commit()

        session.execute(
            text("INSERT INTO nexa_phase1_rollback_test (id, note) VALUES (1, 'should_rollback')")
        )
        with pytest.raises(RuntimeError, match="trigger rollback"):
            gen.throw(RuntimeError("trigger rollback"))

        # Confirm pool remains healthy and serves a clean follow-up session.
        followup = manager.session_scope()
        next_session = next(followup)
        try:
            assert next_session.execute(text("SELECT 1")).scalar_one() == 1
        finally:
            followup.close()
    finally:
        manager.dispose()
        assert manager.is_initialized is False


def test_postgres_unreachable_host_handled_safely_without_leaking_credentials() -> None:
    sentinel_secret = "NEXA_SENTINEL_DB_SECRET_999"
    manager = DatabaseManager(
        database_url=f"postgresql+psycopg://nexa:{sentinel_secret}@127.0.0.1:59999/nexa_ai",
        connect_timeout=1,
    )
    try:
        health = manager.check_connection()
        assert health.state == "unhealthy"
        assert health.latency_ms is not None
        assert sentinel_secret not in health.detail
        assert "59999" not in health.detail
    finally:
        manager.dispose()


async def test_fastapi_health_readiness_and_db_dependency_with_live_postgres() -> None:
    live_settings = _load_live_postgres_settings()
    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-PG-Integration",
        env="testing",
        database_url=live_settings.database_url,
    )
    app = create_app(settings=settings)

    @app.get("/api/v1/_test-pg-query")
    def _pg_query(session: Session = Depends(get_db_session)) -> dict[str, int]:  # noqa: B008
        value = int(session.execute(text("SELECT 42")).scalar_one())
        return {"value": value}

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        health_resp = await client.get("/api/v1/health")
        assert health_resp.status_code == 200
        health_data = health_resp.json()
        assert health_data["status"] == "ok"
        components = {item["name"]: item for item in health_data["components"]}
        assert components["postgresql"]["state"] == "healthy"
        assert components["postgresql"]["latency_ms"] >= 0.0

        ready_resp = await client.get("/api/v1/health/ready")
        assert ready_resp.status_code == 200
        ready_data = ready_resp.json()
        assert ready_data["status"] == "ready"
        assert ready_data["database"]["state"] == "healthy"

        query_resp = await client.get("/api/v1/_test-pg-query")
        assert query_resp.status_code == 200
        assert query_resp.json() == {"value": 42}


async def test_fastapi_health_and_readiness_when_postgres_unreachable() -> None:
    sentinel_secret = "NEXA_UNREACHABLE_SECRET_777"
    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-PG-Down",
        env="testing",
        database_url=SecretStr(
            f"postgresql+psycopg://nexa:{sentinel_secret}@127.0.0.1:59999/nexa_ai"
        ),
        db_connect_timeout=1,
    )
    app = create_app(settings=settings)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        health_resp = await client.get("/api/v1/health")
        assert health_resp.status_code == 200
        health_body = health_resp.json()
        assert health_body["status"] == "degraded"
        components = {item["name"]: item for item in health_body["components"]}
        assert components["postgresql"]["state"] == "unhealthy"
        assert sentinel_secret not in health_resp.text

        ready_resp = await client.get("/api/v1/health/ready")
        assert ready_resp.status_code == 503
        ready_body = ready_resp.json()
        assert ready_body["error"]["code"] == "service_unavailable"
        assert ready_body["error"]["details"]["database_state"] == "unhealthy"
        assert sentinel_secret not in ready_resp.text
