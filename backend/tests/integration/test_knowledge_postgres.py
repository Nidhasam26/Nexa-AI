"""Live PostgreSQL integration tests for Phase 4.0a knowledge base, constraints, and concurrency."""

from __future__ import annotations

import hashlib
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
from nexa_ai.core.exceptions import ConflictError, NotFoundError, ValidationError
from nexa_ai.core.migrations import build_alembic_config, get_migration_heads
from nexa_ai.core.orm import utc_now
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.acquisition import (
    DocumentIngestionInput,
    EntityDraft,
    FactDraft,
    KnowledgeAcquisitionService,
    RelationDraft,
    SemanticIndexingPolicy,
    StructuredBundleInput,
)
from nexa_ai.knowledge.contracts import EvidenceInput
from nexa_ai.knowledge.graph import (
    GraphPathQuery,
    GraphTraversalQuery,
    KnowledgeGraphService,
)
from nexa_ai.knowledge.models import (
    KnowledgeEntity,
    KnowledgeSemanticOutbox,
    KnowledgeSource,
)
from nexa_ai.knowledge.repositories import KnowledgeSemanticOutboxRepository
from nexa_ai.knowledge.services import KnowledgeService
from nexa_ai.security.models import User

pytestmark = pytest.mark.integration

_PREVIOUS_REVISION = "b8c9d0e1f2a3"
_CURRENT_KNOWLEDGE_REVISION = "c9d0e1f2a3b4"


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


