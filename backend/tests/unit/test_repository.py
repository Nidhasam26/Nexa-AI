"""Unit tests for the generic SQLAlchemy 2.0 repository layer and UnitOfWork."""

import inspect
import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import Integer, MetaData, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from nexa_ai.core import repository as repository_module
from nexa_ai.core import unit_of_work as uow_module
from nexa_ai.core.exceptions import NotFoundError, ValidationError
from nexa_ai.core.orm import (
    NAMING_CONVENTION,
    TYPE_ANNOTATION_MAP,
    SafeReprMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)
from nexa_ai.core.repository import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    BaseRepository,
    Page,
    PageRequest,
)
from nexa_ai.core.unit_of_work import UnitOfWork

pytestmark = pytest.mark.unit


class _RepoTestBase(SafeReprMixin, DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = TYPE_ANNOTATION_MAP


class _RepoTestEntity(UUIDPrimaryKeyMixin, TimestampMixin, _RepoTestBase):
    __abstract__ = True


class _SampleItem(_RepoTestEntity):
    __tablename__ = "unit_repo_sample_items"

    category: Mapped[str] = mapped_column(String(32), nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    note: Mapped[str | None] = mapped_column(String(120), nullable=True)
    internal_secret: Mapped[str] = mapped_column(String(64), nullable=False, default="hidden")


class _SampleItemRepository(BaseRepository[_SampleItem, uuid.UUID]):
    model = _SampleItem
    filterable_fields = frozenset({"category", "priority", "note"})

    def find_by_code(self, code: str) -> _SampleItem | None:
        stmt = self._base_select().where(_SampleItem.code == code)
        return self._execute_scalar_one_or_none(stmt)

    def list_min_priority(
        self,
        min_priority: int,
        *,
        page: PageRequest | None = None,
    ) -> Page[_SampleItem]:
        stmt = self._base_select().where(_SampleItem.priority >= min_priority)
        return self._execute_page(stmt, page=page)


@pytest.fixture
def sqlite_session_factory() -> Iterator[sessionmaker[Session]]:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    _RepoTestBase.metadata.create_all(engine)
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    try:
        yield factory
    finally:
        engine.dispose()


def test_repository_and_uow_modules_are_independent_of_fastapi() -> None:
    repo_source = inspect.getsource(repository_module)
    uow_source = inspect.getsource(uow_module)
    assert "from fastapi" not in repo_source
    assert "import fastapi" not in repo_source
    assert "from fastapi" not in uow_source
    assert "import fastapi" not in uow_source


def test_page_request_validation_and_bounds() -> None:
    default_page = PageRequest()
    assert default_page.limit == DEFAULT_PAGE_LIMIT
    assert default_page.offset == 0
    assert default_page.max_limit == MAX_PAGE_LIMIT

    with pytest.raises(ValidationError):
        PageRequest(limit=0)
    with pytest.raises(ValidationError):
        PageRequest(limit=-1)
    with pytest.raises(ValidationError):
        PageRequest(limit=MAX_PAGE_LIMIT + 1)
    with pytest.raises(ValidationError):
        PageRequest(offset=-1)
    with pytest.raises(ValidationError):
        PageRequest(limit=1, max_limit=0)

    custom = PageRequest(limit=10, offset=5, max_limit=10)
    assert custom.limit == 10
    assert custom.offset == 5


def test_repository_requires_model_attribute(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    class _BrokenRepo(BaseRepository[_SampleItem, uuid.UUID]):
        pass

    with UnitOfWork(sqlite_session_factory) as uow, pytest.raises(TypeError, match="model"):
        _BrokenRepo(uow.session)


def test_crud_missing_records_and_query_extensions(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    with UnitOfWork(sqlite_session_factory) as uow:
        repo = _SampleItemRepository(uow.session)
        item = repo.add(
            _SampleItem(category="ops", code="item-1", priority=5, note="initial"),
            flush=True,
        )
        item_id = item.id
        uow.commit()

    with UnitOfWork(sqlite_session_factory) as uow:
        repo = _SampleItemRepository(uow.session)
        fetched = repo.get_by_id(item_id)
        assert fetched is not None
        assert fetched.code == "item-1"
        assert repo.get_by_id_or_raise(item_id).id == item_id
        assert repo.exists(item_id) is True
        assert repo.count() == 1

        by_code = repo.find_by_code("item-1")
        assert by_code is not None
        assert by_code.id == item_id
        assert repo.find_by_code("missing-code") is None

        missing_id = uuid.uuid4()
        assert repo.get_by_id(missing_id) is None
        assert repo.exists(missing_id) is False
        assert repo.delete_by_id(missing_id) is False
        with pytest.raises(NotFoundError):
            repo.get_by_id_or_raise(missing_id)

        assert repo.delete_by_id(item_id) is True
        uow.commit()

    with UnitOfWork(sqlite_session_factory) as uow:
        repo = _SampleItemRepository(uow.session)
        assert repo.exists(item_id) is False
        assert repo.count() == 0


def test_pagination_boundaries_filtering_and_allowlist_enforcement(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    with UnitOfWork(sqlite_session_factory) as uow:
        repo = _SampleItemRepository(uow.session)
        repo.add_all(
            [
                _SampleItem(category="alpha", code="a-1", priority=1, note=None),
                _SampleItem(category="alpha", code="a-2", priority=3, note="has-note"),
                _SampleItem(category="alpha", code="a-3", priority=5, note=None),
                _SampleItem(category="beta", code="b-1", priority=4, note="beta-note"),
                _SampleItem(category="beta", code="b-2", priority=2, note=None),
            ]
        )
        uow.commit()

    with UnitOfWork(sqlite_session_factory) as uow:
        repo = _SampleItemRepository(uow.session)

        # Deterministic full pagination traversal with limit=2.
        page_1 = repo.list_page(page=PageRequest(limit=2, offset=0))
        page_2 = repo.list_page(page=PageRequest(limit=2, offset=2))
        page_3 = repo.list_page(page=PageRequest(limit=2, offset=4))
        page_past_end = repo.list_page(page=PageRequest(limit=2, offset=10))

        assert page_1.total == 5
        assert len(page_1.items) == 2 and page_1.has_more is True
        assert len(page_2.items) == 2 and page_2.has_more is True
        assert len(page_3.items) == 1 and page_3.has_more is False
        assert page_past_end.items == ()
        assert page_past_end.total == 5
        assert page_past_end.has_more is False

        seen_codes = [item.code for item in (*page_1.items, *page_2.items, *page_3.items)]
        assert len(set(seen_codes)) == 5

        # Allowlisted equality & IS NULL filtering.
        alpha_page = repo.list_page(filters={"category": "alpha"})
        assert alpha_page.total == 3
        assert {item.code for item in alpha_page.items} == {"a-1", "a-2", "a-3"}

        null_note_page = repo.list_page(filters={"category": "alpha", "note": None})
        assert null_note_page.total == 2
        assert {item.code for item in null_note_page.items} == {"a-1", "a-3"}

        # Custom query extension with pagination.
        high_prio = repo.list_min_priority(4, page=PageRequest(limit=10, offset=0))
        assert high_prio.total == 2
        assert {item.code for item in high_prio.items} == {"a-3", "b-1"}

        # Non-allowlisted / sensitive / unknown filter fields must be rejected.
        with pytest.raises(ValidationError):
            repo.list_page(filters={"internal_secret": "hidden"})
        with pytest.raises(ValidationError):
            repo.count(filters={"nonexistent_col": "x"})


def test_transaction_ownership_no_silent_commits_and_uow_rollbacks(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    uow = UnitOfWork(sqlite_session_factory)
    assert uow.is_active is False
    with pytest.raises(RuntimeError, match="not active"):
        _ = uow.session

    # 1. Exiting UnitOfWork without commit() must roll back staged repository mutations.
    with UnitOfWork(sqlite_session_factory) as active_uow:
        assert active_uow.is_active is True
        repo = _SampleItemRepository(active_uow.session)
        repo.add(_SampleItem(category="ops", code="uncommitted-1", priority=1), flush=True)
        with pytest.raises(RuntimeError, match="already active"):
            active_uow.__enter__()

    with UnitOfWork(sqlite_session_factory) as verify_uow:
        assert _SampleItemRepository(verify_uow.session).count() == 0

    # 2. Exception inside UnitOfWork must roll back cleanly.
    with pytest.raises(RuntimeError, match="boom"), UnitOfWork(sqlite_session_factory) as err_uow:
        repo = _SampleItemRepository(err_uow.session)
        repo.add(_SampleItem(category="ops", code="rolled-back-on-err", priority=1), flush=True)
        raise RuntimeError("boom")

    with UnitOfWork(sqlite_session_factory) as verify_uow:
        assert _SampleItemRepository(verify_uow.session).count() == 0

    # 3. Post-commit uncommitted second write must still roll back on exit.
    with UnitOfWork(sqlite_session_factory) as mixed_uow:
        repo = _SampleItemRepository(mixed_uow.session)
        repo.add(_SampleItem(category="ops", code="committed-1", priority=1))
        mixed_uow.commit()
        repo.add(_SampleItem(category="ops", code="uncommitted-2", priority=2), flush=True)

    with UnitOfWork(sqlite_session_factory) as verify_uow:
        repo = _SampleItemRepository(verify_uow.session)
        assert repo.count() == 1
        assert repo.find_by_code("committed-1") is not None
        assert repo.find_by_code("uncommitted-2") is None
