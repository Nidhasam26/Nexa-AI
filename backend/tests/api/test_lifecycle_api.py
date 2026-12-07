"""API and lifespan tests for ApplicationLifecycle, EventDispatcher, and BackgroundTaskManager."""

import asyncio
import logging
import os
import socket
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import httpx
import pytest
from fastapi import Depends

from nexa_ai.api.dependencies import (
    get_db_session,
    get_event_dispatcher,
    get_task_manager,
    run_async_db_call,
    run_blocking_db_call,
)
from nexa_ai.communication import (
    ApplicationLifecycle,
    BackgroundTaskManager,
    BaseEvent,
    EventDispatcher,
)
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.exceptions import ServiceUnavailableError
from nexa_ai.core.unit_of_work import create_unit_of_work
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


async def test_lifecycle_shutdown_order_and_unresponsive_hook_isolation() -> None:
    order: list[str] = []
    release_stubborn_hook = asyncio.Event()

    class _OrderedTaskManager(BackgroundTaskManager):
        async def shutdown(
            self,
            timeout: float | None = None,
            *,
            cancel_timeout: float | None = None,
        ) -> object:  # type: ignore[override]
            order.append("task_manager")
            return await super().shutdown(timeout=timeout, cancel_timeout=cancel_timeout)

    class _OrderedDispatcher(EventDispatcher):
        def clear(self) -> None:
            order.append("event_dispatcher")
            super().clear()

    class _OrderedDatabaseManager(DatabaseManager):
        def dispose(self) -> None:
            order.append("db_dispose")
            super().dispose()

    async def _pre_active_turns() -> None:
        order.append("active_turns")

    async def _stubborn_provider_aclose() -> None:
        order.append("inference_provider")
        try:
            await release_stubborn_hook.wait()
        except asyncio.CancelledError:
            # Deliberately suppress cancellation to exercise bounded cancel grace.
            await release_stubborn_hook.wait()

    settings = Settings(_env_file=None, env="testing")
    db_manager = _OrderedDatabaseManager("sqlite+pysqlite:///:memory:")
    db_manager.get_engine()
    lifecycle = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager,
        event_dispatcher=_OrderedDispatcher(),
        task_manager=_OrderedTaskManager(max_concurrent_tasks=2, shutdown_timeout_seconds=0.5),
        pre_shutdown_hooks=(("active_turns", _pre_active_turns, 0.5),),
        shutdown_hooks=(("inference_provider", _stubborn_provider_aclose, 0.1),),
    )

    await lifecycle.startup()
    try:
        with pytest.raises(TimeoutError, match="unresponsive"):
            await lifecycle.shutdown()
    finally:
        release_stubborn_hook.set()

    assert order == [
        "active_turns",
        "task_manager",
        "inference_provider",
        "event_dispatcher",
        "db_dispose",
    ]
    assert db_manager.is_initialized is False
    assert lifecycle.state == "stopped"


