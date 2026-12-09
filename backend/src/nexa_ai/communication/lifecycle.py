"""Deterministic, idempotent application lifecycle coordinator with quiescence-gated disposal."""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal

from nexa_ai import __version__
from nexa_ai.communication.events import EventDispatcher
from nexa_ai.communication.tasks import BackgroundTaskManager, TaskShutdownReport
from nexa_ai.core.config import (
    DB_PROBE_SETTLE_MAX_SECONDS,
    HOOK_CANCEL_GRACE_MAX_SECONDS,
    Settings,
)
from nexa_ai.core.database import DatabaseManager

logger = logging.getLogger("nexa_ai.communication.lifecycle")

LifecycleState = Literal["created", "starting", "running", "stopping", "stopped", "failed"]
HookPhase = Literal["startup", "shutdown"]
LifecycleHook = (
    tuple[str, Callable[[], Awaitable[None]]]
    | tuple[str, Callable[[], Awaitable[None]], float | None]
)
ShutdownHook = LifecycleHook


def _unpack_hook(
    entry: LifecycleHook,
) -> tuple[str, Callable[[], Awaitable[None]], float | None]:
    if len(entry) == 2:
        name, hook = entry
        return name, hook, None
    return entry


class ApplicationLifecycle:
    """Coordinates ordered startup and reverse-order cleanup across app services.

    Startup order (rolls back already-started resources on failure):
      1. Re-enable database admission, invoke reset callbacks, and start
         ``BackgroundTaskManager``.
      2. Verify PostgreSQL connectivity within ``db_health_check_timeout_seconds``
         (non-fatal telemetry if unavailable or timed out).
      3. Run bounded ``post_db_ready_hooks`` non-fatally when the database is
         configured and healthy (e.g., idempotent built-in agent seeding).

    Shutdown order (always executes all cleanup steps even on partial error):
      1. Run ``pre_shutdown_hooks`` (bounded, e.g., active inference turn cancellation).
      2. Drain and cancel ``BackgroundTaskManager`` (while DB & events remain open).
      3. Run ``shutdown_hooks`` (bounded, e.g., inference provider ``aclose()``).
      4. Clear ``EventDispatcher`` subscriptions.
      5. Block new DB admission (``db_manager.begin_shutdown()``), wait up to the
         bounded settle window for tracked sessions and probes, and dispose the
         database pool off-loop ONLY when quiescent (zero tracked sessions/probes,
         zero checked-out pool connections, zero unresponsive background tasks, and
         zero unfinished persisting turns). Otherwise defer disposal and log CRITICAL.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        db_manager: DatabaseManager,
        event_dispatcher: EventDispatcher,
        task_manager: BackgroundTaskManager,
        pre_shutdown_hooks: Sequence[LifecycleHook] = (),
        shutdown_hooks: Sequence[LifecycleHook] = (),
        post_db_ready_hooks: Sequence[LifecycleHook] = (),
        startup_reset_callbacks: Sequence[Callable[[], None]] = (),
        unfinished_persisting_turns_provider: Callable[[], int] | None = None,
    ) -> None:
        self._settings = settings
        self._db_manager = db_manager
        self._event_dispatcher = event_dispatcher
        self._task_manager = task_manager
        self._pre_shutdown_hooks: tuple[LifecycleHook, ...] = tuple(pre_shutdown_hooks)
        self._shutdown_hooks: tuple[LifecycleHook, ...] = tuple(shutdown_hooks)
        self._post_db_ready_hooks: tuple[LifecycleHook, ...] = tuple(post_db_ready_hooks)
        self._startup_reset_callbacks: tuple[Callable[[], None], ...] = tuple(
            startup_reset_callbacks
        )
        self._unfinished_persisting_turns_provider = unfinished_persisting_turns_provider
        self._state: LifecycleState = "created"

    @property
    def state(self) -> LifecycleState:
        """Return the current lifecycle state."""
        return self._state

    @staticmethod
    def _attach_abandoned_task_callback(
        task: asyncio.Task[None],
        hook_name: str,
        *,
        phase: HookPhase = "shutdown",
    ) -> None:
        """Retrieve late exceptions from abandoned hook tasks without blocking progress."""

        def _consume_exception(done_task: asyncio.Task[None]) -> None:
            if done_task.cancelled():
                return
            with contextlib.suppress(Exception):
                exc = done_task.exception()
                if exc is not None:
                    logger.error(
                        f"Abandoned lifecycle {phase} hook terminated with error",
                        extra={
                            "hook_name": hook_name,
                            "phase": phase,
                            "error_type": type(exc).__name__,
                        },
                    )

        task.add_done_callback(_consume_exception)

    async def _run_bounded_hook(
        self,
        hook_name: str,
        hook: Callable[[], Awaitable[None]],
        timeout_seconds: float | None,
        *,
        phase: HookPhase = "shutdown",
    ) -> None:
        """Execute one lifecycle hook with optional timeout and bounded cancellation grace.

        Unlike raw ``asyncio.wait_for()``, an unresponsive hook that suppresses
        ``asyncio.CancelledError`` cannot hang startup or shutdown indefinitely:
        after ``timeout_seconds`` + ``min(1.0, timeout_seconds)`` cancel grace
        (or on outer cancellation), an error is logged and lifecycle continues.
        """
        if timeout_seconds is None:
            await hook()
            return

        budget = max(0.0, float(timeout_seconds))
        cancel_grace = min(HOOK_CANCEL_GRACE_MAX_SECONDS, budget)
        phase_label = "Startup" if phase == "startup" else "Shutdown"

        async def _invoke() -> None:
            await hook()

        task: asyncio.Task[None] = asyncio.create_task(
            _invoke(),
            name=f"nexa-{phase}-hook:{hook_name}",
        )
        try:
            done, pending = await asyncio.wait((task,), timeout=budget)
        except asyncio.CancelledError:
            self._attach_abandoned_task_callback(task, hook_name, phase=phase)
            if not task.done():
                task.cancel()
                await asyncio.wait((task,), timeout=cancel_grace)
            raise

        if task in done:
            task.result()
            return

        if pending:
            task.cancel()
            try:
                cancel_done, still_pending = await asyncio.wait((task,), timeout=cancel_grace)
            except asyncio.CancelledError:
                self._attach_abandoned_task_callback(task, hook_name, phase=phase)
                if not task.done():
                    await asyncio.wait((task,), timeout=cancel_grace)
                raise

            if still_pending:
                self._attach_abandoned_task_callback(task, hook_name, phase=phase)
                logger.error(
                    f"Lifecycle {phase} hook did not terminate after cancellation",
                    extra={
                        "hook_name": hook_name,
                        "phase": phase,
                        "timeout_seconds": budget,
                        "cancel_grace_seconds": cancel_grace,
                    },
                )
                raise TimeoutError(
                    f"{phase_label} hook '{hook_name}' timed out after {budget}s and remained "
                    "unresponsive."
                )
            if cancel_done:
                with contextlib.suppress(asyncio.CancelledError):
                    task.result()
                logger.warning(
                    f"Lifecycle {phase} hook timed out and was cancelled",
                    extra={
                        "hook_name": hook_name,
                        "phase": phase,
                        "timeout_seconds": budget,
                    },
                )
                raise TimeoutError(f"{phase_label} hook '{hook_name}' timed out after {budget}s.")

    async def _run_hook_group(
        self,
        hooks: tuple[LifecycleHook, ...],
        errors: list[Exception],
    ) -> None:
        for entry in hooks:
            hook_name, hook, timeout_seconds = _unpack_hook(entry)
            try:
                await self._run_bounded_hook(hook_name, hook, timeout_seconds)
            except Exception as exc:
                logger.exception(
                    "Lifecycle shutdown hook failed",
                    extra={"hook_name": hook_name},
                )
                errors.append(exc)

    async def _cleanup_resources(self) -> list[Exception]:
        """Run reverse-order resource cleanup, isolating and collecting any failures."""
        errors: list[Exception] = []
        unresponsive_tasks = 0

        try:
            await self._run_hook_group(self._pre_shutdown_hooks, errors)
            try:
                report = await self._task_manager.shutdown()
                if isinstance(report, TaskShutdownReport):
                    unresponsive_tasks = report.unresponsive_count
            except Exception as exc:
                logger.exception("Background task manager shutdown failed")
                errors.append(exc)
        finally:
            await self._run_hook_group(self._shutdown_hooks, errors)

            try:
                self._event_dispatcher.clear()
            except Exception as exc:
                logger.exception("Event dispatcher cleanup failed")
                errors.append(exc)

            try:
                self._db_manager.begin_shutdown()
                settle_timeout = min(
                    self._settings.db_health_check_timeout_seconds,
                    DB_PROBE_SETTLE_MAX_SECONDS,
                )
                quiescence = await asyncio.to_thread(
                    self._db_manager.wait_for_active_ops,
                    settle_timeout,
                )
                effective_unresponsive_tasks = max(
                    unresponsive_tasks,
                    self._task_manager.active_count,
                )
                unfinished_persisting_turns = (
                    self._unfinished_persisting_turns_provider()
                    if self._unfinished_persisting_turns_provider is not None
                    else 0
                )

                if (
                    quiescence.is_quiescent
                    and effective_unresponsive_tasks == 0
                    and unfinished_persisting_turns == 0
                ):
                    await self._db_manager.dispose_async()
                else:
                    logger.critical(
                        "Database disposal deferred: active work did not settle within "
                        "shutdown waiting budget",
                        extra={
                            "active_sessions": quiescence.active_sessions,
                            "active_probes": quiescence.active_probes,
                            "checked_out": quiescence.checked_out,
                            "unresponsive_tasks": effective_unresponsive_tasks,
                            "unfinished_persisting_turns": unfinished_persisting_turns,
                        },
                    )
                    errors.append(
                        RuntimeError(
                            "Database disposal deferred: active work did not settle within "
                            "shutdown waiting budget."
                        )
                    )
            except Exception as exc:
                logger.exception("Database pool disposal failed")
                errors.append(exc)
        return errors

    async def startup(self) -> None:
        """Execute deterministic startup once (idempotent if already running).

        If an unexpected error occurs mid-startup, already-started resources are
        cleaned up in reverse order and state transitions to ``"failed"``, allowing
        a safe retry once the underlying fault is resolved.
        """
        if self._state == "running":
            logger.warning("Application lifecycle startup skipped; already running")
            return
        if self._state in {"starting", "stopping"}:
            raise RuntimeError(
                f"Cannot start application lifecycle while in state '{self._state}'."
            )

        self._state = "starting"
        logger.info(
            "Starting Nexa-AI backend",
            extra={
                "version": __version__,
                "environment": self._settings.env,
                "database_configured": self._db_manager.is_configured,
                "qdrant_configured": self._settings.is_qdrant_configured,
            },
        )

        try:
            self._db_manager.allow_connections()
            for reset_cb in self._startup_reset_callbacks:
                reset_cb()
            self._task_manager.start()

            if self._db_manager.is_configured:
                probe_timeout = self._settings.db_health_check_timeout_seconds
                try:
                    db_health = await asyncio.wait_for(
                        asyncio.to_thread(self._db_manager.check_connection),
                        timeout=probe_timeout,
                    )
                except TimeoutError:
                    logger.warning(
                        "Database connectivity probe timed out at startup",
                        extra={"timeout_seconds": probe_timeout},
                    )
                else:
                    if db_health.state == "healthy":
                        logger.info(
                            "Database connection verified at startup",
                            extra={"latency_ms": db_health.latency_ms},
                        )
                        for entry in self._post_db_ready_hooks:
                            hook_name, hook, timeout_seconds = _unpack_hook(entry)
                            try:
                                await self._run_bounded_hook(
                                    hook_name,
                                    hook,
                                    timeout_seconds,
                                    phase="startup",
                                )
                            except Exception as exc:
                                logger.warning(
                                    "Non-fatal post-DB startup hook failed",
                                    extra={
                                        "hook_name": hook_name,
                                        "error_type": type(exc).__name__,
                                    },
                                )
                    else:
                        logger.warning(
                            "Database unavailable at startup",
                            extra={
                                "state": db_health.state,
                                "latency_ms": db_health.latency_ms,
                            },
                        )
        except BaseException as exc:
            if isinstance(exc, Exception):
                logger.exception("Application lifecycle startup failed; rolling back resources")
            else:
                logger.warning("Application lifecycle startup interrupted; rolling back resources")
            try:
                await self._cleanup_resources()
            finally:
                self._state = "failed"
            raise

        self._state = "running"

    async def shutdown(self) -> None:
        """Execute reverse-order resource cleanup safely (idempotent if already stopped)."""
        if self._state in {"stopped", "created"}:
            self._state = "stopped"
            return
        if self._state == "stopping":
            logger.warning("Application lifecycle shutdown skipped; already stopping")
            return

        self._state = "stopping"
        try:
            errors = await self._cleanup_resources()
        finally:
            self._state = "stopped"
            logger.info("Stopped Nexa-AI backend")

        if len(errors) == 1:
            raise errors[0]
        if len(errors) > 1:
            raise ExceptionGroup(
                "Application lifecycle shutdown encountered multiple errors.",
                errors,
            )
