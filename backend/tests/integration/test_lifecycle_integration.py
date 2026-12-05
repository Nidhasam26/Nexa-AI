"""Phase 1.7 integration tests for ApplicationLifecycle across FastAPI, DB, events, and tasks."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar

import pytest
from fastapi import Depends, FastAPI
from pydantic import SecretStr
from sqlalchemy import text

from nexa_ai.api.dependencies import get_db_manager, get_event_dispatcher, get_task_manager
from nexa_ai.communication import BackgroundTaskManager, BaseEvent, EventDispatcher
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseManager

pytestmark = pytest.mark.integration


@dataclass(frozen=True, slots=True, kw_only=True)
class _LifecycleDrainEvent(BaseEvent):
    event_type: ClassVar[str] = "integration.lifecycle.drain"
    label: str


async def test_full_lifespan_coordinates_db_events_and_background_tasks(
    sqlite_database_url: str,
    open_integration_app: Callable[..., Any],
) -> None:
    task_started = asyncio.Event()
    allow_finish = asyncio.Event()
    observed_events: list[tuple[str, str | None]] = []
    db_probe_results: list[int] = []
    captured_app: list[FastAPI] = []

    async def _on_drain(event: _LifecycleDrainEvent) -> None:
        observed_events.append((event.label, event.correlation_id))

    def _configure(app: FastAPI) -> None:
        @app.post("/api/v1/_it-lifecycle-submit")
        async def _submit_db_task(
            db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
            dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
            task_manager: BackgroundTaskManager = Depends(get_task_manager),  # noqa: B008
        ) -> dict[str, str]:
            async def _drain_job() -> None:
                task_started.set()
                await asyncio.wait_for(allow_finish.wait(), timeout=2.0)
                assert db_manager.is_initialized is True
                gen = db_manager.session_scope()
                session = next(gen)
                try:
                    value = int(session.execute(text("SELECT 1")).scalar_one())
                    db_probe_results.append(value)
                finally:
                    gen.close()
                await dispatcher.publish(_LifecycleDrainEvent(label="bg-db-ok"))

            managed = task_manager.submit("lifecycle-db-drain", _drain_job())
            return {"task_id": managed.task_id}

    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Lifecycle-IT",
        env="testing",
        database_url=SecretStr(sqlite_database_url),
        max_background_tasks=4,
        task_shutdown_timeout_seconds=2.0,
    )

    releaser: asyncio.Task[None] | None = None
    try:
        async with open_integration_app(settings=settings, configure_app=_configure) as (
            app,
            client,
        ):
            captured_app.append(app)
            assert app.state.lifecycle.state == "running"
            assert app.state.task_manager.state == "running"
            assert app.state.db_manager.is_initialized is True

            app.state.event_dispatcher.subscribe(_LifecycleDrainEvent, _on_drain)
            assert app.state.event_dispatcher.handler_count(_LifecycleDrainEvent) == 1

            resp = await client.post(
                "/api/v1/_it-lifecycle-submit",
                headers={"X-Request-ID": "req-lifecycle-001"},
            )
            assert resp.status_code == 200
            await asyncio.wait_for(task_started.wait(), timeout=2.0)
            assert app.state.task_manager.active_count == 1

            async def _release_during_shutdown() -> None:
                loop = asyncio.get_running_loop()
                deadline = loop.time() + 2.0
                while app.state.task_manager.state != "shutting_down":
                    assert loop.time() < deadline
                    await asyncio.sleep(0.005)
                allow_finish.set()

            releaser = asyncio.create_task(_release_during_shutdown())
    finally:
        if releaser is not None:
            await asyncio.wait_for(releaser, timeout=2.0)

    app_after = captured_app[0]
    assert db_probe_results == [1]
    assert observed_events == [("bg-db-ok", "req-lifecycle-001")]
    assert app_after.state.lifecycle.state == "stopped"
    assert app_after.state.task_manager.state == "stopped"
    assert app_after.state.task_manager.active_count == 0
    assert app_after.state.task_manager.completed_count == 1
    assert app_after.state.event_dispatcher.handler_count() == 0
    assert app_after.state.db_manager.is_initialized is False


async def test_lifespan_startup_survives_unreachable_database_and_shuts_down_cleanly(
    open_integration_app: Callable[..., Any],
) -> None:
    sentinel = "LIFECYCLE_UNREACHABLE_SECRET_123"
    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Unreachable-IT",
        env="testing",
        database_url=SecretStr(
            f"postgresql+psycopg://nexa:{sentinel}@127.0.0.1:59999/nexa_ai"
        ),
        db_connect_timeout=1,
    )
    captured_app: list[FastAPI] = []

    async with open_integration_app(settings=settings) as (app, client):
        captured_app.append(app)
        assert app.state.lifecycle.state == "running"
        assert app.state.task_manager.state == "running"

        health_resp = await client.get("/api/v1/health")
        assert health_resp.status_code == 200
        assert health_resp.json()["status"] == "degraded"
        assert sentinel not in health_resp.text

        ready_resp = await client.get("/api/v1/health/ready")
        assert ready_resp.status_code == 503
        assert ready_resp.json()["error"]["details"]["database_state"] == "unhealthy"
        assert sentinel not in ready_resp.text

    app_after = captured_app[0]
    assert app_after.state.lifecycle.state == "stopped"
    assert app_after.state.task_manager.state == "stopped"
    assert app_after.state.db_manager.is_initialized is False


async def test_multiple_app_instances_maintain_strict_resource_isolation(
    tmp_path: Any,
    open_integration_app: Callable[..., Any],
) -> None:
    db_a = f"sqlite+pysqlite:///{(tmp_path / 'app_a.db').as_posix()}"
    db_b = f"sqlite+pysqlite:///{(tmp_path / 'app_b.db').as_posix()}"

    settings_a = Settings(
        _env_file=None,
        app_name="Nexa-App-A",
        env="testing",
        database_url=SecretStr(db_a),
        max_background_tasks=2,
    )
    settings_b = Settings(
        _env_file=None,
        app_name="Nexa-App-B",
        env="testing",
        database_url=SecretStr(db_b),
        max_background_tasks=5,
    )

    events_a: list[str] = []
    events_b: list[str] = []

    async def _handler_a(event: _LifecycleDrainEvent) -> None:
        events_a.append(event.label)

    async def _handler_b(event: _LifecycleDrainEvent) -> None:
        events_b.append(event.label)

    async with (
        open_integration_app(settings=settings_a) as (app_a, client_a),
        open_integration_app(settings=settings_b) as (app_b, client_b),
    ):
        assert app_a.state.event_dispatcher is not app_b.state.event_dispatcher
        assert app_a.state.task_manager is not app_b.state.task_manager
        assert app_a.state.db_manager is not app_b.state.db_manager
        assert app_a.state.lifecycle is not app_b.state.lifecycle
        assert app_a.state.task_manager.max_concurrent_tasks == 2
        assert app_b.state.task_manager.max_concurrent_tasks == 5

        app_a.state.event_dispatcher.subscribe(_LifecycleDrainEvent, _handler_a)
        app_b.state.event_dispatcher.subscribe(_LifecycleDrainEvent, _handler_b)

        await app_a.state.event_dispatcher.publish(_LifecycleDrainEvent(label="only-a"))
        assert events_a == ["only-a"]
        assert events_b == []

        resp_a = await client_a.get("/api/v1/health")
        resp_b = await client_b.get("/api/v1/health")
        assert resp_a.json()["service"] == "Nexa-App-A"
        assert resp_b.json()["service"] == "Nexa-App-B"

    assert app_a.state.lifecycle.state == "stopped"
    assert app_b.state.lifecycle.state == "stopped"
    assert app_a.state.event_dispatcher.handler_count() == 0
    assert app_b.state.event_dispatcher.handler_count() == 0
    assert app_a.state.db_manager.is_initialized is False
    assert app_b.state.db_manager.is_initialized is False
