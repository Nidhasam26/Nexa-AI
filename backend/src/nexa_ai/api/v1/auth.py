"""REST API v1 endpoints for credential authentication and rotating refresh sessions."""

from fastapi import APIRouter, Depends, Request, Response, status

from nexa_ai.api.dependencies import (
    ActorContext,
    get_actor_context,
    get_auth_service,
    get_event_dispatcher,
    get_rate_limiter,
    get_settings_dep,
    resolve_request_client_ip,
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
from nexa_ai.communication import EventDispatcher
from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import AuthenticationError, RateLimitError
from nexa_ai.monitoring import publish_audit_event
from nexa_ai.security import (
    AuditReason,
    AuthService,
    InMemoryRateLimiter,
    RateLimitPolicy,
    SecurityAuditEvent,
    generate_opaque_token,
    hash_rate_limit_identifier,
)

router = APIRouter(prefix="/auth", tags=["auth"])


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
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AuthTokenResponse:
    """Create a new user account with password credentials and issue initial tokens."""
    client = resolve_request_client_ip(request)
    acct_hash = hash_rate_limit_identifier(payload.email.strip().lower())
    window = float(settings.rate_limit_register_window_seconds)
    ip_key = f"register:bff:{client.ip}" if client.is_shared_proxy else f"register:ip:{client.ip}"
    ip_limit = (
        settings.rate_limit_shared_bff_register_requests
        if client.is_shared_proxy
        else settings.rate_limit_register_ip_requests
    )
    try:
        rate_limiter.check_many(
            (
                (
                    f"register:acct:{acct_hash}",
                    RateLimitPolicy(
                        max_requests=settings.rate_limit_register_account_requests,
                        window_seconds=window,
                    ),
                ),
                (
                    ip_key,
                    RateLimitPolicy(max_requests=ip_limit, window_seconds=window),
                ),
            )
        )
    except RateLimitError as exc:
        rl_reason: AuditReason = (
            "rate_limiter_saturated"
            if exc.details.get("saturated") is True
            else "register_rate_limited"
        )
        rl_meta = (
            (("retry_after_seconds", exc.retry_after_seconds),)
            if exc.retry_after_seconds is not None
            else ()
        )
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.rate_limit",
                outcome="throttled",
                reason=rl_reason,
                metadata=rl_meta,
                source="api",
            ),
        )
        raise

    result = await run_async_db_call(
        auth_service.register(
            email=payload.email,
            display_name=payload.display_name,
            password=payload.password,
            user_agent=request.headers.get("user-agent"),
            ip_address=client.ip,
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
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AuthTokenResponse:
    """Verify credentials and issue a signed JWT access token + HttpOnly refresh cookie."""
    client = resolve_request_client_ip(request)
    acct_hash = hash_rate_limit_identifier(payload.email.strip().lower())
    window = float(settings.rate_limit_login_window_seconds)
    ip_key = f"login:bff:{client.ip}" if client.is_shared_proxy else f"login:ip:{client.ip}"
    ip_limit = (
        settings.rate_limit_shared_bff_login_requests
        if client.is_shared_proxy
        else settings.rate_limit_login_ip_requests
    )
    try:
        rate_limiter.check_many(
            (
                (
                    f"login:acct:{acct_hash}",
                    RateLimitPolicy(
                        max_requests=settings.rate_limit_login_account_requests,
                        window_seconds=window,
                    ),
                ),
                (
                    ip_key,
                    RateLimitPolicy(max_requests=ip_limit, window_seconds=window),
                ),
            )
        )
    except RateLimitError as exc:
        rl_reason: AuditReason = (
            "rate_limiter_saturated"
            if exc.details.get("saturated") is True
            else "login_rate_limited"
        )
        rl_meta = (
            (("retry_after_seconds", exc.retry_after_seconds),)
            if exc.retry_after_seconds is not None
            else ()
        )
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.rate_limit",
                outcome="throttled",
                reason=rl_reason,
                metadata=rl_meta,
                source="api",
            ),
        )
        raise

    result = await run_async_db_call(
        auth_service.login(
            email=payload.email,
            password=payload.password,
            user_agent=request.headers.get("user-agent"),
            ip_address=client.ip,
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
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> AuthTokenResponse:
    """Atomically rotate the HttpOnly refresh token with reuse detection."""
    client = resolve_request_client_ip(request)
    window = float(settings.rate_limit_refresh_window_seconds)
    ip_key = f"refresh:bff:{client.ip}" if client.is_shared_proxy else f"refresh:ip:{client.ip}"
    ip_limit = (
        settings.rate_limit_shared_bff_refresh_requests
        if client.is_shared_proxy
        else settings.rate_limit_refresh_ip_requests
    )
    try:
        rate_limiter.check(
            ip_key,
            RateLimitPolicy(max_requests=ip_limit, window_seconds=window),
        )
    except RateLimitError as exc:
        rl_reason: AuditReason = (
            "rate_limiter_saturated"
            if exc.details.get("saturated") is True
            else "refresh_ip_rate_limited"
        )
        rl_meta = (
            (("retry_after_seconds", exc.retry_after_seconds),)
            if exc.retry_after_seconds is not None
            else ()
        )
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.rate_limit",
                outcome="throttled",
                reason=rl_reason,
                metadata=rl_meta,
                source="api",
            ),
        )
        raise

    raw_refresh = request.cookies.get(settings.auth_refresh_cookie_name)
    if not raw_refresh:
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="auth.refresh",
                outcome="failure",
                reason="missing_refresh_cookie",
                source="api",
            ),
        )
        raise AuthenticationError("Refresh token cookie is missing.")

    result = await run_async_db_call(
        auth_service.refresh(
            raw_refresh_token=raw_refresh,
            user_agent=request.headers.get("user-agent"),
            ip_address=client.ip,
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
