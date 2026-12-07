"""Domain service for Nexa-AI user identity and account lifecycle management."""

import asyncio
import contextlib
import logging
import re
import uuid
from typing import cast

from sqlalchemy.exc import IntegrityError

from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.events import BaseEvent, EventPublisher
from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from nexa_ai.core.orm import utc_now
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.security.events import (
    SecurityAuditEvent,
    UserCreatedEvent,
    UserStatusChangedEvent,
)
from nexa_ai.security.models import User, UserRole, UserStatus
from nexa_ai.security.repositories import AuthSessionRepository, UserRepository

logger = logging.getLogger("nexa_ai.security.services")

_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_MAX_EMAIL_LENGTH = 320
_MAX_DISPLAY_NAME_LENGTH = 120


def normalize_email(raw_email: str) -> str:
    """Validate and normalize an email address to lowercase trimmed form."""
    normalized = raw_email.strip().lower()
    if not normalized or len(normalized) > _MAX_EMAIL_LENGTH or not _EMAIL_RE.fullmatch(normalized):
        raise ValidationError("A valid email address is required.", details={"field": "email"})
    return normalized


def normalize_display_name(raw_name: str) -> str:
    """Validate and trim a user display name."""
    normalized = raw_name.strip()
    if not normalized or len(normalized) > _MAX_DISPLAY_NAME_LENGTH:
        raise ValidationError(
            f"Display name must be between 1 and {_MAX_DISPLAY_NAME_LENGTH} characters.",
            details={"field": "display_name"},
        )
    return normalized