async def test_lifecycle_non_quiescent_shutdown_defers_db_disposal_and_logs_critical(
    caplog: pytest.LogCaptureFixture,
) -> None:
    disposed_calls: list[str] = []

    class _SpyDatabaseManager(DatabaseManager):
        def dispose(self) -> None:
            disposed_calls.append("disposed")
            super().dispose()

    # Case 1: Active tracked UnitOfWork session prevents disposal.
    settings = Settings(
        _env_file=None,
        env="testing",
        db_health_check_timeout_seconds=0.5,
        task_shutdown_timeout_seconds=0.2,
    )
    db_manager = _SpyDatabaseManager("sqlite+pysqlite:///:memory:")
    lifecycle = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager,
        event_dispatcher=EventDispatcher(),
        task_manager=BackgroundTaskManager(max_concurrent_tasks=2, shutdown_timeout_seconds=0.2),
    )
    await lifecycle.startup()
    with (
        caplog.at_level(logging.CRITICAL, logger="nexa_ai.communication.lifecycle"),
        create_unit_of_work(db_manager),
        pytest.raises(RuntimeError, match="Database disposal deferred"),
    ):
        await lifecycle.shutdown()
    assert disposed_calls == []
    assert db_manager.is_shutting_down is True
    assert lifecycle.state == "stopped"
    assert any("Database disposal deferred" in r.message for r in caplog.records)
    db_manager.allow_connections()
    db_manager.dispose()

    # Case 2: Unfinished persisting turn (Tx B) prevents disposal even when sessions=0.
    disposed_calls.clear()
    db_manager2 = _SpyDatabaseManager("sqlite+pysqlite:///:memory:")
    db_manager2.get_engine()
    lifecycle2 = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager2,
        event_dispatcher=EventDispatcher(),
        task_manager=BackgroundTaskManager(max_concurrent_tasks=2, shutdown_timeout_seconds=0.2),
        unfinished_persisting_turns_provider=lambda: 1,
    )
    await lifecycle2.startup()
    with pytest.raises(RuntimeError, match="Database disposal deferred"):
        await lifecycle2.shutdown()
    assert disposed_calls == []
    assert db_manager2.is_shutting_down is True
    db_manager2.allow_connections()
    db_manager2.dispose()

    # Case 3: Unresponsive background task surviving cancellation grace prevents disposal.
    disposed_calls.clear()
    release_bg = asyncio.Event()
    bg_started = asyncio.Event()
    db_manager3 = _SpyDatabaseManager("sqlite+pysqlite:///:memory:")
    db_manager3.get_engine()
    task_mgr3 = BackgroundTaskManager(max_concurrent_tasks=2, shutdown_timeout_seconds=0.1)
    lifecycle3 = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager3,
        event_dispatcher=EventDispatcher(),
        task_manager=task_mgr3,
    )
    await lifecycle3.startup()

    async def _stubborn_bg() -> None:
        bg_started.set()
        try:
            await release_bg.wait()
        except asyncio.CancelledError:
            await release_bg.wait()

    managed = task_mgr3.submit("stubborn-bg", _stubborn_bg())
    await asyncio.wait_for(bg_started.wait(), timeout=2.0)
    try:
        with pytest.raises(RuntimeError, match="Database disposal deferred"):
            await lifecycle3.shutdown()
        assert disposed_calls == []
        assert db_manager3.is_shutting_down is True
    finally:
        release_bg.set()
        await asyncio.gather(managed.task, return_exceptions=True)
        db_manager3.allow_connections()
        db_manager3.dispose()


async def test_db_network_os_error_translation_does_not_misclassify_filesystem_errors() -> None:
    def _raise_conn() -> None:
        raise ConnectionResetError("peer reset")

    def _raise_timeout() -> None:
        raise TimeoutError("socket timed out")

    def _raise_dns() -> None:
        raise socket.gaierror("dns lookup failed")

    def _raise_fs() -> None:
        raise FileNotFoundError("unrelated missing file")

    for fn in (_raise_conn, _raise_timeout, _raise_dns):
        with pytest.raises(ServiceUnavailableError):
            await run_blocking_db_call(fn)

    with pytest.raises(FileNotFoundError):
        await run_blocking_db_call(_raise_fs)

    async def _async_conn() -> None:
        raise ConnectionRefusedError("db refused")

    async def _async_perm() -> None:
        raise PermissionError("unrelated filesystem permission")

    with pytest.raises(ServiceUnavailableError):
        await run_async_db_call(_async_conn())

    with pytest.raises(PermissionError):
        await run_async_db_call(_async_perm())

    # Also verify get_db_session translates network OSError -> 503 while leaving FileNotFoundError.
    app = create_app(
        settings=Settings(
            _env_file=None,
            env="testing",
            database_url="sqlite+pysqlite:///:memory:",  # type: ignore[arg-type]
        )
    )

    @app.get("/api/v1/_test-db-net-err")
    def _net_err(_session: object = Depends(get_db_session)) -> dict[str, str]:  # noqa: B008
        raise ConnectionResetError("socket reset mid-request")

    @app.get("/api/v1/_test-fs-err")
    def _fs_err(_session: object = Depends(get_db_session)) -> dict[str, str]:  # noqa: B008
        raise FileNotFoundError("not a db failure")

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        r503 = await client.get("/api/v1/_test-db-net-err")
        assert r503.status_code == 503
        assert r503.json()["error"]["code"] == "service_unavailable"

        r500 = await client.get("/api/v1/_test-fs-err")
        assert r500.status_code == 500
        assert r500.json()["error"]["code"] == "internal_server_error"


