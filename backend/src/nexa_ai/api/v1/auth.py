"""REST API v1 endpoints for credential authentication and rotating refresh sessions."""

from fastapi import APIRouter, Depends, Request, Response, status

from nexa_ai.api.dependencies import (
    ActorContext,
    get_actor_context,
    get_auth_service,
    get_settings_dep,
    run_async_db_call,
    verify_refresh_csrf,
)
from nexa_ai.api.v1.schemas import (
    AuthLoginRequest,
    AuthRegisterRequest,
    AuthTokenResponse,
    LogoutResponse,
    UserResponse,
)
from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import AuthenticationError
from nexa_ai.security import AuthService, generate_opaque_token

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_ip(request: Request) -> str | None:
    if request.client is None:
        return None
    return request.client.host


def _set_auth_cookies(
    response: Response,
    *,
    refresh_token: str,
    settings: Settings,
) -> None:
    secure = settings.is_refresh_cookie_secure
    samesite = settings.auth_refresh_cookie_samesite
    refresh_cookie_path = settings.auth_refresh_cookie_path
    csrf_cookie_path = settings.auth_csrf_cookie_path
    max_age = settings.auth_refresh_token_ttl_seconds

    response.set_cookie(
        key=settings.auth_refresh_cookie_name,
        value=refresh_token,
        httponly=True,
        secure=secure,
        samesite=samesite,
        path=refresh_cookie_path,
        max_age=max_age,
    )
    response.set_cookie(
        key=settings.auth_csrf_cookie_name,
        value=generate_opaque_token(24),
        httponly=False,
        secure=secure,
        samesite=samesite,
        path=csrf_cookie_path,
        max_age=max_age,
    )


def _clear_auth_cookies(response: Response, *, settings: Settings) -> None:
    secure = settings.is_refresh_cookie_secure
    samesite = settings.auth_refresh_cookie_samesite
    refresh_cookie_path = settings.auth_refresh_cookie_path
    csrf_cookie_path = settings.auth_csrf_cookie_path

    response.delete_cookie(
        key=settings.auth_refresh_cookie_name,
        path=refresh_cookie_path,
        secure=secure,
        samesite=samesite,
    )
    response.delete_cookie(
        key=settings.auth_csrf_cookie_name,
        path=csrf_cookie_path,
        secure=secure,
        samesite=samesite,
    )


@router.post(
    "/register",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new standard user with Argon2id credentials",
)
async def register(
    payload: AuthRegisterRequest,
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> AuthTokenResponse:
    """Create a new user account with password credentials and issue initial tokens."""
    result = await run_async_db_call(
        auth_service.register(
            email=payload.email,
            display_name=payload.display_name,
            password=payload.password,
            user_agent=request.headers.get("user-agent"),
            ip_address=_client_ip(request),
        )
    )
    _set_auth_cookies(response, refresh_token=result.refresh_token, settings=settings)
    return AuthTokenResponse(
        access_token=result.access_token,
        expires_in=result.expires_in,
        user=UserResponse.from_model(result.user),
    )


@router.post(
    "/login",
    response_model=AuthTokenResponse,
    summary="Authenticate with email and password",
)
async def login(
    payload: AuthLoginRequest,
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> AuthTokenResponse:
    """Verify credentials and issue a signed JWT access token + HttpOnly refresh cookie."""
    result = await run_async_db_call(
        auth_service.login(
            email=payload.email,
            password=payload.password,
            user_agent=request.headers.get("user-agent"),
            ip_address=_client_ip(request),
        )
    )
    _set_auth_cookies(response, refresh_token=result.refresh_token, settings=settings)
    return AuthTokenResponse(
        access_token=result.access_token,
        expires_in=result.expires_in,
        user=UserResponse.from_model(result.user),
    )


@router.post(
    "/refresh",
    response_model=AuthTokenResponse,
    summary="Rotate refresh session cookie and issue a fresh JWT access token",
    dependencies=[Depends(verify_refresh_csrf)],
)
async def refresh_session(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> AuthTokenResponse:
    """Atomically rotate the HttpOnly refresh token with reuse detection."""
    raw_refresh = request.cookies.get(settings.auth_refresh_cookie_name)
    if not raw_refresh:
        raise AuthenticationError("Refresh token cookie is missing.")

    result = await run_async_db_call(
        auth_service.refresh(
            raw_refresh_token=raw_refresh,
            user_agent=request.headers.get("user-agent"),
            ip_address=_client_ip(request),
        )
    )
    _set_auth_cookies(response, refresh_token=result.refresh_token, settings=settings)
    return AuthTokenResponse(
        access_token=result.access_token,
        expires_in=result.expires_in,
        user=UserResponse.from_model(result.user),
    )


@router.post(
    "/logout",
    response_model=LogoutResponse,
    summary="Revoke the current refresh session and clear auth cookies",
    dependencies=[Depends(verify_refresh_csrf)],
)
async def logout(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> LogoutResponse:
    """Revoke the current refresh cookie session idempotently and clear cookies."""
    raw_refresh = request.cookies.get(settings.auth_refresh_cookie_name)
    revoked = await run_async_db_call(auth_service.logout(raw_refresh_token=raw_refresh))
    _clear_auth_cookies(response, settings=settings)
    return LogoutResponse(revoked_sessions=1 if revoked else 0)


@router.post(
    "/logout-all",
    response_model=LogoutResponse,
    summary="Revoke all active refresh sessions for the authenticated user",
)
async def logout_all(
    response: Response,
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> LogoutResponse:
    """Invalidate every active session belonging to the authenticated user."""
    revoked_count = await run_async_db_call(auth_service.logout_all(user_id=actor.user_id))
    _clear_auth_cookies(response, settings=settings)
    return LogoutResponse(revoked_sessions=revoked_count)
