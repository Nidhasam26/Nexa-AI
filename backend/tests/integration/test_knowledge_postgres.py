"""Live PostgreSQL integration tests for Phase 4.0a knowledge base, constraints, and concurrency."""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import threading
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from types import MappingProxyType
from typing import Any

import pytest
from alembic import command
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.exceptions import ConflictError, NotFoundError, ValidationError
from nexa_ai.core.migrations import build_alembic_config, get_migration_heads
from nexa_ai.core.orm import utc_now
from nexa_ai.core.unit_of_work import UnitOfWork, create_unit_of_work
from nexa_ai.knowledge import (
    AndNode,
    AssertFactConclusion,
    BackwardChainQuery,
    EmitFlagConclusion,
    EntityTypeNode,
    FactPatternNode,
    KnowledgeInferenceService,
    KnowledgeRuleService,
    LiteralTerm,
    VarTerm,
)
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
    KnowledgeRule,
    KnowledgeSemanticOutbox,
    KnowledgeSource,
)
from nexa_ai.knowledge.repositories import KnowledgeSemanticOutboxRepository
from nexa_ai.knowledge.services import KnowledgeService
from nexa_ai.security.events import SecurityAuditEvent
from nexa_ai.security.models import User

pytestmark = pytest.mark.integration

_PREVIOUS_REVISION = "c9d0e1f2a3b4"
_CURRENT_KNOWLEDGE_REVISION = "d0e1f2a3b4c5"
_CURRENT_HEAD_REVISION = "f2a3b4c5d6e7"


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
    assert get_migration_heads(cfg) == (_CURRENT_HEAD_REVISION,)
    try:
        command.downgrade(cfg, _PREVIOUS_REVISION)
        command.upgrade(cfg, _CURRENT_HEAD_REVISION)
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
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import dataclass, field
    from datetime import timedelta
    from types import MappingProxyType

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
    from sqlalchemy.engine import make_url

    raw_url = live_postgres_settings.database_url.get_secret_value()
    iso_schema = f"nexa_sem_iso_{uuid.uuid4().hex[:12]}"
    admin_manager = create_database_manager(live_postgres_settings)
    manager: Any = None
    uid = uuid.uuid4()
    uid_other = uuid.uuid4()

    try:
        with admin_manager.get_engine().begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {iso_schema}"))

        parsed_url = make_url(raw_url)
        existing_opts = parsed_url.query.get("options")
        opt_parts: list[str] = []
        if isinstance(existing_opts, str):
            if existing_opts.strip():
                opt_parts.append(existing_opts.strip())
        elif isinstance(existing_opts, tuple):
            opt_parts.extend(p.strip() for p in existing_opts if isinstance(p, str) and p.strip())
        opt_parts.append(f"-c search_path={iso_schema},public")
        merged_opts = " ".join(opt_parts)

        iso_url = parsed_url.update_query_dict({"options": merged_opts}).render_as_string(
            hide_password=False
        )
        iso_settings = live_postgres_settings.model_copy(
            update={"database_url": SecretStr(iso_url)}
        )
        manager = create_database_manager(iso_settings)
        with manager.get_engine().connect() as check_conn:
            assert check_conn.scalar(text("SELECT current_schema()")) == iso_schema

        command.upgrade(
            build_alembic_config(
                database_url=iso_url,
                version_table_schema=iso_schema,
            ),
            "head",
        )
        session_factory = manager.get_session_factory()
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

        # Regression: an unrelated user's active segmented document missing completion in
        # repl_policy must block global historical cleanup even when uid's sources are complete.
        with session_factory() as session:
            session.add(
                User(
                    id=uid_other,
                    email=f"sem-other-{uid_other}@example.com",
                    display_name="Other Semantic User",
                    role="user",
                    status="active",
                )
            )
            session.commit()
        other_acq = KnowledgeAcquisitionService(
            lambda: UnitOfWork(session_factory),
            indexing_policy=policy,
        )
        other_src = other_acq.ingest_document(
            DocumentIngestionInput(
                title="Unindexed Cross-Tenant Doc",
                source_type="document",
                content="Another user active document missing replacement indexing.",
                format="plain_text",
            ),
            actor_user_id=uid_other,
        ).source.id
        assert asyncio.run(worker.run_once()) == 1  # Indexes other_src into old policy collection.
        # repl_policy is complete for uid, yet still missing other_src -> must raise ConflictError.
        with pytest.raises(ConflictError):
            enqueue_historical_collection_cleanup(
                uow_factory=lambda: UnitOfWork(session_factory),
                historical_collection_name=policy.collection_name,
                replacement_collection_name=repl_policy.collection_name,
            )

        # Now index other_src into repl_policy; cleanup readiness must pass cleanly.
        other_repl = enqueue_reindex_from_postgres(
            uow_factory=lambda: UnitOfWork(session_factory),
            policy=repl_policy,
            scope="user",
            owner_id=uid_other,
            batch_size=2,
        )
        assert other_repl.jobs_enqueued == 1
        assert asyncio.run(repl_worker.run_once()) == 1

        cleanup_summary = enqueue_historical_collection_cleanup(
            uow_factory=lambda: UnitOfWork(session_factory),
            historical_collection_name=policy.collection_name,
            replacement_collection_name=repl_policy.collection_name,
        )
        assert cleanup_summary.delete_jobs_enqueued == 5
        assert asyncio.run(worker.run_once()) == 5
        assert len(qdrant.collections[policy.collection_name]) == 0
        assert len(qdrant.collections[repl_policy.collection_name]) == 4
        assert any(
            pt.payload.get("source_id") == str(other_src)
            for pt in qdrant.collections[repl_policy.collection_name].values()
        )
    finally:
        if manager is not None:
            manager.dispose()
        try:
            with admin_manager.get_engine().begin() as conn:
                conn.execute(text(f"DROP SCHEMA IF EXISTS {iso_schema} CASCADE"))
        finally:
            admin_manager.dispose()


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


def _cleanup_knowledge_api_pg_rows(
    settings: Settings,
    *,
    user_ids: list[uuid.UUID],
    slug_tag: str,
    entity_ids: list[uuid.UUID] | None = None,
    relation_ids: list[uuid.UUID] | None = None,
    source_ids: list[uuid.UUID] | None = None,
) -> None:
    mgr = create_database_manager(settings)
    slug_pattern = f"%{slug_tag}%"
    eids = list(entity_ids or [])
    rids = list(relation_ids or [])
    sids = list(source_ids or [])
    try:
        with mgr.get_engine().begin() as conn:
            found_eids = (
                conn.execute(
                    text(
                        "SELECT id FROM knowledge_entities "
                        "WHERE id = ANY(:eids) OR owner_id = ANY(:uids) OR slug LIKE :pat"
                    ),
                    {"eids": eids, "uids": user_ids, "pat": slug_pattern},
                )
                .scalars()
                .all()
            )
            all_eids = list({*eids, *found_eids})

            found_rids = (
                conn.execute(
                    text(
                        "SELECT id FROM knowledge_relations "
                        "WHERE id = ANY(:rids) OR owner_id = ANY(:uids) OR slug LIKE :pat"
                    ),
                    {"rids": rids, "uids": user_ids, "pat": slug_pattern},
                )
                .scalars()
                .all()
            )
            all_rids = list({*rids, *found_rids})

            found_sids = (
                conn.execute(
                    text(
                        "SELECT id FROM knowledge_sources "
                        "WHERE id = ANY(:sids) OR owner_id = ANY(:uids) OR title LIKE :pat"
                    ),
                    {"sids": sids, "uids": user_ids, "pat": slug_pattern},
                )
                .scalars()
                .all()
            )
            all_sids = list({*sids, *found_sids})

            found_fids = (
                conn.execute(
                    text(
                        "SELECT id FROM knowledge_facts "
                        "WHERE owner_id = ANY(:uids) "
                        "OR relation_id = ANY(:rids) "
                        "OR subject_entity_id = ANY(:eids) "
                        "OR object_entity_id = ANY(:eids)"
                    ),
                    {"uids": user_ids, "rids": all_rids, "eids": all_eids},
                )
                .scalars()
                .all()
            )

            conn.execute(
                text(
                    "DELETE FROM knowledge_semantic_outbox "
                    "WHERE owner_id = ANY(:uids) OR source_id = ANY(:sids)"
                ),
                {"uids": user_ids, "sids": all_sids},
            )
            if found_fids or all_sids:
                conn.execute(
                    text(
                        "DELETE FROM knowledge_fact_evidence "
                        "WHERE fact_id = ANY(:fids) OR source_id = ANY(:sids)"
                    ),
                    {"fids": list(found_fids), "sids": all_sids},
                )
            if found_fids:
                conn.execute(
                    text("DELETE FROM knowledge_facts WHERE id = ANY(:fids)"),
                    {"fids": list(found_fids)},
                )
            if all_sids or user_ids:
                conn.execute(
                    text(
                        "DELETE FROM knowledge_document_segments "
                        "WHERE owner_id = ANY(:uids) OR source_id = ANY(:sids)"
                    ),
                    {"uids": user_ids, "sids": all_sids},
                )
            if all_sids or user_ids:
                conn.execute(
                    text(
                        "DELETE FROM knowledge_sources "
                        "WHERE owner_id = ANY(:uids) OR id = ANY(:sids)"
                    ),
                    {"uids": user_ids, "sids": all_sids},
                )
            if all_rids or user_ids:
                conn.execute(
                    text(
                        "DELETE FROM knowledge_relations "
                        "WHERE owner_id = ANY(:uids) OR id = ANY(:rids)"
                    ),
                    {"uids": user_ids, "rids": all_rids},
                )
            if all_eids or user_ids:
                conn.execute(
                    text(
                        "DELETE FROM knowledge_entities "
                        "WHERE owner_id = ANY(:uids) OR id = ANY(:eids)"
                    ),
                    {"uids": user_ids, "eids": all_eids},
                )
            if user_ids:
                conn.execute(
                    text("DELETE FROM users WHERE id = ANY(:uids)"),
                    {"uids": user_ids},
                )
    finally:
        mgr.dispose()


