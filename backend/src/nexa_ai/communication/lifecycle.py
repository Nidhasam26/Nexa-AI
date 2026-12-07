"""Deterministic, idempotent application lifecycle coordinator."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal

from nexa_ai import __version__
from nexa_ai.communication.events import EventDispatcher
from nexa_ai.communication.tasks import BackgroundTaskManager
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseManager

logger = logging.getLogger("nexa_ai.communication.lifecycle")

LifecycleState = Literal["created", "starting", "running", "stopping", "stopped", "failed"]
ShutdownHook = tuple[str, Callable[[], Awaitable[None]]]


class ApplicationLifecycle:
    """Coordinates ordered startup and reverse-order cleanup across app services.

    Startup order (rolls back already-started resources on failure):
      1. Start ``BackgroundTaskManager``.
      2. Verify PostgreSQL connectivity (non-fatal telemetry if configured).

    Shutdown order (always executes all cleanup steps even on partial error):
      1. Drain and cancel ``BackgroundTaskManager`` (while resources are still open).
      2. Run registered generic async ``shutdown_hooks`` (isolated per hook).
      3. Clear ``EventDispatcher`` subscriptions.
      4. Dispose ``DatabaseManager`` connection pool.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        db_manager: DatabaseManager,
        event_dispatcher: EventDispatcher,
        task_manager: BackgroundTaskManager,
        shutdown_hooks: Sequence[ShutdownHook] = (),
    ) -> None:
        self._settings = settings
        self._db_manager = db_manager
        self._event_dispatcher = event_dispatcher
        self._task_manager = task_manager
        self._shutdown_hooks: tuple[ShutdownHook, ...] = tuple(shutdown_hooks)
        self._state: LifecycleState = "created"

    @property
    def state(self) -> LifecycleState:
        """Return the current lifecycle state."""
        return self._state

    async def _cleanup_resources(self) -> list[Exception]:
        """Run reverse-order resource cleanup, isolating and collecting any failures."""
        errors: list[Exception] = []
        try:
            try:
                await self._task_manager.shutdown()
            except Exception as exc:
                logger.exception("Background task manager shutdown failed")
                errors.append(exc)
        finally:
            for hook_name, hook in self._shutdown_hooks:
                try:
                    await hook()
                except Exception as exc:
                    logger.exception(
                        "Lifecycle shutdown hook failed",
                        extra={"hook_name": hook_name},
                    )
                    errors.append(exc)
            try:
                self._event_dispatcher.clear()
            except Exception as exc:
                logger.exception("Event dispatcher cleanup failed")
                errors.append(exc)
            try:
                self._db_manager.dispose()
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
            self._task_manager.start()

            if self._db_manager.is_configured:
                db_health = await asyncio.to_thread(self._db_manager.check_connection)
                if db_health.state == "healthy":
                    logger.info(
                        "Database connection verified at startup",
                        extra={"latency_ms": db_health.latency_ms},
                    )
                else:
                    logger.warning(
                        "Database unavailable at startup",
                        extra={"state": db_health.state, "latency_ms": db_health.latency_ms},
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
