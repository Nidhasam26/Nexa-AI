"""FastAPI application factory and entrypoint for Nexa-AI."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from nexa_ai import __version__
from nexa_ai.api.error_handlers import register_exception_handlers
from nexa_ai.api.middleware import RequestContextMiddleware
from nexa_ai.api.router import api_router
from nexa_ai.core.config import Settings, get_settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.logging import configure_logging
from nexa_ai.monitoring.health import HealthService

logger = logging.getLogger("nexa_ai.main")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct and configure the Nexa-AI FastAPI application."""
    runtime_settings = settings or get_settings()
    configure_logging(
        level=runtime_settings.log_level,
        log_format=runtime_settings.log_format,
    )

    db_manager = create_database_manager(runtime_settings)
    health_service = HealthService(runtime_settings, db_manager=db_manager)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "Starting Nexa-AI backend",
            extra={
                "version": __version__,
                "environment": runtime_settings.env,
                "database_configured": db_manager.is_configured,
                "qdrant_configured": runtime_settings.is_qdrant_configured,
            },
        )
        if db_manager.is_configured:
            db_health = db_manager.check_connection()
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
        yield
        db_manager.dispose()
        logger.info("Stopped Nexa-AI backend")

    application = FastAPI(
        title=runtime_settings.app_name,
        version=__version__,
        debug=runtime_settings.debug,
        lifespan=lifespan,
        telemetry={"tracing": False, "metrics": False, "logs": False},
    )

    application.state.settings = runtime_settings
    application.state.db_manager = db_manager
    application.state.health_service = health_service

    application.add_middleware(
        CORSMiddleware,
        allow_origins=runtime_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Accept", "Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
    )
    application.add_middleware(RequestContextMiddleware)

    register_exception_handlers(application)
    application.include_router(api_router)

    return application


app = create_app()
