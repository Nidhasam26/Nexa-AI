"""API and lifespan tests for ApplicationLifecycle, EventDispatcher, and BackgroundTaskManager."""

import asyncio
from dataclasses import dataclass
from typing import ClassVar

import httpx
import pytest
from fastapi import Depends

from nexa_ai.api.dependencies import get_event_dispatcher, get_task_manager
from nexa_ai.communication import (
    ApplicationLifecycle,
    BackgroundTaskManager,
    BaseEvent,
    EventDispatcher,
)
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseManager
from nexa_ai.main import create_app

pytestmark = pytest.mark.api


@dataclass(frozen=True, slots=True, kw_only=True)
class _LifecycleSampleEvent(BaseEvent):
    event_type: ClassVar[str] = "test.lifecycle.sample"
    message: str


async def test_fastapi_lifespan_wires_dependencies_and_cleans_up_resources() -> None:
    app = create_app(
        settings=Settings(
            _env_file=None,
            env="testing",
            max_background_tasks=4,
            task_shutdown_timeout_seconds=0.5,
        )
    )
    observed: list[tuple[str, str | None]] = []

    async def _on_sample(event: _LifecycleSampleEvent) -> None:
        observed.append((event.message, event.correlation_id))

    @app.post("/api/v1/_test-comm")
    async def _trigger_comm(
        dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
        task_manager: BackgroundTaskManager = Depends(get_task_manager),  # noqa: B008
    ) -> dict[str, int | str]:
        result = await dispatcher.publish(_LifecycleSampleEvent(message="dispatched"))

        async def _bg_job() -> None:
            await asyncio.sleep(0.01)

        managed = task_manager.submit("route-bg-job", _bg_job())
        await managed.task
        return {
            "handlers_invoked": result.handlers_invoked,
            "task_manager_state": task_manager.state,
        }

    assert app.state.lifecycle.state == "created"
    assert app.state.task_manager.state == "created"

    async with app.router.lifespan_context(app):
        assert app.state.lifecycle.state == "running"
        assert app.state.task_manager.state == "running"

        app.state.event_dispatcher.subscribe(_LifecycleSampleEvent, _on_sample)
        assert app.state.event_dispatcher.handler_count(_LifecycleSampleEvent) == 1

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            resp = await client.post(
                "/api/v1/_test-comm",
                headers={"X-Request-ID": "trace-comm-001"},
            )
            assert resp.status_code == 200
            assert resp.json() == {
                "handlers_invoked": 1,
                "task_manager_state": "running",
            }

        assert observed == [("dispatched", "trace-comm-001")]

    # After lifespan exit, resources must be cleanly stopped and cleared.
    assert app.state.lifecycle.state == "stopped"
    assert app.state.task_manager.state == "stopped"
    assert app.state.task_manager.active_count == 0
    assert app.state.event_dispatcher.handler_count() == 0


async def test_lifecycle_shutdown_drains_tasks_before_disposing_db_and_is_idempotent() -> None:
    events_log: list[str] = []

    class _TrackingDatabaseManager(DatabaseManager):
        def dispose(self) -> None:
            events_log.append("db_disposed")
            super().dispose()

    settings = Settings(_env_file=None, env="testing")
    db_manager = _TrackingDatabaseManager(database_url="sqlite+pysqlite:///:memory:")
    db_manager.get_engine()
    dispatcher = EventDispatcher()
    task_manager = BackgroundTaskManager(max_concurrent_tasks=2, shutdown_timeout_seconds=1.0)
    lifecycle = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager,
        event_dispatcher=dispatcher,
        task_manager=task_manager,
    )

    await lifecycle.startup()
    # Duplicate startup must be a safe no-op.
    await lifecycle.startup()
    assert lifecycle.state == "running"

    async def _db_using_task() -> None:
        await asyncio.sleep(0.02)
        assert db_manager.is_initialized is True
        events_log.append("task_finished_before_db_dispose")

    task_manager.submit("db-task", _db_using_task())

    await lifecycle.shutdown()
    assert lifecycle.state == "stopped"
    assert db_manager.is_initialized is False
    assert events_log == ["task_finished_before_db_dispose", "db_disposed"]

    # Duplicate shutdown must not re-dispose or raise.
    await lifecycle.shutdown()
    assert events_log == ["task_finished_before_db_dispose", "db_disposed"]