def test_uvicorn_subprocess_normal_and_degraded_shutdown_exit_codes() -> None:
    backend_src = str((Path(__file__).resolve().parents[2] / "src").resolve())
    env = dict(os.environ)
    env["PYTHONPATH"] = (
        f"{backend_src}{os.pathsep}{env['PYTHONPATH']}"
        if env.get("PYTHONPATH")
        else backend_src
    )

    runner_script = """
import asyncio, socket, sys
import uvicorn
from nexa_ai.core.config import Settings
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.main import create_app

mode = sys.argv[1]
app = create_app(
    settings=Settings(
        _env_file=None,
        env="testing",
        database_url="sqlite+pysqlite:///:memory:",
        db_health_check_timeout_seconds=0.5,
        task_shutdown_timeout_seconds=0.2,
    )
)
disposed_flag = [False]
orig_dispose = app.state.db_manager.dispose
def _tracked_dispose():
    disposed_flag[0] = True
    orig_dispose()
app.state.db_manager.dispose = _tracked_dispose

sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sock.bind(("127.0.0.1", 0))
sock.listen(5)

config = uvicorn.Config(app, host="127.0.0.1", port=sock.getsockname()[1], log_level="info")
server = uvicorn.Server(config)

async def _run():
    held_uow = None
    async def _trigger_shutdown():
        nonlocal held_uow
        while not server.started:
            await asyncio.sleep(0.02)
        if mode == "degraded":
            held_uow = create_unit_of_work(app.state.db_manager)
            held_uow.__enter__()
        server.should_exit = True

    trigger = asyncio.create_task(_trigger_shutdown())
    try:
        await server.serve(sockets=[sock])
    finally:
        await trigger
        if held_uow is not None:
            held_uow.__exit__(None, None, None)
        sock.close()
        print(f"DISPOSE_CALLED={disposed_flag[0]}", flush=True)

asyncio.run(_run())
"""

    normal_proc = subprocess.run(
        [sys.executable, "-c", runner_script, "normal"],
        capture_output=True,
        text=True,
        timeout=60.0,
        env=env,
        check=False,
    )
    normal_out = normal_proc.stdout + "\n" + normal_proc.stderr
    assert normal_proc.returncode == 0, normal_out
    assert "Application shutdown complete." in normal_out
    assert "Stopped Nexa-AI backend" in normal_out
    assert "DISPOSE_CALLED=True" in normal_out

    degraded_proc = subprocess.run(
        [sys.executable, "-c", runner_script, "degraded"],
        capture_output=True,
        text=True,
        timeout=60.0,
        env=env,
        check=False,
    )
    degraded_out = degraded_proc.stdout + "\n" + degraded_proc.stderr
    # Verified Uvicorn 0.55.0 behavior: logs shutdown failure & exits 0 without forced os._exit.
    assert degraded_proc.returncode == 0, degraded_out
    assert "Database disposal deferred" in degraded_out
    assert "Application shutdown failed. Exiting." in degraded_out
    assert "DISPOSE_CALLED=False" in degraded_out


