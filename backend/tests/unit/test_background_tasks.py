"""Unit tests for the supervised in-process BackgroundTaskManager."""

import asyncio
import logging

import pytest

from nexa_ai.communication.tasks import (
    BackgroundTaskManager,
    TaskLimitExceededError,
    TaskManagerStateError,
)

pytestmark = pytest.mark.unit


async def test_task_submission_execution_and_cleanup() -> None:
    manager = BackgroundTaskManager(max_concurrent_tasks=4, shutdown_timeout_seconds=1.0)
    manager.start()

    results: list[str] = []

    async def _work(label: str) -> str:
        await asyncio.sleep(0.01)
        results.append(label)
        return label

    managed = manager.submit("sample-work", _work("done"))
    assert manager.active_count == 1
    assert await managed.task == "done"

    await manager.wait_all(timeout=1.0)
    assert manager.active_count == 0
    assert manager.completed_count == 1
    assert manager.failed_count == 0
    assert results == ["done"]

    report = await manager.shutdown()
    assert report.completed_gracefully == 0
    assert report.cancelled_count == 0
    assert manager.state == "stopped"


async def test_rejects_submission_when_not_running_and_closes_coro() -> None:
    manager = BackgroundTaskManager()

    async def _noop() -> None:
        await asyncio.sleep(0)

    # Rejected before start()
    with pytest.raises(TaskManagerStateError):
        manager.submit("early-task", _noop())

    manager.start()
    await manager.shutdown()

    # Rejected after shutdown()
    with pytest.raises(TaskManagerStateError):
        manager.submit("late-task", _noop())


async def test_max_concurrent_tasks_cap_prevents_uncontrolled_creation() -> None:
    manager = BackgroundTaskManager(max_concurrent_tasks=2, shutdown_timeout_seconds=1.0)
    manager.start()
    gate = asyncio.Event()

    async def _blocked() -> None:
        await gate.wait()

    try:
        manager.submit("t1", _blocked())
        manager.submit("t2", _blocked())
        assert manager.active_count == 2

        with pytest.raises(TaskLimitExceededError):
            manager.submit("t3-over-limit", _blocked())
    finally:
        gate.set()
        await manager.shutdown()
        assert manager.active_count == 0


async def test_task_failures_are_logged_and_observable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager = BackgroundTaskManager(max_concurrent_tasks=4, shutdown_timeout_seconds=1.0)
    manager.start()

    async def _failing() -> None:
        await asyncio.sleep(0.005)
        raise ValueError("background failure")

    with caplog.at_level(logging.ERROR, logger="nexa_ai.communication.tasks"):
        managed = manager.submit("boom-task", _failing())
        await managed.task

    assert manager.active_count == 0
    assert manager.failed_count == 1
    assert len(manager.recent_failures) == 1
    assert manager.recent_failures[0].name == "boom-task"
    assert manager.recent_failures[0].error_type == "ValueError"
    assert "Background task failed" in caplog.text

    await manager.shutdown()


async def test_explicit_cancellation_and_shutdown_timeout_cancellation() -> None:
    manager = BackgroundTaskManager(max_concurrent_tasks=4, shutdown_timeout_seconds=0.05)
    manager.start()

    started_1 = asyncio.Event()
    started_2 = asyncio.Event()

    async def _long_running(flag: asyncio.Event) -> None:
        flag.set()
        await asyncio.sleep(30.0)

    t1 = manager.submit("cancel-me", _long_running(started_1))
    manager.submit("timeout-me", _long_running(started_2))
    await started_1.wait()
    await started_2.wait()

    # Cancel t1 explicitly.
    assert manager.cancel(t1.task_id) is True
    with pytest.raises(asyncio.CancelledError):
        await t1.task
    assert manager.cancel(t1.task_id) is False
    assert manager.active_count == 1

    # Shutdown drains briefly then cancels t2 cleanly.
    report = await manager.shutdown(timeout=0.05)
    assert report.cancelled_count == 1
    assert manager.active_count == 0
    assert manager.cancelled_count == 2
    assert manager.state == "stopped"

    # Second shutdown is safe and idempotent.
    second_report = await manager.shutdown()
    assert second_report.completed_gracefully == 0
    assert second_report.cancelled_count == 0


async def test_graceful_shutdown_drains_fast_tasks() -> None:
    manager = BackgroundTaskManager(max_concurrent_tasks=4, shutdown_timeout_seconds=1.0)
    manager.start()
    # Calling start() twice is idempotent.
    manager.start()

    finished = False

    async def _quick() -> None:
        nonlocal finished
        await asyncio.sleep(0.02)
        finished = True

    manager.submit("quick-drain", _quick())
    report = await manager.shutdown(timeout=1.0)
    assert finished is True
    assert report.completed_gracefully == 1
    assert report.cancelled_count == 0
    assert report.unresponsive_count == 0
    assert manager.active_count == 0


