"""Live PostgreSQL integration tests for BaseRepository and UnitOfWork."""

import uuid

import pytest
from sqlalchemy import Integer, MetaData, String, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.exceptions import NotFoundError, ValidationError
from nexa_ai.core.orm import (
    NAMING_CONVENTION,
    TYPE_ANNOTATION_MAP,
    SafeReprMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)
from nexa_ai.core.repository import BaseRepository, Page, PageRequest
from nexa_ai.core.unit_of_work import create_unit_of_work

pytestmark = pytest.mark.integration


def _load_live_postgres_settings() -> Settings:
    settings = Settings()
    if not settings.is_database_configured or settings.database_url is None:
        pytest.skip("NEXA_DATABASE_URL is not configured for PostgreSQL repository tests.")
    if not settings.database_url.get_secret_value().startswith("postgresql"):
        pytest.skip("NEXA_DATABASE_URL does not point to a PostgreSQL database.")
    return settings


def test_repository_and_uow_end_to_end_on_live_postgres() -> None:
    settings = _load_live_postgres_settings()
    manager = create_database_manager(settings)
    engine = manager.get_engine()

    class PgRepoBase(SafeReprMixin, DeclarativeBase):
        metadata = MetaData(naming_convention=NAMING_CONVENTION)
        type_annotation_map = TYPE_ANNOTATION_MAP

    class PgRepoEntity(UUIDPrimaryKeyMixin, TimestampMixin, PgRepoBase):
        __abstract__ = True

    class PgRepoItem(PgRepoEntity):
        __tablename__ = "p14_repo_items"

        group_name: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
        code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
        score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
        tag: Mapped[str | None] = mapped_column(String(48), nullable=True)

    class PgRepoItemRepository(BaseRepository[PgRepoItem, uuid.UUID]):
        model = PgRepoItem
        filterable_fields = frozenset({"group_name", "tag"})

        def search_code_ilike(
            self,
            pattern: str,
            *,
            page: PageRequest | None = None,
        ) -> Page[PgRepoItem]:
            stmt = self._base_select().where(PgRepoItem.code.ilike(pattern))
            return self._execute_page(stmt, page=page)

    PgRepoBase.metadata.drop_all(engine)
    PgRepoBase.metadata.create_all(engine)

    try:
        # 1. Explicit commit persists multiple entities with native PostgreSQL UUIDs.
        with create_unit_of_work(manager) as uow:
            repo = PgRepoItemRepository(uow.session)
            created = repo.add_all(
                [
                    PgRepoItem(group_name="core", code="Alpha-01", score=10, tag=None),
                    PgRepoItem(group_name="core", code="alpha-02", score=20, tag="v1"),
                    PgRepoItem(group_name="core", code="Beta-01", score=30, tag="v1"),
                    PgRepoItem(group_name="edge", code="Gamma-01", score=40, tag=None),
                ],
                flush=True,
            )
            first_id = created[0].id
            uow.commit()

        # 2. Verify UUID lookups, missing record errors, pagination, filtering, and PG ILIKE.
        with create_unit_of_work(manager) as uow:
            repo = PgRepoItemRepository(uow.session)
            assert repo.exists(first_id) is True
            fetched = repo.get_by_id_or_raise(first_id)
            assert fetched.code == "Alpha-01"
            assert fetched.created_at.tzinfo is not None

            with pytest.raises(NotFoundError):
                repo.get_by_id_or_raise(uuid.uuid4())

            p1 = repo.list_page(page=PageRequest(limit=2, offset=0))
            p2 = repo.list_page(page=PageRequest(limit=2, offset=2))
            assert p1.total == 4 and len(p1.items) == 2 and p1.has_more is True
            assert p2.total == 4 and len(p2.items) == 2 and p2.has_more is False
            assert len({item.id for item in (*p1.items, *p2.items)}) == 4

            null_tags = repo.list_page(filters={"group_name": "core", "tag": None})
            assert null_tags.total == 1
            assert null_tags.items[0].code == "Alpha-01"

            # PostgreSQL case-insensitive ILIKE query extension.
            ilike_page = repo.search_code_ilike("alpha-%")
            assert ilike_page.total == 2
            assert {item.code for item in ilike_page.items} == {"Alpha-01", "alpha-02"}

            # Disallowed filter field is rejected before hitting PostgreSQL.
            with pytest.raises(ValidationError):
                repo.list_page(filters={"score": 10})

        # 3. Verify uncommitted exit does NOT persist changes on PostgreSQL.
        with create_unit_of_work(manager) as uow:
            repo = PgRepoItemRepository(uow.session)
            repo.add(PgRepoItem(group_name="temp", code="Uncommitted-PG", score=99), flush=True)

        with create_unit_of_work(manager) as uow:
            assert PgRepoItemRepository(uow.session).count() == 4

        # 4. Verify PostgreSQL IntegrityError rolls back cleanly and pool stays usable.
        with pytest.raises(IntegrityError), create_unit_of_work(manager) as uow:
            repo = PgRepoItemRepository(uow.session)
            repo.add(PgRepoItem(group_name="dup", code="Alpha-01", score=1), flush=True)
            uow.commit()

        # 5. Delete by ID and verify clean commit.
        with create_unit_of_work(manager) as uow:
            repo = PgRepoItemRepository(uow.session)
            assert repo.delete_by_id(first_id) is True
            uow.commit()

        with create_unit_of_work(manager) as uow:
            repo = PgRepoItemRepository(uow.session)
            assert repo.exists(first_id) is False
            assert repo.count() == 3
    finally:
        PgRepoBase.metadata.drop_all(engine)
        with engine.connect() as conn:
            remaining = conn.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                      AND table_name = 'p14_repo_items'
                    """
                )
            ).scalar_one()
        manager.dispose()
        assert remaining == 0
