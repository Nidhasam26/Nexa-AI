"""Phase 1.7 integration tests for events, background tasks, context propagation, and shutdown."""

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
from nexa_ai.core.logging import request_id_var

pytestmark = pytest.mark.integration


@dataclass(frozen=True, slots=True, kw_only=True)
class _RoutePublishedEvent(BaseEvent):
    event_type: ClassVar[str] = "integration.comm.route_published"
    payload: str


async def test_http_route_event_dispatch_propagates_request_id_and_logs_handler_failures(
    open_integration_app: Callable[..., Any],
    capture_logs: Callable[[], Any],
) -> None:
    observed: list[tuple[str, str | None]] = []

    async def _failing_handler(event: _RoutePublishedEvent) -> None:
        del event
        raise RuntimeError("subscriber failure during HTTP request")

    async def _healthy_handler(event: _RoutePublishedEvent) -> None:
        observed.append((event.payload, event.correlation_id))

    def _configure(app: FastAPI) -> None:
        @app.post("/api/v1/_it-publish-event")
        async def _publish(
            dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
        ) -> dict[str, Any]:
            result = await dispatcher.publish(
                _RoutePublishedEvent(payload="route-event", source="it_route")
            )
            return {
                "handlers_invoked": result.handlers_invoked,
                "succeeded": result.succeeded,
                "failure_count": len(result.failures),
                "failure_type": result.failures[0].error_type if result.failures else None,
            }

    async with open_integration_app(configure_app=_configure) as (app, client):
        app.state.event_dispatcher.subscribe(_RoutePublishedEvent, _failing_handler)
        app.state.event_dispatcher.subscribe(_RoutePublishedEvent, _healthy_handler)

        with capture_logs() as captured:
            resp = await client.post(
                "/api/v1/_it-publish-event",
                headers={"X-Request-ID": "req-evt-corr-101"},
            )

        assert resp.status_code == 200
        assert resp.headers["X-Request-ID"] == "req-evt-corr-101"
        assert resp.json() == {
            "handlers_invoked": 2,
            "succeeded": 1,
            "failure_count": 1,
            "failure_type": "RuntimeError",
        }
        assert observed == [("route-event", "req-evt-corr-101")]

        parsed = captured.json_entries()
        assert any(
            entry.get("logger") == "nexa_ai.communication.events"
            and entry.get("request_id") == "req-evt-corr-101"
            and "Event handler failed" in str(entry.get("message", ""))
            for entry in parsed
        )


async def test_http_route_background_task_inherits_request_context_and_enforces_concurrency_cap(
    open_integration_app: Callable[..., Any],
) -> None:
    task_started = asyncio.Event()
    release_task = asyncio.Event()
    task_finished = asyncio.Event()
    inherited_request_ids: list[str | None] = []

    def _configure(app: FastAPI) -> None:
        @app.post("/api/v1/_it-submit-bg")
        async def _submit_bg(
            task_manager: BackgroundTaskManager = Depends(get_task_manager),  # noqa: B008
        ) -> dict[str, str]:
            async def _background_job() -> None:
                inherited_request_ids.append(request_id_var.get())
                task_started.set()
                await asyncio.wait_for(release_task.wait(), timeout=2.0)
                task_finished.set()

            managed = task_manager.submit("http-bg-job", _background_job())
            return {"task_id": managed.task_id}

    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Comm-IT",
        env="testing",
        max_background_tasks=1,
        task_shutdown_timeout_seconds=1.0,
    )

    async with open_integration_app(settings=settings, configure_app=_configure) as (app, client):
        # 1. First HTTP request submits fire-and-forget task; response returns immediately.
        first = await client.post(
            "/api/v1/_it-submit-bg",
            headers={"X-Request-ID": "req-bg-ctx-555"},
        )
        assert first.status_code == 200
        await asyncio.wait_for(task_started.wait(), timeout=2.0)
        assert inherited_request_ids == ["req-bg-ctx-555"]
        assert app.state.task_manager.active_count == 1

        # 2. Second request exceeds max_background_tasks=1 -> structured 503 + security headers.
        overflow = await client.post(
            "/api/v1/_it-submit-bg",
            headers={"X-Request-ID": "req-bg-cap-503"},
        )
        assert overflow.status_code == 503
        assert overflow.headers["X-Request-ID"] == "req-bg-cap-503"
        assert overflow.headers["X-Content-Type-Options"] == "nosniff"
        body = overflow.json()
        assert body["request_id"] == "req-bg-cap-503"
        assert body["error"]["code"] == "task_limit_exceeded"
        assert body["error"]["details"]["max_concurrent_tasks"] == 1

        # 3. Release background task and confirm clean completion before teardown.
        release_task.set()
        await asyncio.wait_for(task_finished.wait(), timeout=2.0)
        await app.state.task_manager.wait_all(timeout=2.0)
        assert app.state.task_manager.active_count == 0
        assert app.state.task_manager.completed_count == 1


