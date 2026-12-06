"""SQLAlchemy 2.0 repository for the ``User`` identity model.

Repositories never commit transactions; transaction boundaries belong strictly
to the calling service / ``UnitOfWork``.
"""

import uuid

from sqlalchemy import literal, select

from nexa_ai.core.repository import BaseRepository, Page, PageRequest
from nexa_ai.security.models import User, UserStatus


class UserRepository(BaseRepository[User, uuid.UUID]):
    """Typed persistence queries for ``User`` records."""

    model = User
    filterable_fields = frozenset({"status"})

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


__all__ = ["UserRepository"]