async def test_active_turns_inner_timeout_does_not_race_outer_hook_and_l4_startup_retry(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "m1_l4_lifecycle.db"
    settings = Settings(
        _env_file=None,
        env="testing",
        database_url=f"sqlite+pysqlite:///{db_file.as_posix()}",  # type: ignore[arg-type]
        active_turn_shutdown_timeout_seconds=0.5,
        task_shutdown_timeout_seconds=0.2,
    )
    app = create_app(settings=settings)
    owner_id = uuid.uuid4()
    conv_id = uuid.uuid4()

    # M1 regression: a non-persisting turn that finishes just after cancel_all_for_shutdown's
    # inner 0.5s wait (before the outer 1.0s safety margin) must NOT trigger a spurious
    # TimeoutError from _run_bounded_hook, and must log its shutdown summary cleanly.
    await app.state.lifecycle.startup()
    handle = app.state.active_turn_guard.acquire(owner_id, conv_id)

    async def _release_shortly_after_inner_wait() -> None:
        await handle.cancel_event.wait()
        await asyncio.sleep(0.55)
        app.state.active_turn_guard.release(owner_id, conv_id, turn_id=handle.turn_id)

    captured_messages: list[str] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured_messages.append(record.getMessage())

    orch_logger = logging.getLogger("nexa_ai.intelligence.orchestration")
    list_handler = _ListHandler()
    orch_logger.addHandler(list_handler)
    releaser = asyncio.create_task(_release_shortly_after_inner_wait())
    try:
        await app.state.lifecycle.shutdown()
    finally:
        orch_logger.removeHandler(list_handler)
        await releaser

    assert app.state.lifecycle.state == "stopped"
    assert app.state.db_manager.is_initialized is False
    assert any("Shutdown cancelled active inference turns" in msg for msg in captured_messages)

    # L4 regression: direct ApplicationLifecycle.startup() retry after a rolled-back startup
    # must reopen ActiveTurnGuard without requiring FastAPI lifespan wrapper.
    app2 = create_app(settings=settings)
    orig_check = app2.state.db_manager.check_connection
    fail_once = [True]

    def _flaky_check() -> object:
        if fail_once[0]:
            fail_once[0] = False
            raise RuntimeError("transient startup failure")
        return orig_check()

    app2.state.db_manager.check_connection = _flaky_check  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="transient startup failure"):
        await app2.state.lifecycle.startup()
    assert app2.state.lifecycle.state == "failed"
    assert app2.state.active_turn_guard.is_shutting_down is True

    await app2.state.lifecycle.startup()
    assert app2.state.lifecycle.state == "running"
    assert app2.state.active_turn_guard.is_shutting_down is False
    retry_handle = app2.state.active_turn_guard.acquire(owner_id, conv_id)
    app2.state.active_turn_guard.release(owner_id, conv_id, turn_id=retry_handle.turn_id)
    await app2.state.lifecycle.shutdown()


async def test_outer_cancelled_during_stubborn_hook_is_bounded_and_retrieves_late_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # M2 + L3 regression: outer CancelledError during a cancellation-suppressing hook must
    # remain bounded by cancel_grace (no hang in asyncio.gather), re-raise CancelledError,
    # and retrieve late exceptions from the abandoned hook task cleanly.
    hook_entered = asyncio.Event()
    release_hook = asyncio.Event()

    async def _stubborn_exploding_hook() -> None:
        hook_entered.set()
        try:
            await release_hook.wait()
        except asyncio.CancelledError:
            await release_hook.wait()
            raise RuntimeError("late abandoned hook failure") from None

    settings = Settings(_env_file=None, env="testing")
    db_manager = DatabaseManager("sqlite+pysqlite:///:memory:")
    db_manager.get_engine()
    lifecycle = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager,
        event_dispatcher=EventDispatcher(),
        task_manager=BackgroundTaskManager(max_concurrent_tasks=2, shutdown_timeout_seconds=0.2),
        shutdown_hooks=(("stubborn_provider", _stubborn_exploding_hook, 0.2),),
    )

    await lifecycle.startup()
    shutdown_task = asyncio.create_task(lifecycle.shutdown())
    await asyncio.wait_for(hook_entered.wait(), timeout=2.0)

    shutdown_task.cancel()
    started_cancel = asyncio.get_running_loop().time()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(shutdown_task, timeout=1.5)
    elapsed = asyncio.get_running_loop().time() - started_cancel

    assert elapsed < 1.0
    assert lifecycle.state == "stopped"

    with caplog.at_level(logging.ERROR, logger="nexa_ai.communication.lifecycle"):
        release_hook.set()
        await asyncio.sleep(0.05)

    assert any(
        "Abandoned lifecycle shutdown hook terminated with error" in rec.message
        for rec in caplog.records
    )
