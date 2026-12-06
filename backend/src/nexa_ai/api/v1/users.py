"""REST API v1 endpoints for user registration and self-profile management."""

from fastapi import APIRouter, Depends, status

from nexa_ai.api.dependencies import (
    ActorContext,
    get_actor_context,
    get_user_service,
    require_domain_api_allowed,
    run_async_db_call,
    run_blocking_db_call,
)
from nexa_ai.api.v1.schemas import (
    RegisterUserRequest,
    UpdateUserProfileRequest,
    UserResponse,
)
from nexa_ai.security import UserService

router = APIRouter(prefix="/users", tags=["users"])


@router.post(
    "",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new active user",
    dependencies=[Depends(require_domain_api_allowed)],
)
async def register_user(
    payload: RegisterUserRequest,
    user_service: UserService = Depends(get_user_service),  # noqa: B008
) -> UserResponse:
    """Create a new active user account (fails closed in production/staging pre-auth)."""
    user = await run_async_db_call(
        user_service.create_user(
            email=payload.email,
            display_name=payload.display_name,
        )
    )
    return UserResponse.from_model(user)


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Retrieve the current user's profile",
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
    summary="Update the current user's display name",
)
async def update_current_user_profile(
    payload: UpdateUserProfileRequest,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    user_service: UserService = Depends(get_user_service),  # noqa: B008
) -> UserResponse:
    """Update only the current active user's display name."""
    user = await run_async_db_call(
        user_service.update_display_name(
            actor.user_id,
            display_name=payload.display_name,
        )
    )
    return UserResponse.from_model(user)
