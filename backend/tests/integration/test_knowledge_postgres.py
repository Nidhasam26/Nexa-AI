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
from nexa_ai.knowledge.graph import (
    GraphPathQuery,
    GraphTraversalQuery,
    KnowledgeGraphService,
)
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


def test_knowledge_graph_sql_endpoint_filtering_on_live_postgres(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()
    tag = uuid.uuid4().hex[:10]
    uid_a = uuid.uuid4()
    uid_b = uuid.uuid4()
    sys_entity_ids: list[uuid.UUID] = []
    sys_rel_ids: list[uuid.UUID] = []
    sys_src_ids: list[uuid.UUID] = []

    try:
        session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
        with session_factory() as session:
            session.add_all(
                [
                    User(
                        id=uid_a,
                        email=f"kb_graph_a_{tag}@example.com",
                        display_name="KB Graph A",
                        role="user",
                        status="active",
                    ),
                    User(
                        id=uid_b,
                        email=f"kb_graph_b_{tag}@example.com",
                        display_name="KB Graph B",
                        role="user",
                        status="active",
                    ),
                ]
            )
            session.commit()

        def _uow() -> UnitOfWork:
            return UnitOfWork(session_factory)

        svc = KnowledgeService(_uow)
        graph_svc = KnowledgeGraphService(_uow)

        rel_a = svc.create_relation(
            slug=f"pg-rel-a-{tag}",
            name=f"PG Rel A {tag}",
            scope="user",
            actor_user_id=uid_a,
        )
        src_a = svc.create_source(
            title=f"PG Src A {tag}",
            source_type="manual",
            scope="user",
            actor_user_id=uid_a,
        )
        root = svc.create_entity(
            slug=f"pg-root-{tag}",
            name=f"PG Root {tag}",
            entity_type="concept",
            scope="user",
            actor_user_id=uid_a,
        )
        del_n1 = svc.create_entity(
            slug=f"pg-del-1-{tag}",
            name=f"PG Deleted 1 {tag}",
            entity_type="concept",
            scope="user",
            actor_user_id=uid_a,
        )
        del_n2 = svc.create_entity(
            slug=f"pg-del-2-{tag}",
            name=f"PG Deleted 2 {tag}",
            entity_type="concept",
            scope="user",
            actor_user_id=uid_a,
        )
        act_n1 = svc.create_entity(
            slug=f"pg-act-1-{tag}",
            name=f"PG Active 1 {tag}",
            entity_type="concept",
            scope="user",
            actor_user_id=uid_a,
        )

        svc.create_fact(
            subject_entity_id=root.id,
            relation_id=rel_a.id,
            object_entity_id=del_n1.id,
            evidence=[EvidenceInput(source_id=src_a.id, locator="d1")],
            scope="user",
            actor_user_id=uid_a,
        )
        svc.create_fact(
            subject_entity_id=root.id,
            relation_id=rel_a.id,
            object_entity_id=del_n2.id,
            evidence=[EvidenceInput(source_id=src_a.id, locator="d2")],
            scope="user",
            actor_user_id=uid_a,
        )
        f_act1 = svc.create_fact(
            subject_entity_id=root.id,
            relation_id=rel_a.id,
            object_entity_id=act_n1.id,
            evidence=[EvidenceInput(source_id=src_a.id, locator="a1")],
            scope="user",
            actor_user_id=uid_a,
        )

        # Soft-delete the two earlier neighbors so their active facts remain in the DB
        # ahead of f_act1 in (created_at, id) order.
        svc.delete_entity(del_n1.id, expected_version=del_n1.version, actor_user_id=uid_a)
        svc.delete_entity(del_n2.id, expected_version=del_n2.version, actor_user_id=uid_a)

        # 1. With max_edges=1, SQL endpoint filtering skips deleted neighbors before LIMIT.
        sub_one = graph_svc.traverse_subgraph(
            GraphTraversalQuery(root_entity_id=root.id, max_depth=1, max_edges=1),
            actor_user_id=uid_a,
        )
        assert [e.id for e in sub_one.edges] == [f_act1.id]
        assert {n.id for n in sub_one.nodes} == {root.id, act_n1.id}
        assert sub_one.truncated is False

        path_one = graph_svc.find_shortest_path(
            GraphPathQuery(
                source_entity_id=root.id,
                target_entity_id=act_n1.id,
                max_depth=2,
                max_edges=1,
            ),
            actor_user_id=uid_a,
        )
        assert path_one.found is True
        assert path_one.truncated is False
        assert [e.id for e in path_one.path] == [f_act1.id]

        # 2. Adding a second active neighbor causes genuine edge_limit truncation at max_edges=1.
        act_n2 = svc.create_entity(
            slug=f"pg-act-2-{tag}",
            name=f"PG Active 2 {tag}",
            entity_type="concept",
            scope="user",
            actor_user_id=uid_a,
        )
        svc.create_fact(
            subject_entity_id=root.id,
            relation_id=rel_a.id,
            object_entity_id=act_n2.id,
            evidence=[EvidenceInput(source_id=src_a.id, locator="a2")],
            scope="user",
            actor_user_id=uid_a,
        )
        sub_trunc = graph_svc.traverse_subgraph(
            GraphTraversalQuery(root_entity_id=root.id, max_depth=1, max_edges=1),
            actor_user_id=uid_a,
        )
        assert [e.id for e in sub_trunc.edges] == [f_act1.id]
        assert sub_trunc.truncated is True

        path_trunc = graph_svc.find_shortest_path(
            GraphPathQuery(
                source_entity_id=root.id,
                target_entity_id=act_n2.id,
                max_depth=2,
                max_edges=1,
            ),
            actor_user_id=uid_a,
        )
        assert path_trunc.found is False
        assert path_trunc.truncated is True

        # 3. Literal-object facts (object_entity_id IS NULL) are preserved by the outer join.
        f_lit = svc.create_fact(
            subject_entity_id=act_n1.id,
            relation_id=rel_a.id,
            object_value="literal-preserved",
            object_datatype="string",
            evidence=[EvidenceInput(source_id=src_a.id, locator="lit")],
            scope="user",
            actor_user_id=uid_a,
        )
        lit_sub = graph_svc.traverse_subgraph(
            GraphTraversalQuery(root_entity_id=act_n1.id, direction="outgoing", max_depth=1),
            actor_user_id=uid_a,
        )
        assert [e.id for e in lit_sub.literal_facts] == [f_lit.id]
        assert lit_sub.literal_facts[0].object_value == "literal-preserved"

        # 4. Shared system entities do not expose another user's private subgraph or consume budget.
        sys_rel = svc.create_relation(
            slug=f"pg-sys-rel-{tag}",
            name=f"PG Sys Rel {tag}",
            scope="system",
            is_admin=True,
        )
        sys_src = svc.create_source(
            title=f"PG Sys Src {tag}",
            source_type="manual",
            scope="system",
            is_admin=True,
        )
        sys_hub = svc.create_entity(
            slug=f"pg-sys-hub-{tag}",
            name=f"PG Sys Hub {tag}",
            entity_type="concept",
            scope="system",
            is_admin=True,
        )
        sys_leaf = svc.create_entity(
            slug=f"pg-sys-leaf-{tag}",
            name=f"PG Sys Leaf {tag}",
            entity_type="concept",
            scope="system",
            is_admin=True,
        )
        sys_rel_ids.append(sys_rel.id)
        sys_src_ids.append(sys_src.id)
        sys_entity_ids.extend([sys_hub.id, sys_leaf.id])

        rel_b = svc.create_relation(
            slug=f"pg-rel-b-{tag}",
            name=f"PG Rel B {tag}",
            scope="user",
            actor_user_id=uid_b,
        )
        src_b = svc.create_source(
            title=f"PG Src B {tag}",
            source_type="manual",
            scope="user",
            actor_user_id=uid_b,
        )
        priv_b = svc.create_entity(
            slug=f"pg-priv-b-{tag}",
            name=f"PG Priv B {tag}",
            entity_type="concept",
            scope="user",
            actor_user_id=uid_b,
        )
        svc.create_fact(
            subject_entity_id=sys_hub.id,
            relation_id=rel_b.id,
            object_entity_id=priv_b.id,
            evidence=[EvidenceInput(source_id=src_b.id, locator="priv-b")],
            scope="user",
            actor_user_id=uid_b,
        )
        f_sys = svc.create_fact(
            subject_entity_id=sys_hub.id,
            relation_id=sys_rel.id,
            object_entity_id=sys_leaf.id,
            evidence=[EvidenceInput(source_id=sys_src.id, locator="sys-leaf")],
            scope="system",
            is_admin=True,
        )

        # User A with max_edges=1 sees only the system edge, never User B's earlier private edge.
        hub_for_a = graph_svc.traverse_subgraph(
            GraphTraversalQuery(root_entity_id=sys_hub.id, max_depth=1, max_edges=1),
            actor_user_id=uid_a,
        )
        assert [e.id for e in hub_for_a.edges] == [f_sys.id]
        assert {n.id for n in hub_for_a.nodes} == {sys_hub.id, sys_leaf.id}
        assert hub_for_a.truncated is False
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM knowledge_facts WHERE owner_id IN (:ua, :ub)"),
                {"ua": uid_a, "ub": uid_b},
            )
            if sys_entity_ids:
                conn.execute(
                    text(
                        "DELETE FROM knowledge_facts WHERE subject_entity_id = ANY(:eids) "
                        "OR object_entity_id = ANY(:eids)"
                    ),
                    {"eids": sys_entity_ids},
                )
            conn.execute(
                text("DELETE FROM knowledge_relations WHERE owner_id IN (:ua, :ub)"),
                {"ua": uid_a, "ub": uid_b},
            )
            if sys_rel_ids:
                conn.execute(
                    text("DELETE FROM knowledge_relations WHERE id = ANY(:rids)"),
                    {"rids": sys_rel_ids},
                )
            conn.execute(
                text("DELETE FROM knowledge_entities WHERE owner_id IN (:ua, :ub)"),
                {"ua": uid_a, "ub": uid_b},
            )
            if sys_entity_ids:
                conn.execute(
                    text("DELETE FROM knowledge_entities WHERE id = ANY(:eids)"),
                    {"eids": sys_entity_ids},
                )
            conn.execute(
                text("DELETE FROM knowledge_sources WHERE owner_id IN (:ua, :ub)"),
                {"ua": uid_a, "ub": uid_b},
            )
            if sys_src_ids:
                conn.execute(
                    text("DELETE FROM knowledge_sources WHERE id = ANY(:sids)"),
                    {"sids": sys_src_ids},
                )
            conn.execute(
                text("DELETE FROM users WHERE id IN (:ua, :ub)"),
                {"ua": uid_a, "ub": uid_b},
            )
        manager.dispose()
