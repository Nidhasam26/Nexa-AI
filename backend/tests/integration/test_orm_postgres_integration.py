"""PostgreSQL integration tests verifying SQLAlchemy 2.0 ORM architecture on live PostgreSQL."""

import time
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.orm import (
    NAMING_CONVENTION,
    TYPE_ANNOTATION_MAP,
    SafeReprMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)

pytestmark = pytest.mark.integration


def _load_live_postgres_settings() -> Settings:
    settings = Settings()
    if not settings.is_database_configured or settings.database_url is None:
        pytest.skip("NEXA_DATABASE_URL is not configured for PostgreSQL ORM integration tests.")
    if not settings.database_url.get_secret_value().startswith("postgresql"):
        pytest.skip("NEXA_DATABASE_URL does not point to a PostgreSQL database.")
    return settings


def test_orm_uuid_timestamps_and_naming_conventions_on_live_postgres() -> None:
    settings = _load_live_postgres_settings()
    manager = create_database_manager(settings)
    engine = manager.get_engine()

    class PgTestBase(SafeReprMixin, DeclarativeBase):
        metadata = MetaData(naming_convention=NAMING_CONVENTION)
        type_annotation_map = TYPE_ANNOTATION_MAP

    class PgTestEntityBase(UUIDPrimaryKeyMixin, TimestampMixin, PgTestBase):
        __abstract__ = True

    class PgParent(PgTestEntityBase):
        __tablename__ = "p12_test_parents"
        __table_args__ = (
            UniqueConstraint("namespace", "code"),
            Index(None, "namespace", "code"),
            CheckConstraint("priority >= 0", name="priority_non_negative"),
        )

        namespace: Mapped[str] = mapped_column(String(32), nullable=False)
        code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
        priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    class PgChild(PgTestEntityBase):
        __tablename__ = "p12_test_children"

        parent_id: Mapped[uuid.UUID] = mapped_column(
            ForeignKey("p12_test_parents.id", ondelete="CASCADE"),
            nullable=False,
        )
        note: Mapped[str] = mapped_column(String(120), nullable=False)

    PgTestBase.metadata.drop_all(engine)
    PgTestBase.metadata.create_all(engine)

    try:
        # 1. Verify native PostgreSQL column types in information_schema.
        with engine.connect() as conn:
            col_rows = conn.execute(
                text(
                    """
                    SELECT column_name, data_type
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'p12_test_parents'
                    """
                )
            ).all()
            col_types = {row[0]: row[1] for row in col_rows}
            assert col_types["id"] == "uuid"
            assert col_types["created_at"] == "timestamp with time zone"
            assert col_types["updated_at"] == "timestamp with time zone"

            # 2. Verify PostgreSQL constraint and index names match NAMING_CONVENTION.
            constraint_rows = conn.execute(
                text(
                    """
                    SELECT conname
                    FROM pg_constraint
                    WHERE conrelid IN (
                        'public.p12_test_parents'::regclass,
                        'public.p12_test_children'::regclass
                    )
                    """
                )
            ).all()
            constraints = {row[0] for row in constraint_rows}
            assert "pk_p12_test_parents" in constraints
            assert "pk_p12_test_children" in constraints
            assert "uq_p12_test_parents_namespace_code" in constraints
            assert "ck_p12_test_parents_priority_non_negative" in constraints
            assert "fk_p12_test_children_parent_id_p12_test_parents" in constraints

            index_rows = conn.execute(
                text(
                    """
                    SELECT indexname
                    FROM pg_indexes
                    WHERE schemaname = 'public'
                      AND tablename = 'p12_test_parents'
                    """
                )
            ).all()
            indexes = {row[0] for row in index_rows}
            assert "ix_p12_test_parents_code" in indexes
            assert "ix_p12_test_parents_namespace_code" in indexes

        # 3. Verify UUID PK generation, UTC timestamps, update trigger, and FK/CK enforcement.
        with Session(engine) as session:
            parent = PgParent(namespace="core", code="alpha", priority=1)
            session.add(parent)
            session.commit()
            session.refresh(parent)

            assert isinstance(parent.id, uuid.UUID)
            assert parent.id.version == 4
            assert isinstance(parent.created_at, datetime)
            assert isinstance(parent.updated_at, datetime)
            assert parent.created_at.tzinfo is not None
            assert parent.updated_at.tzinfo is not None
            assert parent.created_at.utcoffset() == UTC.utcoffset(parent.created_at)

            child = PgChild(parent_id=parent.id, note="linked")
            session.add(child)
            session.commit()
            session.refresh(child)
            assert child.parent_id == parent.id

            original_created_at = parent.created_at
            original_updated_at = parent.updated_at
            time.sleep(0.02)
            parent.priority = 2
            session.commit()
            session.refresh(parent)

            assert parent.created_at == original_created_at
            assert parent.updated_at > original_updated_at

            # Check constraint violation must raise IntegrityError on PostgreSQL.
            session.add(PgParent(namespace="core", code="bad-prio", priority=-1))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Unique composite constraint violation must raise IntegrityError.
            session.add(PgParent(namespace="core", code="alpha", priority=5))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # 4. Verify PostgreSQL server-side DEFAULT now() works on raw SQL inserts.
        raw_uuid = uuid.uuid4()
        with engine.begin() as conn:
            row = conn.execute(
                text(
                    """
                    INSERT INTO p12_test_parents (id, namespace, code, priority)
                    VALUES (:id, 'raw', 'sql-default', 0)
                    RETURNING created_at, updated_at
                    """
                ),
                {"id": raw_uuid},
            ).one()
            assert row[0] is not None and row[0].tzinfo is not None
            assert row[1] is not None and row[1].tzinfo is not None
    finally:
        PgTestBase.metadata.drop_all(engine)
        with engine.connect() as conn:
            remaining = conn.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                      AND table_name LIKE 'p12_test_%'
                    """
                )
            ).scalar_one()
        manager.dispose()
        assert remaining == 0
