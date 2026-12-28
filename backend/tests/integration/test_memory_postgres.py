"""PostgreSQL tests for Milestone 8 persistent memory migration & partial unique index."""

from __future__ import annotations

import uuid

import pytest
from alembic import command
from sqlalchemy import text

from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.exceptions import ConflictError
from nexa_ai.core.migrations import build_alembic_config, get_migration_heads
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.memory import MemoryService
from nexa_ai.security.models import User

pytestmark = pytest.mark.integration


def test_memory_postgres_migration_and_partial_unique_index(
    live_postgres_settings: Settings,
) -> None:
    assert live_postgres_settings.database_url is not None
    cfg = build_alembic_config(
        database_url=live_postgres_settings.database_url.get_secret_value(),
    )
    assert get_migration_heads(cfg) == ("f2a3b4c5d6e7",)
    command.upgrade(cfg, "head")

    mgr = create_database_manager(live_postgres_settings)
    sf = mgr.get_session_factory()
    svc = MemoryService(lambda: create_unit_of_work(mgr))
    u1 = uuid.uuid4()
    u2 = uuid.uuid4()
    tag = uuid.uuid4().hex[:8]
    try:
        with sf() as session:
            session.add_all(
                [
                    User(
                        id=u1,
                        email=f"pgmem1_{tag}@example.com",
                        display_name="PG Mem 1",
                        role="user",
                        status="active",
                    ),
                    User(
                        id=u2,
                        email=f"pgmem2_{tag}@example.com",
                        display_name="PG Mem 2",
                        role="user",
                        status="active",
                    ),
                ]
            )
            session.commit()

        # Users can independently hold active memories with the same key
        m1 = svc.create_memory(
            u1,
            category="preference",
            memory_key="pg_style",
            content="Concise answers",
        )
        m2 = svc.create_memory(
            u2,
            category="preference",
            memory_key="pg_style",
            content="Detailed explanations",
        )
        assert m1.item.owner_id != m2.item.owner_id

        # Conflict check + overwrite superseding works under PostgreSQL partial unique index
        with pytest.raises(ConflictError):
            svc.create_memory(
                u1,
                category="preference",
                memory_key="pg_style",
                content="Bullet format",
            )
        m1_over = svc.create_memory(
            u1,
            category="preference",
            memory_key="pg_style",
            content="Bullet format",
            overwrite_existing=True,
        )
        assert m1_over.superseded_id == m1.item.id
        assert len(svc.list_memories(u1)) == 1
        assert len(svc.list_memories(u2)) == 1
    finally:
        with sf() as session:
            session.execute(text("DELETE FROM users WHERE id IN (:u1, :u2)"), {"u1": u1, "u2": u2})
            session.commit()
        mgr.dispose()