async def _register_pg_api_user(
    client: Any,
    *,
    email: str,
    display_name: str,
    password: str,
) -> tuple[uuid.UUID, dict[str, str]]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "display_name": display_name, "password": password},
    )
    assert reg.status_code == 201, reg.text
    data = reg.json()
    return uuid.UUID(data["user"]["id"]), {"Authorization": f"Bearer {data['access_token']}"}


async def test_knowledge_api_postgres_scope_concurrency_hashes_versions_and_audit(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    tag = uuid.uuid4().hex[:8]
    pg_pw = "PG-Knowledge-API-40c-2026!"
    created_user_ids: list[uuid.UUID] = []
    created_entity_ids: list[uuid.UUID] = []
    created_relation_ids: list[uuid.UUID] = []
    created_source_ids: list[uuid.UUID] = []

    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Knowledge-API-PG-IT",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        rate_limit_knowledge_mutation_requests=100,
        rate_limit_knowledge_mutation_window_seconds=60,
        rate_limit_knowledge_ingestion_requests=50,
        rate_limit_knowledge_ingestion_window_seconds=60,
        rate_limit_knowledge_query_requests=100,
        rate_limit_knowledge_query_window_seconds=60,
    )

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            audit_events: list[SecurityAuditEvent] = []

            async def _collect_audit(ev: Any) -> None:
                if isinstance(ev, SecurityAuditEvent):
                    audit_events.append(ev)

            app.state.event_dispatcher.subscribe(SecurityAuditEvent, _collect_audit)

            uid_a, hdr_a = await _register_pg_api_user(
                client, email=f"kpg-a-{tag}@example.com", display_name="PG User A", password=pg_pw
            )
            uid_b, hdr_b = await _register_pg_api_user(
                client, email=f"kpg-b-{tag}@example.com", display_name="PG User B", password=pg_pw
            )
            uid_adm, hdr_adm = await _register_pg_api_user(
                client, email=f"kpg-adm-{tag}@example.com", display_name="PG Admin", password=pg_pw
            )
            created_user_ids.extend([uid_a, uid_b, uid_adm])

            with create_unit_of_work(app.state.db_manager) as uow:
                adm_row = uow.session.get(User, uid_adm)
                assert adm_row is not None
                adm_row.role = "admin"
                uow.commit()

            # 1. RBAC & scope isolation (including admin's own private resource -> 404).
            assert (
                await client.post(
                    "/api/v1/knowledge/system/entities",
                    headers=hdr_a,
                    json={"slug": f"forb-{tag}", "name": "Forb", "entity_type": "concept"},
                )
            ).status_code == 403

            ent_a = (
                await client.post(
                    "/api/v1/knowledge/entities",
                    headers=hdr_a,
                    json={"slug": f"ent-a-{tag}", "name": "Entity A", "entity_type": "concept"},
                )
            ).json()
            created_entity_ids.append(uuid.UUID(ent_a["id"]))

            adm_priv_ent = (
                await client.post(
                    "/api/v1/knowledge/entities",
                    headers=hdr_adm,
                    json={"slug": f"adm-priv-{tag}", "name": "Adm Priv", "entity_type": "concept"},
                )
            ).json()
            created_entity_ids.append(uuid.UUID(adm_priv_ent["id"]))

            assert (
                await client.get(f"/api/v1/knowledge/entities/{ent_a['id']}", headers=hdr_b)
            ).status_code == 404
            assert (
                await client.patch(
                    f"/api/v1/knowledge/system/entities/{ent_a['id']}",
                    headers=hdr_adm,
                    json={"expected_version": 1, "name": "Nope"},
                )
            ).status_code == 404
            assert (
                await client.patch(
                    f"/api/v1/knowledge/system/entities/{adm_priv_ent['id']}",
                    headers=hdr_adm,
                    json={"expected_version": 1, "name": "Own Priv Blocked"},
                )
            ).status_code == 404

            sys_ent = (
                await client.post(
                    "/api/v1/knowledge/system/entities",
                    headers=hdr_adm,
                    json={"slug": f"sys-ent-{tag}", "name": "Sys Ent", "entity_type": "policy"},
                )
            ).json()
            created_entity_ids.append(uuid.UUID(sys_ent["id"]))
            assert (
                await client.get(f"/api/v1/knowledge/entities/{sys_ent['id']}", headers=hdr_a)
            ).status_code == 200
            assert (
                await client.patch(
                    f"/api/v1/knowledge/entities/{sys_ent['id']}",
                    headers=hdr_a,
                    json={"expected_version": 1, "name": "Tamper"},
                )
            ).status_code == 403

            # 2. Concurrent source creation with duplicate active content_hash on PG.
            dup_hash = hashlib.sha256(f"pg-hash-{tag}".encode()).hexdigest()
            audits_before_hash_race = len(audit_events)
            conc_sources = await asyncio.gather(
                *[
                    client.post(
                        "/api/v1/knowledge/sources",
                        headers=hdr_a,
                        json={
                            "source_type": "manual",
                            "title": f"PG Hash Src {tag} #{idx}",
                            "content_hash": dup_hash,
                        },
                    )
                    for idx in range(5)
                ]
            )
            created_srcs = [r for r in conc_sources if r.status_code == 201]
            conflict_srcs = [r for r in conc_sources if r.status_code == 409]
            assert len(created_srcs) == 1
            assert len(conflict_srcs) == 4
            assert all(
                r.json()["error"]["code"] == "knowledge_source_hash_conflict"
                for r in conflict_srcs
            )
            src_a_id = uuid.UUID(created_srcs[0].json()["id"])
            created_source_ids.append(src_a_id)
            hash_audits = [
                ev
                for ev in audit_events[audits_before_hash_race:]
                if ev.action == "knowledge.source_created"
            ]
            assert len(hash_audits) == 1

            # Different user can use the same content_hash; archiving frees the hash for User A.
            src_b = await client.post(
                "/api/v1/knowledge/sources",
                headers=hdr_b,
                json={
                    "source_type": "manual",
                    "title": f"PG B Hash {tag}",
                    "content_hash": dup_hash,
                },
            )
            assert src_b.status_code == 201
            created_source_ids.append(uuid.UUID(src_b.json()["id"]))

            assert (
                await client.post(
                    f"/api/v1/knowledge/sources/{src_a_id}/archive",
                    headers=hdr_a,
                )
            ).status_code == 200
            src_a_reused = await client.post(
                "/api/v1/knowledge/sources",
                headers=hdr_a,
                json={
                    "source_type": "manual",
                    "title": f"PG Reused Hash {tag}",
                    "content_hash": dup_hash,
                },
            )
            assert src_a_reused.status_code == 201
            active_src_id = src_a_reused.json()["id"]
            created_source_ids.append(uuid.UUID(active_src_id))

            # 3. Concurrent expected_version updates -> 1 x 200 and 3 x 409 + 1 audit.
            audits_before_ver = len(audit_events)
            ver_resps = await asyncio.gather(
                *[
                    client.patch(
                        f"/api/v1/knowledge/entities/{ent_a['id']}",
                        headers=hdr_a,
                        json={"expected_version": 1, "name": f"Race Name {idx}"},
                    )
                    for idx in range(4)
                ]
            )
            ver_ok = [r for r in ver_resps if r.status_code == 200]
            ver_conf = [r for r in ver_resps if r.status_code == 409]
            assert len(ver_ok) == 1
            assert len(ver_conf) == 3
            assert ver_ok[0].json()["version"] == 2
            assert all(r.json()["error"]["code"] == "knowledge_version_conflict" for r in ver_conf)
            assert (
                len(
                    [
                        ev
                        for ev in audit_events[audits_before_ver:]
                        if ev.action == "knowledge.entity_updated"
                    ]
                )
                == 1
            )

            # 4. Relation deletion vs active facts + concurrent delete_relation vs create_fact race.
            rel_busy = (
                await client.post(
                    "/api/v1/knowledge/relations",
                    headers=hdr_a,
                    json={"slug": f"rel-busy-{tag}", "name": "Busy Rel"},
                )
            ).json()
            created_relation_ids.append(uuid.UUID(rel_busy["id"]))

            secret_excerpt = f"PG_SECRET_EXCERPT_{tag}"
            fact_created = (
                await client.post(
                    "/api/v1/knowledge/facts",
                    headers=hdr_a,
                    json={
                        "subject_entity_id": ent_a["id"],
                        "relation_id": rel_busy["id"],
                        "object_value": "ground-truth",
                        "object_datatype": "string",
                        "valid_from": "2026-01-15T12:00:00Z",
                        "valid_until": "2026-11-15T12:00:00Z",
                        "evidence": [
                            {
                                "source_id": active_src_id,
                                "locator": "p1",
                                "excerpt": secret_excerpt,
                            }
                        ],
                    },
                )
            )
            assert fact_created.status_code == 201
            fact_id = fact_created.json()["id"]

            del_busy = await client.delete(
                f"/api/v1/knowledge/relations/{rel_busy['id']}?expected_version=1",
                headers=hdr_a,
            )
            assert del_busy.status_code == 409
            assert del_busy.json()["error"]["code"] == "knowledge_relation_in_use"

            # Concurrent delete_relation vs create_fact race -> invariant holds on PG.
            rel_race = (
                await client.post(
                    "/api/v1/knowledge/relations",
                    headers=hdr_a,
                    json={"slug": f"rel-race-{tag}", "name": "Race Rel"},
                )
            ).json()
            created_relation_ids.append(uuid.UUID(rel_race["id"]))

            race_del, race_fact = await asyncio.gather(
                client.delete(
                    f"/api/v1/knowledge/relations/{rel_race['id']}?expected_version=1",
                    headers=hdr_a,
                ),
                client.post(
                    "/api/v1/knowledge/facts",
                    headers=hdr_a,
                    json={
                        "subject_entity_id": ent_a["id"],
                        "relation_id": rel_race["id"],
                        "object_value": "race-val",
                        "object_datatype": "string",
                        "evidence": [{"source_id": active_src_id, "locator": "race-1"}],
                    },
                ),
            )
            assert race_del.status_code in (204, 409)
            assert race_fact.status_code in (201, 404)
            # Invariant: never both deleted relation AND created active fact.
            assert not (race_del.status_code == 204 and race_fact.status_code == 201)

            # 5. Independent temporal PATCH on TIMESTAMPTZ + failed-write audit suppression.
            t_clr_until = await client.patch(
                f"/api/v1/knowledge/facts/{fact_id}",
                headers=hdr_a,
                json={"expected_version": 1, "valid_until": None},
            )
            assert t_clr_until.status_code == 200
            assert t_clr_until.json()["version"] == 2
            assert t_clr_until.json()["valid_from"] is not None
            assert t_clr_until.json()["valid_until"] is None

            audits_before_bad_temporal = len(audit_events)
            t_set_bounds = await client.patch(
                f"/api/v1/knowledge/facts/{fact_id}",
                headers=hdr_a,
                json={"expected_version": 2, "valid_from": None},
            )
            assert t_set_bounds.status_code == 200
            assert t_set_bounds.json()["version"] == 3
            assert t_set_bounds.json()["valid_from"] is None

            t_invalid = await client.patch(
                f"/api/v1/knowledge/facts/{fact_id}",
                headers=hdr_a,
                json={
                    "expected_version": 3,
                    "valid_from": "2026-12-01T00:00:00Z",
                    "valid_until": "2026-01-01T00:00:00Z",
                },
            )
            assert t_invalid.status_code == 422
            # Only the valid v2->v3 transition emitted an audit event, not the failed 422.
            assert (
                len(
                    [
                        ev
                        for ev in audit_events[audits_before_bad_temporal:]
                        if ev.action == "knowledge.fact_updated"
                    ]
                )
                == 1
            )

            # Confirm zero raw secrets or titles leaked into any audit event metadata.
            for ev in audit_events:
                for _k, val in ev.metadata:
                    assert secret_excerpt not in str(val)
                    assert tag not in str(val)
    finally:
        _cleanup_knowledge_api_pg_rows(
            live_postgres_settings,
            user_ids=created_user_ids,
            slug_tag=tag,
            entity_ids=created_entity_ids,
            relation_ids=created_relation_ids,
            source_ids=created_source_ids,
        )


