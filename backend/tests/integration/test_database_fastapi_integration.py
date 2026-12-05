"""Phase 1.7 integration tests for FastAPI DI, SQLAlchemy sessions, UnitOfWork, and repositories."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import Depends, FastAPI
from pydantic import BaseModel, SecretStr
from sqlalchemy import Integer, MetaData, String, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from nexa_ai.api.dependencies import get_db_manager, get_db_session
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.exceptions import NexaError, ValidationError
from nexa_ai.core.orm import (
    NAMING_CONVENTION,
    TYPE_ANNOTATION_MAP,
    SafeReprMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)
from nexa_ai.core.repository import BaseRepository, PageRequest
from nexa_ai.core.unit_of_work import create_unit_of_work

pytestmark = pytest.mark.integration


class _ItemPayload(BaseModel):
    group_name: str
    code: str
    score: int = 0


def _build_record_model(
    *,
    table_name: str,
    schema: str | None = None,
) -> tuple[type[DeclarativeBase], type[Any], type[BaseRepository[Any, uuid.UUID]]]:
    """Create an isolated test-only ORM base, model, and repository."""

    class _ItBase(SafeReprMixin, DeclarativeBase):
        metadata = MetaData(naming_convention=NAMING_CONVENTION, schema=schema)
        type_annotation_map = TYPE_ANNOTATION_MAP

    class _ItEntity(UUIDPrimaryKeyMixin, TimestampMixin, _ItBase):
        __abstract__ = True

    class _ItRecord(_ItEntity):
        __tablename__ = table_name
        __table_args__ = ({"schema": schema},) if schema is not None else ()

        group_name: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
        code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
        score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    class _ItRecordRepository(BaseRepository[_ItRecord, uuid.UUID]):
        model = _ItRecord
        filterable_fields = frozenset({"group_name"})

    return _ItBase, _ItRecord, _ItRecordRepository


async def test_fastapi_session_dependency_commits_and_rolls_back_on_error_sqlite(
    sqlite_database_url: str,
    open_integration_app: Callable[..., Any],
) -> None:
    it_base, record_model, repo_cls = _build_record_model(table_name="p17_session_records")

    def _configure(app: FastAPI) -> None:
        it_base.metadata.create_all(app.state.db_manager.get_engine())

        @app.post("/api/v1/_it-session-items", status_code=201)
        def _create_item(
            payload: _ItemPayload,
            session: Session = Depends(get_db_session),  # noqa: B008
        ) -> dict[str, Any]:
            repo = repo_cls(session)
            entity = repo.add(
                record_model(
                    group_name=payload.group_name,
                    code=payload.code,
                    score=payload.score,
                ),
                flush=True,
            )
            session.commit()
            return {"id": str(entity.id), "code": entity.code}

        @app.post("/api/v1/_it-session-items-fail")
        def _create_and_fail(
            payload: _ItemPayload,
            session: Session = Depends(get_db_session),  # noqa: B008
        ) -> dict[str, str]:
            repo = repo_cls(session)
            repo.add(
                record_model(
                    group_name=payload.group_name,
                    code=payload.code,
                    score=payload.score,
                ),
                flush=True,
            )
            raise ValidationError("Simulated domain validation failure after flush")

        @app.get("/api/v1/_it-session-items")
        def _list_items(
            session: Session = Depends(get_db_session),  # noqa: B008
        ) -> dict[str, Any]:
            repo = repo_cls(session)
            page = repo.list_page(page=PageRequest(limit=10, offset=0))
            return {"total": page.total, "codes": [item.code for item in page.items]}

    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Session-IT",
        env="testing",
        database_url=SecretStr(sqlite_database_url),
    )

    async with open_integration_app(settings=settings, configure_app=_configure) as (_, client):
        # 1. Explicit commit persists across independent HTTP requests.
        created = await client.post(
            "/api/v1/_it-session-items",
            json={"group_name": "core", "code": "commit-01", "score": 10},
        )
        assert created.status_code == 201
        assert created.json()["code"] == "commit-01"

        # 2. Route raising after flush must roll back cleanly via session_scope.
        failed = await client.post(
            "/api/v1/_it-session-items-fail",
            json={"group_name": "core", "code": "should-rollback", "score": 99},
            headers={"X-Request-ID": "req-rollback-422"},
        )
        assert failed.status_code == 422
        assert failed.json()["request_id"] == "req-rollback-422"
        assert failed.json()["error"]["code"] == "validation_error"

        # 3. Subsequent request sees only the committed record; pool stays healthy.
        listed = await client.get("/api/v1/_it-session-items")
        assert listed.status_code == 200
        assert listed.json() == {"total": 1, "codes": ["commit-01"]}


async def test_fastapi_uow_and_repository_commit_rollback_and_integrity_error_sqlite(
    sqlite_database_url: str,
    open_integration_app: Callable[..., Any],
) -> None:
    it_base, record_model, repo_cls = _build_record_model(table_name="p17_uow_records")

    def _configure(app: FastAPI) -> None:
        it_base.metadata.create_all(app.state.db_manager.get_engine())

        @app.post("/api/v1/_it-uow-items", status_code=201)
        def _create_uow_item(
            payload: _ItemPayload,
            commit: bool = True,
            db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
        ) -> dict[str, Any]:
            with create_unit_of_work(db_manager) as uow:
                repo = repo_cls(uow.session)
                try:
                    entity = repo.add(
                        record_model(
                            group_name=payload.group_name,
                            code=payload.code,
                            score=payload.score,
                        ),
                        flush=True,
                    )
                    if commit:
                        uow.commit()
                except IntegrityError as exc:
                    raise NexaError(
                        "Duplicate record code.",
                        error_code="conflict",
                        status_code=409,
                    ) from exc
                return {"id": str(entity.id), "code": entity.code, "committed": commit}

        @app.get("/api/v1/_it-uow-items")
        def _list_uow_items(
            group_name: str | None = None,
            limit: int = 10,
            offset: int = 0,
            db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
        ) -> dict[str, Any]:
            with create_unit_of_work(db_manager) as uow:
                repo = repo_cls(uow.session)
                filters = {"group_name": group_name} if group_name is not None else None
                page = repo.list_page(
                    page=PageRequest(limit=limit, offset=offset),
                    filters=filters,
                )
                return {
                    "total": page.total,
                    "has_more": page.has_more,
                    "codes": [item.code for item in page.items],
                }

    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-UoW-IT",
        env="testing",
        database_url=SecretStr(sqlite_database_url),
    )

    async with open_integration_app(settings=settings, configure_app=_configure) as (_, client):
        # 1. Committed writes persist.
        r1 = await client.post(
            "/api/v1/_it-uow-items",
            json={"group_name": "alpha", "code": "uow-1", "score": 1},
        )
        r2 = await client.post(
            "/api/v1/_it-uow-items",
            json={"group_name": "alpha", "code": "uow-2", "score": 2},
        )
        r3 = await client.post(
            "/api/v1/_it-uow-items",
            json={"group_name": "beta", "code": "uow-3", "score": 3},
        )
        assert r1.status_code == 201 and r2.status_code == 201 and r3.status_code == 201

        # 2. Uncommitted UoW exit rolls back automatically.
        uncommitted = await client.post(
            "/api/v1/_it-uow-items?commit=false",
            json={"group_name": "alpha", "code": "uow-uncommitted", "score": 9},
        )
        assert uncommitted.status_code == 201
        assert uncommitted.json()["committed"] is False

        # 3. Duplicate unique key rolls back and translates cleanly to 409 ConflictError.
        duplicate = await client.post(
            "/api/v1/_it-uow-items",
            json={"group_name": "alpha", "code": "uow-1", "score": 5},
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "conflict"

        # 4. Filtering and pagination reflect only the 3 committed records.
        filtered = await client.get("/api/v1/_it-uow-items?group_name=alpha&limit=1&offset=0")
        assert filtered.status_code == 200
        assert filtered.json()["total"] == 2
        assert filtered.json()["has_more"] is True
        assert len(filtered.json()["codes"]) == 1

        all_items = await client.get("/api/v1/_it-uow-items")
        assert all_items.json()["total"] == 3
        assert set(all_items.json()["codes"]) == {"uow-1", "uow-2", "uow-3"}


async def test_fastapi_db_session_translates_operational_errors_to_503_without_leaking_secrets(
    open_integration_app: Callable[..., Any],
    capture_logs: Callable[[], Any],
) -> None:
    sentinel = "DB_DEP_SENTINEL_PASSWORD_888"
    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-DB-503-IT",
        env="testing",
        database_url=SecretStr(
            f"postgresql+psycopg://nexa:{sentinel}@127.0.0.1:59999/nexa_ai"
        ),
        db_connect_timeout=1,
    )

    def _configure(app: FastAPI) -> None:
        @app.get("/api/v1/_it-db-boom")
        def _query(session: Session = Depends(get_db_session)) -> dict[str, int]:  # noqa: B008
            return {"one": int(session.execute(text("SELECT 1")).scalar_one())}

    async with open_integration_app(settings=settings, configure_app=_configure) as (_, client):
        with capture_logs() as captured:
            resp = await client.get(
                "/api/v1/_it-db-boom",
                headers={"X-Request-ID": "req-db-503"},
            )

        assert resp.status_code == 503
        assert resp.headers["X-Request-ID"] == "req-db-503"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.json()["error"]["code"] == "service_unavailable"
        assert resp.json()["request_id"] == "req-db-503"
        assert sentinel not in resp.text
        assert all(sentinel not in line for line in captured.lines)


async def test_fastapi_uow_repository_end_to_end_on_live_postgres(
    isolated_postgres_schema: tuple[Settings, str],
    open_integration_app: Callable[..., Any],
) -> None:
    live_settings, schema_name = isolated_postgres_schema
    table_name = "p17_pg_records"
    it_base, record_model, repo_cls = _build_record_model(
        table_name=table_name,
        schema=schema_name,
    )

    def _configure(app: FastAPI) -> None:
        engine = app.state.db_manager.get_engine()
        it_base.metadata.create_all(engine)

        @app.post("/api/v1/_it-pg-items", status_code=201)
        def _create_pg_item(
            payload: _ItemPayload,
            commit: bool = True,
            db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
        ) -> dict[str, Any]:
            with create_unit_of_work(db_manager) as uow:
                repo = repo_cls(uow.session)
                try:
                    entity = repo.add(
                        record_model(
                            group_name=payload.group_name,
                            code=payload.code,
                            score=payload.score,
                        ),
                        flush=True,
                    )
                    if commit:
                        uow.commit()
                except IntegrityError as exc:
                    raise NexaError(
                        "Duplicate PostgreSQL record code.",
                        error_code="conflict",
                        status_code=409,
                    ) from exc
                return {
                    "id": str(entity.id),
                    "code": entity.code,
                    "has_tz": entity.created_at.tzinfo is not None,
                }

        @app.get("/api/v1/_it-pg-items")
        def _list_pg_items(
            session: Session = Depends(get_db_session),  # noqa: B008
        ) -> dict[str, Any]:
            repo = repo_cls(session)
            page = repo.list_page(page=PageRequest(limit=10, offset=0))
            return {
                "total": page.total,
                "ids": [str(item.id) for item in page.items],
                "codes": [item.code for item in page.items],
            }

        @app.delete("/api/v1/_it-pg-items/{item_id}")
        def _delete_pg_item(
            item_id: uuid.UUID,
            db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
        ) -> dict[str, bool]:
            with create_unit_of_work(db_manager) as uow:
                repo = repo_cls(uow.session)
                deleted = repo.delete_by_id(item_id)
                uow.commit()
                return {"deleted": deleted}

    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-PG-FastAPI-IT",
        env="testing",
        database_url=live_settings.database_url,
    )

    async with open_integration_app(settings=app_settings, configure_app=_configure) as (
        app,
        client,
    ):
        # Verify the table exists ONLY in the isolated schema and NOT in `public`.
        with app.state.db_manager.get_engine().connect() as conn:
            isolated_count = int(
                conn.execute(
                    text(
                        """
                        SELECT COUNT(*)
                        FROM information_schema.tables
                        WHERE table_schema = :schema_name
                          AND table_name = :table_name
                        """
                    ),
                    {"schema_name": schema_name, "table_name": table_name},
                ).scalar_one()
            )
            public_count = int(
                conn.execute(
                    text(
                        """
                        SELECT COUNT(*)
                        FROM information_schema.tables
                        WHERE table_schema = 'public'
                          AND table_name = :table_name
                        """
                    ),
                    {"table_name": table_name},
                ).scalar_one()
            )
            assert isolated_count == 1
            assert public_count == 0

        # 1. Create and commit via HTTP -> UnitOfWork -> BaseRepository -> PostgreSQL.
        created = await client.post(
            "/api/v1/_it-pg-items",
            json={"group_name": "pg-core", "code": "pg-alpha", "score": 42},
        )
        assert created.status_code == 201
        created_data = created.json()
        created_id = uuid.UUID(created_data["id"])
        assert created_id.version == 4
        assert created_data["has_tz"] is True

        # 2. Uncommitted UoW route rolls back cleanly on PostgreSQL.
        uncommitted = await client.post(
            "/api/v1/_it-pg-items?commit=false",
            json={"group_name": "pg-core", "code": "pg-temp", "score": 0},
        )
        assert uncommitted.status_code == 201

        # 3. Duplicate unique constraint raises IntegrityError -> rollback -> 409 ConflictError.
        duplicate = await client.post(
            "/api/v1/_it-pg-items",
            json={"group_name": "pg-core", "code": "pg-alpha", "score": 99},
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "conflict"

        # 4. Read via request-scoped `get_db_session` sees exactly the 1 committed record.
        listed = await client.get("/api/v1/_it-pg-items")
        assert listed.status_code == 200
        assert listed.json() == {
            "total": 1,
            "ids": [str(created_id)],
            "codes": ["pg-alpha"],
        }

        # 5. Delete via UoW commits cleanly.
        deleted = await client.delete(f"/api/v1/_it-pg-items/{created_id}")
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True}

        after_delete = await client.get("/api/v1/_it-pg-items")
        assert after_delete.json()["total"] == 0
