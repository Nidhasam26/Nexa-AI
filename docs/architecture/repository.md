# Nexa-AI Repository Layer & Transaction Architecture

## Overview

Nexa-AI separates persistence queries from business services and HTTP transport using two lightweight, strictly-typed primitives under `nexa_ai.core`:

- [backend/src/nexa_ai/core/repository.py](../../backend/src/nexa_ai/core/repository.py) — `BaseRepository[ModelT, IdT]`, `PageRequest`, `Page[ModelT]`, `DEFAULT_PAGE_LIMIT` (`50`), and `MAX_PAGE_LIMIT` (`200`).
- [backend/src/nexa_ai/core/unit_of_work.py](../../backend/src/nexa_ai/core/unit_of_work.py) — `UnitOfWork` and `create_unit_of_work(db_manager)` for explicit session and transaction lifecycle ownership.

---

## Core Design Principles

1. **Zero FastAPI Coupling**: Neither `BaseRepository` nor `UnitOfWork` imports FastAPI or Starlette. Domain services and background workers reuse the exact same persistence layer as HTTP routes.
2. **No Global Sessions**: Every repository receives a `Session` explicitly via `__init__(session)`.
3. **Explicit Transaction Ownership (No Silent Commits)**:
   - Repository methods (`add`, `add_all`, `delete`, `delete_by_id`) **never** call `session.commit()`.
   - Calling services or `UnitOfWork` own transaction boundaries (`uow.commit()`, `uow.rollback()`).
   - Exiting a `UnitOfWork` context with an exception or an open uncommitted transaction automatically rolls back before closing the session.
4. **Bounded, Deterministic Pagination**:
   - `PageRequest` enforces `1 <= limit <= max_limit` (default `50`, hard cap `200`) and `offset >= 0`, raising `ValidationError` on invalid bounds.
   - `_apply_default_ordering()` orders paginated queries deterministically (`created_at ASC`, then primary key `ASC`) so pages never skip or duplicate rows across requests.
5. **Allowlist-Only Generic Filtering**:
   - Subclasses explicitly declare `filterable_fields: ClassVar[frozenset[str]]` (empty by default).
   - Any attempt to filter by an unapproved, sensitive, or nonexistent field raises `ValidationError` before executing SQL.
   - Filtering with `None` safely translates to SQL `IS NULL`.
6. **Domain Query Encapsulation**:
   - Business logic never builds raw SQLAlchemy `select(...)` expressions.
   - Concrete domain repositories subclass `BaseRepository` and implement typed query methods using protected helpers (`_base_select()`, `_execute_page()`, `_execute_scalar_one_or_none()`, `_execute_count()`).

---

## Extension Pattern for Future Domain Modules

```python
import uuid
from typing import ClassVar

from nexa_ai.core.repository import BaseRepository, Page, PageRequest
from nexa_ai.core.unit_of_work import create_unit_of_work


class ExampleRepository(BaseRepository[ExampleEntity, uuid.UUID]):
    model = ExampleEntity
    filterable_fields: ClassVar[frozenset[str]] = frozenset({"status"})

    def find_by_slug(self, slug: str) -> ExampleEntity | None:
        stmt = self._base_select().where(ExampleEntity.slug == slug)
        return self._execute_scalar_one_or_none(stmt)

    def list_recent(self, *, page: PageRequest | None = None) -> Page[ExampleEntity]:
        stmt = self._base_select().order_by(ExampleEntity.created_at.desc())
        return self._execute_page(stmt, page=page, apply_default_ordering=False)
```

Usage at the service / transaction boundary:

```python
with create_unit_of_work(db_manager) as uow:
    repo = ExampleRepository(uow.session)
    entity = repo.add(ExampleEntity(slug="alpha"), flush=True)
    uow.commit()
```

> **Phase 1.4 Status**: Only the generic repository and Unit-of-Work infrastructure exist. Domain-specific entities and repositories (auth, users, conversations, messages, memory) are intentionally deferred to upcoming domain phases.
