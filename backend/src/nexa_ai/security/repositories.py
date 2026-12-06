"""SQLAlchemy 2.0 repositories for ``User``, ``AuthCredential``, and ``AuthSession``.

Repositories never commit transactions; transaction boundaries belong strictly
to the calling service / ``UnitOfWork``.
"""

import uuid
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, literal, select, update

from nexa_ai.core.repository import BaseRepository, Page, PageRequest
from nexa_ai.security.models import AuthCredential, AuthSession, User, UserStatus


class UserRepository(BaseRepository[User, uuid.UUID]):
    """Typed persistence queries for ``User`` records."""

    model = User
    filterable_fields = frozenset({"status", "role"})

    def get_by_id_for_update(self, user_id: uuid.UUID) -> User | None:
        """Fetch a user by ID with an exclusive row lock (``SELECT ... FOR UPDATE``)."""
        stmt = (
            self._base_select()
            .where(User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return self._execute_scalar_one_or_none(stmt)

    def get_by_active_email(self, email: str) -> User | None:
        """Return the non-deleted user matching normalized ``email``, if any."""
        normalized = email.strip().lower()
        stmt = self._base_select().where(
            User.email == normalized,
            User.status != "deleted",
        )
        return self._execute_scalar_one_or_none(stmt)

    def get_active_by_id(self, user_id: uuid.UUID) -> User | None:
        """Return the user with ``user_id`` only if their account is active."""
        stmt = self._base_select().where(
            User.id == user_id,
            User.status == "active",
        )
        return self._execute_scalar_one_or_none(stmt)

    def get_non_deleted_by_id(self, user_id: uuid.UUID) -> User | None:
        """Return the user with ``user_id`` if they exist and are not deleted."""
        stmt = self._base_select().where(
            User.id == user_id,
            User.status != "deleted",
        )
        return self._execute_scalar_one_or_none(stmt)

    def is_active_user(self, user_id: uuid.UUID) -> bool:
        """Return True when ``user_id`` references an existing active user."""
        stmt = (
            select(literal(1))
            .where(User.id == user_id, User.status == "active")
            .limit(1)
        )
        return self._session.execute(stmt).scalar_one_or_none() is not None

    def list_users(
        self,
        *,
        status: UserStatus | None = None,
        include_deleted: bool = False,
        page: PageRequest | None = None,
    ) -> Page[User]:
        """Return a bounded, deterministically ordered page of users."""
        stmt = self._base_select()
        if status is not None:
            stmt = stmt.where(User.status == status)
        elif not include_deleted:
            stmt = stmt.where(User.status != "deleted")
        return self._execute_page(stmt, page=page)


class AuthCredentialRepository(BaseRepository[AuthCredential, uuid.UUID]):
    """Typed persistence queries for Argon2id ``AuthCredential`` records."""

    model = AuthCredential

    def get_by_user_id(self, user_id: uuid.UUID) -> AuthCredential | None:
        """Return the credential record linked to ``user_id``, if any."""
        stmt = self._base_select().where(AuthCredential.user_id == user_id)
        return self._execute_scalar_one_or_none(stmt)


class AuthSessionRepository(BaseRepository[AuthSession, uuid.UUID]):
    """Typed persistence queries and atomic revocations for ``AuthSession`` records."""

    model = AuthSession
    filterable_fields = frozenset({"user_id", "family_id"})

    def get_user_id_by_token_hash(self, token_hash: str) -> uuid.UUID | None:
        """Return the immutable owning ``user_id`` for ``token_hash`` without locking."""
        stmt = select(AuthSession.user_id).where(AuthSession.token_hash == token_hash)
        return self._session.execute(stmt).scalar_one_or_none()

    def get_by_token_hash(
        self,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> AuthSession | None:
        """Fetch an ``AuthSession`` by its HMAC-SHA256 hash, optionally locking the row."""
        stmt = self._base_select().where(AuthSession.token_hash == token_hash)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self._execute_scalar_one_or_none(stmt)

    def revoke_family(self, family_id: uuid.UUID, *, revoked_at: datetime) -> int:
        """Revoke all unrevoked sessions belonging to ``family_id``."""
        stmt = (
            update(AuthSession)
            .where(
                AuthSession.family_id == family_id,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
        )
        result = cast(CursorResult[Any], self._session.execute(stmt))
        return int(result.rowcount or 0)

    def revoke_all_for_user(self, user_id: uuid.UUID, *, revoked_at: datetime) -> int:
        """Revoke all active sessions belonging to ``user_id``."""
        stmt = (
            update(AuthSession)
            .where(
                AuthSession.user_id == user_id,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
        )
        result = cast(CursorResult[Any], self._session.execute(stmt))
        return int(result.rowcount or 0)

    def count_active_for_user(self, user_id: uuid.UUID, *, now: datetime) -> int:
        """Count currently active (unrevoked, unexpired) sessions for ``user_id``."""
        stmt = self._base_select().where(
            AuthSession.user_id == user_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
        )
        return self._execute_count(stmt)


__all__ = ["AuthCredentialRepository", "AuthSessionRepository", "UserRepository"]
