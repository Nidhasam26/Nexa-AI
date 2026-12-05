"""SQLAlchemy 2.0 declarative ORM architecture, naming conventions, and reusable mixins."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from sqlalchemy import DateTime, MetaData, Uuid, func
from sqlalchemy.inspection import inspect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Deterministic constraint and index naming conventions for Alembic migrations.
# Uses %(column_0_N_name)s so single-column and composite constraints stay unambiguous.
NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Shared SQLAlchemy 2.0 type annotation map applied across all declarative models.
TYPE_ANNOTATION_MAP: dict[type[Any], Any] = {
    uuid.UUID: Uuid(as_uuid=True),
    datetime: DateTime(timezone=True),
}


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(tz=UTC)


# Reusable SQLAlchemy 2.0 annotated column types for domain models.
UUIDPK = Annotated[
    uuid.UUID,
    mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        sort_order=-100,
    ),
]

CreatedAt = Annotated[
    datetime,
    mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=func.now(),
        sort_order=90,
    ),
]

UpdatedAt = Annotated[
    datetime,
    mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=func.now(),
        sort_order=91,
    ),
]


class SafeReprMixin:
    """Provides a safe, primary-key-only __repr__ that avoids leaking sensitive columns."""

    def __repr__(self) -> str:
        cls_name = type(self).__name__
        try:
            mapper = inspect(type(self))
            pk_parts = [
                f"{col.key}={getattr(self, col.key, None)!r}"
                for col in mapper.primary_key
            ]
        except Exception:
            pk_parts = []
        joined = ", ".join(pk_parts)
        return f"<{cls_name}({joined})>"


class UUIDPrimaryKeyMixin:
    """Reusable mixin providing a native UUID v4 primary key column."""

    id: Mapped[UUIDPK]


class TimestampMixin:
    """Reusable mixin providing timezone-aware UTC created_at and updated_at columns."""

    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class Base(SafeReprMixin, DeclarativeBase):
    """Shared SQLAlchemy 2.0 declarative base for all Nexa-AI ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = TYPE_ANNOTATION_MAP


class EntityBase(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Abstract base for standard Nexa-AI domain entities with UUID PK and UTC timestamps."""

    __abstract__ = True
