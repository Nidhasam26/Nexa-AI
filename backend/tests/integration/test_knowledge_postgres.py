"""Live PostgreSQL integration tests for Phase 4.0a knowledge base, constraints, and concurrency."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.exceptions import ConflictError, ValidationError
from nexa_ai.core.migrations import build_alembic_config, get_migration_heads
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.contracts import EvidenceInput
from nexa_ai.knowledge.models import KnowledgeEntity
from nexa_ai.knowledge.services import KnowledgeService
from nexa_ai.security.models import User

pytestmark = pytest.mark.integration

_PREVIOUS_REVISION = "4903dcfd6486"
_CURRENT_KNOWLEDGE_REVISION = "a7b8c9d0e1f2"


def test_knowledge_schema_constraints_and_jsonb_on_live_postgres(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()
    tag = uuid.uuid4().hex[:10]
    created_user_ids: list[uuid.UUID] = []

    try:
        with engine.connect() as conn:
            col_types = {
                (r[0], r[1]): r[2]
                for r in conn.execute(
                    text(
                        """
                        SELECT table_name, column_name, data_type
                        FROM information_schema.columns
                        WHERE table_schema = 'public'
                          AND table_name LIKE 'knowledge_%'
                        """
                    )
                ).fetchall()
            }
            assert col_types[("knowledge_entities", "metadata")] == "jsonb"
            assert col_types[("knowledge_entities", "aliases")] == "jsonb"
            assert col_types[("knowledge_facts", "metadata")] == "jsonb"

        session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
        uid = uuid.uuid4()
        created_user_ids.append(uid)
        with session_factory() as session:
            session.add(
                User(
                    id=uid,
                    email=f"kb_{tag}@example.com",
                    display_name="KB PG User",
                    role="user",
                    status="active",
                )
            )
            session.commit()

        # Verify CHECK constraint: scope='system' cannot have owner_id.
        with session_factory() as session:
            session.add(
                KnowledgeEntity(
                    slug=f"bad-sys-{tag}",
                    name="Bad Sys",
                    entity_type="concept",
                    scope="system",
                    owner_id=uid,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # Verify partial unique index for active/archived user slugs.
        with session_factory() as session:
            session.add(
                KnowledgeEntity(
                    slug=f"dup-{tag}",
                    name="First",
                    entity_type="concept",
                    scope="user",
                    owner_id=uid,
                )
            )
            session.commit()

        with session_factory() as session:
            session.add(
                KnowledgeEntity(
                    slug=f"dup-{tag}",
                    name="Second",
                    entity_type="concept",
                    scope="user",
                    owner_id=uid,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
    finally:
        if created_user_ids:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "DELETE FROM knowledge_entities WHERE owner_id = ANY(:uids)"
                    ),
                    {"uids": created_user_ids},
                )
                conn.execute(
                    text("DELETE FROM users WHERE id = ANY(:uids)"),
                    {"uids": created_user_ids},
                )
        manager.dispose()


def test_knowledge_concurrent_version_conflict_and_cycle_serialization_on_postgres(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()
    session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    tag = uuid.uuid4().hex[:10]
    uid = uuid.uuid4()

    try:
        with session_factory() as session:
            session.add(
                User(
                    id=uid,
                    email=f"kb_conc_{tag}@example.com",
                    display_name="KB Concurrency User",
                    role="user",
                    status="active",
                )
            )
            session.commit()

        svc = KnowledgeService(lambda: UnitOfWork(session_factory=session_factory))
        a = svc.create_entity(
            slug=f"a-{tag}",
            name="A",
            entity_type="concept",
            scope="user",
            actor_user_id=uid,
        )
        b = svc.create_entity(
            slug=f"b-{tag}",
            name="B",
            entity_type="concept",
            scope="user",
            actor_user_id=uid,
        )
        rel_acyclic = svc.create_relation(
            slug=f"acyclic-{tag}",
            name="Acyclic",
            allows_cycles=False,
            scope="user",
            actor_user_id=uid,
        )
        rel_func = svc.create_relation(
            slug=f"func-{tag}",
            name="Functional",
            is_functional=True,
            scope="user",
            actor_user_id=uid,
        )
        src = svc.create_source(
            source_type="manual",
            title=f"Src {tag}",
            scope="user",
            actor_user_id=uid,
        )

        fact = svc.create_fact(
            subject_entity_id=a.id,
            relation_id=rel_func.id,
            object_value="Initial",
            object_datatype="string",
            evidence=[EvidenceInput(source_id=src.id, locator="init")],
            scope="user",
            actor_user_id=uid,
        )

        # 1. Concurrent optimistic version updates: exactly one succeeds, one raises ConflictError.
        barrier_v = threading.Barrier(2)

        def _update_conf(conf: float) -> str:
            barrier_v.wait(timeout=5)
            try:
                svc.update_fact(
                    fact.id,
                    expected_version=1,
                    confidence=conf,
                    actor_user_id=uid,
                )
                return "ok"
            except ConflictError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            res_v = list(pool.map(_update_conf, [0.8, 0.9]))
        assert sorted(res_v) == ["conflict", "ok"]

        # 2. Concurrent opposite-direction edge creation on allows_cycles=False:
        #    A -> B and B -> A simultaneously: exactly one succeeds, one raises ValidationError.
        barrier_c = threading.Barrier(2)

        def _create_edge(pair: tuple[uuid.UUID, uuid.UUID, str]) -> str:
            s_id, o_id, loc = pair
            barrier_c.wait(timeout=5)
            try:
                svc.create_fact(
                    subject_entity_id=s_id,
                    relation_id=rel_acyclic.id,
                    object_entity_id=o_id,
                    evidence=[EvidenceInput(source_id=src.id, locator=loc)],
                    scope="user",
                    actor_user_id=uid,
                )
                return "ok"
            except ValidationError:
                return "cycle"

        with ThreadPoolExecutor(max_workers=2) as pool:
            res_c = list(pool.map(_create_edge, [(a.id, b.id, "e1"), (b.id, a.id, "e2")]))
        assert sorted(res_c) == ["cycle", "ok"]
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM knowledge_facts WHERE owner_id = :uid"), {"uid": uid})
            conn.execute(
                text("DELETE FROM knowledge_relations WHERE owner_id = :uid"),
                {"uid": uid},
            )
            conn.execute(text("DELETE FROM knowledge_entities WHERE owner_id = :uid"), {"uid": uid})
            conn.execute(text("DELETE FROM knowledge_sources WHERE owner_id = :uid"), {"uid": uid})
            conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
        manager.dispose()


def test_knowledge_alembic_downgrade_and_upgrade_roundtrip(
    live_postgres_settings: Settings,
) -> None:
    assert live_postgres_settings.database_url is not None
    cfg = build_alembic_config(
        database_url=live_postgres_settings.database_url.get_secret_value()
    )
    assert get_migration_heads(cfg) == (_CURRENT_KNOWLEDGE_REVISION,)
    try:
        command.downgrade(cfg, _PREVIOUS_REVISION)
        command.upgrade(cfg, _CURRENT_KNOWLEDGE_REVISION)
    except Exception:
        command.upgrade(cfg, "head")
        raise
