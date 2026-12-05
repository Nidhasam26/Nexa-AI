"""Health, readiness, and system metadata endpoints for API v1."""

from fastapi import APIRouter, Request
from pydantic import BaseModel

from nexa_ai import __version__
from nexa_ai.core.exceptions import ServiceUnavailableError
from nexa_ai.core.registry import ARCHITECTURAL_MODULES, ModuleStatus
from nexa_ai.monitoring.health import HealthReport, HealthService, ReadinessReport

router = APIRouter(tags=["system"])


class ModuleInfoResponse(BaseModel):
    """Public schema representing one architectural module."""

    name: str
    status: ModuleStatus
    responsibility: str


class SystemModulesResponse(BaseModel):
    """Inventory of Nexa-AI modular monolith packages."""

    service: str
    version: str
    architecture: str
    total_modules: int
    active_modules: int
    scaffolded_modules: int
    modules: list[ModuleInfoResponse]


@router.get("/health", response_model=HealthReport, summary="Service health check")
async def health_check(request: Request) -> HealthReport:
    """Return liveness status, uptime, and honest backing-service health."""
    health_service: HealthService = request.app.state.health_service
    return health_service.get_health()


@router.get(
    "/health/ready",
    response_model=ReadinessReport,
    summary="Database readiness check",
)
async def readiness_check(request: Request) -> ReadinessReport:
    """Verify PostgreSQL connectivity and return 503 if the database is not ready."""
    health_service: HealthService = request.app.state.health_service
    report = health_service.get_readiness()
    if report.status != "ready":
        raise ServiceUnavailableError(
            "Service is not ready: database check failed.",
            details={
                "database_state": report.database.state,
                "detail": report.database.detail,
            },
        )
    return report


@router.get(
    "/system/modules",
    response_model=SystemModulesResponse,
    summary="List architectural modules and implementation status",
)
async def list_system_modules(request: Request) -> SystemModulesResponse:
    """Return the transparent implementation state of all Nexa-AI modules."""
    settings = request.app.state.settings
    modules = [
        ModuleInfoResponse(
            name=mod.name,
            status=mod.status,
            responsibility=mod.responsibility,
        )
        for mod in ARCHITECTURAL_MODULES
    ]
    active_count = sum(1 for mod in modules if mod.status == "active")
    return SystemModulesResponse(
        service=settings.app_name,
        version=__version__,
        architecture="modular-monolith",
        total_modules=len(modules),
        active_modules=active_count,
        scaffolded_modules=len(modules) - active_count,
        modules=modules,
    )