async def test_lifespan_shutdown_drains_fast_http_tasks_and_cancels_slow_tasks(
    sqlite_database_url: str,
    open_integration_app: Callable[..., Any],
) -> None:
    fast_started = asyncio.Event()
    release_fast = asyncio.Event()
    slow_started = asyncio.Event()
    fast_completed = False
    slow_cancelled = False
    captured_app: list[FastAPI] = []

    def _configure(app: FastAPI) -> None:
        @app.post("/api/v1/_it-start-fast-and-slow")
        async def _start_both(
            db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
            task_manager: BackgroundTaskManager = Depends(get_task_manager),  # noqa: B008
        ) -> dict[str, int]:
            async def _fast_job() -> None:
                nonlocal fast_completed
                fast_started.set()
                await asyncio.wait_for(release_fast.wait(), timeout=2.0)
                gen = db_manager.session_scope()
                session = next(gen)
                try:
                    assert int(session.execute(text("SELECT 1")).scalar_one()) == 1
                finally:
                    gen.close()
                fast_completed = True

            async def _slow_job() -> None:
                nonlocal slow_cancelled
                slow_started.set()
                try:
                    await asyncio.sleep(30.0)
                except asyncio.CancelledError:
                    slow_cancelled = True
                    raise

            task_manager.submit("fast-drain-job", _fast_job())
            task_manager.submit("slow-cancel-job", _slow_job())
            return {"active": task_manager.active_count}

    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Shutdown-IT",
        env="testing",
        database_url=SecretStr(sqlite_database_url),
        max_background_tasks=4,
        task_shutdown_timeout_seconds=0.15,
    )

    releaser: asyncio.Task[None] | None = None
    try:
        async with open_integration_app(settings=settings, configure_app=_configure) as (
            app,
            client,
        ):
            captured_app.append(app)
            resp = await client.post("/api/v1/_it-start-fast-and-slow")
            assert resp.status_code == 200
            assert resp.json() == {"active": 2}

            await asyncio.wait_for(fast_started.wait(), timeout=2.0)
            await asyncio.wait_for(slow_started.wait(), timeout=2.0)

            async def _release_fast_on_shutdown() -> None:
                loop = asyncio.get_running_loop()
                deadline = loop.time() + 2.0
                while app.state.task_manager.state != "shutting_down":
                    assert loop.time() < deadline
                    await asyncio.sleep(0.005)
                release_fast.set()

            releaser = asyncio.create_task(_release_fast_on_shutdown())
    finally:
        if releaser is not None:
            await asyncio.wait_for(releaser, timeout=2.0)

    app_after = captured_app[0]
    assert fast_completed is True
    assert slow_cancelled is True
    assert app_after.state.lifecycle.state == "stopped"
    assert app_after.state.task_manager.state == "stopped"
    assert app_after.state.task_manager.active_count == 0
    assert app_after.state.task_manager.completed_count == 1
    assert app_after.state.task_manager.cancelled_count == 1
    assert app_after.state.event_dispatcher.handler_count() == 0
    assert app_after.state.db_manager.is_initialized is False