async def test_knowledge_api_postgres_archive_graph_pagination_semantic_reauth_and_rate_limits(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    from nexa_ai.knowledge.embeddings import DeterministicMockEmbeddingProvider
    from nexa_ai.knowledge.qdrant import SemanticSearchFilter, VectorPoint, VectorSearchHit

    class _MixedPgSemanticIndex:
        def __init__(self) -> None:
            self.hits: list[VectorSearchHit] = []

        async def ready(self) -> bool:
            return True

        async def ensure_collection(
            self, collection_name: str, *, vector_size: int, distance: Any = "Cosine"
        ) -> None:
            del collection_name, vector_size, distance

        async def upsert_points(
            self, collection_name: str, points: Sequence[VectorPoint], *, expected_dimensions: int
        ) -> None:
            del collection_name, points, expected_dimensions

        async def delete_points(self, collection_name: str, point_ids: Sequence[uuid.UUID]) -> None:
            del collection_name, point_ids

        async def search(
            self,
            collection_name: str,
            *,
            query_vector: Sequence[float],
            search_filter: SemanticSearchFilter,
            limit: int = 10,
            score_threshold: float | None = None,
        ) -> tuple[VectorSearchHit, ...]:
            del collection_name, query_vector, search_filter, score_threshold
            return tuple(self.hits[:limit])

        async def aclose(self) -> None:
            return None

    tag = uuid.uuid4().hex[:8]
    pg_pw = "PG-Knowledge-Graph-40c-2026!"
    created_user_ids: list[uuid.UUID] = []
    created_entity_ids: list[uuid.UUID] = []
    created_relation_ids: list[uuid.UUID] = []
    created_source_ids: list[uuid.UUID] = []

    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Knowledge-Graph-PG-IT",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        embedding_provider="mock",
        qdrant_url="http://127.0.0.1:6333",
        rate_limit_knowledge_mutation_requests=100,
        rate_limit_knowledge_mutation_window_seconds=60,
        rate_limit_knowledge_ingestion_requests=50,
        rate_limit_knowledge_ingestion_window_seconds=60,
        rate_limit_knowledge_query_requests=4,
        rate_limit_knowledge_query_window_seconds=60,
    )

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            uid_a, hdr_a = await _register_pg_api_user(
                client, email=f"kgraph-a-{tag}@example.com", display_name="Graph A", password=pg_pw
            )
            uid_b, hdr_b = await _register_pg_api_user(
                client, email=f"kgraph-b-{tag}@example.com", display_name="Graph B", password=pg_pw
            )
            uid_adm, hdr_adm = await _register_pg_api_user(
                client,
                email=f"kgraph-adm-{tag}@example.com",
                display_name="Graph Adm",
                password=pg_pw,
            )
            created_user_ids.extend([uid_a, uid_b, uid_adm])

            with create_unit_of_work(app.state.db_manager) as uow:
                adm_row = uow.session.get(User, uid_adm)
                assert adm_row is not None
                adm_row.role = "admin"
                uow.commit()

            # 1. Document acquisition, segments, idempotent archive & outbox cleanup on PG.
            doc_a_active = (
                await client.post(
                    "/api/v1/knowledge/acquire/document",
                    headers=hdr_a,
                    json={
                        "title": f"PG Doc Active {tag}",
                        "format": "markdown",
                        "content": "# Root\n\nActive PostgreSQL grounded knowledge.",
                    },
                )
            ).json()
            created_source_ids.append(uuid.UUID(doc_a_active["source"]["id"]))

            doc_a_arch = (
                await client.post(
                    "/api/v1/knowledge/acquire/document",
                    headers=hdr_a,
                    json={
                        "title": f"PG Doc Archived {tag}",
                        "format": "plain_text",
                        "content": "To be archived on PostgreSQL.",
                    },
                )
            ).json()
            arch_src_id = doc_a_arch["source"]["id"]
            created_source_ids.append(uuid.UUID(arch_src_id))

            assert (
                await client.get(f"/api/v1/knowledge/sources/{arch_src_id}/segments", headers=hdr_a)
            ).status_code == 200
            assert (
                await client.post(f"/api/v1/knowledge/sources/{arch_src_id}/archive", headers=hdr_a)
            ).status_code == 200
            assert (
                await client.post(f"/api/v1/knowledge/sources/{arch_src_id}/archive", headers=hdr_a)
            ).status_code == 200
            assert (
                await client.get(f"/api/v1/knowledge/sources/{arch_src_id}/segments", headers=hdr_a)
            ).status_code == 404
            src_get = await client.get(f"/api/v1/knowledge/sources/{arch_src_id}", headers=hdr_a)
            assert src_get.status_code == 200
            assert src_get.json()["status"] == "archived"

            with create_unit_of_work(app.state.db_manager) as uow:
                del_jobs = [
                    j
                    for j in KnowledgeSemanticOutboxRepository(uow.session).list_for_source(
                        uuid.UUID(arch_src_id)
                    )
                    if j.operation == "delete"
                ]
                assert len(del_jobs) == 1

            doc_b = (
                await client.post(
                    "/api/v1/knowledge/acquire/document",
                    headers=hdr_b,
                    json={
                        "title": f"PG Doc B {tag}",
                        "format": "plain_text",
                        "content": "User B confidential segment.",
                    },
                )
            ).json()
            created_source_ids.append(uuid.UUID(doc_b["source"]["id"]))

            doc_sys = (
                await client.post(
                    "/api/v1/knowledge/system/acquire/document",
                    headers=hdr_adm,
                    json={
                        "title": f"PG Doc Sys {tag}",
                        "format": "plain_text",
                        "content": "Shared system document.",
                    },
                )
            ).json()
            created_source_ids.append(uuid.UUID(doc_sys["source"]["id"]))

            # 2. Visibility before pagination limits + shared system-entity traversal.
            sys_hub = (
                await client.post(
                    "/api/v1/knowledge/system/entities",
                    headers=hdr_adm,
                    json={"slug": f"hub-{tag}", "name": "Sys Hub", "entity_type": "concept"},
                )
            ).json()
            e_a1 = (
                await client.post(
                    "/api/v1/knowledge/entities",
                    headers=hdr_a,
                    json={"slug": f"ua-1-{tag}", "name": "UA 1", "entity_type": "concept"},
                )
            ).json()
            e_a2 = (
                await client.post(
                    "/api/v1/knowledge/entities",
                    headers=hdr_a,
                    json={"slug": f"ua-2-{tag}", "name": "UA 2", "entity_type": "concept"},
                )
            ).json()
            e_b1 = (
                await client.post(
                    "/api/v1/knowledge/entities",
                    headers=hdr_b,
                    json={"slug": f"ub-1-{tag}", "name": "UB Secret", "entity_type": "concept"},
                )
            ).json()
            created_entity_ids.extend(
                [uuid.UUID(x["id"]) for x in (sys_hub, e_a1, e_a2, e_b1)]
            )

            rel_sys = (
                await client.post(
                    "/api/v1/knowledge/system/relations",
                    headers=hdr_adm,
                    json={"slug": f"connects-{tag}", "name": "Connects"},
                )
            ).json()
            created_relation_ids.append(uuid.UUID(rel_sys["id"]))

            await client.post(
                "/api/v1/knowledge/facts",
                headers=hdr_a,
                json={
                    "subject_entity_id": e_a1["id"],
                    "relation_id": rel_sys["id"],
                    "object_entity_id": sys_hub["id"],
                    "evidence": [
                        {"source_id": doc_a_active["source"]["id"], "locator": "edge-a1"}
                    ],
                },
            )
            await client.post(
                "/api/v1/knowledge/facts",
                headers=hdr_b,
                json={
                    "subject_entity_id": sys_hub["id"],
                    "relation_id": rel_sys["id"],
                    "object_entity_id": e_b1["id"],
                    "evidence": [{"source_id": doc_b["source"]["id"], "locator": "edge-b1"}],
                },
            )

            page1 = await client.get(
                f"/api/v1/knowledge/entities?scope=user&query={tag}&limit=1&offset=0",
                headers=hdr_a,
            )
            assert page1.status_code == 200
            assert page1.json()["total"] == 2
            assert page1.json()["has_more"] is True
            assert len(page1.json()["items"]) == 1
            page2 = await client.get(
                f"/api/v1/knowledge/entities?scope=user&query={tag}&limit=1&offset=1",
                headers=hdr_a,
            )
            assert page2.status_code == 200
            assert page2.json()["total"] == 2
            assert page2.json()["has_more"] is False
            assert {page1.json()["items"][0]["id"], page2.json()["items"][0]["id"]} == {
                e_a1["id"],
                e_a2["id"],
            }

            # Query call #1: traverse from UA 1 through shared Sys Hub -> must NOT expose UB Secret.
            trav = await client.post(
                "/api/v1/knowledge/graph/traverse",
                headers=hdr_a,
                json={"root_entity_id": e_a1["id"], "max_depth": 3, "direction": "outgoing"},
            )
            assert trav.status_code == 200
            trav_node_ids = {n["id"] for n in trav.json()["nodes"]}
            assert trav_node_ids == {e_a1["id"], sys_hub["id"]}
            assert e_b1["id"] not in trav_node_ids

            # Query call #2: shortest path to User B's secret returns 404 (invisible target).
            assert (
                await client.post(
                    "/api/v1/knowledge/graph/shortest-path",
                    headers=hdr_a,
                    json={"source_entity_id": e_a1["id"], "target_entity_id": e_b1["id"]},
                )
            ).status_code == 404

            # 3. Semantic search PostgreSQL reauthorization (Query calls #3 & #4).
            fake_index = _MixedPgSemanticIndex()
            fake_index.hits = [
                VectorSearchHit(
                    point_id=uuid.UUID(doc_a_active["segments"][0]["id"]),
                    score=0.99,
                    payload=MappingProxyType({"source_id": doc_a_active["source"]["id"]}),
                ),
                VectorSearchHit(
                    point_id=uuid.UUID(doc_a_arch["segments"][0]["id"]),
                    score=0.98,
                    payload=MappingProxyType({"source_id": arch_src_id}),
                ),
                VectorSearchHit(
                    point_id=uuid.UUID(doc_b["segments"][0]["id"]),
                    score=0.97,
                    payload=MappingProxyType({"source_id": doc_b["source"]["id"]}),
                ),
                VectorSearchHit(
                    point_id=uuid.UUID(doc_sys["segments"][0]["id"]),
                    score=0.96,
                    payload=MappingProxyType({"source_id": doc_sys["source"]["id"]}),
                ),
            ]
            app.state.embedding_provider = DeterministicMockEmbeddingProvider(dimensions=16)
            app.state.qdrant_index = fake_index

            sem_all = await client.post(
                "/api/v1/knowledge/search/semantic",
                headers=hdr_a,
                json={"query": "grounded", "include_system": True, "limit": 10},
            )
            assert sem_all.status_code == 200
            assert {h["source"]["id"] for h in sem_all.json()["hits"]} == {
                doc_a_active["source"]["id"],
                doc_sys["source"]["id"],
            }

            sem_user = await client.post(
                "/api/v1/knowledge/search/semantic",
                headers=hdr_a,
                json={"query": "grounded", "include_system": False, "limit": 10},
            )
            assert sem_user.status_code == 200
            assert [h["source"]["id"] for h in sem_user.json()["hits"]] == [
                doc_a_active["source"]["id"]
            ]

            # 4. Rate limit on shared app.state: 5th query for User A -> 429 + Retry-After,
            #    while User B succeeds and User A calling /system/* still gets 403.
            rl_hit = await client.post(
                "/api/v1/knowledge/search/semantic",
                headers=hdr_a,
                json={"query": "grounded", "limit": 5},
            )
            assert rl_hit.status_code == 429
            assert "Retry-After" in rl_hit.headers

            b_sem = await client.post(
                "/api/v1/knowledge/search/semantic",
                headers=hdr_b,
                json={"query": "confidential", "include_system": False, "limit": 5},
            )
            assert b_sem.status_code == 200
            assert [h["source"]["id"] for h in b_sem.json()["hits"]] == [
                doc_b["source"]["id"]
            ]

            assert (
                await client.post(
                    "/api/v1/knowledge/system/entities",
                    headers=hdr_a,
                    json={"slug": f"forb-rl-{tag}", "name": "Forb", "entity_type": "concept"},
                )
            ).status_code == 403
    finally:
        _cleanup_knowledge_api_pg_rows(
            live_postgres_settings,
            user_ids=created_user_ids,
            slug_tag=tag,
            entity_ids=created_entity_ids,
            relation_ids=created_relation_ids,
            source_ids=created_source_ids,
        )


