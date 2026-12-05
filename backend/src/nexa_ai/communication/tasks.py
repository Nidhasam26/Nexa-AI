"""Controlled in-process application background task supervisor."""

import asyncio
import logging
import uuid
from collections import deque
from collections.abc import Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from nexa_ai.core.exceptions import NexaError

logger = logging.getLogger("nexa_ai.communication.tasks")

TaskManagerState = Literal["created", "running", "shutting_down", "stopped"]


class TaskManagerError(NexaError):
    """Base exception for managed background task errors."""

    status_code = 503
    error_code = "task_manager_error"


class TaskManagerStateError(TaskManagerError):
    """Raised when a task is submitted while the manager is not running."""

    status_code = 503
    error_code = "task_manager_not_running"


class TaskLimitExceededError(TaskManagerError):
    """Raised when active background tasks reach the configured concurrency cap."""

    status_code = 503
    error_code = "task_limit_exceeded"


@dataclass(frozen=True, slots=True)
class TaskFailureRecord:
    """Observable record of an unhandled exception inside a background task."""

    task_id: str
    name: str
    error_type: str
    failed_at: datetime


@dataclass(frozen=True, slots=True)
class ManagedTask:
    """Handle to a supervised background ``asyncio.Task``."""

    task_id: str
    name: str
    created_at: datetime
    task: asyncio.Task[Any]


@dataclass(frozen=True, slots=True)
class TaskShutdownReport:
    """Summary of graceful draining and cancellation during shutdown."""

    completed_gracefully: int
    cancelled_count: int
    unresponsive_count: int = 0


