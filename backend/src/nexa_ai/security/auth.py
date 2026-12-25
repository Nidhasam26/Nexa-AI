"""Authentication, rotating refresh-session, and reuse-detection service."""

import asyncio
import contextlib
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy.exc import IntegrityError

from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.events import BaseEvent, EventPublisher
from nexa_ai.core.exceptions import (
    AuthenticationError,
    ConflictError,
    PermissionDeniedError,
    RateLimitError,
    ValidationError,
)
from nexa_ai.core.orm import utc_now
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.security.events import AuditReason, SecurityAuditEvent, UserCreatedEvent
from nexa_ai.security.models import AuthCredential, AuthSession, User, UserRole, UserStatus
from nexa_ai.security.passwords import PasswordService
from nexa_ai.security.rate_limit import InMemoryRateLimiter, RateLimitPolicy
from nexa_ai.security.repositories import (
    AuthCredentialRepository,
    AuthSessionRepository,
    UserRepository,
)
from nexa_ai.security.services import normalize_display_name, normalize_email
from nexa_ai.security.tokens import TokenService

logger = logging.getLogger("nexa_ai.security.auth")

_MAX_USER_AGENT_LENGTH = 256
_MAX_IP_LENGTH = 64


@dataclass(frozen=True, slots=True)
class AuthResult:
    """Result returned by register, login, and refresh operations."""

    user: User
    access_token: str
    expires_in: int
    refresh_token: str
    session_id: uuid.UUID