def test_knowledge_rules_constraints_partial_indexes_and_concurrency_on_postgres(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()
    session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    tag = uuid.uuid4().hex[:10]
    uid_a = uuid.uuid4()
    uid_b = uuid.uuid4()
    created_sys_rule_ids: list[uuid.UUID] = []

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
                          AND table_name = 'knowledge_rules'
                        """
                    )
                ).fetchall()
            }
            assert col_types[("knowledge_rules", "condition_ast")] == "jsonb"
            assert col_types[("knowledge_rules", "conclusions_ast")] == "jsonb"
            assert col_types[("knowledge_rules", "metadata")] == "jsonb"

        with session_factory() as session:
            session.add_all(
                [
                    User(
                        id=uid_a,
                        email=f"krule_a_{tag}@example.com",
                        display_name="Rule PG A",
                        role="user",
                        status="active",
                    ),
                    User(
                        id=uid_b,
                        email=f"krule_b_{tag}@example.com",
                        display_name="Rule PG B",
                        role="user",
                        status="active",
                    ),
                ]
            )
            session.commit()

        # Verify DB CHECK constraints directly on PostgreSQL.
        base_cond = {
            "node_type": "entity_type",
            "entity": {"kind": "var", "name": "?x"},
            "entity_type": "service",
        }
        base_concl = [
            {
                "conclusion_type": "emit_flag",
                "flag_code": "checked",
                "target": {"kind": "var", "name": "?x"},
                "severity": "info",
                "message_template": "",
            }
        ]
        bad_rows = [
            # scope_owner_consistent
            KnowledgeRule(
                slug=f"bad-sys-owner-{tag}",
                name="Bad Sys",
                scope="system",
                owner_id=uid_a,
                condition_ast=base_cond,
                conclusions_ast=base_concl,
            ),
            # enabled_requires_active
            KnowledgeRule(
                slug=f"bad-arch-enabled-{tag}",
                name="Bad Enabled",
                scope="user",
                owner_id=uid_a,
                status="archived",
                is_enabled=True,
                condition_ast=base_cond,
                conclusions_ast=base_concl,
            ),
            # priority_range
            KnowledgeRule(
                slug=f"bad-prio-{tag}",
                name="Bad Priority",
                scope="user",
                owner_id=uid_a,
                priority=1001,
                condition_ast=base_cond,
                conclusions_ast=base_concl,
            ),
            # source_locator_consistent
            KnowledgeRule(
                slug=f"bad-loc-{tag}",
                name="Bad Locator",
                scope="user",
                owner_id=uid_a,
                source_id=None,
                source_locator="orphan-loc",
                condition_ast=base_cond,
                conclusions_ast=base_concl,
            ),
            # deleted_at_consistent
            KnowledgeRule(
                slug=f"bad-del-{tag}",
                name="Bad DeletedAt",
                scope="user",
                owner_id=uid_a,
                status="active",
                deleted_at=utc_now(),
                condition_ast=base_cond,
                conclusions_ast=base_concl,
            ),
        ]
        for bad_rule in bad_rows:
            with session_factory() as session:
                session.add(bad_rule)
                with pytest.raises(IntegrityError):
                    session.commit()
                session.rollback()

        svc = KnowledgeService(lambda: UnitOfWork(session_factory=session_factory))
        rule_svc = KnowledgeRuleService(lambda: UnitOfWork(session_factory=session_factory))

        src_a = svc.create_source(
            source_type="manual",
            title=f"Rule PG Source {tag}",
            scope="user",
            actor_user_id=uid_a,
        )
        cond = EntityTypeNode(entity=VarTerm("?x"), entity_type="service")
        concls = [EmitFlagConclusion(flag_code=f"flag-{tag}", target=VarTerm("?x"))]

        # Concurrent duplicate slug creation -> strictly 1 created, 1 ConflictError.
        race_slug = f"race-rule-{tag}"
        barrier_slug = threading.Barrier(2)

        def _create_dup(idx: int) -> str:
            barrier_slug.wait(timeout=5)
            try:
                rule_svc.create_rule(
                    slug=race_slug,
                    name=f"Race Rule {idx}",
                    condition=cond,
                    conclusions=concls,
                    priority=20,
                    source_id=src_a.id,
                    source_locator=f"line-{idx}",
                    scope="user",
                    actor_user_id=uid_a,
                )
                return "ok"
            except ConflictError as exc:
                assert exc.error_code == "knowledge_rule_slug_conflict"
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            slug_res = list(pool.map(_create_dup, [1, 2]))
        assert sorted(slug_res) == ["conflict", "ok"]

        # Same slug for User B succeeds (owner partial unique index separation).
        rule_b = rule_svc.create_rule(
            slug=race_slug,
            name="User B Rule",
            condition=cond,
            conclusions=concls,
            priority=10,
            scope="user",
            actor_user_id=uid_b,
        )
        assert rule_b.owner_id == uid_b

        # System rule & list_runnable ordering.
        sys_rule = rule_svc.create_rule(
            slug=f"sys-race-rule-{tag}",
            name="System PG Rule",
            condition=cond,
            conclusions=concls,
            priority=100,
            scope="system",
            is_admin=True,
        )
        created_sys_rule_ids.append(sys_rule.id)

        runnable_a = rule_svc.list_runnable_rules(actor_user_id=uid_a, include_system=True)
        runnable_ids = [r.id for r in runnable_a if tag in r.slug]
        assert runnable_ids[0] == sys_rule.id
        assert len(runnable_ids) == 2

        user_a_rule = [r for r in runnable_a if r.slug == race_slug][0]

        # Concurrent optimistic version updates on PostgreSQL -> strictly 1 ok, 1 ConflictError.
        barrier_ver = threading.Barrier(2)

        def _update_prio(prio: int) -> str:
            barrier_ver.wait(timeout=5)
            try:
                rule_svc.update_rule(
                    user_a_rule.id,
                    expected_version=1,
                    priority=prio,
                    actor_user_id=uid_a,
                )
                return "ok"
            except ConflictError as exc:
                assert exc.error_code == "knowledge_version_conflict"
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            ver_res = list(pool.map(_update_prio, [30, 40]))
        assert sorted(ver_res) == ["conflict", "ok"]

        # Archive forces is_enabled=False; delete frees slug for reuse on partial index.
        archived = rule_svc.archive_rule(
            user_a_rule.id,
            expected_version=2,
            actor_user_id=uid_a,
        )
        assert archived.status == "archived"
        assert archived.is_enabled is False

        with pytest.raises(ConflictError):
            rule_svc.create_rule(
                slug=race_slug,
                name="Blocked While Archived",
                condition=cond,
                conclusions=concls,
                scope="user",
                actor_user_id=uid_a,
            )

        deleted = rule_svc.delete_rule(
            user_a_rule.id,
            expected_version=archived.version,
            actor_user_id=uid_a,
        )
        assert deleted.status == "deleted"
        reused = rule_svc.create_rule(
            slug=race_slug,
            name="Reused After Delete",
            condition=cond,
            conclusions=concls,
            scope="user",
            actor_user_id=uid_a,
        )
        assert reused.id != user_a_rule.id
    finally:
        with engine.begin() as conn:
            if created_sys_rule_ids:
                conn.execute(
                    text("DELETE FROM knowledge_rules WHERE id = ANY(:rids)"),
                    {"rids": created_sys_rule_ids},
                )
            conn.execute(
                text("DELETE FROM knowledge_rules WHERE owner_id = ANY(:uids)"),
                {"uids": [uid_a, uid_b]},
            )
            conn.execute(
                text("DELETE FROM knowledge_sources WHERE owner_id = ANY(:uids)"),
                {"uids": [uid_a, uid_b]},
            )
            conn.execute(
                text("DELETE FROM users WHERE id = ANY(:uids)"),
                {"uids": [uid_a, uid_b]},
            )
        manager.dispose()


def test_knowledge_rules_isolated_schema_migration_roundtrip_on_postgres(
    isolated_postgres_schema: tuple[Settings, str],
) -> None:
    pg_settings, schema_name = isolated_postgres_schema
    manager = create_database_manager(pg_settings)
    engine = manager.get_engine()

    try:
        with engine.connect() as conn:
            conn.execute(text(f"SET search_path TO {schema_name}"))
            conn.commit()

            cfg = build_alembic_config(version_table_schema=schema_name)
            cfg.attributes["connection"] = conn

            command.upgrade(cfg, "head")
            tables_at_head = {
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = :schema"
                    ),
                    {"schema": schema_name},
                ).fetchall()
            }
            assert "knowledge_rules" in tables_at_head

            command.downgrade(cfg, _PREVIOUS_REVISION)
            tables_after_down = {
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = :schema"
                    ),
                    {"schema": schema_name},
                ).fetchall()
            }
            assert "knowledge_rules" not in tables_after_down
            assert "knowledge_semantic_outbox" in tables_after_down

            command.upgrade(cfg, _CURRENT_KNOWLEDGE_REVISION)
            tables_after_reup = {
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = :schema"
                    ),
                    {"schema": schema_name},
                ).fetchall()
            }
            assert "knowledge_rules" in tables_after_reup
    finally:
        manager.dispose()


def test_knowledge_inference_postgres_provenance_concurrency_and_isolation(
    live_postgres_settings: Settings,
) -> None:
    """Verify live PostgreSQL forward/backward inference, concurrent persistence, and isolation."""
    manager = create_database_manager(live_postgres_settings)
    session_factory = manager.get_session_factory()

    def _uow() -> UnitOfWork:
        return create_unit_of_work(manager)

    kb_svc = KnowledgeService(_uow)
    rule_svc = KnowledgeRuleService(_uow)
    inf_svc = KnowledgeInferenceService(_uow)

    tag = secrets.token_hex(4)
    uid_a = uuid.uuid4()
    uid_b = uuid.uuid4()

    try:
        with session_factory() as session:
            session.add_all(
                [
                    User(
                        id=uid_a,
                        email=f"inf_pg_a_{tag}@example.com",
                        display_name="Inf PG A",
                        role="user",
                        status="active",
                    ),
                    User(
                        id=uid_b,
                        email=f"inf_pg_b_{tag}@example.com",
                        display_name="Inf PG B",
                        role="user",
                        status="active",
                    ),
                ]
            )
            session.commit()

        src_a = kb_svc.create_source(
            source_type="manual",
            title=f"Inf PG Src A {tag}",
            actor_user_id=uid_a,
        )
        src_b = kb_svc.create_source(
            source_type="manual",
            title=f"Inf PG Src B {tag}",
            actor_user_id=uid_b,
        )

        ent_a = kb_svc.create_entity(
            slug=f"pg-svc-a-{tag}",
            name="PG Service A",
            entity_type="service",
            actor_user_id=uid_a,
        )
        ent_b = kb_svc.create_entity(
            slug=f"pg-secret-b-{tag}",
            name="PG Secret B",
            entity_type="service",
            actor_user_id=uid_b,
        )
        rel_input = kb_svc.create_relation(
            slug=f"pg-has-alert-{tag}",
            name="PG Has Alert",
            actor_user_id=uid_a,
        )
        rel_derived = kb_svc.create_relation(
            slug=f"pg-needs-triage-{tag}",
            name="PG Needs Triage",
            actor_user_id=uid_a,
        )
        rel_input_b = kb_svc.create_relation(
            slug=f"pg-has-alert-{tag}",
            name="PG Has Alert B",
            actor_user_id=uid_b,
        )

        kb_svc.create_fact(
            subject_entity_id=ent_a.id,
            relation_id=rel_input.id,
            object_value="high",
            object_datatype="string",
            confidence=0.9,
            evidence=[EvidenceInput(source_id=src_a.id, locator="pg-1")],
            actor_user_id=uid_a,
        )
        kb_svc.create_fact(
            subject_entity_id=ent_b.id,
            relation_id=rel_input_b.id,
            object_value="high",
            object_datatype="string",
            evidence=[EvidenceInput(source_id=src_b.id, locator="pg-b1")],
            actor_user_id=uid_b,
        )

        rule_svc.create_rule(
            slug=f"pg-triage-rule-{tag}",
            name="PG Triage Rule",
            condition=AndNode(
                children=(
                    EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
                    FactPatternNode(
                        subject=VarTerm("?x"),
                        relation_slug=rel_input.slug,
                        object=LiteralTerm("high", "string"),
                    ),
                )
            ),
            conclusions=[
                AssertFactConclusion(
                    subject=VarTerm("?x"),
                    relation_slug=rel_derived.slug,
                    object=LiteralTerm("true", "boolean"),
                    confidence_mode="min_premise",
                    confidence_value=0.95,
                )
            ],
            actor_user_id=uid_a,
        )

        # 1. Backward chaining proves derived goal before persistence.
        bc = inf_svc.prove_fact(
            BackwardChainQuery(
                subject_entity_id=ent_a.id,
                relation_id=rel_derived.id,
                object_value="true",
                object_datatype="boolean",
            ),
            actor_user_id=uid_a,
        )
        assert bc.proved is True
        assert bc.status == "proved"
        assert bc.proof_tree is not None and bc.proof_tree.kind == "rule"

        # 2. Concurrent persist_derived=True calls serialize cleanly and deduplicate idempotently.
        barrier = threading.Barrier(2)

        def _worker() -> Any:
            barrier.wait(timeout=5)
            return inf_svc.run_forward(actor_user_id=uid_a, persist_derived=True)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_worker)
            f2 = pool.submit(_worker)
            r1 = f1.result(timeout=30)
            r2 = f2.result(timeout=30)

        assert r1.complete is True and r2.complete is True
        all_persisted = kb_svc.list_facts(
            actor_user_id=uid_a,
            subject_entity_id=ent_a.id,
            relation_id=rel_derived.id,
        )
        assert all_persisted.total == 1
        derived_fact = all_persisted.items[0]
        assert derived_fact.metadata.get("derived_by_rule_slug") == f"pg-triage-rule-{tag}"
        assert len(derived_fact.evidence) == 1
        assert derived_fact.evidence[0].locator == f"rule:pg-triage-rule-{tag}:v1"

        # 3. Tenant isolation: User B's entity never appears in User A's trace, and User B cannot
        # see User A's derived fact.
        for step in r1.trace.steps:
            for binding_group in step.bindings:
                assert all(ent_b.slug not in val for _, val in binding_group)
        assert kb_svc.list_facts(actor_user_id=uid_b, scope="user").total == 1
    finally:
        with manager.get_engine().begin() as conn:
            conn.execute(
                text(
                    "DELETE FROM knowledge_fact_evidence WHERE fact_id IN "
                    "(SELECT id FROM knowledge_facts WHERE owner_id = ANY(:uids))"
                ),
                {"uids": [uid_a, uid_b]},
            )
            conn.execute(
                text("DELETE FROM knowledge_facts WHERE owner_id = ANY(:uids)"),
                {"uids": [uid_a, uid_b]},
            )
            conn.execute(
                text("DELETE FROM knowledge_rules WHERE owner_id = ANY(:uids)"),
                {"uids": [uid_a, uid_b]},
            )
            conn.execute(
                text("DELETE FROM knowledge_sources WHERE owner_id = ANY(:uids)"),
                {"uids": [uid_a, uid_b]},
            )
            conn.execute(
                text("DELETE FROM knowledge_relations WHERE owner_id = ANY(:uids)"),
                {"uids": [uid_a, uid_b]},
            )
            conn.execute(
                text("DELETE FROM knowledge_entities WHERE owner_id = ANY(:uids)"),
                {"uids": [uid_a, uid_b]},
            )
            conn.execute(
                text("DELETE FROM users WHERE id = ANY(:uids)"),
                {"uids": [uid_a, uid_b]},
            )
        manager.dispose()


def test_knowledge_rules_and_reasoning_api_live_postgres(
    live_postgres_settings: Settings,
) -> None:
    """End-to-end live PostgreSQL HTTP test for Phase 4.1c rule CRUD, reasoning & concurrency."""
    import httpx

    from nexa_ai.main import create_app

    tag = secrets.token_hex(4)
    pw = "Phase41c-PG-Strong-2026!"
    email_a = f"api_pg_a_{tag}@example.com"
    email_b = f"api_pg_b_{tag}@example.com"

    pg_settings = live_postgres_settings.model_copy(
        update={
            "rate_limit_knowledge_mutation_requests": 100,
            "rate_limit_knowledge_query_requests": 100,
        }
    )

    created_uids: list[uuid.UUID] = []

    async def _run() -> None:
        app = create_app(settings=pg_settings)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
                timeout=30.0,
            ) as client:
                reg_a = await client.post(
                    "/api/v1/auth/register",
                    json={"email": email_a, "display_name": "PG A", "password": pw},
                )
                assert reg_a.status_code == 201, reg_a.text
                reg_b = await client.post(
                    "/api/v1/auth/register",
                    json={"email": email_b, "display_name": "PG B", "password": pw},
                )
                assert reg_b.status_code == 201, reg_b.text

                log_a = (
                    await client.post(
                        "/api/v1/auth/login",
                        json={"email": email_a, "password": pw},
                    )
                ).json()
                log_b = (
                    await client.post(
                        "/api/v1/auth/login",
                        json={"email": email_b, "password": pw},
                    )
                ).json()
                tok_a = str(log_a["access_token"])
                tok_b = str(log_b["access_token"])
                uid_a = uuid.UUID(str(log_a["user"]["id"]))
                created_uids.append(uid_a)
                uid_b = uuid.UUID(str(log_b["user"]["id"]))
                created_uids.append(uid_b)
                hdr_a = {"Authorization": f"Bearer {tok_a}"}
                hdr_b = {"Authorization": f"Bearer {tok_b}"}

                src_a = (
                    await client.post(
                        "/api/v1/knowledge/sources",
                        headers=hdr_a,
                        json={"source_type": "manual", "title": f"PG API Src {tag}"},
                    )
                ).json()
                ent_a = (
                    await client.post(
                        "/api/v1/knowledge/entities",
                        headers=hdr_a,
                        json={
                            "slug": f"pg-api-svc-{tag}",
                            "name": "PG API Svc",
                            "entity_type": "service",
                        },
                    )
                ).json()
                rel_in = (
                    await client.post(
                        "/api/v1/knowledge/relations",
                        headers=hdr_a,
                        json={"slug": f"pg-api-in-{tag}", "name": "PG In"},
                    )
                ).json()
                rel_out = (
                    await client.post(
                        "/api/v1/knowledge/relations",
                        headers=hdr_a,
                        json={"slug": f"pg-api-out-{tag}", "name": "PG Out"},
                    )
                ).json()
                await client.post(
                    "/api/v1/knowledge/facts",
                    headers=hdr_a,
                    json={
                        "subject_entity_id": ent_a["id"],
                        "relation_id": rel_in["id"],
                        "object_value": "critical",
                        "object_datatype": "string",
                        "evidence": [{"source_id": src_a["id"], "locator": "pg-api-1"}],
                    },
                )
                rule_resp = await client.post(
                    "/api/v1/knowledge/rules",
                    headers=hdr_a,
                    json={
                        "slug": f"pg-api-rule-{tag}",
                        "name": "PG API Rule",
                        "condition": {
                            "node_type": "fact_pattern",
                            "subject": {"kind": "var", "name": "?x"},
                            "relation_slug": rel_in["slug"],
                            "object": {
                                "kind": "literal",
                                "value": "critical",
                                "datatype": "string",
                            },
                        },
                        "conclusions": [
                            {
                                "conclusion_type": "assert_fact",
                                "subject": {"kind": "var", "name": "?x"},
                                "relation_slug": rel_out["slug"],
                                "object": {
                                    "kind": "literal",
                                    "value": "true",
                                    "datatype": "boolean",
                                },
                            }
                        ],
                    },
                )
                assert rule_resp.status_code == 201, rule_resp.text
                rule_id = rule_resp.json()["id"]

                # User B gets 404 anti-enumeration on User A's rule.
                assert (
                    await client.get(f"/api/v1/knowledge/rules/{rule_id}", headers=hdr_b)
                ).status_code == 404

                # Backward chaining proves derived fact via HTTP.
                bc = await client.post(
                    "/api/v1/knowledge/reasoning/backward",
                    headers=hdr_a,
                    json={
                        "subject_entity_id": ent_a["id"],
                        "relation_id": rel_out["id"],
                        "object_value": "true",
                        "object_datatype": "boolean",
                    },
                )
                assert bc.status_code == 200, bc.text
                assert bc.json()["proved"] is True

                # Concurrent HTTP persist_derived=True calls deduplicate cleanly on PostgreSQL.
                r1, r2 = await asyncio.gather(
                    client.post(
                        "/api/v1/knowledge/reasoning/forward",
                        headers=hdr_a,
                        json={"persist_derived": True, "rule_ids": [rule_id]},
                    ),
                    client.post(
                        "/api/v1/knowledge/reasoning/forward",
                        headers=hdr_a,
                        json={"persist_derived": True, "rule_ids": [rule_id]},
                    ),
                )
                assert r1.status_code == 200 and r2.status_code == 200

                facts_out = (
                    await client.get(
                        "/api/v1/knowledge/facts",
                        headers=hdr_a,
                        params={"subject_entity_id": ent_a["id"], "relation_id": rel_out["id"]},
                    )
                ).json()
                assert facts_out["total"] == 1

    try:
        asyncio.run(_run())
    finally:
        uids = list(created_uids)
        if uids:
            cleanup_mgr = create_database_manager(live_postgres_settings)
            try:
                with cleanup_mgr.get_engine().begin() as conn:
                    conn.execute(
                        text(
                            "DELETE FROM knowledge_fact_evidence WHERE fact_id IN "
                            "(SELECT id FROM knowledge_facts WHERE owner_id = ANY(:uids))"
                        ),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_facts WHERE owner_id = ANY(:uids)"),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_rules WHERE owner_id = ANY(:uids)"),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_sources WHERE owner_id = ANY(:uids)"),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_relations WHERE owner_id = ANY(:uids)"),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_entities WHERE owner_id = ANY(:uids)"),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM users WHERE id = ANY(:uids)"),
                        {"uids": uids},
                    )
            finally:
                cleanup_mgr.dispose()


def test_knowledge_grounded_agent_turn_live_postgres(
    live_postgres_settings: Settings,
) -> None:
    """End-to-end live PostgreSQL test for Phase 4.2a knowledge-grounded agent turns."""
    import httpx

    from nexa_ai.inference.contracts import (
        InferenceRequest,
        InferenceResponse,
        InferenceStreamDelta,
    )
    from nexa_ai.inference.providers.mock import MockInferenceProvider
    from nexa_ai.main import create_app

    class _RecordingPGProvider(MockInferenceProvider):
        def __init__(self) -> None:
            super().__init__(default_model="nexa-mock-v1")
            self.recorded: list[InferenceRequest] = []

        async def generate(self, request: InferenceRequest) -> InferenceResponse:
            self.recorded.append(request)
            return await super().generate(request)

        async def stream(self, request: InferenceRequest) -> Any:
            self.recorded.append(request)
            delta: InferenceStreamDelta
            async for delta in super().stream(request):
                yield delta

    tag = secrets.token_hex(4)
    pw = "Phase42a-PG-Strong-2026!"
    email_a = f"ground_pg_a_{tag}@example.com"
    email_b = f"ground_pg_b_{tag}@example.com"
    pg_settings = live_postgres_settings.model_copy(
        update={
            "inference_provider": "mock",
            "inference_default_model": "nexa-mock-v1",
            "knowledge_grounding_enabled": True,
            "rate_limit_turns_requests": 100,
            "rate_limit_knowledge_mutation_requests": 100,
            "rate_limit_knowledge_query_requests": 100,
        }
    )

    created_uids: list[uuid.UUID] = []

    async def _run() -> None:
        app = create_app(settings=pg_settings)
        recorder = _RecordingPGProvider()
        async with app.router.lifespan_context(app):
            app.state.inference_provider = recorder
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
                timeout=30.0,
            ) as client:
                for email, name in ((email_a, "PG Ground A"), (email_b, "PG Ground B")):
                    reg = await client.post(
                        "/api/v1/auth/register",
                        json={"email": email, "display_name": name, "password": pw},
                    )
                    assert reg.status_code == 201, reg.text

                log_a = (
                    await client.post(
                        "/api/v1/auth/login",
                        json={"email": email_a, "password": pw},
                    )
                ).json()
                log_b = (
                    await client.post(
                        "/api/v1/auth/login",
                        json={"email": email_b, "password": pw},
                    )
                ).json()
                uid_a = uuid.UUID(str(log_a["user"]["id"]))
                uid_b = uuid.UUID(str(log_b["user"]["id"]))
                created_uids.extend([uid_a, uid_b])
                hdr_a = {"Authorization": f"Bearer {log_a['access_token']}"}
                hdr_b = {"Authorization": f"Bearer {log_b['access_token']}"}

                src_a = (
                    await client.post(
                        "/api/v1/knowledge/sources",
                        headers=hdr_a,
                        json={"source_type": "manual", "title": f"PG Ground Src {tag}"},
                    )
                ).json()
                ent_a = (
                    await client.post(
                        "/api/v1/knowledge/entities",
                        headers=hdr_a,
                        json={
                            "slug": f"pg-ground-svc-{tag}",
                            "name": "PG Ground Service",
                            "entity_type": "service",
                        },
                    )
                ).json()
                rel_in = (
                    await client.post(
                        "/api/v1/knowledge/relations",
                        headers=hdr_a,
                        json={"slug": f"pg-ground-risk-{tag}", "name": "PG Ground Risk"},
                    )
                ).json()
                rel_out = (
                    await client.post(
                        "/api/v1/knowledge/relations",
                        headers=hdr_a,
                        json={"slug": f"pg-ground-alert-{tag}", "name": "PG Ground Alert"},
                    )
                ).json()
                fact_a = (
                    await client.post(
                        "/api/v1/knowledge/facts",
                        headers=hdr_a,
                        json={
                            "subject_entity_id": ent_a["id"],
                            "relation_id": rel_in["id"],
                            "object_value": "severe",
                            "object_datatype": "string",
                            "verification_status": "verified",
                            "evidence": [{"source_id": src_a["id"], "locator": "pg-g-1"}],
                        },
                    )
                ).json()
                rule_a = await client.post(
                    "/api/v1/knowledge/rules",
                    headers=hdr_a,
                    json={
                        "slug": f"pg-ground-rule-{tag}",
                        "name": "PG Ground Rule",
                        "condition": {
                            "node_type": "fact_pattern",
                            "subject": {"kind": "var", "name": "?x"},
                            "relation_slug": rel_in["slug"],
                            "object": {
                                "kind": "literal",
                                "value": "severe",
                                "datatype": "string",
                            },
                        },
                        "conclusions": [
                            {
                                "conclusion_type": "assert_fact",
                                "subject": {"kind": "var", "name": "?x"},
                                "relation_slug": rel_out["slug"],
                                "object": {
                                    "kind": "literal",
                                    "value": "true",
                                    "datatype": "boolean",
                                },
                            }
                        ],
                    },
                )
                assert rule_a.status_code == 201, rule_a.text

                agent_a = (
                    await client.post(
                        "/api/v1/agents",
                        headers=hdr_a,
                        json={
                            "slug": f"pg-grounded-agent-{tag}",
                            "name": "PG Grounded Agent",
                            "metadata": {"knowledge": {"enabled": True}},
                        },
                    )
                ).json()
                conv_a = (
                    await client.post(
                        "/api/v1/conversations",
                        headers=hdr_a,
                        json={"title": "PG Grounded Conv", "agent_id": agent_a["id"]},
                    )
                ).json()

                # Non-streaming grounded turn on live PostgreSQL.
                t1 = await client.post(
                    f"/api/v1/conversations/{conv_a['id']}/turns",
                    headers=hdr_a,
                    json={"content": f"Check risk for pg-ground-svc-{tag}"},
                )
                assert t1.status_code == 201, t1.text
                kg1 = t1.json()["assistant_message"]["metadata"]["knowledge_grounding"]
                assert kg1["enabled"] is True
                assert kg1["status"] == "grounded"
                assert kg1["counts"]["verified_facts"] == 1
                assert kg1["counts"]["derived_facts"] == 1
                assert fact_a["id"] in kg1["fact_ids"]
                assert f"pg-ground-rule-{tag}@v1" in kg1["rule_refs"]
                assert "DERIVED (not verified)" in (
                    recorder.recorded[-1].config.system_instruction or ""
                )

                # Streaming grounded turn on live PostgreSQL.
                t2 = await client.post(
                    f"/api/v1/conversations/{conv_a['id']}/turns/stream",
                    headers=hdr_a,
                    json={"content": f"Stream status for pg-ground-svc-{tag}"},
                )
                assert t2.status_code == 200, t2.text
                assert "event: turn.started" in t2.text
                assert "event: turn.completed" in t2.text

                # Strictly read-only: still only 1 persisted fact.
                facts_a = (await client.get("/api/v1/knowledge/facts", headers=hdr_a)).json()
                assert facts_a["total"] == 1

                # User B's grounded agent receives ZERO of User A's private knowledge.
                agent_b = (
                    await client.post(
                        "/api/v1/agents",
                        headers=hdr_b,
                        json={
                            "slug": f"pg-grounded-b-{tag}",
                            "name": "PG Grounded B",
                            "metadata": {"knowledge": {"enabled": True}},
                        },
                    )
                ).json()
                conv_b = (
                    await client.post(
                        "/api/v1/conversations",
                        headers=hdr_b,
                        json={"title": "PG B Conv", "agent_id": agent_b["id"]},
                    )
                ).json()
                tb = await client.post(
                    f"/api/v1/conversations/{conv_b['id']}/turns",
                    headers=hdr_b,
                    json={"content": f"Check pg-ground-svc-{tag}"},
                )
                assert tb.status_code == 201, tb.text
                kgb = tb.json()["assistant_message"]["metadata"]["knowledge_grounding"]
                assert kgb["counts"]["verified_facts"] == 0
                assert kgb["counts"]["derived_facts"] == 0
                assert f"pg-ground-svc-{tag}" not in (
                    recorder.recorded[-1].config.system_instruction or ""
                )

    try:
        asyncio.run(_run())
    finally:
        uids = list(created_uids)
        if uids:
            cleanup_mgr = create_database_manager(live_postgres_settings)
            try:
                with cleanup_mgr.get_engine().begin() as conn:
                    conn.execute(
                        text(
                            "DELETE FROM messages WHERE conversation_id IN "
                            "(SELECT id FROM conversations WHERE owner_id = ANY(:uids))"
                        ),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM conversations WHERE owner_id = ANY(:uids)"),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM agents WHERE owner_id = ANY(:uids)"),
                        {"uids": uids},
                    )
                    conn.execute(
                        text(
                            "DELETE FROM knowledge_fact_evidence WHERE fact_id IN "
                            "(SELECT id FROM knowledge_facts WHERE owner_id = ANY(:uids))"
                        ),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_facts WHERE owner_id = ANY(:uids)"),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_rules WHERE owner_id = ANY(:uids)"),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_sources WHERE owner_id = ANY(:uids)"),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_relations WHERE owner_id = ANY(:uids)"),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_entities WHERE owner_id = ANY(:uids)"),
                        {"uids": uids},
                    )
                    conn.execute(
                        text("DELETE FROM users WHERE id = ANY(:uids)"),
                        {"uids": uids},
                    )
            finally:
                cleanup_mgr.dispose()


def test_tool_execution_engine_postgres_knowledge_tools_and_isolation(
    live_postgres_settings: Settings,
) -> None:
    """Verify all 5 knowledge tools via ToolExecutionEngine against live PostgreSQL."""
    from nexa_ai.execution import (
        ToolExecutionRequest,
        create_knowledge_tool_execution_engine,
    )
    from nexa_ai.tools import ToolAuthorizationContext

    tag = uuid.uuid4().hex[:8]
    db_mgr = create_database_manager(live_postgres_settings)
    uow_factory = lambda: create_unit_of_work(db_mgr)  # noqa: E731
    created_uids: list[uuid.UUID] = []

    try:
        uid_a = uuid.uuid4()
        uid_b = uuid.uuid4()
        created_uids.extend([uid_a, uid_b])
        with create_unit_of_work(db_mgr) as uow:
            uow.session.add_all(
                [
                    User(
                        id=uid_a,
                        email=f"tool-a-{tag}@example.com",
                        display_name="Tool User A",
                        role="user",
                        status="active",
                    ),
                    User(
                        id=uid_b,
                        email=f"tool-b-{tag}@example.com",
                        display_name="Tool User B",
                        role="user",
                        status="active",
                    ),
                ]
            )
            uow.commit()

        knowledge_svc = KnowledgeService(uow_factory)
        graph_svc = KnowledgeGraphService(uow_factory)
        rule_svc = KnowledgeRuleService(uow_factory)
        inference_svc = KnowledgeInferenceService(uow_factory)

        ent_a1 = knowledge_svc.create_entity(
            slug=f"pg-tool-svc-{tag}",
            name=f"PG Tool Service {tag}",
            entity_type="service",
            scope="user",
            actor_user_id=uid_a,
        )
        ent_a2 = knowledge_svc.create_entity(
            slug=f"pg-tool-team-{tag}",
            name=f"PG Tool Team {tag}",
            entity_type="organization",
            scope="user",
            actor_user_id=uid_a,
        )
        rel_dep = knowledge_svc.create_relation(
            slug=f"pg-tool-dep-{tag}",
            name="PG Tool Depends On",
            scope="user",
            actor_user_id=uid_a,
        )
        knowledge_svc.create_relation(
            slug=f"pg-tool-crit-{tag}",
            name="PG Tool Critical",
            scope="user",
            actor_user_id=uid_a,
        )
        src_a = knowledge_svc.create_source(
            source_type="manual",
            title=f"PG Tool Spec {tag}",
            scope="user",
            actor_user_id=uid_a,
        )
        fact_a = knowledge_svc.create_fact(
            subject_entity_id=ent_a1.id,
            relation_id=rel_dep.id,
            object_entity_id=ent_a2.id,
            evidence=[EvidenceInput(source_id=src_a.id, excerpt="Service depends on team.")],
            scope="user",
            actor_user_id=uid_a,
        )
        rule_svc.create_rule(
            slug=f"pg-tool-rule-{tag}",
            name="PG Tool Rule",
            description="Derives critical relation from dependency.",
            condition={
                "node_type": "fact_pattern",
                "subject": {"kind": "var", "name": "?s"},
                "relation_slug": f"pg-tool-dep-{tag}",
                "object": {"kind": "var", "name": "?t"},
            },
            conclusions=[
                {
                    "conclusion_type": "assert_fact",
                    "subject": {"kind": "var", "name": "?s"},
                    "relation_slug": f"pg-tool-crit-{tag}",
                    "object": {"kind": "var", "name": "?t"},
                }
            ],
            scope="user",
            actor_user_id=uid_a,
        )

        engine = create_knowledge_tool_execution_engine(
            knowledge_service=knowledge_svc,
            graph_service=graph_svc,
            inference_service=inference_svc,
            semantic_search_service=None,
        )
        ctx_a = ToolAuthorizationContext.standard_user(uid_a)
        ctx_b = ToolAuthorizationContext.standard_user(uid_b)

        async def _verify() -> None:
            # User A sees own entity; User B does not.
            s_a = await engine.execute(
                ToolExecutionRequest(
                    tool_name="knowledge.search_entities",
                    arguments={"query": f"pg-tool-svc-{tag}"},
                ),
                context=ctx_a,
            )
            assert s_a.result.ok is True
            assert s_a.result.data is not None
            assert s_a.result.data["total"] == 1

            s_b = await engine.execute(
                ToolExecutionRequest(
                    tool_name="knowledge.search_entities",
                    arguments={"query": f"pg-tool-svc-{tag}"},
                ),
                context=ctx_b,
            )
            assert s_b.result.ok is True
            assert s_b.result.data is not None
            assert s_b.result.data["total"] == 0

            # Graph traversal & cross-user anti-enumeration
            g_a = await engine.execute(
                ToolExecutionRequest(
                    tool_name="knowledge.query_graph",
                    arguments={"root_entity_id": str(ent_a1.id), "max_depth": 2},
                ),
                context=ctx_a,
            )
            assert g_a.result.ok is True
            assert g_a.result.data is not None
            assert g_a.result.data["node_count"] == 2
            assert g_a.result.data["edge_count"] == 1

            g_b = await engine.execute(
                ToolExecutionRequest(
                    tool_name="knowledge.query_graph",
                    arguments={"root_entity_id": str(ent_a1.id)},
                ),
                context=ctx_b,
            )
            assert g_b.result.ok is False
            assert g_b.result.error_code == "tool_record_not_found"

            # Lookup fact for User A vs User B
            l_a = await engine.execute(
                ToolExecutionRequest(
                    tool_name="knowledge.lookup_record",
                    arguments={"record_type": "fact", "record_id": str(fact_a.id)},
                ),
                context=ctx_a,
            )
            assert l_a.result.ok is True
            l_b = await engine.execute(
                ToolExecutionRequest(
                    tool_name="knowledge.lookup_record",
                    arguments={"record_type": "fact", "record_id": str(fact_a.id)},
                ),
                context=ctx_b,
            )
            assert l_b.result.ok is False
            assert l_b.result.error_code == "tool_record_not_found"

            # Deterministic read-only inference (no persisted facts)
            before_count = knowledge_svc.list_facts(actor_user_id=uid_a).total
            inf_a = await engine.execute(
                ToolExecutionRequest(
                    tool_name="knowledge.run_inference",
                    arguments={"include_system": False},
                ),
                context=ctx_a,
            )
            assert inf_a.result.ok is True
            assert inf_a.result.data is not None
            assert inf_a.result.data["complete"] is True
            assert inf_a.result.data["derived_fact_count"] == 1
            assert knowledge_svc.list_facts(actor_user_id=uid_a).total == before_count

            # Document retrieval degrades gracefully when Qdrant is not configured
            doc_a = await engine.execute(
                ToolExecutionRequest(
                    tool_name="knowledge.retrieve_documents",
                    arguments={"query": "service dependency"},
                ),
                context=ctx_a,
            )
            assert doc_a.result.ok is True
            assert doc_a.result.data is not None
            assert doc_a.result.data["semantic_available"] is False
            assert doc_a.result.data["degraded_reason"] == "not_configured"

        asyncio.run(_verify())
    finally:
        if created_uids:
            with db_mgr.get_engine().begin() as conn:
                conn.execute(
                    text(
                        "DELETE FROM knowledge_fact_evidence WHERE fact_id IN "
                        "(SELECT id FROM knowledge_facts WHERE owner_id = ANY(:uids))"
                    ),
                    {"uids": created_uids},
                )
                conn.execute(
                    text("DELETE FROM knowledge_facts WHERE owner_id = ANY(:uids)"),
                    {"uids": created_uids},
                )
                conn.execute(
                    text("DELETE FROM knowledge_rules WHERE owner_id = ANY(:uids)"),
                    {"uids": created_uids},
                )
                conn.execute(
                    text("DELETE FROM knowledge_sources WHERE owner_id = ANY(:uids)"),
                    {"uids": created_uids},
                )
                conn.execute(
                    text("DELETE FROM knowledge_relations WHERE owner_id = ANY(:uids)"),
                    {"uids": created_uids},
                )
                conn.execute(
                    text("DELETE FROM knowledge_entities WHERE owner_id = ANY(:uids)"),
                    {"uids": created_uids},
                )
                conn.execute(
                    text("DELETE FROM users WHERE id = ANY(:uids)"),
                    {"uids": created_uids},
                )
        db_mgr.dispose()
