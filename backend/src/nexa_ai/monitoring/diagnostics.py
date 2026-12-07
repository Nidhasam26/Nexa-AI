"""Admin-only runtime diagnostics service producing strictly sanitized aggregate snapshots.

Privacy & non-blocking guarantees:
  - Exposes aggregate operational data only: zero secrets, database URLs, API
    keys, emails, IP addresses, user/session/family identifiers, prompts, or
    raw tracebacks.
  - Both the database connectivity probe (``db_manager.check_connection``) and
    the aggregate session-count query (``AuthSessionRepository.get_session_stats``)
    execute off the asyncio event loop via ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from nexa_ai import __version__
from nexa_ai.communication.lifecycle import ApplicationLifecycle, LifecycleState
from nexa_ai.communication.tasks import BackgroundTaskManager, TaskManagerState
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseHealth, DatabaseHealthState, DatabaseManager
from nexa_ai.core.exceptions import ConfigurationError
from nexa_ai.core.orm import utc_now
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.inference import InferenceProvider, StreamingInferenceProvider
from nexa_ai.intelligence import ActiveTurnGuard
from nexa_ai.monitoring.metrics import OperationalMetrics, OperationalMetricsSnapshot
from nexa_ai.security.rate_limit import InMemoryRateLimiter
from nexa_ai.security.repositories import AuthSessionRepository, SessionStats

logger = logging.getLogger("nexa_ai.monitoring.diagnostics")


class DatabasePoolDiagnostics(BaseModel):
    """Sanitized read-only SQLAlchemy connection-pool telemetry."""

    is_configured: bool
    is_initialized: bool
    pool_class: str | None = None
    pool_size: int | None = None
    checked_in: int | None = None
    checked_out: int | None = None
    overflow: int | None = None
    max_overflow: int | None = None


class DatabaseDiagnostics(BaseModel):
    """Sanitized live database health and connection-pool snapshot."""

    state: DatabaseHealthState
    detail: str
    latency_ms: float | None = None
    pool: DatabasePoolDiagnostics


class SanitizedTaskFailure(BaseModel):
    """Sanitized background task failure entry (no tracebacks, args, or secrets)."""

    task_name: str
    error_type: str
    failed_at: datetime


class BackgroundTaskDiagnostics(BaseModel):
    """Bounded operational snapshot of the supervised background task manager."""

    state: TaskManagerState
    active_count: int
    max_concurrent_tasks: int
    completed_count: int
    cancelled_count: int
    failed_count: int
    recent_failures: list[SanitizedTaskFailure]


class ActiveTurnsDiagnostics(BaseModel):
    """Aggregate concurrent inference turn occupancy and configured caps."""

    active_count: int
    max_concurrent_turns_per_user: int
    max_concurrent_turns_global: int


class RateLimiterDiagnostics(BaseModel):
    """Aggregate capacity and sweep counters for the in-memory rate limiter."""

    enabled: bool
    tracked_keys: int
    max_keys: int
    total_entries: int
    max_total_entries: int
    full_sweep_count: int


class SessionStatsDiagnostics(BaseModel):
    """Strictly aggregate auth-session counts (zero user/session identifiers)."""

    available: bool
    active_sessions: int = 0
    expired_or_revoked_sessions: int = 0
    total_sessions: int = 0


class InferenceDiagnostics(BaseModel):
    """Sanitized AI inference provider configuration and availability metadata."""

    configured: bool
    provider: str
    default_model: str | None = None
    streaming_supported: bool


class AdminDiagnosticsReport(BaseModel):
    """Admin-only runtime diagnostics payload exposed at GET /api/v1/system/diagnostics."""

    status: Literal["ok", "degraded"]
    service: str
    version: str
    environment: str
    timestamp: datetime
    uptime_seconds: float
    lifecycle_state: LifecycleState
    database: DatabaseDiagnostics
    background_tasks: BackgroundTaskDiagnostics
    active_turns: ActiveTurnsDiagnostics
    rate_limiter: RateLimiterDiagnostics
    sessions: SessionStatsDiagnostics
    inference: InferenceDiagnostics
    metrics: OperationalMetricsSnapshot


class AdminDiagnosticsService:
    """Collects non-blocking, strictly sanitized operational diagnostics for admins."""

    def __init__(
        self,
        *,
        settings: Settings,
        db_manager: DatabaseManager,
        lifecycle: ApplicationLifecycle,
        task_manager: BackgroundTaskManager,
        active_turn_guard: ActiveTurnGuard,
        rate_limiter: InMemoryRateLimiter,
        metrics: OperationalMetrics,
        inference_provider: InferenceProvider | None = None,
        started_at: datetime | None = None,
    ) -> None:
        self._settings = settings
        self._db_manager = db_manager
        self._lifecycle = lifecycle
        self._task_manager = task_manager
        self._active_turn_guard = active_turn_guard
        self._rate_limiter = rate_limiter
        self._metrics = metrics
        self._inference_provider = inference_provider
        self._started_at = started_at or datetime.now(tz=UTC)

    def _query_session_stats_sync(self) -> SessionStats:
        with create_unit_of_work(self._db_manager) as uow:
            return AuthSessionRepository(uow.session).get_session_stats(now=utc_now())

    async def get_diagnostics_async(
        self,
        *,
        inference_provider: InferenceProvider | None = None,
    ) -> AdminDiagnosticsReport:
        """Assemble diagnostics with all DB I/O executed off the asyncio event loop."""
        now = datetime.now(tz=UTC)
        uptime = max(0.0, round((now - self._started_at).total_seconds(), 3))

        # 1. Live DB connectivity probe strictly off the event loop within configured budget.
        probe_started = time.perf_counter()
        probe_timeout = self._settings.db_health_check_timeout_seconds
        try:
            db_health = await asyncio.wait_for(
                asyncio.to_thread(self._db_manager.check_connection),
                timeout=probe_timeout,
            )
        except TimeoutError:
            probe_latency_ms = round((time.perf_counter() - probe_started) * 1000.0, 2)
            logger.warning(
                "Admin diagnostics DB probe exceeded timeout budget",
                extra={"timeout_seconds": probe_timeout, "latency_ms": probe_latency_ms},
            )
            db_health = DatabaseHealth(
                state="unhealthy",
                detail="Database connectivity check timed out.",
                latency_ms=probe_latency_ms,
            )
        pool_status = self._db_manager.get_pool_status()
        database_diag = DatabaseDiagnostics(
            state=db_health.state,
            detail=db_health.detail,
            latency_ms=db_health.latency_ms,
            pool=DatabasePoolDiagnostics(
                is_configured=pool_status.is_configured,
                is_initialized=pool_status.is_initialized,
                pool_class=pool_status.pool_class,
                pool_size=pool_status.pool_size,
                checked_in=pool_status.checked_in,
                checked_out=pool_status.checked_out,
                overflow=pool_status.overflow,
                max_overflow=pool_status.max_overflow,
            ),
        )

        # 2. Aggregate session stats strictly off the event loop (safe fallback if DB unavailable).
        sessions_diag = SessionStatsDiagnostics(available=False)
        if db_health.state == "healthy":
            try:
                stats = await asyncio.to_thread(self._query_session_stats_sync)
                sessions_diag = SessionStatsDiagnostics(
                    available=True,
                    active_sessions=stats.active_sessions,
                    expired_or_revoked_sessions=stats.expired_or_revoked_sessions,
                    total_sessions=stats.total_sessions,
                )
            except (SQLAlchemyError, ConfigurationError, OSError) as exc:
                logger.warning(
                    "Admin diagnostics session stats query failed",
                    extra={"error_type": type(exc).__name__},
                )

        # 3. Background tasks, active turns, rate limiter, inference, and metrics snapshots.
        bg_diag = BackgroundTaskDiagnostics(
            state=self._task_manager.state,
            active_count=self._task_manager.active_count,
            max_concurrent_tasks=self._task_manager.max_concurrent_tasks,
            completed_count=self._task_manager.completed_count,
            cancelled_count=self._task_manager.cancelled_count,
            failed_count=self._task_manager.failed_count,
            recent_failures=[
                SanitizedTaskFailure(
                    task_name=rec.name,
                    error_type=rec.error_type,
                    failed_at=rec.failed_at,
                )
                for rec in self._task_manager.recent_failures
            ],
        )

        turns_diag = ActiveTurnsDiagnostics(
            active_count=self._active_turn_guard.active_count,
            max_concurrent_turns_per_user=self._active_turn_guard.max_concurrent_turns_per_user,
            max_concurrent_turns_global=self._active_turn_guard.max_concurrent_turns_global,
        )

        rl_snap = self._rate_limiter.snapshot()
        rl_diag = RateLimiterDiagnostics(
            enabled=rl_snap.enabled,
            tracked_keys=rl_snap.tracked_keys,
            max_keys=rl_snap.max_keys,
            total_entries=rl_snap.total_entries,
            max_total_entries=rl_snap.max_total_entries,
            full_sweep_count=rl_snap.full_sweep_count,
        )

        effective_provider = (
            inference_provider if inference_provider is not None else self._inference_provider
        )
        if effective_provider is not None:
            inference_diag = InferenceDiagnostics(
                configured=True,
                provider=effective_provider.provider_name,
                default_model=effective_provider.default_model,
                streaming_supported=isinstance(effective_provider, StreamingInferenceProvider),
            )
        else:
            inference_diag = InferenceDiagnostics(
                configured=False,
                provider=self._settings.inference_provider,
                default_model=None,
                streaming_supported=False,
            )

        overall_status: Literal["ok", "degraded"] = (
            "degraded"
            if (
                db_health.state == "unhealthy"
                or (db_health.state == "healthy" and not sessions_diag.available)
                or self._lifecycle.state in {"failed", "stopped", "stopping"}
            )
            else "ok"
        )

        return AdminDiagnosticsReport(
            status=overall_status,
            service=self._settings.app_name,
            version=__version__,
            environment=self._settings.env,
            timestamp=now,
            uptime_seconds=uptime,
            lifecycle_state=self._lifecycle.state,
            database=database_diag,
            background_tasks=bg_diag,
            active_turns=turns_diag,
            rate_limiter=rl_diag,
            sessions=sessions_diag,
            inference=inference_diag,
            metrics=self._metrics.snapshot(),
        )


__all__ = [
    "ActiveTurnsDiagnostics",
    "AdminDiagnosticsReport",
    "AdminDiagnosticsService",
    "BackgroundTaskDiagnostics",
    "DatabaseDiagnostics",
    "DatabasePoolDiagnostics",
    "InferenceDiagnostics",
    "RateLimiterDiagnostics",
    "SanitizedTaskFailure",
    "SessionStatsDiagnostics",
]
