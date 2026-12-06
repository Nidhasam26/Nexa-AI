"""Authentication, rotating refresh-session, and reuse-detection service."""

import asyncio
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
    ValidationError,
)
from nexa_ai.core.orm import utc_now
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.security.events import UserCreatedEvent
from nexa_ai.security.models import AuthCredential, AuthSession, User, UserRole, UserStatus
from nexa_ai.security.passwords import PasswordService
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
    ) -> None:
        self._db_manager = db_manager
        self._token_service = token_service
        self._password_service = password_service
        self._event_publisher = event_publisher

    async def _publish_after_commit(self, event: BaseEvent) -> None:
        if self._event_publisher is None:
            return
        try:
            result = await self._event_publisher.publish(event, fail_fast=False)
            if result.has_failures:
                logger.warning(
                    "Auth domain event handlers reported failures after commit",
                    extra={
                        "event_type": event.name,
                        "event_id": str(event.event_id),
                        "failure_count": len(result.failures),
                    },
                )
        except Exception:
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

        user, raw_refresh, session_id = await asyncio.to_thread(_register_tx)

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

        def _login_tx() -> tuple[User, str, uuid.UUID]:
            try:
                normalized_email = normalize_email(email)
            except ValidationError:
                self._password_service.verify_dummy(password)
                raise AuthenticationError("Invalid email or password.") from None

            with create_unit_of_work(self._db_manager) as uow:
                user_repo = UserRepository(uow.session)
                cred_repo = AuthCredentialRepository(uow.session)

                user = user_repo.get_by_active_email(normalized_email)
                credential = (
                    cred_repo.get_by_user_id(user.id) if user is not None else None
                )

                if user is None or credential is None:
                    self._password_service.verify_dummy(password)
                    raise AuthenticationError("Invalid email or password.")

                if not self._password_service.verify_password(
                    password,
                    credential.password_hash,
                ):
                    raise AuthenticationError("Invalid email or password.")

                # Only reveal suspension after credentials have been verified.
                if user.status != "active":
                    raise PermissionDeniedError("User account is suspended.")

                now = utc_now()
                if self._password_service.needs_rehash(credential.password_hash):
                    credential.password_hash = self._password_service.hash_password(password)
                    credential.password_updated_at = now

                raw_refresh, refresh_hash = self._token_service.issue_refresh_token()
                expires_at = now + timedelta(
                    seconds=self._token_service.refresh_token_ttl_seconds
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

        user, raw_refresh, session_id = await asyncio.to_thread(_login_tx)
        access_token, _ = self._token_service.create_access_token(
            user_id=user.id,
            role=cast(UserRole, user.role),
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
            raise AuthenticationError("Invalid or expired refresh token.")

        token_hash = self._token_service.hash_refresh_token(raw_refresh_token.strip())
        ua = _normalize_optional_metadata(user_agent, max_length=_MAX_USER_AGENT_LENGTH)
        ip = _normalize_optional_metadata(ip_address, max_length=_MAX_IP_LENGTH)

        def _refresh_tx() -> tuple[User, str, uuid.UUID]:
            with create_unit_of_work(self._db_manager) as uow:
                user_repo = UserRepository(uow.session)
                session_repo = AuthSessionRepository(uow.session)

                # 1. Unlocked lookup of immutable owner ID so we always acquire locks
                #    in canonical order: `users` row first, then `auth_sessions` row(s).
                owner_id = session_repo.get_user_id_by_token_hash(token_hash)
                if owner_id is None:
                    raise AuthenticationError("Invalid or expired refresh token.")

                # 2. Lock the owning user row FIRST to serialize refresh against
                #    logout_all, suspend_user, soft_delete_user, and logout.
                user = user_repo.get_by_id_for_update(owner_id)

                # 3. Lock the target session row AFTER locking `users`.
                current = session_repo.get_by_token_hash(token_hash, for_update=True)
                if current is None:
                    raise AuthenticationError("Invalid or expired refresh token.")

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
                    raise AuthenticationError("Invalid or expired refresh token.")

                if _as_utc(current.expires_at) <= now:
                    current.revoked_at = now
                    uow.flush()
                    uow.commit()
                    raise AuthenticationError("Invalid or expired refresh token.")

                if user is None or user.status == "deleted":
                    session_repo.revoke_family(current.family_id, revoked_at=now)
                    uow.commit()
                    raise AuthenticationError("Invalid or expired refresh token.")

                if user.status != "active":
                    session_repo.revoke_family(current.family_id, revoked_at=now)
                    uow.commit()
                    raise PermissionDeniedError("User account is suspended.")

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
                return user, new_raw_refresh, replacement.id

        user, new_raw_refresh, new_session_id = await asyncio.to_thread(_refresh_tx)
        access_token, _ = self._token_service.create_access_token(
            user_id=user.id,
            role=cast(UserRole, user.role),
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

        def _logout_tx() -> bool:
            with create_unit_of_work(self._db_manager) as uow:
                user_repo = UserRepository(uow.session)
                session_repo = AuthSessionRepository(uow.session)

                owner_id = session_repo.get_user_id_by_token_hash(token_hash)
                if owner_id is None:
                    return False

                # Canonical lock order: lock `users` row first, then `auth_sessions`.
                user_repo.get_by_id_for_update(owner_id)
                current = session_repo.get_by_token_hash(token_hash, for_update=True)
                if current is None:
                    return False

                now = utc_now()
                if current.rotated_at is not None:
                    session_repo.revoke_family(current.family_id, revoked_at=now)
                elif current.revoked_at is None:
                    current.revoked_at = now
                    uow.flush()
                uow.commit()
                return True

        return await asyncio.to_thread(_logout_tx)

    async def logout_all(self, *, user_id: uuid.UUID) -> int:
        """Revoke all active refresh sessions for ``user_id``."""

        def _logout_all_tx() -> int:
            with create_unit_of_work(self._db_manager) as uow:
                # Canonical lock order: lock `users` row first so any in-flight
                # refresh commits before bulk revocation snapshots `auth_sessions`.
                UserRepository(uow.session).get_by_id_for_update(user_id)
                now = utc_now()
                revoked = AuthSessionRepository(uow.session).revoke_all_for_user(
                    user_id,
                    revoked_at=now,
                )
                uow.commit()
                return revoked

        return await asyncio.to_thread(_logout_all_tx)


__all__ = ["AuthResult", "AuthService"]