def _normalize_optional_metadata(raw: str | None, *, max_length: int) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    return cleaned[:max_length]


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class AuthService:
    """Owns Argon2id credential registration, login, JWT issuance, and session rotation."""

    def __init__(
        self,
        *,
        db_manager: DatabaseManager,
        token_service: TokenService,
        password_service: PasswordService,
        event_publisher: EventPublisher | None = None,
        max_active_sessions_per_user: int = 10,
        session_prune_retention_seconds: int = 86_400,
        rate_limiter: InMemoryRateLimiter | None = None,
        refresh_family_rate_limit: RateLimitPolicy | None = None,
    ) -> None:
        self._db_manager = db_manager
        self._token_service = token_service
        self._password_service = password_service
        self._event_publisher = event_publisher
        self._max_active_sessions_per_user = max(1, max_active_sessions_per_user)
        self._session_prune_retention_seconds = max(0, session_prune_retention_seconds)
        self._rate_limiter = rate_limiter
        self._refresh_family_rate_limit = refresh_family_rate_limit or RateLimitPolicy(
            max_requests=30,
            window_seconds=60.0,
        )

    async def _publish_after_commit(self, event: BaseEvent) -> None:
        if self._event_publisher is None:
            return
        try:
            result = await self._event_publisher.publish(event, fail_fast=False)
            if result.has_failures:
                with contextlib.suppress(Exception):
                    logger.warning(
                        "Auth domain event handlers reported failures after commit",
                        extra={
                            "event_type": event.name,
                            "event_id": str(event.event_id),
                            "failure_count": len(result.failures),
                        },
                    )
        except Exception:
            with contextlib.suppress(Exception):
                logger.exception(
                    "Auth domain event publication failed after commit",
                    extra={"event_type": event.name, "event_id": str(event.event_id)},
                )

    async def register(
        self,
        *,
        email: str,
        display_name: str,
        password: str,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> AuthResult:
        """Register a new standard ``user`` with Argon2id credentials and initial session."""
        normalized_email = normalize_email(email)
        normalized_name = normalize_display_name(display_name)
        ua = _normalize_optional_metadata(user_agent, max_length=_MAX_USER_AGENT_LENGTH)
        ip = _normalize_optional_metadata(ip_address, max_length=_MAX_IP_LENGTH)

        def _register_tx() -> tuple[User, str, uuid.UUID]:
            # Validate password policy and compute Argon2id hash off the event loop.
            password_hash = self._password_service.hash_password(password)
            raw_refresh, refresh_hash = self._token_service.issue_refresh_token()
            now = utc_now()
            expires_at = now + timedelta(
                seconds=self._token_service.refresh_token_ttl_seconds
            )

            try:
                with create_unit_of_work(self._db_manager) as uow:
                    user_repo = UserRepository(uow.session)
                    if user_repo.get_by_active_email(normalized_email) is not None:
                        raise ConflictError("Registration could not be completed.")

                    # Public registration always assigns standard non-admin role.
                    user = user_repo.add(
                        User(
                            email=normalized_email,
                            display_name=normalized_name,
                            role="user",
                            status="active",
                        ),
                        flush=True,
                    )
                    AuthCredentialRepository(uow.session).add(
                        AuthCredential(
                            user_id=user.id,
                            password_hash=password_hash,
                            password_updated_at=now,
                        ),
                        flush=True,
                    )
                    session_row = AuthSessionRepository(uow.session).add(
                        AuthSession(
                            user_id=user.id,
                            family_id=uuid.uuid4(),
                            token_hash=refresh_hash,
                            expires_at=expires_at,
                            user_agent=ua,
                            ip_address=ip,
                        ),
                        flush=True,
                    )
                    uow.commit()
                    return user, raw_refresh, session_row.id
            except IntegrityError as exc:
                raise ConflictError("Registration could not be completed.") from exc

        try:
            user, raw_refresh, session_id = await asyncio.to_thread(_register_tx)
        except ConflictError:
            await self._publish_after_commit(
                SecurityAuditEvent(
                    action="auth.register",
                    outcome="failure",
                    reason="duplicate_email",
                    source="security",
                )
            )
            raise

        access_token, _ = self._token_service.create_access_token(
            user_id=user.id,
            role=cast(UserRole, user.role),
        )
        await self._publish_after_commit(
            UserCreatedEvent(
                user_id=user.id,
                status=cast(UserStatus, user.status),
                source="security",
            )
        )
        await self._publish_after_commit(
            SecurityAuditEvent(
                action="auth.register",
                outcome="success",
                actor_user_id=user.id,
                metadata=(("session_id", str(session_id)),),
                source="security",
            )
        )
        return AuthResult(
            user=user,
            access_token=access_token,
            expires_in=self._token_service.access_token_ttl_seconds,
            refresh_token=raw_refresh,
            session_id=session_id,
        )

    async def login(
        self,
        *,
        email: str,
        password: str,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> AuthResult:
        """Authenticate credentials without revealing whether an email is registered."""
        ua = _normalize_optional_metadata(user_agent, max_length=_MAX_USER_AGENT_LENGTH)
        ip = _normalize_optional_metadata(ip_address, max_length=_MAX_IP_LENGTH)

        def _login_tx() -> tuple[
            User | None,
            str | None,
            uuid.UUID | None,
            bool,
            int,
            int,
            str | None,
            uuid.UUID | None,
        ]:
            try:
                normalized_email = normalize_email(email)
            except ValidationError:
                self._password_service.verify_dummy(password)
                return None, None, None, False, 0, 0, "invalid_credentials", None

            # Step 1: Lookup user + credential hash in a brief read transaction so we
            # never hold a DB pool connection checked out during CPU/RAM-heavy Argon2id.
            candidate_user_id: uuid.UUID | None = None
            stored_hash: str | None = None
            with create_unit_of_work(self._db_manager) as read_uow:
                user = UserRepository(read_uow.session).get_by_active_email(normalized_email)
                if user is not None:
                    cred = AuthCredentialRepository(read_uow.session).get_by_user_id(user.id)
                    if cred is not None:
                        candidate_user_id = user.id
                        stored_hash = cred.password_hash

            if candidate_user_id is None or stored_hash is None:
                self._password_service.verify_dummy(password)
                return None, None, None, False, 0, 0, "invalid_credentials", None

            # Step 2: Execute Argon2id verification cleanly outside any DB transaction.
            if not self._password_service.verify_password(password, stored_hash):
                return None, None, None, False, 0, 0, "invalid_credentials", None

            # Step 3: Acquire canonical row lock (`users` -> `auth_sessions`) and issue session.
            with create_unit_of_work(self._db_manager) as uow:
                user_repo = UserRepository(uow.session)
                cred_repo = AuthCredentialRepository(uow.session)

                locked_user = user_repo.get_by_id_for_update(candidate_user_id)
                if locked_user is None or locked_user.status == "deleted":
                    return None, None, None, False, 0, 0, "invalid_credentials", None

                # Only reveal suspension after credentials have been verified.
                if locked_user.status != "active":
                    return None, None, None, False, 0, 0, "account_suspended", locked_user.id

                credential = cred_repo.get_by_user_id(locked_user.id)
                if credential is None:
                    return None, None, None, False, 0, 0, "invalid_credentials", None

                now = utc_now()
                rehashed = False
                if self._password_service.needs_rehash(credential.password_hash):
                    credential.password_hash = self._password_service.hash_password(password)
                    credential.password_updated_at = now
                    rehashed = True

                session_repo = AuthSessionRepository(uow.session)
                active_sessions = session_repo.list_active_for_user_oldest_first(
                    locked_user.id,
                    now=now,
                )
                overflow = len(active_sessions) - self._max_active_sessions_per_user + 1
                evicted_count = 0
                if overflow > 0:
                    for stale_session in active_sessions[:overflow]:
                        stale_session.revoked_at = now
                    evicted_count = overflow
                    uow.flush()

                prune_cutoff = now - timedelta(
                    seconds=self._session_prune_retention_seconds
                )
                pruned_count = session_repo.prune_stale_sessions(
                    now=now,
                    cutoff=prune_cutoff,
                    batch_size=50,
                    user_id=locked_user.id,
                )

                raw_refresh, refresh_hash = self._token_service.issue_refresh_token()
                expires_at = now + timedelta(
                    seconds=self._token_service.refresh_token_ttl_seconds
                )
                session_row = session_repo.add(
                    AuthSession(
                        user_id=locked_user.id,
                        family_id=uuid.uuid4(),
                        token_hash=refresh_hash,
                        expires_at=expires_at,
                        user_agent=ua,
                        ip_address=ip,
                    ),
                    flush=True,
                )
                uow.commit()
                return (
                    locked_user,
                    raw_refresh,
                    session_row.id,
                    rehashed,
                    evicted_count,
                    pruned_count,
                    None,
                    None,
                )

        (
            user,
            raw_refresh,
            session_id,
            rehashed,
            evicted_count,
            pruned_count,
            failure_reason,
            denied_user_id,
        ) = await asyncio.to_thread(_login_tx)

        if failure_reason == "invalid_credentials":
            await self._publish_after_commit(
                SecurityAuditEvent(
                    action="auth.login",
                    outcome="failure",
                    reason="invalid_credentials",
                    source="security",
                )
            )
            raise AuthenticationError("Invalid email or password.")
        if failure_reason == "account_suspended":
            await self._publish_after_commit(
                SecurityAuditEvent(
                    action="auth.login",
                    outcome="denied",
                    actor_user_id=denied_user_id,
                    reason="account_suspended",
                    source="security",
                )
            )
            raise PermissionDeniedError("User account is suspended.")

        assert user is not None and raw_refresh is not None and session_id is not None

        access_token, _ = self._token_service.create_access_token(
            user_id=user.id,
            role=cast(UserRole, user.role),
        )
        await self._publish_after_commit(
            SecurityAuditEvent(
                action="auth.login",
                outcome="success",
                actor_user_id=user.id,
                metadata=(("session_id", str(session_id)),),
                source="security",
            )
        )
        if rehashed:
            await self._publish_after_commit(
                SecurityAuditEvent(
                    action="auth.password_rehash",
                    outcome="success",
                    actor_user_id=user.id,
                    source="security",
                )
            )
        if evicted_count > 0:
            await self._publish_after_commit(
                SecurityAuditEvent(
                    action="auth.session_evicted",
                    outcome="success",
                    actor_user_id=user.id,
                    reason="session_cap_exceeded",
                    metadata=(("evicted_count", evicted_count),),
                    source="security",
                )
            )
        if pruned_count > 0:
            await self._publish_after_commit(
                SecurityAuditEvent(
                    action="auth.sessions_pruned",
                    outcome="success",
                    actor_user_id=user.id,
                    reason="retention_expired",
                    metadata=(("pruned_count", pruned_count),),
                    source="security",
                )
            )
        return AuthResult(
            user=user,
            access_token=access_token,
            expires_in=self._token_service.access_token_ttl_seconds,
            refresh_token=raw_refresh,
            session_id=session_id,
        )

    async def refresh(
        self,
        *,
        raw_refresh_token: str,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> AuthResult:
        """Atomically rotate a refresh token with row-locked reuse detection."""
        if not raw_refresh_token or not raw_refresh_token.strip():
            await self._publish_after_commit(
                SecurityAuditEvent(
                    action="auth.refresh",
                    outcome="failure",
                    reason="invalid_token",
                    source="security",
                )
            )
            raise AuthenticationError("Invalid or expired refresh token.")

        token_hash = self._token_service.hash_refresh_token(raw_refresh_token.strip())
        ua = _normalize_optional_metadata(user_agent, max_length=_MAX_USER_AGENT_LENGTH)
        ip = _normalize_optional_metadata(ip_address, max_length=_MAX_IP_LENGTH)

        def _refresh_tx() -> tuple[
            User | None,
            str | None,
            uuid.UUID | None,
            uuid.UUID | None,
            SecurityAuditEvent | None,
            Exception | None,
        ]:
            with create_unit_of_work(self._db_manager) as uow:
                user_repo = UserRepository(uow.session)
                session_repo = AuthSessionRepository(uow.session)

                # 1. Unlocked lookup of immutable owner ID so we always acquire locks
                #    in canonical order: `users` row first, then `auth_sessions` row(s).
                owner_id = session_repo.get_user_id_by_token_hash(token_hash)
                if owner_id is None:
                    return (
                        None,
                        None,
                        None,
                        None,
                        SecurityAuditEvent(
                            action="auth.refresh",
                            outcome="failure",
                            reason="invalid_token",
                            source="security",
                        ),
                        AuthenticationError("Invalid or expired refresh token."),
                    )

                # 2. Lock the owning user row FIRST to serialize refresh against
                #    logout_all, suspend_user, soft_delete_user, and logout.
                user = user_repo.get_by_id_for_update(owner_id)

                # 3. Lock the target session row AFTER locking `users`.
                current = session_repo.get_by_token_hash(token_hash, for_update=True)
                if current is None:
                    return (
                        None,
                        None,
                        None,
                        None,
                        SecurityAuditEvent(
                            action="auth.refresh",
                            outcome="failure",
                            reason="invalid_token",
                            source="security",
                        ),
                        AuthenticationError("Invalid or expired refresh token."),
                    )

                now = utc_now()

                # Reuse detection: any replay of an already rotated or revoked token
                # revokes the entire session family and commits the revocation first.
                if current.rotated_at is not None or current.revoked_at is not None:
                    revoked_count = session_repo.revoke_family(
                        current.family_id,
                        revoked_at=now,
                    )
                    uow.commit()
                    logger.warning(
                        "Refresh token reuse or revoked-token replay detected",
                        extra={
                            "user_id": str(current.user_id),
                            "family_id": str(current.family_id),
                            "revoked_count": revoked_count,
                        },
                    )
                    return (
                        None,
                        None,
                        None,
                        None,
                        SecurityAuditEvent(
                            action="auth.refresh_reuse_detected",
                            outcome="denied",
                            actor_user_id=current.user_id,
                            reason="token_reuse_detected",
                            metadata=(
                                ("family_id", str(current.family_id)),
                                ("revoked_count", revoked_count),
                            ),
                            source="security",
                        ),
                        AuthenticationError("Invalid or expired refresh token."),
                    )

                if _as_utc(current.expires_at) <= now:
                    current.revoked_at = now
                    uow.flush()
                    uow.commit()
                    return (
                        None,
                        None,
                        None,
                        None,
                        SecurityAuditEvent(
                            action="auth.refresh",
                            outcome="failure",
                            actor_user_id=current.user_id,
                            reason="expired_token",
                            metadata=(("family_id", str(current.family_id)),),
                            source="security",
                        ),
                        AuthenticationError("Invalid or expired refresh token."),
                    )

                if user is None or user.status == "deleted":
                    session_repo.revoke_family(current.family_id, revoked_at=now)
                    uow.commit()
                    return (
                        None,
                        None,
                        None,
                        None,
                        SecurityAuditEvent(
                            action="auth.refresh",
                            outcome="denied",
                            actor_user_id=current.user_id,
                            reason="account_deleted",
                            metadata=(("family_id", str(current.family_id)),),
                            source="security",
                        ),
                        AuthenticationError("Invalid or expired refresh token."),
                    )

                if user.status != "active":
                    session_repo.revoke_family(current.family_id, revoked_at=now)
                    uow.commit()
                    return (
                        None,
                        None,
                        None,
                        None,
                        SecurityAuditEvent(
                            action="auth.refresh",
                            outcome="denied",
                            actor_user_id=current.user_id,
                            reason="account_suspended",
                            metadata=(("family_id", str(current.family_id)),),
                            source="security",
                        ),
                        PermissionDeniedError("User account is suspended."),
                    )

                # Per-family refresh rate limit runs AFTER reuse/expiry/user validation
                # so replay detection is never bypassed, and BEFORE rotation so a 429
                # leaves `current` unrotated and intact for retry after Retry-After.
                if self._rate_limiter is not None:
                    try:
                        self._rate_limiter.check(
                            f"refresh:family:{current.family_id}",
                            self._refresh_family_rate_limit,
                        )
                    except RateLimitError as exc:
                        # Roll back transaction cleanly leaving `current` unrotated.
                        uow.rollback()
                        rl_reason: AuditReason = (
                            "rate_limiter_saturated"
                            if exc.details.get("saturated") is True
                            else "refresh_family_rate_limited"
                        )
                        rl_meta: tuple[tuple[str, str | int | bool], ...] = (
                            (
                                ("family_id", str(current.family_id)),
                                ("retry_after_seconds", exc.retry_after_seconds),
                            )
                            if exc.retry_after_seconds is not None
                            else (("family_id", str(current.family_id)),)
                        )
                        return (
                            None,
                            None,
                            None,
                            None,
                            SecurityAuditEvent(
                                action="security.rate_limit",
                                outcome="throttled",
                                actor_user_id=current.user_id,
                                reason=rl_reason,
                                metadata=rl_meta,
                                source="security",
                            ),
                            exc,
                        )

                new_raw_refresh, new_hash = self._token_service.issue_refresh_token()
                new_expires_at = now + timedelta(
                    seconds=self._token_service.refresh_token_ttl_seconds
                )
                replacement = session_repo.add(
                    AuthSession(
                        user_id=user.id,
                        family_id=current.family_id,
                        token_hash=new_hash,
                        expires_at=new_expires_at,
                        user_agent=ua,
                        ip_address=ip,
                    ),
                    flush=True,
                )
                current.rotated_at = now
                current.revoked_at = now
                current.replaced_by_session_id = replacement.id
                uow.flush()
                uow.commit()
                return user, new_raw_refresh, replacement.id, current.family_id, None, None

        (
            user,
            new_raw_refresh,
            new_session_id,
            family_id,
            audit_event,
            error_to_raise,
        ) = await asyncio.to_thread(_refresh_tx)

        if audit_event is not None:
            await self._publish_after_commit(audit_event)
        if error_to_raise is not None:
            raise error_to_raise

        assert (
            user is not None
            and new_raw_refresh is not None
            and new_session_id is not None
            and family_id is not None
        )
        access_token, _ = self._token_service.create_access_token(
            user_id=user.id,
            role=cast(UserRole, user.role),
        )
        await self._publish_after_commit(
            SecurityAuditEvent(
                action="auth.refresh",
                outcome="success",
                actor_user_id=user.id,
                metadata=(
                    ("family_id", str(family_id)),
                    ("session_id", str(new_session_id)),
                ),
                source="security",
            )
        )
        return AuthResult(
            user=user,
            access_token=access_token,
            expires_in=self._token_service.access_token_ttl_seconds,
            refresh_token=new_raw_refresh,
            session_id=new_session_id,
        )

    async def logout(self, *, raw_refresh_token: str | None) -> bool:
        """Revoke the session associated with ``raw_refresh_token`` (idempotent)."""
        if not raw_refresh_token or not raw_refresh_token.strip():
            return False

        token_hash = self._token_service.hash_refresh_token(raw_refresh_token.strip())

        def _logout_tx() -> tuple[bool, uuid.UUID | None, int]:
            with create_unit_of_work(self._db_manager) as uow:
                user_repo = UserRepository(uow.session)
                session_repo = AuthSessionRepository(uow.session)

                owner_id = session_repo.get_user_id_by_token_hash(token_hash)
                if owner_id is None:
                    return False, None, 0

                # Canonical lock order: lock `users` row first, then `auth_sessions`.
                user_repo.get_by_id_for_update(owner_id)
                current = session_repo.get_by_token_hash(token_hash, for_update=True)
                if current is None:
                    return False, None, 0

                now = utc_now()
                revoked_count = 0
                if current.rotated_at is not None:
                    revoked_count = session_repo.revoke_family(
                        current.family_id,
                        revoked_at=now,
                    )
                elif current.revoked_at is None:
                    current.revoked_at = now
                    revoked_count = 1
                    uow.flush()
                uow.commit()
                return True, owner_id, revoked_count

        revoked, owner_id, revoked_count = await asyncio.to_thread(_logout_tx)
        if revoked:
            await self._publish_after_commit(
                SecurityAuditEvent(
                    action="auth.logout",
                    outcome="success",
                    actor_user_id=owner_id,
                    metadata=(("revoked_count", revoked_count),),
                    source="security",
                )
            )
        return revoked

    async def logout_all(self, *, user_id: uuid.UUID) -> int:
        """Revoke all active refresh sessions for ``user_id``."""

        def _logout_all_tx() -> tuple[int, int]:
            with create_unit_of_work(self._db_manager) as uow:
                # Canonical lock order: lock `users` row first so any in-flight
                # refresh commits before bulk revocation snapshots `auth_sessions`.
                UserRepository(uow.session).get_by_id_for_update(user_id)
                now = utc_now()
                revoked = AuthSessionRepository(uow.session).revoke_all_for_user(
                    user_id,
                    revoked_at=now,
                )
                prune_cutoff = now - timedelta(
                    seconds=self._session_prune_retention_seconds
                )
                pruned = AuthSessionRepository(uow.session).prune_stale_sessions(
                    now=now,
                    cutoff=prune_cutoff,
                    batch_size=50,
                    user_id=user_id,
                )
                uow.commit()
                return revoked, pruned

        revoked, pruned = await asyncio.to_thread(_logout_all_tx)
        await self._publish_after_commit(
            SecurityAuditEvent(
                action="auth.logout_all",
                outcome="success",
                actor_user_id=user_id,
                metadata=(("revoked_count", revoked),),
                source="security",
            )
        )
        if pruned > 0:
            await self._publish_after_commit(
                SecurityAuditEvent(
                    action="auth.sessions_pruned",
                    outcome="success",
                    actor_user_id=user_id,
                    reason="retention_expired",
                    metadata=(("pruned_count", pruned),),
                    source="security",
                )
            )
        return revoked

    async def prune_expired_sessions(
        self,
        *,
        batch_size: int = 500,
        retention_seconds: int | None = None,
        now: datetime | None = None,
    ) -> int:
        """Delete bounded expired/revoked sessions whose families have no active sessions."""
        effective_retention = (
            self._session_prune_retention_seconds
            if retention_seconds is None
            else max(0, retention_seconds)
        )
        effective_now = now or utc_now()
        cutoff = effective_now - timedelta(seconds=effective_retention)

        def _prune_tx() -> int:
            with create_unit_of_work(self._db_manager) as uow:
                deleted = AuthSessionRepository(uow.session).prune_stale_sessions(
                    now=effective_now,
                    cutoff=cutoff,
                    batch_size=batch_size,
                )
                uow.commit()
                return deleted

        deleted = await asyncio.to_thread(_prune_tx)
        if deleted > 0:
            await self._publish_after_commit(
                SecurityAuditEvent(
                    action="auth.sessions_pruned",
                    outcome="success",
                    reason="retention_expired",
                    metadata=(("pruned_count", deleted),),
                    source="security",
                )
            )
        return deleted


__all__ = ["AuthResult", "AuthService"]
