"""Application health and readiness reporting service."""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel

from nexa_ai import __version__
from nexa_ai.core.config import Settings

DependencyState = Literal["not_configured", "configured_unverified"]


class ComponentStatus(BaseModel):
    """Honest status for an external backing service without faking connectivity."""

    name: str
    state: DependencyState
    detail: str


class HealthReport(BaseModel):
    """Structured health check response model."""

    status: Literal["ok"]
    service: str
    version: str
    environment: str
    timestamp: datetime
    uptime_seconds: float
    components: list[ComponentStatus]


class HealthService:
    """Produces accurate liveness and configuration status reports."""

    def __init__(self, settings: Settings, started_at: datetime | None = None) -> None:
        self._settings = settings
        self._started_at = started_at or datetime.now(tz=UTC)

    def get_health(self) -> HealthReport:
        """Build a live health report reflecting actual runtime configuration."""
        now = datetime.now(tz=UTC)
        uptime = max(0.0, round((now - self._started_at).total_seconds(), 3))

        components = [
            ComponentStatus(
                name="postgresql",
                state="configured_unverified"
                if self._settings.is_database_configured
                else "not_configured",
                detail=(
                    "NEXA_DATABASE_URL is configured; live DB ping is deferred to readiness checks."
                    if self._settings.is_database_configured
                    else "NEXA_DATABASE_URL is not set."
                ),
            ),
            ComponentStatus(
                name="qdrant",
                state="configured_unverified"
                if self._settings.is_qdrant_configured
                else "not_configured",
                detail=(
                    "NEXA_QDRANT_URL is configured; live vector store ping is not yet enabled."
                    if self._settings.is_qdrant_configured
                    else "NEXA_QDRANT_URL is not set."
                ),
            ),
        ]

        return HealthReport(
            status="ok",
            service=self._settings.app_name,
            version=__version__,
            environment=self._settings.env,
            timestamp=now,
            uptime_seconds=uptime,
            components=components,
        )
