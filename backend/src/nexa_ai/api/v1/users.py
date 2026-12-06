"""REST API v1 endpoints for authenticated self-profile and admin user lifecycle controls."""

import uuid

from fastapi import APIRouter, Depends

from nexa_ai.api.dependencies import (
    ActorContext,
    get_actor_context,
    get_user_service,
    require_admin,
    run_async_db_call,
    run_blocking_db_call,
)
from nexa_ai.api.v1.schemas import UpdateUserProfileRequest, UserResponse
from nexa_ai.core.exceptions import ConflictError
from nexa_ai.security import UserService

router = APIRouter(prefix="/users", tags=["users"])


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Retrieve the authenticated user's profile",
)
async def get_current_user_profile(
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    user_service: UserService = Depends(get_user_service),  # noqa: B008
) -> UserResponse:
    """Return the verified active user's profile."""
    user = await run_blocking_db_call(user_service.get_active_user, actor.user_id)
    return UserResponse.from_model(user)


@router.patch(
    "/me",
    response_model=UserResponse,
    summary="Update the authenticated user's display name",
)
async def update_current_user_profile(
    payload: UpdateUserProfileRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    user_service: UserService = Depends(get_user_service),  # noqa: B008
) -> UserResponse:
    """Update only the authenticated active user's display name."""
    user = await run_async_db_call(
        user_service.update_display_name(
            actor.user_id,
            display_name=payload.display_name,
        )
    )
    return UserResponse.from_model(user)


@router.post(
    "/{user_id}/suspend",
    response_model=UserResponse,
    summary="Suspend a user account and revoke all active sessions (admin only)",
)
async def suspend_user(
    user_id: uuid.UUID,
    admin: ActorContext = Depends(require_admin),  # noqa: B008
    user_service: UserService = Depends(get_user_service),  # noqa: B008
) -> UserResponse:
    """Suspend ``user_id`` and revoke all active sessions (requires admin role)."""
    if user_id == admin.user_id:
        raise ConflictError("Administrators cannot suspend their own account.")
    user = await run_async_db_call(user_service.suspend_user(user_id))
    return UserResponse.from_model(user)


@router.post(
    "/{user_id}/reactivate",
    response_model=UserResponse,
    summary="Reactivate a suspended user account (admin only)",
)
async def reactivate_user(
    user_id: uuid.UUID,
    _admin: ActorContext = Depends(require_admin),  # noqa: B008
    user_service: UserService = Depends(get_user_service),  # noqa: B008
) -> UserResponse:
    """Restore a suspended user account back to active status (requires admin role)."""
    user = await run_async_db_call(user_service.reactivate_user(user_id))
    return UserResponse.from_model(user)
