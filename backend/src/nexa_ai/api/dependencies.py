"""FastAPI dependency providers for database sessions and core services."""

import logging
from collections.abc import Generator

from fastapi import Request
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.exceptions import ConfigurationError, ServiceUnavailableError

logger = logging.getLogger("nexa_ai.api.dependencies")


def get_db_manager(request: Request) -> DatabaseManager:
    """Return the application's DatabaseManager instance."""
    db_manager: DatabaseManager = request.app.state.db_manager
    return db_manager


def get_db_session(request: Request) -> Generator[Session, None, None]:
    """Provide a request-scoped SQLAlchemy session with safe failure translation."""
    db_manager = get_db_manager(request)
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")

    try:
        yield from db_manager.session_scope()
    except ConfigurationError as exc:
        logger.warning("Database configuration error during request")
        raise ServiceUnavailableError("Database configuration is invalid.") from exc
    except SQLAlchemyError as exc:
        logger.warning(
            "Database error during request",
            extra={"error_type": type(exc).__name__},
        )
        raise ServiceUnavailableError("Database is currently unavailable.") from exc