async def test_lifecycle_startup_failure_rolls_back_resources_and_allows_retry() -> None:
    fail_once = True

    class _FlakyStartupDatabaseManager(DatabaseManager):
        def check_connection(self) -> object:  # type: ignore[override]
            self.get_engine()
            if fail_once:
                raise RuntimeError("startup database probe crashed")
            return super().check_connection()

    settings = Settings(_env_file=None, env="testing")
    db_manager = _FlakyStartupDatabaseManager(database_url="sqlite+pysqlite:///:memory:")
    dispatcher = EventDispatcher()
    task_manager = BackgroundTaskManager(max_concurrent_tasks=2, shutdown_timeout_seconds=0.5)
    lifecycle = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager,
        event_dispatcher=dispatcher,
        task_manager=task_manager,
    )

    async def _noop(event: _LifecycleSampleEvent) -> None:
        del event

    dispatcher.subscribe(_LifecycleSampleEvent, _noop)

    with pytest.raises(RuntimeError, match="startup database probe crashed"):
        await lifecycle.startup()

    # Already-started resources must be rolled back and state must be consistent.
    assert lifecycle.state == "failed"
    assert task_manager.state == "stopped"
    assert db_manager.is_initialized is False
    assert dispatcher.handler_count() == 0

    # Once the transient fault clears, startup can be safely retried.
    fail_once = False
    await lifecycle.startup()
    assert lifecycle.state == "running"
    assert task_manager.state == "running"
    assert db_manager.is_initialized is True

    await lifecycle.shutdown()
    assert lifecycle.state == "stopped"
    assert task_manager.state == "stopped"
    assert db_manager.is_initialized is False


async def test_lifecycle_shutdown_isolates_step_failures_and_always_disposes_db() -> None:
    cleanup_calls: list[str] = []

    class _FailingTaskManager(BackgroundTaskManager):
        async def shutdown(
            self,
            timeout: float | None = None,
            *,
            cancel_timeout: float | None = None,
        ) -> object:  # type: ignore[override]
            del timeout, cancel_timeout
            cleanup_calls.append("task_shutdown_failed")
            raise RuntimeError("task manager shutdown boom")

    class _FailingDispatcher(EventDispatcher):
        def clear(self) -> None:
            cleanup_calls.append("dispatcher_clear_failed")
            raise RuntimeError("dispatcher clear boom")

    class _TrackingDatabaseManager(DatabaseManager):
        def dispose(self) -> None:
            cleanup_calls.append("db_disposed")
            super().dispose()

    settings = Settings(_env_file=None, env="testing")
    db_manager = _TrackingDatabaseManager(database_url="sqlite+pysqlite:///:memory:")
    db_manager.get_engine()
    lifecycle = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager,
        event_dispatcher=_FailingDispatcher(),
        task_manager=_FailingTaskManager(),
    )

    await lifecycle.startup()
    with pytest.raises(ExceptionGroup) as exc_info:
        await lifecycle.shutdown()

    assert len(exc_info.value.exceptions) == 2
    assert cleanup_calls == ["task_shutdown_failed", "dispatcher_clear_failed", "db_disposed"]
    assert db_manager.is_initialized is False
    assert lifecycle.state == "stopped"

    # Repeated shutdown after failed shutdown remains a safe no-op.
    await lifecycle.shutdown()
    assert cleanup_calls == ["task_shutdown_failed", "dispatcher_clear_failed", "db_disposed"]


async def test_lifecycle_state_transitions_to_stopped_even_if_db_dispose_fails() -> None:
    class _FailingDisposeDatabaseManager(DatabaseManager):
        def dispose(self) -> None:
            raise RuntimeError("db dispose boom")

    settings = Settings(_env_file=None, env="testing")
    db_manager = _FailingDisposeDatabaseManager(database_url="sqlite+pysqlite:///:memory:")
    dispatcher = EventDispatcher()
    task_manager = BackgroundTaskManager(max_concurrent_tasks=2, shutdown_timeout_seconds=0.5)
    lifecycle = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager,
        event_dispatcher=dispatcher,
        task_manager=task_manager,
    )

    await lifecycle.startup()
    with pytest.raises(RuntimeError, match="db dispose boom"):
        await lifecycle.shutdown()

    assert lifecycle.state == "stopped"
    assert task_manager.state == "stopped"

    # Second shutdown must not re-run disposal or raise.
    await lifecycle.shutdown()
    assert lifecycle.state == "stopped"
