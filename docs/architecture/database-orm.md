# Nexa-AI SQLAlchemy 2.0 ORM & Database Architecture

## Overview

Nexa-AI standardizes relational persistence around **SQLAlchemy 2.0** (`Mapped`, `mapped_column`, `DeclarativeBase`) and **Alembic**, centralized in:

- `backend/src/nexa_ai/core/orm.py` — Shared `Base`, `EntityBase`, naming conventions, type maps, and reusable mixins.
- `backend/src/nexa_ai/core/models.py` — Deterministic model discovery for Alembic metadata registration.
- `backend/src/nexa_ai/core/database.py` — Pooled `DatabaseManager`, session lifecycle, and live health checks.
- `backend/alembic/env.py` — Alembic migration runner wired to `discover_models()` and `Base.metadata`.

---

## Core Conventions

### 1. Metadata Naming Conventions

All constraints and indexes inherit deterministic names from `NAMING_CONVENTION` on `Base.metadata` using `%(column_0_N_name)s` so both single-column and composite constraints remain unambiguous in Alembic diffs:

| Key | Pattern | Example |
| --- | --- | --- |
| `pk` | `pk_%(table_name)s` | `pk_items` |
| `fk` | `fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s` | `fk_child_parent_id_parent` |
| `uq` | `uq_%(table_name)s_%(column_0_N_name)s` | `uq_items_tenant_id_slug` |
| `ix` | `ix_%(table_name)s_%(column_0_N_name)s` | `ix_items_slug` |
| `ck` | `ck_%(table_name)s_%(constraint_name)s` | `ck_items_non_negative` |

> **PostgreSQL 63-byte identifier limit**: Keep table and column names concise so generated FK/UQ names remain under PostgreSQL's 63-byte limit (otherwise SQLAlchemy appends a deterministic hash truncation suffix).

### 2. Shared Type Annotation Map

`Base.type_annotation_map` enforces cross-dialect safety:
- `uuid.UUID` → `Uuid(as_uuid=True)` (native PostgreSQL `UUID` type; compatible with SQLite in unit tests).
- `datetime` → `DateTime(timezone=True)` (PostgreSQL `TIMESTAMP WITH TIME ZONE`).

### 3. Reusable Mixins & `EntityBase`

- **`UUIDPrimaryKeyMixin`**: Adds `id: Mapped[UUIDPK]` (`Uuid(as_uuid=True)`, `primary_key=True`, `default=uuid.uuid4`, `sort_order=-100`).
- **`TimestampMixin`**: Adds timezone-aware UTC `created_at` (`default=utc_now`, `server_default=func.now()`) and `updated_at` (`default=utc_now`, `onupdate=utc_now`, `server_default=func.now()`).
- **`EntityBase(UUIDPrimaryKeyMixin, TimestampMixin, Base)`**: Abstract base (`__abstract__ = True`) for standard domain entities needing UUID primary keys and timestamps.
- **`SafeReprMixin`**: Inherited by `Base`; emits `<ClassName(id=...)>` using primary keys only so sensitive fields are never leaked into logs or exception output.

### 4. Extending in Future Domain Modules

Future modules register persistent tables by placing SQLAlchemy models in `nexa_ai/<module>/models.py`:

```python
from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from nexa_ai.core.orm import EntityBase


class ExampleDomainRecord(EntityBase):
    __tablename__ = "example_domain_records"

    name: Mapped[str] = mapped_column(String(120), nullable=False)
```

When Alembic runs, `backend/alembic/env.py` calls `discover_models()`, which scans all registered architectural modules for `<module>.models` submodules and imports them automatically before reading `Base.metadata` (`compare_type=True`, `compare_server_default=True`).

> **Phase 1.2 Status**: No domain tables (auth, users, conversations, messages, memory) are defined yet; `Base.metadata.tables` is intentionally empty until domain phases begin.
