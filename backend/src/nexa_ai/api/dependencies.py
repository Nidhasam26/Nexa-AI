"""FastAPI dependency providers for database sessions, domain services, and actor identity."""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass

from fastapi import Depends, Request
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from nexa_ai.communication import BackgroundTaskManager, ConversationService, EventDispatcher
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.exceptions import (
    ConfigurationError,
    NotFoundError,
    PermissionDeniedError,
    ServiceUnavailableError,
)
from nexa_ai.security import UserService

logger = logging.getLogger("nexa_ai.api.dependencies")

ACTOR_HEADER_NAME = "X-Nexa-User-ID"
_PRODUCTION_ENVS = frozenset({"production", "staging"})


@dataclass(frozen=True, slots=True)
class ActorContext:
    """Verified acting user identity for the current HTTP request."""

    user_id: uuid.UUID


def get_settings_dep(request: Request) -> Settings:
    """Return the application's runtime Settings instance."""
    settings: Settings = request.app.state.settings
    return settings


def get_db_manager(request: Request) -> DatabaseManager:
    """Return the application's DatabaseManager instance."""
    db_manager: DatabaseManager = request.app.state.db_manager
    return db_manager


def get_event_dispatcher(request: Request) -> EventDispatcher:
    """Return the application's in-process EventDispatcher instance."""
    dispatcher: EventDispatcher = request.app.state.event_dispatcher
    return dispatcher


def get_task_manager(request: Request) -> BackgroundTaskManager:
    """Return the application's supervised BackgroundTaskManager instance."""
    manager: BackgroundTaskManager = request.app.state.task_manager
    return manager


def require_domain_api_allowed(
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
) -> None:
    """Fail closed in production/staging until real authentication is implemented."""
    if settings.env in _PRODUCTION_ENVS:
        raise PermissionDeniedError(
            "Authentication is required for domain endpoints in this environment."
        )


def get_user_service(
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> UserService:
    """Provide a request-wired ``UserService`` backed by the app's DB and event dispatcher."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return UserService(db_manager=db_manager, event_publisher=dispatcher)


def get_conversation_service(
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> ConversationService:
    """Provide a request-wired ``ConversationService`` backed by the app's DB and events."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return ConversationService(db_manager=db_manager, event_publisher=dispatcher)


async def run_blocking_db_call[ResultT](
    func: Callable[..., ResultT],
    *args: object,
    **kwargs: object,
) -> ResultT:
    """Execute a synchronous DB/service call off the event loop with safe error translation."""
    try:
        return await asyncio.to_thread(func, *args, **kwargs)
    except ConfigurationError as exc:
        logger.warning("Database configuration error during domain request")
        raise ServiceUnavailableError("Database configuration is invalid.") from exc
    except SQLAlchemyError as exc:
        logger.warning(
            "Database error during domain request",
            extra={"error_type": type(exc).__name__},
        )
        raise ServiceUnavailableError("Database is currently unavailable.") from exc


async def run_async_db_call[ResultT](coro: Awaitable[ResultT]) -> ResultT:
    """Await a domain service coroutine while translating unexpected DB errors to 503."""
    try:
        return await coro
    except ConfigurationError as exc:
        logger.warning("Database configuration error during domain request")
        raise ServiceUnavailableError("Database configuration is invalid.") from exc
    except SQLAlchemyError as exc:
        logger.warning(
            "Database error during domain request",
            extra={"error_type": type(exc).__name__},
        )
        raise ServiceUnavailableError("Database is currently unavailable.") from exc


async def get_actor_context(
    request: Request,
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> ActorContext:
    """Resolve and verify the acting user identity without trusting raw headers.

    - In ``production`` and ``staging``, always fails closed with 403 until real
      authentication is implemented.
    - In ``development`` and ``testing``, parses ``X-Nexa-User-ID`` and verifies
      against the database that the user exists and has ``status == 'active'``.
    """
    require_domain_api_allowed(settings)

    raw_header = request.headers.get(ACTOR_HEADER_NAME)
    if not raw_header or not raw_header.strip():
        raise PermissionDeniedError(f"Missing required {ACTOR_HEADER_NAME} header.")

    try:
        user_id = uuid.UUID(raw_header.strip())
    except ValueError as exc:
        raise PermissionDeniedError(
            f"Invalid {ACTOR_HEADER_NAME} header value."
        ) from exc

    user_service = get_user_service(db_manager=db_manager, dispatcher=dispatcher)
    try:
        active_user = await run_blocking_db_call(user_service.get_active_user, user_id)
    except NotFoundError as exc:
        raise PermissionDeniedError("An active user account is required.") from exc

    return ActorContext(user_id=active_user.id)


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
