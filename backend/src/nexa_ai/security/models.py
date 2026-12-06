"""SQLAlchemy 2.0 ORM models for the Nexa-AI identity and authentication domain."""

import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column

from nexa_ai.core.orm import EntityBase, utc_now

UserStatus = Literal["active", "suspended", "deleted"]
USER_STATUS_VALUES: tuple[UserStatus, ...] = ("active", "suspended", "deleted")

UserRole = Literal["user", "admin"]
USER_ROLE_VALUES: tuple[UserRole, ...] = ("user", "admin")


class User(EntityBase):
    """Core user identity, role, and account lifecycle record (free of secret hashes)."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("length(email) > 0", name="email_non_empty"),
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        CheckConstraint("length(display_name) > 0", name="display_name_non_empty"),
        CheckConstraint(
            "status IN ('active', 'suspended', 'deleted')",
            name="status_valid",
        ),
        CheckConstraint(
            "role IN ('user', 'admin')",
            name="role_valid",
        ),
        CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) "
            "OR (status != 'deleted' AND deleted_at IS NULL)",
            name="deleted_at_consistent",
        ),
        Index(None, "status"),
        Index(
            "uq_users_active_email",
            "email",
            unique=True,
            postgresql_where=text("status != 'deleted'"),
            sqlite_where=text("status != 'deleted'"),
        ),
    )

    email: Mapped[str] = mapped_column(String(320), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="user",
        server_default="user",
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="active",
        server_default="active",
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class AuthCredential(EntityBase):
    """Isolated Argon2id password credential record linked 1:1 with ``User``."""

    __tablename__ = "auth_credentials"
    __table_args__ = (
        CheckConstraint("length(password_hash) > 0", name="password_hash_non_empty"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    password_updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=func.now(),
    )


class AuthSession(EntityBase):
    """Hashed rotating refresh-token session supporting family-wide reuse revocation."""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        CheckConstraint("length(token_hash) = 64", name="token_hash_sha256_len"),
        CheckConstraint("expires_at > created_at", name="expires_after_created"),
        Index(None, "user_id"),
        Index(None, "family_id"),
        Index(None, "expires_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    family_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    rotated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    replaced_by_session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("auth_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)


__all__ = [
    "USER_ROLE_VALUES",
    "USER_STATUS_VALUES",
    "AuthCredential",
    "AuthSession",
    "User",
    "UserRole",
    "UserStatus",
]