def test_knowledge_acquisition_atomic_idempotent_concurrent_and_segments_on_postgres(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()
    tag = uuid.uuid4().hex[:10]
    uid_a = uuid.uuid4()
    uid_b = uuid.uuid4()
    sys_src_ids: list[uuid.UUID] = []

    try:
        session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
        with session_factory() as session:
            session.add_all(
                [
                    User(
                        id=uid_a,
                        email=f"acq_pg_a_{tag}@example.com",
                        display_name="Acq PG A",
                        role="user",
                        status="active",
                    ),
                    User(
                        id=uid_b,
                        email=f"acq_pg_b_{tag}@example.com",
                        display_name="Acq PG B",
                        role="user",
                        status="active",
                    ),
                ]
            )
            session.commit()

        def _uow() -> UnitOfWork:
            return UnitOfWork(session_factory)

        acq_svc = KnowledgeAcquisitionService(_uow)

        # 1. Atomic ingestion + fact deduplication across two distinct sources.
        csv1 = (
            "subject_slug,relation_slug,object_slug,locator,excerpt\n"
            f"pg-sub-{tag},pg-rel-{tag},pg-obj-{tag},row-1,First evidence\n"
        )
        csv2 = (
            "subject_slug,relation_slug,object_slug,locator,excerpt\n"
            f"pg-sub-{tag},pg-rel-{tag},pg-obj-{tag},row-2,Second evidence\n"
        )
        r1 = acq_svc.ingest_csv(title=f"CSV1 {tag}", raw_csv=csv1, actor_user_id=uid_a)
        r2 = acq_svc.ingest_csv(title=f"CSV2 {tag}", raw_csv=csv2, actor_user_id=uid_a)
        assert r1.facts_created == 1
        assert r2.facts_created == 0
        assert r2.facts_deduplicated == 1
        assert r2.facts[0].id == r1.facts[0].id
        assert len(r2.facts[0].evidence) == 2

        # 2. Full rollback on mid-batch failure (zero orphaned sources or entities).
        bad = StructuredBundleInput(
            title=f"Rollback {tag}",
            entities=(EntityDraft(slug=f"pg-orphan-{tag}", name="PG Orphan"),),
            facts=(
                FactDraft(
                    subject_slug=f"pg-orphan-{tag}",
                    relation_slug="missing-relation",
                    object_value="x",
                    object_datatype="string",
                ),
            ),
        )
        with pytest.raises(NotFoundError):
            acq_svc.ingest_structured(bad, actor_user_id=uid_a)
        with session_factory() as session:
            assert (
                session.query(KnowledgeSource)
                .filter(KnowledgeSource.title == f"Rollback {tag}")
                .count()
                == 0
            )
            assert (
                session.query(KnowledgeEntity)
                .filter(KnowledgeEntity.slug == f"pg-orphan-{tag}")
                .count()
                == 0
            )

        # 3. Concurrent identical source ingestion serializes cleanly with one source.
        barrier = threading.Barrier(2)
        doc_text = f"# Title {tag}\n\nConcurrent body {tag}.\n"

        def _ingest_concurrent(_idx: int) -> tuple[uuid.UUID, bool]:
            barrier.wait(timeout=5)
            res = acq_svc.ingest_document(
                DocumentIngestionInput(
                    title=f"Concurrent Doc {tag}",
                    format="markdown",
                    content=doc_text,
                ),
                actor_user_id=uid_a,
            )
            return res.source.id, res.deduplicated

        with ThreadPoolExecutor(max_workers=2) as pool:
            conc_results = list(pool.map(_ingest_concurrent, [0, 1]))
        assert conc_results[0][0] == conc_results[1][0]
        assert sorted(d for _, d in conc_results) == [False, True]

        # 4. Identical content across User B and System scope are isolated.
        res_b = acq_svc.ingest_document(
            DocumentIngestionInput(title=f"Doc B {tag}", format="markdown", content=doc_text),
            actor_user_id=uid_b,
        )
        res_sys = acq_svc.ingest_document(
            DocumentIngestionInput(title=f"Doc Sys {tag}", format="markdown", content=doc_text),
            scope="system",
            is_admin=True,
        )
        sys_src_ids.append(res_sys.source.id)
        assert len({conc_results[0][0], res_b.source.id, res_sys.source.id}) == 3
        assert len(acq_svc.list_document_segments(res_b.source.id, actor_user_id=uid_b)) == 2

        # 5. Archived and soft-deleted sources hide segments and do NOT block new active sources.
        with session_factory() as session:
            src_b = session.get(KnowledgeSource, res_b.source.id)
            assert src_b is not None
            src_b.status = "archived"
            session.commit()
        with pytest.raises(NotFoundError):
            acq_svc.list_document_segments(res_b.source.id, actor_user_id=uid_b)
        re_b_arch = acq_svc.ingest_document(
            DocumentIngestionInput(title=f"Doc B Arch {tag}", format="markdown", content=doc_text),
            actor_user_id=uid_b,
        )
        assert re_b_arch.deduplicated is False
        assert re_b_arch.source.id != res_b.source.id

        with session_factory() as session:
            src_b2 = session.get(KnowledgeSource, re_b_arch.source.id)
            assert src_b2 is not None
            src_b2.status = "deleted"
            src_b2.deleted_at = utc_now()
            session.commit()
        with pytest.raises(NotFoundError):
            acq_svc.list_document_segments(re_b_arch.source.id, actor_user_id=uid_b)
        re_b = acq_svc.ingest_document(
            DocumentIngestionInput(title=f"Doc B Re {tag}", format="markdown", content=doc_text),
            actor_user_id=uid_b,
        )
        assert re_b.deduplicated is False
        assert re_b.source.id != re_b_arch.source.id

        # 6. Partial unique indexes enforce active uniqueness for user & system, allow NULL hashes.
        dup_hash = re_b.source.content_hash
        assert dup_hash is not None
        with session_factory() as session:
            session.add(
                KnowledgeSource(
                    source_type="document",
                    title=f"Dup User Active {tag}",
                    content_hash=dup_hash,
                    scope="user",
                    owner_id=uid_b,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            session.add(
                KnowledgeSource(
                    source_type="document",
                    title=f"Dup Sys Active {tag}",
                    content_hash=dup_hash,
                    scope="system",
                    owner_id=None,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # NULL content_hash remains unconstrained for active sources.
            session.add_all(
                [
                    KnowledgeSource(
                        source_type="manual",
                        title=f"Null Hash 1 {tag}",
                        content_hash=None,
                        scope="user",
                        owner_id=uid_b,
                    ),
                    KnowledgeSource(
                        source_type="manual",
                        title=f"Null Hash 2 {tag}",
                        content_hash=None,
                        scope="user",
                        owner_id=uid_b,
                    ),
                ]
            )
            session.commit()
        # 7. Concurrent multi-fact batches with reversed entity order and distinct hashes
        #    complete without deadlock, and concurrent same-slug creation serializes cleanly.
        ent_x = f"pg-deadlock-x-{tag}"
        ent_y = f"pg-deadlock-y-{tag}"
        rel_dl = f"pg-deadlock-rel-{tag}"
        b1 = StructuredBundleInput(
            title=f"Deadlock Batch 1 {tag}",
            content_hash=hashlib.sha256(f"dl-1-{tag}".encode()).hexdigest(),
            entities=(
                EntityDraft(slug=ent_x, name="Entity X"),
                EntityDraft(slug=ent_y, name="Entity Y"),
            ),
            relations=(RelationDraft(slug=rel_dl, name="Deadlock Rel"),),
            facts=(
                FactDraft(
                    subject_slug=ent_x,
                    relation_slug=rel_dl,
                    object_value="val-x-1",
                    object_datatype="string",
                    locator="dl-1-x",
                ),
                FactDraft(
                    subject_slug=ent_y,
                    relation_slug=rel_dl,
                    object_value="val-y-1",
                    object_datatype="string",
                    locator="dl-1-y",
                ),
            ),
        )
        b2 = StructuredBundleInput(
            title=f"Deadlock Batch 2 {tag}",
            content_hash=hashlib.sha256(f"dl-2-{tag}".encode()).hexdigest(),
            entities=(
                EntityDraft(slug=ent_y, name="Entity Y"),
                EntityDraft(slug=ent_x, name="Entity X"),
            ),
            relations=(RelationDraft(slug=rel_dl, name="Deadlock Rel"),),
            facts=(
                FactDraft(
                    subject_slug=ent_y,
                    relation_slug=rel_dl,
                    object_value="val-y-2",
                    object_datatype="string",
                    locator="dl-2-y",
                ),
                FactDraft(
                    subject_slug=ent_x,
                    relation_slug=rel_dl,
                    object_value="val-x-2",
                    object_datatype="string",
                    locator="dl-2-x",
                ),
            ),
        )
        dl_barrier = threading.Barrier(2)

        def _run_batch(bundle: StructuredBundleInput) -> int:
            dl_barrier.wait(timeout=5)
            res = acq_svc.ingest_structured(bundle, actor_user_id=uid_a)
            return res.facts_created

        with ThreadPoolExecutor(max_workers=2) as pool:
            dl_counts = list(pool.map(_run_batch, [b1, b2]))
        assert dl_counts == [2, 2]

        # 8. Interleave KnowledgeAcquisitionService.ingest_structured and
        #    KnowledgeService.create_fact concurrently on overlapping entities/relations.
        kb_svc = KnowledgeService(_uow)
        ov_ent_1 = kb_svc.create_entity(
            slug=f"pg-ov-1-{tag}",
            name="Overlap 1",
            entity_type="concept",
            scope="user",
            actor_user_id=uid_a,
        )
        ov_ent_2 = kb_svc.create_entity(
            slug=f"pg-ov-2-{tag}",
            name="Overlap 2",
            entity_type="concept",
            scope="user",
            actor_user_id=uid_a,
        )
        ov_rel = kb_svc.create_relation(
            slug=f"pg-ov-rel-{tag}",
            name="Overlap Rel",
            scope="user",
            actor_user_id=uid_a,
        )
        ov_src = kb_svc.create_source(
            title=f"Overlap Manual Src {tag}",
            source_type="manual",
            scope="user",
            actor_user_id=uid_a,
        )
        ov_bundle = StructuredBundleInput(
            title=f"Overlap Acq Bundle {tag}",
            content_hash=hashlib.sha256(f"ov-acq-{tag}".encode()).hexdigest(),
            facts=(
                FactDraft(
                    subject_slug=ov_ent_1.slug,
                    relation_slug=ov_rel.slug,
                    object_slug=ov_ent_2.slug,
                    locator="ov-acq-1",
                ),
                FactDraft(
                    subject_slug=ov_ent_2.slug,
                    relation_slug=ov_rel.slug,
                    object_value="ov-lit-2",
                    object_datatype="string",
                    locator="ov-acq-2",
                ),
            ),
        )
        ov_barrier = threading.Barrier(2)

        def _run_acq() -> int:
            ov_barrier.wait(timeout=5)
            return acq_svc.ingest_structured(ov_bundle, actor_user_id=uid_a).facts_created

        def _run_create_fact() -> uuid.UUID:
            ov_barrier.wait(timeout=5)
            return kb_svc.create_fact(
                subject_entity_id=ov_ent_2.id,
                relation_id=ov_rel.id,
                object_entity_id=ov_ent_1.id,
                evidence=[EvidenceInput(source_id=ov_src.id, locator="ov-kb-1")],
                scope="user",
                actor_user_id=uid_a,
            ).id

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_acq = pool.submit(_run_acq)
            fut_kb = pool.submit(_run_create_fact)
            assert fut_acq.result(timeout=10) == 2
            created_kb_id = fut_kb.result(timeout=10)
            assert created_kb_id is not None
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM knowledge_facts WHERE owner_id IN (:ua, :ub)"),
                {"ua": uid_a, "ub": uid_b},
            )
            conn.execute(
                text("DELETE FROM knowledge_relations WHERE owner_id IN (:ua, :ub)"),
                {"ua": uid_a, "ub": uid_b},
            )
            conn.execute(
                text("DELETE FROM knowledge_entities WHERE owner_id IN (:ua, :ub)"),
                {"ua": uid_a, "ub": uid_b},
            )
            conn.execute(
                text("DELETE FROM knowledge_document_segments WHERE owner_id IN (:ua, :ub)"),
                {"ua": uid_a, "ub": uid_b},
            )
            conn.execute(
                text("DELETE FROM knowledge_sources WHERE owner_id IN (:ua, :ub)"),
                {"ua": uid_a, "ub": uid_b},
            )
            if sys_src_ids:
                conn.execute(
                    text("DELETE FROM knowledge_document_segments WHERE source_id = ANY(:sids)"),
                    {"sids": sys_src_ids},
                )
                conn.execute(
                    text("DELETE FROM knowledge_sources WHERE id = ANY(:sids)"),
                    {"sids": sys_src_ids},
                )
            conn.execute(
                text("DELETE FROM users WHERE id IN (:ua, :ub)"),
                {"ua": uid_a, "ub": uid_b},
            )
        manager.dispose()


def test_knowledge_semantic_outbox_atomic_lifecycle_and_constraints_on_postgres(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()
    tag = uuid.uuid4().hex[:10]
    uid = uuid.uuid4()

    try:
        session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
        with session_factory() as session:
            session.add(
                User(
                    id=uid,
                    email=f"outbox_pg_{tag}@example.com",
                    display_name="Outbox PG",
                    role="user",
                    status="active",
                )
            )
            session.commit()

        def _uow() -> UnitOfWork:
            return UnitOfWork(session_factory)

        policy = SemanticIndexingPolicy(
            enabled=True,
            embedding_model="nexa-mock-embed-v1",
            embedding_dimensions=64,
        )
        acq_svc = KnowledgeAcquisitionService(_uow, indexing_policy=policy)
        kb_svc = KnowledgeService(_uow)

        # 1. Atomic ingestion commits source, segments, and pending outbox upsert job.
        res = acq_svc.ingest_document(
            DocumentIngestionInput(
                title=f"Outbox Doc {tag}",
                format="markdown",
                content=f"# Heading {tag}\n\nBody paragraph {tag}.",
            ),
            actor_user_id=uid,
        )
        assert res.segments_created == 2

        with session_factory() as session:
            outbox = KnowledgeSemanticOutboxRepository(session)
            jobs = outbox.list_for_source(res.source.id)
            assert len(jobs) == 1
            upsert_job = jobs[0]
            assert upsert_job.operation == "upsert"
            assert upsert_job.status == "pending"
            assert len(upsert_job.point_ids_json) == 2

            # 2. Partial unique index blocks duplicate pending jobs for same target.
            session.add(
                KnowledgeSemanticOutbox(
                    operation="upsert",
                    source_id=res.source.id,
                    scope="user",
                    owner_id=uid,
                    embedding_model="nexa-mock-embed-v1",
                    embedding_dimensions=64,
                    collection_name=upsert_job.collection_name,
                    status="pending",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # 3. After completion, a new pending job for re-indexing is permitted.
            outbox.mark_completed(upsert_job.id)
            session.commit()

            re_job, created = outbox.enqueue(
                operation="upsert",
                source_id=res.source.id,
                scope="user",
                owner_id=uid,
                embedding_model="other-embed-v2",
                embedding_dimensions=128,
                collection_name="nexa_segments_other_embed_v2_128d",
                point_ids=[seg.id for seg in res.segments],
            )
            assert created is True
            session.commit()

        # 4. Archival supersedes pending upsert and enqueues delete jobs for both collections.
        kb_svc.archive_source(res.source.id, actor_user_id=uid)
        with session_factory() as session:
            outbox = KnowledgeSemanticOutboxRepository(session)
            all_jobs = outbox.list_for_source(res.source.id)
            sup = [j for j in all_jobs if j.id == re_job.id][0]
            assert sup.status == "completed"
            assert sup.last_error_code == "superseded"
            deletes = [j for j in all_jobs if j.operation == "delete"]
            assert {j.collection_name for j in deletes} == {
                "nexa_segments_nexa_mock_embed_v1_64d",
                "nexa_segments_other_embed_v2_128d",
            }

            # 5. Hard-deleting the source preserves pending delete jobs and point_ids.
            src_orm = session.get(KnowledgeSource, res.source.id)
            assert src_orm is not None
            session.delete(src_orm)
            session.commit()

            remaining = outbox.list_for_source(res.source.id, status="pending")
            assert len(remaining) == 2
            assert all(len(j.point_ids_json) == 2 for j in remaining)

        # 6. Concurrent outbox.enqueue for the same pending target deduplicates via savepoint.
        conc_src_id = uuid.uuid4()
        p_a = uuid.uuid4()
        p_b = uuid.uuid4()
        conc_barrier = threading.Barrier(2)

        def _concurrent_enqueue(pid: uuid.UUID) -> tuple[uuid.UUID, bool]:
            conc_barrier.wait(timeout=5)
            with UnitOfWork(session_factory) as uow:
                repo = KnowledgeSemanticOutboxRepository(uow.session)
                job, was_created = repo.enqueue(
                    operation="delete",
                    source_id=conc_src_id,
                    scope="user",
                    owner_id=uid,
                    embedding_model="nexa-mock-embed-v1",
                    embedding_dimensions=64,
                    collection_name="nexa_segments_conc_64d",
                    point_ids=[pid],
                )
                uow.commit()
                return job.id, was_created

        with ThreadPoolExecutor(max_workers=2) as pool:
            conc_out = list(pool.map(_concurrent_enqueue, [p_a, p_b]))
        assert conc_out[0][0] == conc_out[1][0]
        assert sorted(c for _, c in conc_out) == [False, True]
        with session_factory() as session:
            winner = KnowledgeSemanticOutboxRepository(session).get_by_id(conc_out[0][0])
            assert winner is not None
            assert set(winner.point_ids_json) == {str(p_a), str(p_b)}
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM knowledge_semantic_outbox WHERE owner_id = :uid"),
                {"uid": uid},
            )
            conn.execute(
                text("DELETE FROM knowledge_document_segments WHERE owner_id = :uid"),
                {"uid": uid},
            )
            conn.execute(
                text("DELETE FROM knowledge_sources WHERE owner_id = :uid"),
                {"uid": uid},
            )
            conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
        manager.dispose()


def test_semantic_worker_skip_locked_lease_recovery_and_archive_race_postgres(
    live_postgres_settings: Settings,
) -> None:
    import asyncio
    from collections.abc import Sequence
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import dataclass, field
    from datetime import timedelta
    from types import MappingProxyType
    from typing import Any

    from nexa_ai.core.exceptions import ConflictError
    from nexa_ai.core.orm import utc_now
    from nexa_ai.knowledge.embeddings import DeterministicMockEmbeddingProvider
    from nexa_ai.knowledge.qdrant import (
        SemanticIndex,
        SemanticSearchFilter,
        VectorDistance,
        VectorPoint,
        VectorSearchHit,
    )
    from nexa_ai.knowledge.semantic import (
        SemanticIndexWorker,
        SemanticSearchService,
        enqueue_historical_collection_cleanup,
        enqueue_reindex_from_postgres,
    )
    from nexa_ai.knowledge.services import KnowledgeService

    @dataclass
    class _PgFakeQdrant(SemanticIndex):
        collections: dict[str, dict[uuid.UUID, VectorPoint]] = field(default_factory=dict)
        on_upsert: Any = None

        async def ready(self) -> bool:
            return True

        async def ensure_collection(
            self,
            collection_name: str,
            *,
            vector_size: int,
            distance: VectorDistance = "Cosine",
        ) -> None:
            del vector_size, distance
            self.collections.setdefault(collection_name, {})

        async def upsert_points(
            self,
            collection_name: str,
            points: Sequence[VectorPoint],
            *,
            expected_dimensions: int,
        ) -> None:
            del expected_dimensions
            if self.on_upsert is not None:
                self.on_upsert(collection_name, points)
            col = self.collections.setdefault(collection_name, {})
            for pt in points:
                col[pt.point_id] = pt

        async def delete_points(
            self,
            collection_name: str,
            point_ids: Sequence[uuid.UUID],
        ) -> None:
            col = self.collections.setdefault(collection_name, {})
            for pid in point_ids:
                col.pop(pid, None)

        async def search(
            self,
            collection_name: str,
            *,
            query_vector: Sequence[float],
            search_filter: SemanticSearchFilter,
            limit: int = 10,
            score_threshold: float | None = None,
        ) -> tuple[VectorSearchHit, ...]:
            del query_vector, search_filter, score_threshold
            col = self.collections.get(collection_name, {})
            return tuple(
                VectorSearchHit(
                    point_id=pt.point_id,
                    score=0.95,
                    payload=MappingProxyType(dict(pt.payload)),
                )
                for pt in list(col.values())[:limit]
            )

        async def aclose(self) -> None:
            return None

    assert live_postgres_settings.database_url is not None
    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()
    session_factory = manager.get_session_factory()
    uid = uuid.uuid4()

    try:
        with session_factory() as session:
            session.add(
                User(
                    id=uid,
                    email=f"sem-{uid}@example.com",
                    display_name="Semantic PG User",
                    role="user",
                    status="active",
                )
            )
            session.commit()

        embedder = DeterministicMockEmbeddingProvider(dimensions=16)
        policy = SemanticIndexingPolicy(
            enabled=True,
            embedding_model=embedder.model_id,
            embedding_dimensions=16,
        )
        assert policy.collection_name is not None
        acq = KnowledgeAcquisitionService(
            lambda: UnitOfWork(session_factory),
            indexing_policy=policy,
        )
        svc = KnowledgeService(lambda: UnitOfWork(session_factory))

        # 1. Enqueue 4 distinct document sources; test concurrent SKIP LOCKED claims.
        src_ids = [
            acq.ingest_document(
                DocumentIngestionInput(
                    title=f"PG Sem {i}",
                    source_type="document",
                    content=f"PostgreSQL semantic outbox test document {i}.",
                    format="plain_text",
                ),
                actor_user_id=uid,
            ).source.id
            for i in range(4)
        ]

        barrier = threading.Barrier(2)
        t0 = utc_now()

        def _claim_two(worker_name: str) -> list[uuid.UUID]:
            barrier.wait(timeout=5)
            with UnitOfWork(session_factory) as uow:
                repo = KnowledgeSemanticOutboxRepository(uow.session)
                claimed = repo.claim_batch(
                    worker_id=worker_name,
                    now=t0,
                    lease_seconds=10.0,
                    batch_size=2,
                )
                ids = [j.id for j in claimed]
                uow.commit()
                return ids

        with ThreadPoolExecutor(max_workers=2) as pool:
            claimed_lists = list(pool.map(_claim_two, ["pg-w1", "pg-w2"]))
        all_claimed = claimed_lists[0] + claimed_lists[1]
        assert len(all_claimed) == 4
        assert len(set(all_claimed)) == 4  # Zero double-claims under SKIP LOCKED.

        # 2. Lease expiry recovery & stale worker completion rejection.
        t_expired = t0 + timedelta(seconds=15)
        with UnitOfWork(session_factory) as uow:
            repo = KnowledgeSemanticOutboxRepository(uow.session)
            reclaimed = repo.claim_batch(
                worker_id="pg-recovery",
                now=t_expired,
                lease_seconds=60.0,
                batch_size=10,
            )
            assert len(reclaimed) == 4
            assert all(j.attempt_count == 1 for j in reclaimed)
            ok_stale, _ = repo.complete_leased(
                reclaimed[0].id,
                lease_owner="pg-w1",
                completed_at=t_expired,
            )
            assert ok_stale is False
            for j in reclaimed:
                ok_valid, _ = repo.complete_leased(
                    j.id,
                    lease_owner="pg-recovery",
                    completed_at=t_expired,
                )
                assert ok_valid is True
            uow.commit()

        # 3. fail_leased coalescing under PostgreSQL's real partial unique index.
        extra_pid = uuid.uuid4()
        with UnitOfWork(session_factory) as uow:
            repo = KnowledgeSemanticOutboxRepository(uow.session)
            c_job, _ = repo.enqueue(
                operation="upsert",
                source_id=src_ids[0],
                scope="user",
                owner_id=uid,
                embedding_model=embedder.model_id,
                embedding_dimensions=16,
                collection_name="nexa_pg_coalesce_16d",
                point_ids=[src_ids[0]],
                next_attempt_at=t0,
            )
            claimed_c = repo.claim_batch(worker_id="pg-c1", now=t0, lease_seconds=60.0)
            assert [j.id for j in claimed_c] == [c_job.id]
            sibling_c, _ = repo.enqueue(
                operation="upsert",
                source_id=src_ids[0],
                scope="user",
                owner_id=uid,
                embedding_model=embedder.model_id,
                embedding_dimensions=16,
                collection_name="nexa_pg_coalesce_16d",
                point_ids=[extra_pid],
                next_attempt_at=t0,
            )
            ok_coal, res_coal = repo.fail_leased(
                c_job.id,
                lease_owner="pg-c1",
                next_attempt_at=t0 + timedelta(seconds=5),
                error_code="transient",
            )
            assert ok_coal is True
            assert res_coal is not None
            assert res_coal.last_error_code == "superseded_on_retry"
            assert repo.mark_completed(sibling_c.id) is not None
            uow.commit()

        # 4. Reindex enqueueing + concurrent archive mid-upsert race on PostgreSQL.
        qdrant = _PgFakeQdrant()
        summary = enqueue_reindex_from_postgres(
            uow_factory=lambda: UnitOfWork(session_factory),
            policy=policy,
            scope="user",
            owner_id=uid,
            batch_size=2,
        )
        assert summary.jobs_enqueued == 4

        target_archive_id = src_ids[0]
        archived_once = False

        def _archive_first(_col: str, pts: Any) -> None:
            nonlocal archived_once
            if not archived_once and any(
                pt.payload.get("source_id") == str(target_archive_id) for pt in pts
            ):
                archived_once = True
                svc.archive_source(target_archive_id, actor_user_id=uid, is_admin=False)

        qdrant.on_upsert = _archive_first
        worker = SemanticIndexWorker(
            uow_factory=lambda: UnitOfWork(session_factory),
            embedding_provider=embedder,
            qdrant_index=qdrant,
            worker_id="pg-runner",
            batch_size=10,
        )
        # First pass processes all 4 upserts (1 archived mid-upsert -> atomic follow-up delete).
        assert asyncio.run(worker.run_once()) == 4
        qdrant.on_upsert = None
        # Second pass drains delete jobs (policy collection + coalesce collection for src_ids[0]).
        assert asyncio.run(worker.run_once()) == 2

        # Search only returns the 3 active sources, never the archived one.
        search = SemanticSearchService(
            uow_factory=lambda: UnitOfWork(session_factory),
            embedding_provider=embedder,
            qdrant_index=qdrant,
            collection_prefix="nexa_segments",
        )
        res = asyncio.run(
            search.search(
                query="PostgreSQL semantic outbox",
                actor_user_id=uid,
                limit=10,
            )
        )
        assert res.semantic_available is True
        assert {h.source.id for h in res.hits} == set(src_ids[1:])

        # 5. Reindex to replacement collection + historical cleanup safety guard on PostgreSQL.
        repl_embedder = DeterministicMockEmbeddingProvider(dimensions=32)
        repl_policy = SemanticIndexingPolicy(
            enabled=True,
            embedding_model=repl_embedder.model_id,
            embedding_dimensions=32,
        )
        assert repl_policy.collection_name is not None
        repl_summary = enqueue_reindex_from_postgres(
            uow_factory=lambda: UnitOfWork(session_factory),
            policy=repl_policy,
            scope="user",
            owner_id=uid,
            batch_size=2,
        )
        assert repl_summary.jobs_enqueued == 3
        with pytest.raises(ConflictError):
            enqueue_historical_collection_cleanup(
                uow_factory=lambda: UnitOfWork(session_factory),
                historical_collection_name=policy.collection_name,
                replacement_collection_name=repl_policy.collection_name,
            )
        repl_worker = SemanticIndexWorker(
            uow_factory=lambda: UnitOfWork(session_factory),
            embedding_provider=repl_embedder,
            qdrant_index=qdrant,
            worker_id="pg-repl",
            batch_size=10,
        )
        assert asyncio.run(repl_worker.run_once()) == 3
        cleanup_summary = enqueue_historical_collection_cleanup(
            uow_factory=lambda: UnitOfWork(session_factory),
            historical_collection_name=policy.collection_name,
            replacement_collection_name=repl_policy.collection_name,
        )
        assert cleanup_summary.delete_jobs_enqueued == 4
        assert asyncio.run(worker.run_once()) == 4
        assert len(qdrant.collections[policy.collection_name]) == 0
        assert len(qdrant.collections[repl_policy.collection_name]) == 3
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM knowledge_semantic_outbox WHERE owner_id = :uid"),
                {"uid": uid},
            )
            conn.execute(
                text("DELETE FROM knowledge_document_segments WHERE owner_id = :uid"),
                {"uid": uid},
            )
            conn.execute(
                text("DELETE FROM knowledge_sources WHERE owner_id = :uid"),
                {"uid": uid},
            )
            conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
        manager.dispose()


def test_optional_live_qdrant_roundtrip_when_configured() -> None:
    import asyncio
    import os

    from nexa_ai.knowledge.embeddings import DeterministicMockEmbeddingProvider
    from nexa_ai.knowledge.qdrant import (
        QdrantSemanticIndex,
        SemanticIndexResponseError,
        SemanticSearchFilter,
        VectorPoint,
        build_qdrant_collection_name,
    )

    qdrant_url = os.getenv("NEXA_QDRANT_URL", "").strip()
    if not qdrant_url:
        pytest.skip("NEXA_QDRANT_URL is not set; skipping optional live Qdrant test.")

    async def _run() -> None:
        embedder_16 = DeterministicMockEmbeddingProvider(dimensions=16)
        embedder_32 = DeterministicMockEmbeddingProvider(dimensions=32)
        idx = QdrantSemanticIndex(
            base_url=qdrant_url,
            api_key=os.getenv("NEXA_QDRANT_API_KEY"),
            timeout_seconds=5.0,
        )
        try:
            assert await idx.ready() is True
            col16 = build_qdrant_collection_name(
                prefix="nexa_it_tmp",
                model_id=embedder_16.model_id,
                dimensions=16,
            )
            col32 = build_qdrant_collection_name(
                prefix="nexa_it_tmp",
                model_id=embedder_32.model_id,
                dimensions=32,
            )
            await idx.ensure_collection(col16, vector_size=16)
            await idx.ensure_collection(col32, vector_size=32)

            pid = uuid.uuid4()
            vec16 = tuple(0.1 for _ in range(16))
            vec32 = tuple(0.1 for _ in range(32))
            await idx.upsert_points(
                col16,
                [VectorPoint(point_id=pid, vector=vec16, payload={"scope": "system"})],
                expected_dimensions=16,
            )
            await idx.upsert_points(
                col32,
                [VectorPoint(point_id=pid, vector=vec32, payload={"scope": "system"})],
                expected_dimensions=32,
            )
            hits = await idx.search(
                col16,
                query_vector=vec16,
                search_filter=SemanticSearchFilter(include_system=True),
                limit=5,
            )
            assert any(h.point_id == pid for h in hits)
            await idx.delete_points(col16, [pid])
            await idx.delete_points(col32, [pid])

            # Missing collection deletion raises 404 SemanticIndexResponseError.
            with pytest.raises(SemanticIndexResponseError):
                await idx.delete_points("nexa_missing_collection_nonexistent_0d", [pid])
        finally:
            await idx.aclose()
            await embedder_16.aclose()
            await embedder_32.aclose()

    asyncio.run(_run())