class BackgroundTaskManager:
    """Manages bounded in-process asyncio background tasks with observable failures."""

    def __init__(
        self,
        *,
        max_concurrent_tasks: int = 16,
        shutdown_timeout_seconds: float = 5.0,
        max_failure_history: int = 50,
    ) -> None:
        if max_concurrent_tasks < 1:
            raise ValueError("max_concurrent_tasks must be at least 1.")
        if shutdown_timeout_seconds <= 0:
            raise ValueError("shutdown_timeout_seconds must be positive.")

        self._max_concurrent_tasks = max_concurrent_tasks
        self._shutdown_timeout_seconds = shutdown_timeout_seconds
        self._state: TaskManagerState = "created"
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._failure_history: deque[TaskFailureRecord] = deque(maxlen=max_failure_history)
        self._shutdown_lock = asyncio.Lock()
        self._completed_count = 0
        self._cancelled_count = 0
        self._failed_count = 0

    @property
    def state(self) -> TaskManagerState:
        """Return current lifecycle state of the task manager."""
        return self._state

    @property
    def max_concurrent_tasks(self) -> int:
        """Return the configured concurrency cap."""
        return self._max_concurrent_tasks

    @property
    def active_count(self) -> int:
        """Return the number of currently running supervised tasks."""
        return len(self._active_tasks)

    @property
    def completed_count(self) -> int:
        """Return the number of tasks that completed without error."""
        return self._completed_count

    @property
    def cancelled_count(self) -> int:
        """Return the number of tasks that were cancelled."""
        return self._cancelled_count

    @property
    def failed_count(self) -> int:
        """Return the number of tasks that terminated with an unhandled error."""
        return self._failed_count

    @property
    def recent_failures(self) -> tuple[TaskFailureRecord, ...]:
        """Return recent failure records for observability and diagnostics."""
        return tuple(self._failure_history)

    def start(self) -> None:
        """Transition manager into running state (idempotent if already running)."""
        if self._state == "running":
            return
        if self._state == "shutting_down":
            raise TaskManagerStateError("Cannot start task manager while shutting down.")
        self._state = "running"
        logger.info(
            "Background task manager started",
            extra={"max_concurrent_tasks": self._max_concurrent_tasks},
        )

    def submit(
        self,
        name: str,
        coro: Coroutine[Any, Any, Any],
    ) -> ManagedTask:
        """Schedule a supervised background coroutine under the concurrency cap."""
        if self._state != "running":
            coro.close()
            raise TaskManagerStateError(
                f"Cannot submit task '{name}': task manager is '{self._state}'."
            )

        if len(self._active_tasks) >= self._max_concurrent_tasks:
            coro.close()
            raise TaskLimitExceededError(
                "Background task concurrency limit reached.",
                details={"max_concurrent_tasks": self._max_concurrent_tasks},
            )

        task_id = str(uuid.uuid4())
        created_at = datetime.now(tz=UTC)
        started_flag = [False]
        try:
            task = asyncio.create_task(
                self._run_supervised(
                    task_id=task_id,
                    name=name,
                    coro=coro,
                    started_flag=started_flag,
                ),
                name=f"nexa-bg:{name}:{task_id[:8]}",
            )
        except BaseException:
            coro.close()
            raise

        self._active_tasks[task_id] = task

        def _finalize_task(done_task: asyncio.Task[Any]) -> None:
            self._active_tasks.pop(task_id, None)
            if not started_flag[0]:
                coro.close()
                if done_task.cancelled():
                    self._cancelled_count += 1
                    logger.info(
                        "Background task cancelled before execution",
                        extra={"task_id": task_id, "task_name": name},
                    )

        task.add_done_callback(_finalize_task)
        return ManagedTask(
            task_id=task_id,
            name=name,
            created_at=created_at,
            task=task,
        )

    async def _run_supervised(
        self,
        *,
        task_id: str,
        name: str,
        coro: Coroutine[Any, Any, Any],
        started_flag: list[bool],
    ) -> Any:
        started_flag[0] = True
        try:
            result = await coro
            self._completed_count += 1
            logger.debug(
                "Background task completed",
                extra={"task_id": task_id, "task_name": name},
            )
            return result
        except asyncio.CancelledError:
            self._cancelled_count += 1
            logger.info(
                "Background task cancelled",
                extra={"task_id": task_id, "task_name": name},
            )
            raise
        except Exception as exc:
            self._failed_count += 1
            self._failure_history.append(
                TaskFailureRecord(
                    task_id=task_id,
                    name=name,
                    error_type=type(exc).__name__,
                    failed_at=datetime.now(tz=UTC),
                )
            )
            logger.exception(
                "Background task failed",
                extra={
                    "task_id": task_id,
                    "task_name": name,
                    "error_type": type(exc).__name__,
                },
            )
            return None
        finally:
            self._active_tasks.pop(task_id, None)

    def cancel(self, task_id: str) -> bool:
        """Request cancellation of a single active task by ID."""
        task = self._active_tasks.get(task_id)
        if task is None or task.done():
            return False
        return task.cancel()

    async def wait_all(self, timeout: float | None = None) -> None:
        """Await all currently active tasks up to optional ``timeout`` seconds."""
        pending = tuple(self._active_tasks.values())
        if not pending:
            return
        await asyncio.wait(pending, timeout=timeout)

    async def shutdown(
        self,
        timeout: float | None = None,
        *,
        cancel_timeout: float | None = None,
    ) -> TaskShutdownReport:
        """Stop accepting new tasks, drain active tasks gracefully, then cancel stragglers."""
        async with self._shutdown_lock:
            if self._state == "created":
                self._state = "stopped"
                return TaskShutdownReport(
                    completed_gracefully=0,
                    cancelled_count=0,
                    unresponsive_count=0,
                )
            if self._state == "stopped" and not self._active_tasks:
                return TaskShutdownReport(
                    completed_gracefully=0,
                    cancelled_count=0,
                    unresponsive_count=0,
                )

            self._state = "shutting_down"
            drain_timeout = (
                self._shutdown_timeout_seconds if timeout is None else max(0.0, timeout)
            )
            cancel_grace = (
                (self._shutdown_timeout_seconds if drain_timeout == 0 else drain_timeout)
                if cancel_timeout is None
                else max(0.0, cancel_timeout)
            )

            active = tuple(self._active_tasks.values())
            completed_gracefully = 0
            cancelled_count = 0
            unresponsive_count = 0

            try:
                if active:
                    done, pending = await asyncio.wait(active, timeout=drain_timeout)
                    for task in done:
                        if task.cancelled():
                            cancelled_count += 1
                        else:
                            completed_gracefully += 1

                    if pending:
                        for task in pending:
                            task.cancel()
                        cancel_done, still_pending = await asyncio.wait(
                            pending,
                            timeout=cancel_grace,
                        )
                        for task in cancel_done:
                            if task.cancelled():
                                cancelled_count += 1
                            else:
                                completed_gracefully += 1
                                logger.warning(
                                    "Background task suppressed cancellation during shutdown",
                                    extra={"task_name": task.get_name()},
                                )

                        if still_pending:
                            unresponsive_count = len(still_pending)
                            logger.error(
                                "Background tasks did not terminate within shutdown "
                                "cancellation timeout",
                                extra={
                                    "unresponsive_count": unresponsive_count,
                                    "task_names": [t.get_name() for t in still_pending],
                                },
                            )
            except asyncio.CancelledError:
                for task in tuple(self._active_tasks.values()):
                    if not task.done():
                        task.cancel()
                raise
            finally:
                for task_id, task in tuple(self._active_tasks.items()):
                    if task.done():
                        self._active_tasks.pop(task_id, None)
                self._state = "stopped"

            logger.info(
                "Background task manager stopped",
                extra={
                    "completed_gracefully": completed_gracefully,
                    "cancelled_count": cancelled_count,
                    "unresponsive_count": unresponsive_count,
                },
            )
            return TaskShutdownReport(
                completed_gracefully=completed_gracefully,
                cancelled_count=cancelled_count,
                unresponsive_count=unresponsive_count,
            )
