"""SQLAlchemy 2.0 repositories for ``User``, ``AuthCredential``, and ``AuthSession``.

Repositories never commit transactions; transaction boundaries belong strictly
to the calling service / ``UnitOfWork``.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, and_, case, delete, func, literal, or_, select, update
from sqlalchemy.orm import aliased

from nexa_ai.core.repository import BaseRepository, Page, PageRequest
from nexa_ai.security.models import AuthCredential, AuthSession, User, UserStatus


@dataclass(frozen=True, slots=True)
class SessionStats:
    """Strictly aggregate counts of ``auth_sessions`` rows (no user/session IDs)."""

    active_sessions: int
    expired_or_revoked_sessions: int
    total_sessions: int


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

    def list_active_for_user_oldest_first(
        self,
        user_id: uuid.UUID,
        *,
        now: datetime,
    ) -> list[AuthSession]:
        """Return active (unrevoked, unexpired) sessions for ``user_id`` oldest first."""
        stmt = (
            self._base_select()
            .where(
                AuthSession.user_id == user_id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
            )
            .order_by(AuthSession.created_at.asc(), AuthSession.id.asc())
        )
        return list(self._session.execute(stmt).scalars().all())

    def prune_stale_sessions(
        self,
        *,
        now: datetime,
        cutoff: datetime,
        batch_size: int = 500,
        user_id: uuid.UUID | None = None,
    ) -> int:
        """Delete bounded stale rows while preserving every family with an active session.

        Invariant:
            Never delete any ``AuthSession`` row whose ``family_id`` still has
            an active, unexpired session (``revoked_at IS NULL AND expires_at > now``),
            regardless of whether the individual row is expired or revoked. This
            guarantees historical rotated tokens stay available for family-wide
            reuse detection for the entire lifetime of the active family.
        """
        if batch_size < 1:
            return 0

        active_alias = aliased(AuthSession)
        active_family_exists = (
            select(literal(1))
            .where(
                active_alias.family_id == AuthSession.family_id,
                active_alias.revoked_at.is_(None),
                active_alias.expires_at > now,
            )
            .exists()
        )

        conditions = [
            or_(
                AuthSession.expires_at <= cutoff,
                and_(
                    AuthSession.revoked_at.is_not(None),
                    AuthSession.revoked_at <= cutoff,
                ),
            ),
            ~active_family_exists,
        ]
        if user_id is not None:
            conditions.append(AuthSession.user_id == user_id)

        stale_ids_subquery = (
            select(AuthSession.id)
            .where(*conditions)
            .order_by(AuthSession.created_at.asc(), AuthSession.id.asc())
            .limit(batch_size)
        )
        stmt = delete(AuthSession).where(AuthSession.id.in_(stale_ids_subquery))
        result = cast(CursorResult[Any], self._session.execute(stmt))
        return int(result.rowcount or 0)

    def get_session_stats(self, *, now: datetime) -> SessionStats:
        """Return aggregate active vs. expired/revoked session counts in one SQL query."""
        active_expr = func.coalesce(
            func.sum(
                case(
                    (
                        and_(
                            AuthSession.revoked_at.is_(None),
                            AuthSession.expires_at > now,
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        )
        total_expr = func.count(AuthSession.id)
        row = self._session.execute(select(total_expr, active_expr)).one()
        total = int(row[0] or 0)
        active = int(row[1] or 0)
        return SessionStats(
            active_sessions=active,
            expired_or_revoked_sessions=max(0, total - active),
            total_sessions=total,
        )


__all__ = ["AuthCredentialRepository", "AuthSessionRepository", "SessionStats", "UserRepository"]
