"""Generic, strictly-typed SQLAlchemy 2.0 repository layer for Nexa-AI.

Repositories encapsulate persistence queries and stage entity mutations against
an injected SQLAlchemy ``Session``. They remain completely independent of
FastAPI and never commit transactions silently; transaction ownership belongs
strictly to the calling service or ``UnitOfWork`` boundary.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from sqlalchemy import Select, func, literal, select
from sqlalchemy.inspection import inspect
from sqlalchemy.orm import DeclarativeBase, Session

from nexa_ai.core.exceptions import NotFoundError, ValidationError

DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 200


@dataclass(frozen=True, slots=True)
class PageRequest:
    """Validated offset/limit pagination parameters with hard upper bounds."""

    limit: int = DEFAULT_PAGE_LIMIT
    offset: int = 0
    max_limit: int = MAX_PAGE_LIMIT

    def __post_init__(self) -> None:
        if self.max_limit < 1:
            raise ValidationError(
                "Pagination max_limit must be at least 1.",
                details={"max_limit": self.max_limit},
            )
        if self.limit < 1 or self.limit > self.max_limit:
            raise ValidationError(
                f"Pagination limit must be between 1 and {self.max_limit}.",
                details={"limit": self.limit, "max_limit": self.max_limit},
            )
        if self.offset < 0:
            raise ValidationError(
                "Pagination offset must be greater than or equal to 0.",
                details={"offset": self.offset},
            )


@dataclass(frozen=True, slots=True)
class Page[ModelT: DeclarativeBase]:
    """Immutable paginated query result."""

    items: tuple[ModelT, ...]
    total: int
    limit: int
    offset: int

    @property
    def has_more(self) -> bool:
        """Return True when additional records exist beyond this page."""
        return self.offset + len(self.items) < self.total


class BaseRepository[ModelT: DeclarativeBase, IdT]:
    """Reusable SQLAlchemy 2.0 base repository with safe pagination and filtering.

    Subclasses set ``model`` and optionally ``filterable_fields`` (an explicit
    allowlist of column attribute names permitted in generic equality filters).
    Domain-specific queries should be implemented as methods on subclasses using
    ``_base_select()``, ``_execute_page()``, and ``_execute_scalar_one_or_none()``
    so callers never couple directly to SQLAlchemy expressions.
    """

    model: ClassVar[type[Any]]
    filterable_fields: ClassVar[frozenset[str]] = frozenset()

    def __init__(self, session: Session) -> None:
        if not hasattr(self, "model"):
            raise TypeError(
                f"{type(self).__name__} must define a 'model' class attribute."
            )
        self._session = session

    @property
    def session(self) -> Session:
        """Return the injected SQLAlchemy Session owned by the caller/UnitOfWork."""
        return self._session

    # ------------------------------------------------------------------
    # Protected query-building and execution hooks for subclasses
    # ------------------------------------------------------------------

    def _base_select(self) -> Select[ModelT]:
        """Return the base SELECT statement for this repository's model."""
        return select(self.model)

    def _get_allowed_filter_fields(self) -> frozenset[str]:
        """Return the allowlist of column names accepted by ``_apply_filters``."""
        return self.filterable_fields

    def _apply_filters(
        self,
        stmt: Select[ModelT],
        filters: Mapping[str, Any] | None,
    ) -> Select[ModelT]:
        """Apply validated equality filters against explicitly allowlisted columns."""
        if not filters:
            return stmt

        allowed = self._get_allowed_filter_fields()
        mapper = inspect(self.model)
        column_keys = set(mapper.columns.keys())

        for field_name, value in filters.items():
            if field_name not in allowed or field_name not in column_keys:
                raise ValidationError(
                    f"Filtering by '{field_name}' is not allowed on {self.model.__name__}.",
                    details={"field": field_name},
                )
            column_attr = getattr(self.model, field_name)
            if value is None:
                stmt = stmt.where(column_attr.is_(None))
            else:
                stmt = stmt.where(column_attr == value)

        return stmt

    def _apply_default_ordering(
        self,
        stmt: Select[ModelT],
    ) -> Select[ModelT]:
        """Ensure deterministic ordering for paginated queries across databases."""
        mapper = inspect(self.model)
        order_columns: list[Any] = []
        if "created_at" in mapper.columns:
            order_columns.append(self.model.created_at.asc())
        for pk_col in mapper.primary_key:
            order_columns.append(getattr(self.model, pk_col.key).asc())
        if order_columns:
            stmt = stmt.order_by(*order_columns)
        return stmt

    def _execute_count(self, stmt: Select[ModelT]) -> int:
        """Count total rows matching ``stmt`` without ordering or pagination."""
        count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
        return int(self._session.execute(count_stmt).scalar_one())

    def _execute_page(
        self,
        stmt: Select[ModelT],
        *,
        page: PageRequest | None = None,
        apply_default_ordering: bool = True,
    ) -> Page[ModelT]:
        """Execute ``stmt`` with total counting and bounded offset/limit pagination."""
        page_req = page or PageRequest()
        total = self._execute_count(stmt)

        if total == 0 or page_req.offset >= total:
            return Page(
                items=(),
                total=total,
                limit=page_req.limit,
                offset=page_req.offset,
            )

        ordered_stmt = self._apply_default_ordering(stmt) if apply_default_ordering else stmt
        paginated_stmt = ordered_stmt.limit(page_req.limit).offset(page_req.offset)
        rows = tuple(self._session.scalars(paginated_stmt).all())
        return Page(
            items=rows,
            total=total,
            limit=page_req.limit,
            offset=page_req.offset,
        )

    def _execute_scalar_one_or_none(
        self,
        stmt: Select[ModelT],
    ) -> ModelT | None:
        """Execute a scalar query returning a single entity or None."""
        return self._session.scalars(stmt).one_or_none()

    # ------------------------------------------------------------------
    # Standard public CRUD and query methods (never auto-commit)
    # ------------------------------------------------------------------

    def get_by_id(self, entity_id: IdT) -> ModelT | None:
        """Fetch an entity by primary key, returning None if not found."""
        result: ModelT | None = self._session.get(self.model, entity_id)
        return result

    def get_by_id_or_raise(self, entity_id: IdT) -> ModelT:
        """Fetch an entity by primary key or raise ``NotFoundError``."""
        entity = self.get_by_id(entity_id)
        if entity is None:
            raise NotFoundError(
                f"{self.model.__name__} record was not found.",
                details={"entity": self.model.__name__},
            )
        return entity

    def exists(self, entity_id: IdT) -> bool:
        """Return True if a record with ``entity_id`` exists."""
        mapper = inspect(self.model)
        if len(mapper.primary_key) == 1:
            pk_attr = getattr(self.model, mapper.primary_key[0].key)
            stmt = select(literal(1)).where(pk_attr == entity_id).limit(1)
            return self._session.execute(stmt).scalar_one_or_none() is not None
        return self.get_by_id(entity_id) is not None

    def count(self, *, filters: Mapping[str, Any] | None = None) -> int:
        """Return the total number of records matching optional allowlisted filters."""
        stmt = self._apply_filters(self._base_select(), filters)
        return self._execute_count(stmt)

    def list_page(
        self,
        *,
        page: PageRequest | None = None,
        filters: Mapping[str, Any] | None = None,
    ) -> Page[ModelT]:
        """Return a deterministic, bounded page of records matching optional filters."""
        stmt = self._apply_filters(self._base_select(), filters)
        return self._execute_page(stmt, page=page)

    def add(self, entity: ModelT, *, flush: bool = False) -> ModelT:
        """Stage a new or modified entity in the current session without committing."""
        self._session.add(entity)
        if flush:
            self._session.flush()
        return entity

    def add_all(
        self,
        entities: Sequence[ModelT],
        *,
        flush: bool = False,
    ) -> tuple[ModelT, ...]:
        """Stage multiple entities in the current session without committing."""
        items = tuple(entities)
        self._session.add_all(items)
        if flush:
            self._session.flush()
        return items

    def delete(self, entity: ModelT, *, flush: bool = False) -> None:
        """Mark an entity for deletion in the current session without committing."""
        self._session.delete(entity)
        if flush:
            self._session.flush()

    def delete_by_id(self, entity_id: IdT, *, flush: bool = False) -> bool:
        """Mark a record for deletion by primary key; returns False if missing."""
        entity = self.get_by_id(entity_id)
        if entity is None:
            return False
        self.delete(entity, flush=flush)
        return True

    def flush(self) -> None:
        """Flush pending changes to the database within the active transaction."""
        self._session.flush()