async def test_simultaneous_submissions_near_limit_and_simultaneous_finishes() -> None:
    manager = BackgroundTaskManager(max_concurrent_tasks=3, shutdown_timeout_seconds=1.0)
    manager.start()
    gate = asyncio.Event()
    peak_active = 0

    async def _worker(should_fail: bool) -> str:
        nonlocal peak_active
        peak_active = max(peak_active, manager.active_count)
        await gate.wait()
        if should_fail:
            raise RuntimeError("simultaneous boom")
        return "ok"

    accepted = 0
    rejected = 0

    async def _try_submit(index: int) -> None:
        nonlocal accepted, rejected
        try:
            manager.submit(f"race-{index}", _worker(should_fail=(index % 2 == 1)))
            accepted += 1
        except TaskLimitExceededError:
            rejected += 1

    await asyncio.gather(*(_try_submit(i) for i in range(10)))
    assert accepted == 3
    assert rejected == 7
    assert manager.active_count == 3

    gate.set()
    await manager.wait_all(timeout=1.0)

    assert peak_active <= 3
    assert manager.active_count == 0
    assert manager.completed_count + manager.failed_count == 3
    assert manager.failed_count >= 1
    assert len(manager.recent_failures) == manager.failed_count

    # Freed slots accept new work immediately after simultaneous finish/failure.
    extra = manager.submit("post-drain", _worker(should_fail=False))
    assert await extra.task == "ok"
    assert manager.active_count == 0
    await manager.shutdown()


async def test_pre_start_cancellation_releases_slot_without_coroutine_leak() -> None:
    manager = BackgroundTaskManager(max_concurrent_tasks=1, shutdown_timeout_seconds=1.0)
    manager.start()

    async def _never_started() -> None:
        await asyncio.sleep(10.0)

    managed = manager.submit("pre-start-cancel", _never_started())
    assert manager.cancel(managed.task_id) is True

    with pytest.raises(asyncio.CancelledError):
        await managed.task

    # Give done_callback a loop turn if needed and verify zero slot leak.
    await asyncio.sleep(0)
    assert manager.active_count == 0
    assert manager.cancelled_count == 1

    # Single concurrency slot must be immediately reusable.
    async def _follow_up() -> str:
        return "reused"

    second = manager.submit("slot-reuse", _follow_up())
    assert await second.task == "reused"
    await manager.shutdown()


async def test_shutdown_handles_delayed_and_suppressed_cancellation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager = BackgroundTaskManager(max_concurrent_tasks=4, shutdown_timeout_seconds=0.05)
    manager.start()

    delayed_started = asyncio.Event()
    delayed_cleaned = False
    swallow_started = asyncio.Event()
    stubborn_started = asyncio.Event()
    release_stubborn = asyncio.Event()

    async def _delayed_cleanup() -> None:
        nonlocal delayed_cleaned
        delayed_started.set()
        try:
            await asyncio.sleep(10.0)
        finally:
            await asyncio.sleep(0.015)
            delayed_cleaned = True

    async def _swallows_cancel_and_returns() -> str:
        swallow_started.set()
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            return "swallowed"
        return "unreachable"

    async def _stubborn_ignores_cancel() -> None:
        stubborn_started.set()
        while not release_stubborn.is_set():
            try:
                await release_stubborn.wait()
            except asyncio.CancelledError:
                continue

    manager.submit("delayed-cleanup", _delayed_cleanup())
    manager.submit("swallow-return", _swallows_cancel_and_returns())
    stubborn = manager.submit("stubborn-task", _stubborn_ignores_cancel())

    await asyncio.gather(
        delayed_started.wait(),
        swallow_started.wait(),
        stubborn_started.wait(),
    )

    with caplog.at_level(logging.WARNING, logger="nexa_ai.communication.tasks"):
        report = await manager.shutdown(timeout=0.02, cancel_timeout=0.06)

    assert delayed_cleaned is True
    assert report.cancelled_count == 1
    assert report.completed_gracefully == 1
    assert report.unresponsive_count == 1
    assert manager.state == "stopped"
    # Stubborn task is NOT silently abandoned: still tracked until it actually exits.
    assert manager.active_count == 1
    assert "suppressed cancellation" in caplog.text
    assert "did not terminate within shutdown cancellation timeout" in caplog.text

    # Once stubborn task exits, repeated shutdown finishes cleanly with zero active tasks.
    release_stubborn.set()
    await stubborn.task
    second_report = await manager.shutdown()
    assert manager.active_count == 0
    assert second_report.completed_gracefully == 0
    assert second_report.cancelled_count == 0
    assert second_report.unresponsive_count == 0


async def test_concurrent_and_cancelled_shutdown_remain_safe() -> None:
    manager = BackgroundTaskManager(max_concurrent_tasks=2, shutdown_timeout_seconds=0.5)
    manager.start()

    started = asyncio.Event()

    async def _slow() -> None:
        started.set()
        await asyncio.sleep(0.04)

    manager.submit("concurrent-drain", _slow())
    await started.wait()

    # Two concurrent shutdown calls serialize cleanly without double-processing.
    report_a, report_b = await asyncio.gather(
        manager.shutdown(timeout=0.5),
        manager.shutdown(timeout=0.01),
    )
    assert report_a.completed_gracefully + report_b.completed_gracefully == 1
    assert report_a.cancelled_count + report_b.cancelled_count == 0
    assert manager.state == "stopped"
    assert manager.active_count == 0

    # Restart and verify external cancellation of shutdown() cancels tasks and stops cleanly.
    manager.start()
    stuck_started = asyncio.Event()

    async def _stuck() -> None:
        stuck_started.set()
        await asyncio.sleep(10.0)

    managed = manager.submit("stuck-during-cancel", _stuck())
    await stuck_started.wait()

    shutdown_task = asyncio.create_task(manager.shutdown(timeout=5.0))
    await asyncio.sleep(0.01)
    shutdown_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await shutdown_task

    with pytest.raises(asyncio.CancelledError):
        await managed.task
    assert manager.state == "stopped"
    assert manager.active_count == 0
