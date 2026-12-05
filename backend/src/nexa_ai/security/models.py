"""SQLAlchemy 2.0 ORM models for the Nexa-AI identity domain inside ``security``."""

from datetime import datetime
from typing import Literal

from sqlalchemy import CheckConstraint, DateTime, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from nexa_ai.core.orm import EntityBase

UserStatus = Literal["active", "suspended", "deleted"]
USER_STATUS_VALUES: tuple[UserStatus, ...] = ("active", "suspended", "deleted")


class User(EntityBase):
    """Core user identity and account lifecycle record (credentials deferred to auth phase)."""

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


__all__ = ["USER_STATUS_VALUES", "User", "UserStatus"]
