"""Application health and readiness reporting service."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from nexa_ai import __version__
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseHealthState, DatabaseManager

if TYPE_CHECKING:
    from nexa_ai.knowledge.qdrant import SemanticIndex

logger = logging.getLogger("nexa_ai.monitoring.health")

DependencyState = Literal["not_configured", "configured_unverified", "healthy", "unhealthy"]


class ComponentStatus(BaseModel):
    """Honest status for an external backing service."""

    name: str
    state: DependencyState
    detail: str
    latency_ms: float | None = None


class HealthReport(BaseModel):
    """Structured liveness and component health response model."""

    status: Literal["ok", "degraded"]
    service: str
    version: str
    environment: str
    timestamp: datetime
    uptime_seconds: float
    components: list[ComponentStatus]


class ReadinessReport(BaseModel):
    """Structured readiness report verifying required backing stores."""

    status: Literal["ready", "not_ready"]
    service: str
    version: str
    timestamp: datetime
    database: ComponentStatus


class HealthService:
    """Produces accurate liveness and live database readiness reports."""

    def __init__(
        self,
        settings: Settings,
        db_manager: DatabaseManager | None = None,
        started_at: datetime | None = None,
        qdrant_index: SemanticIndex | None = None,
    ) -> None:
        self._settings = settings
        self._db_manager = db_manager
        self._started_at = started_at or datetime.now(tz=UTC)
        self._qdrant_index = qdrant_index

    def _get_postgres_status(self) -> ComponentStatus:
        if self._db_manager is not None:
            db_health = self._db_manager.check_connection()
            return ComponentStatus(
                name="postgresql",
                state=db_health.state,
                detail=db_health.detail,
                latency_ms=db_health.latency_ms,
            )

        state: DatabaseHealthState | Literal["configured_unverified"] = (
            "configured_unverified"
            if self._settings.is_database_configured
            else "not_configured"
        )
        detail = (
            "Database is configured; no DatabaseManager attached."
            if self._settings.is_database_configured
            else "Database is not configured."
        )
        return ComponentStatus(name="postgresql", state=state, detail=detail)

    @property
    def started_at(self) -> datetime:
        """Return UTC startup timestamp used for uptime calculations."""
        return self._started_at

    def _build_health_report(
        self,
        postgres_component: ComponentStatus,
        qdrant_component: ComponentStatus | None = None,
    ) -> HealthReport:
        now = datetime.now(tz=UTC)
        uptime = max(0.0, round((now - self._started_at).total_seconds(), 3))
        resolved_qdrant = qdrant_component or ComponentStatus(
            name="qdrant",
            state="configured_unverified"
            if self._settings.is_qdrant_configured
            else "not_configured",
            detail=(
                "Vector store is configured; live probe is not yet enabled."
                if self._settings.is_qdrant_configured
                else "Vector store is not configured."
            ),
        )
        components = [postgres_component, resolved_qdrant]
        overall_status: Literal["ok", "degraded"] = (
            "degraded" if any(comp.state == "unhealthy" for comp in components) else "ok"
        )
        return HealthReport(
            status=overall_status,
            service=self._settings.app_name,
            version=__version__,
            environment=self._settings.env,
            timestamp=now,
            uptime_seconds=uptime,
            components=components,
        )

    def get_health(self) -> HealthReport:
        """Build a live health report reflecting actual runtime connectivity."""
        return self._build_health_report(self._get_postgres_status())

    def get_readiness(self) -> ReadinessReport:
        """Verify live PostgreSQL connectivity for readiness probes."""
        now = datetime.now(tz=UTC)
        postgres_component = self._get_postgres_status()
        ready_state: Literal["ready", "not_ready"] = (
            "ready" if postgres_component.state == "healthy" else "not_ready"
        )
        return ReadinessReport(
            status=ready_state,
            service=self._settings.app_name,
            version=__version__,
            timestamp=now,
            database=postgres_component,
        )

    async def _get_qdrant_status_async(self) -> ComponentStatus | None:
        if self._qdrant_index is None:
            return None
        started = time.perf_counter()
        timeout = min(max(0.1, float(self._settings.qdrant_timeout_seconds)), 2.0)
        try:
            ready = await asyncio.wait_for(self._qdrant_index.ready(), timeout=timeout)
        except TimeoutError:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            logger.warning(
                "Async Qdrant health probe exceeded timeout budget",
                extra={"timeout_seconds": timeout, "latency_ms": latency_ms},
            )
            return ComponentStatus(
                name="qdrant",
                state="unhealthy",
                detail="Vector store connectivity check timed out.",
                latency_ms=latency_ms,
            )
        except Exception as exc:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            logger.warning(
                "Async Qdrant health probe failed",
                extra={"error_type": type(exc).__name__, "latency_ms": latency_ms},
            )
            return ComponentStatus(
                name="qdrant",
                state="unhealthy",
                detail=f"Vector store connectivity check failed ({type(exc).__name__}).",
                latency_ms=latency_ms,
            )
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if ready:
            return ComponentStatus(
                name="qdrant",
                state="healthy",
                detail="Vector store is reachable and ready.",
                latency_ms=latency_ms,
            )
        return ComponentStatus(
            name="qdrant",
            state="unhealthy",
            detail="Vector store readiness check returned false.",
            latency_ms=latency_ms,
        )

    async def get_health_async(self) -> HealthReport:
        """Run the live health report off the event loop within the configured probe budget."""
        started = time.perf_counter()
        timeout = self._settings.db_health_check_timeout_seconds
        try:
            postgres_component = await asyncio.wait_for(
                asyncio.to_thread(self._get_postgres_status),
                timeout=timeout,
            )
        except TimeoutError:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            logger.warning(
                "Async health probe exceeded timeout budget",
                extra={"timeout_seconds": timeout, "latency_ms": latency_ms},
            )
            postgres_component = ComponentStatus(
                name="postgresql",
                state="unhealthy",
                detail="Database connectivity check timed out.",
                latency_ms=latency_ms,
            )
        qdrant_component = await self._get_qdrant_status_async()
        return self._build_health_report(
            postgres_component,
            qdrant_component=qdrant_component,
        )

    async def get_readiness_async(self) -> ReadinessReport:
        """Run the live readiness probe off the event loop within the configured probe budget."""
        started = time.perf_counter()
        timeout = self._settings.db_health_check_timeout_seconds
        try:
            return await asyncio.wait_for(asyncio.to_thread(self.get_readiness), timeout=timeout)
        except TimeoutError:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            logger.warning(
                "Async readiness probe exceeded timeout budget",
                extra={"timeout_seconds": timeout, "latency_ms": latency_ms},
            )
            return ReadinessReport(
                status="not_ready",
                service=self._settings.app_name,
                version=__version__,
                timestamp=datetime.now(tz=UTC),
                database=ComponentStatus(
                    name="postgresql",
                    state="unhealthy",
                    detail="Database connectivity check timed out.",
                    latency_ms=latency_ms,
                ),
            )