class UserService:
    """Owns user lifecycle rules, ``UnitOfWork`` boundaries, and post-commit events."""

    def __init__(
        self,
        *,
        db_manager: DatabaseManager,
        event_publisher: EventPublisher | None = None,
    ) -> None:
        self._db_manager = db_manager
        self._event_publisher = event_publisher

    async def _publish_after_commit(self, event: BaseEvent) -> None:
        """Best-effort post-commit event publication that never masks a committed write."""
        if self._event_publisher is None:
            return
        try:
            result = await self._event_publisher.publish(event, fail_fast=False)
            if result.has_failures:
                with contextlib.suppress(Exception):
                    logger.warning(
                        "User domain event handlers reported failures after commit",
                        extra={
                            "event_type": event.name,
                            "event_id": str(event.event_id),
                            "failure_count": len(result.failures),
                        },
                    )
        except Exception:
            with contextlib.suppress(Exception):
                logger.exception(
                    "User domain event publication failed after commit",
                    extra={"event_type": event.name, "event_id": str(event.event_id)},
                )

    async def create_user(
        self,
        *,
        email: str,
        display_name: str,
    ) -> User:
        """Create a new active user, rejecting duplicate active/suspended emails."""
        normalized_email = normalize_email(email)
        normalized_name = normalize_display_name(display_name)

        def _create_tx() -> User:
            try:
                with create_unit_of_work(self._db_manager) as uow:
                    repo = UserRepository(uow.session)
                    if repo.get_by_active_email(normalized_email) is not None:
                        raise ConflictError("An account with this email address already exists.")

                    created = repo.add(
                        User(
                            email=normalized_email,
                            display_name=normalized_name,
                            status="active",
                        ),
                        flush=True,
                    )
                    uow.commit()
                    return created
            except IntegrityError as exc:
                raise ConflictError(
                    "An account with this email address already exists."
                ) from exc

        user = await asyncio.to_thread(_create_tx)

        await self._publish_after_commit(
            UserCreatedEvent(
                user_id=user.id,
                status=cast(UserStatus, user.status),
                source="security",
            )
        )
        return user

    def get_user(
        self,
        user_id: uuid.UUID,
        *,
        include_deleted: bool = False,
    ) -> User:
        """Retrieve a user by ID, raising ``NotFoundError`` if absent (or deleted)."""
        with create_unit_of_work(self._db_manager) as uow:
            repo = UserRepository(uow.session)
            user = (
                repo.get_by_id(user_id)
                if include_deleted
                else repo.get_non_deleted_by_id(user_id)
            )
            if user is None:
                raise NotFoundError("User was not found.", details={"entity": "User"})
            uow.session.expunge(user)
            return user

    def get_active_user(self, user_id: uuid.UUID) -> User:
        """Retrieve an active user, rejecting deleted or suspended accounts."""
        with create_unit_of_work(self._db_manager) as uow:
            repo = UserRepository(uow.session)
            user = repo.get_non_deleted_by_id(user_id)
            if user is None:
                raise NotFoundError("User was not found.", details={"entity": "User"})
            if user.status != "active":
                raise PermissionDeniedError("User account is suspended.")
            uow.session.expunge(user)
            return user

    def get_user_by_active_email(self, email: str) -> User | None:
        """Lookup a non-deleted user by normalized email address."""
        normalized_email = normalize_email(email)
        with create_unit_of_work(self._db_manager) as uow:
            user = UserRepository(uow.session).get_by_active_email(normalized_email)
            if user is not None:
                uow.session.expunge(user)
            return user

    async def update_display_name(
        self,
        user_id: uuid.UUID,
        *,
        display_name: str,
    ) -> User:
        """Update display name for an active user (rejects suspended or deleted users)."""
        normalized_name = normalize_display_name(display_name)

        def _update_tx() -> User:
            with create_unit_of_work(self._db_manager) as uow:
                repo = UserRepository(uow.session)
                user = repo.get_non_deleted_by_id(user_id)
                if user is None:
                    raise NotFoundError("User was not found.", details={"entity": "User"})
                if user.status != "active":
                    raise PermissionDeniedError("Suspended user accounts cannot be modified.")
                user.display_name = normalized_name
                uow.flush()
                uow.commit()
                return user

        return await asyncio.to_thread(_update_tx)

    async def suspend_user(
        self,
        user_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None = None,
    ) -> User:
        """Transition an active user account to ``suspended`` (internal/admin domain op)."""

        def _suspend_tx() -> tuple[User, UserStatus, int]:
            with create_unit_of_work(self._db_manager) as uow:
                repo = UserRepository(uow.session)
                # Canonical lock order: lock `users` row first, then revoke sessions.
                user = repo.get_by_id_for_update(user_id)
                if user is None:
                    raise NotFoundError("User was not found.", details={"entity": "User"})
                if user.status == "deleted":
                    raise ConflictError("Deleted user accounts cannot be suspended.")
                if user.status == "suspended":
                    raise ConflictError("User account is already suspended.")

                previous = cast(UserStatus, user.status)
                user.status = "suspended"
                revoked_count = AuthSessionRepository(uow.session).revoke_all_for_user(
                    user.id,
                    revoked_at=utc_now(),
                )
                uow.flush()
                uow.commit()
                return user, previous, revoked_count

        user, previous, revoked_count = await asyncio.to_thread(_suspend_tx)

        await self._publish_after_commit(
            UserStatusChangedEvent(
                user_id=user.id,
                previous_status=previous,
                new_status="suspended",
                source="security",
            )
        )
        await self._publish_after_commit(
            SecurityAuditEvent(
                action="admin.user_suspended",
                outcome="success",
                actor_user_id=actor_user_id,
                target_user_id=user.id,
                metadata=(
                    ("previous_status", previous),
                    ("new_status", "suspended"),
                    ("revoked_count", revoked_count),
                ),
                source="security",
            )
        )
        return user

    async def reactivate_user(
        self,
        user_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None = None,
    ) -> User:
        """Transition a suspended user account back to ``active`` (internal/admin domain op)."""

        def _reactivate_tx() -> tuple[User, UserStatus]:
            with create_unit_of_work(self._db_manager) as uow:
                repo = UserRepository(uow.session)
                user = repo.get_by_id_for_update(user_id)
                if user is None:
                    raise NotFoundError("User was not found.", details={"entity": "User"})
                if user.status == "deleted":
                    raise ConflictError("Deleted user accounts cannot be reactivated.")
                if user.status == "active":
                    raise ConflictError("User account is already active.")

                previous = cast(UserStatus, user.status)
                user.status = "active"
                uow.flush()
                uow.commit()
                return user, previous

        user, previous = await asyncio.to_thread(_reactivate_tx)

        await self._publish_after_commit(
            UserStatusChangedEvent(
                user_id=user.id,
                previous_status=previous,
                new_status="active",
                source="security",
            )
        )
        await self._publish_after_commit(
            SecurityAuditEvent(
                action="admin.user_reactivated",
                outcome="success",
                actor_user_id=actor_user_id,
                target_user_id=user.id,
                metadata=(
                    ("previous_status", previous),
                    ("new_status", "active"),
                ),
                source="security",
            )
        )
        return user

    async def soft_delete_user(
        self,
        user_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None = None,
    ) -> User:
        """Soft-delete a user account, preserving historical rows and freeing active email."""

        def _delete_tx() -> tuple[User, UserStatus, int]:
            with create_unit_of_work(self._db_manager) as uow:
                repo = UserRepository(uow.session)
                # Canonical lock order: lock `users` row first, then revoke sessions.
                user = repo.get_by_id_for_update(user_id)
                if user is None:
                    raise NotFoundError("User was not found.", details={"entity": "User"})
                if user.status == "deleted":
                    raise ConflictError("User account is already deleted.")

                previous = cast(UserStatus, user.status)
                now = utc_now()
                user.status = "deleted"
                user.deleted_at = now
                revoked_count = AuthSessionRepository(uow.session).revoke_all_for_user(
                    user.id,
                    revoked_at=now,
                )
                uow.flush()
                uow.commit()
                return user, previous, revoked_count

        user, previous, revoked_count = await asyncio.to_thread(_delete_tx)

        await self._publish_after_commit(
            UserStatusChangedEvent(
                user_id=user.id,
                previous_status=previous,
                new_status="deleted",
                source="security",
            )
        )
        await self._publish_after_commit(
            SecurityAuditEvent(
                action="admin.user_deleted",
                outcome="success",
                actor_user_id=actor_user_id,
                target_user_id=user.id,
                metadata=(
                    ("previous_status", previous),
                    ("new_status", "deleted"),
                    ("revoked_count", revoked_count),
                ),
                source="security",
            )
        )
        return user

    async def set_user_role(
        self,
        user_id: uuid.UUID,
        *,
        role: UserRole,
        actor_user_id: uuid.UUID | None = None,
    ) -> User:
        """Internal/admin helper to update a non-deleted user's role."""

        def _role_tx() -> tuple[User, UserRole]:
            with create_unit_of_work(self._db_manager) as uow:
                repo = UserRepository(uow.session)
                user = repo.get_by_id_for_update(user_id)
                if user is None or user.status == "deleted":
                    raise NotFoundError("User was not found.", details={"entity": "User"})
                previous_role = cast(UserRole, user.role)
                user.role = role
                uow.flush()
                uow.commit()
                return user, previous_role

        user, previous_role = await asyncio.to_thread(_role_tx)
        await self._publish_after_commit(
            SecurityAuditEvent(
                action="admin.user_role_changed",
                outcome="success",
                actor_user_id=actor_user_id,
                target_user_id=user.id,
                metadata=(
                    ("previous_role", previous_role),
                    ("new_role", role),
                ),
                source="security",
            )
        )
        return user


__all__ = ["UserService", "normalize_display_name", "normalize_email"]
