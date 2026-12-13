"""Unit tests for Phase 4.0b-1 KnowledgeGraphService traversal, search, and isolation."""

from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from nexa_ai.core.exceptions import NotFoundError, ValidationError
from nexa_ai.core.orm import Base
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.contracts import EvidenceInput
from nexa_ai.knowledge.graph import (
    MAX_GRAPH_DEPTH,
    MAX_GRAPH_EDGES,
    MAX_GRAPH_NODES,
    GraphPathQuery,
    GraphTraversalQuery,
    KnowledgeGraphService,
)
from nexa_ai.knowledge.models import (  # noqa: F401
    KnowledgeEntity,
    KnowledgeFact,
    KnowledgeFactEvidence,
    KnowledgeRelation,
    KnowledgeSource,
)
from nexa_ai.knowledge.services import KnowledgeService
from nexa_ai.security.models import User

pytestmark = pytest.mark.unit


@pytest.fixture
def graph_env() -> Generator[
    tuple[KnowledgeService, KnowledgeGraphService, uuid.UUID, uuid.UUID],
    None,
    None,
]:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_conn: object, _record: object) -> None:
        cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine,
        class_=Session,
        expire_on_commit=False,
        autoflush=False,
    )
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    with session_factory() as session:
        session.add_all(
            [
                User(
                    id=user_a,
                    email="graph_a@example.com",
                    display_name="Graph A",
                    role="user",
                    status="active",
                ),
                User(
                    id=user_b,
                    email="graph_b@example.com",
                    display_name="Graph B",
                    role="user",
                    status="active",
                ),
            ]
        )
        session.commit()

    def _uow() -> UnitOfWork:
        return UnitOfWork(session_factory=session_factory)

    try:
        yield KnowledgeService(_uow), KnowledgeGraphService(_uow), user_a, user_b
    finally:
        engine.dispose()


def test_invalid_graph_query_parameters_and_empty_graph(
    graph_env: tuple[KnowledgeService, KnowledgeGraphService, uuid.UUID, uuid.UUID],
) -> None:
    svc, graph_svc, user_a, _ = graph_env
    eid = uuid.uuid4()

    for bad_depth in (0, MAX_GRAPH_DEPTH + 1, True):
        with pytest.raises(ValidationError):
            GraphTraversalQuery(root_entity_id=eid, max_depth=bad_depth)  # type: ignore[arg-type]

    for bad_nodes in (0, MAX_GRAPH_NODES + 1, False):
        with pytest.raises(ValidationError):
            GraphTraversalQuery(root_entity_id=eid, max_nodes=bad_nodes)  # type: ignore[arg-type]

    for bad_edges in (0, MAX_GRAPH_EDGES + 1, True):
        with pytest.raises(ValidationError):
            GraphTraversalQuery(root_entity_id=eid, max_edges=bad_edges)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        GraphTraversalQuery(root_entity_id=eid, direction="sideways")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        GraphTraversalQuery(root_entity_id=eid, as_of=datetime(2026, 1, 1))

    with pytest.raises(ValidationError):
        GraphTraversalQuery(root_entity_id=eid, min_confidence=1.5)

    isolated = svc.create_entity(
        slug="isolated-node",
        name="Isolated Node",
        entity_type="concept",
        scope="user",
        actor_user_id=user_a,
    )
    sub = graph_svc.traverse_subgraph(
        GraphTraversalQuery(root_entity_id=isolated.id, max_depth=3),
        actor_user_id=user_a,
    )
    assert sub.root_entity_id == isolated.id
    assert [n.id for n in sub.nodes] == [isolated.id]
    assert sub.edges == ()
    assert sub.literal_facts == ()
    assert sub.depth_reached == 0
    assert sub.truncated is False

    # GraphPathQuery & relation_ids / verification_statuses validation.
    with pytest.raises(ValidationError):
        GraphPathQuery(source_entity_id=eid, target_entity_id=eid, max_depth=0)
    with pytest.raises(ValidationError):
        GraphTraversalQuery(
            root_entity_id=eid,
            relation_ids="not-a-uuid-sequence",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        GraphTraversalQuery(
            root_entity_id=eid,
            verification_statuses="verified",  # type: ignore[arg-type]
        )


def test_multihop_directions_cycles_literals_and_provenance(
    graph_env: tuple[KnowledgeService, KnowledgeGraphService, uuid.UUID, uuid.UUID],
) -> None:
    svc, graph_svc, user_a, _ = graph_env

    n1 = svc.create_entity(
        slug="n1", name="N1", entity_type="concept", scope="user", actor_user_id=user_a
    )
    n2 = svc.create_entity(
        slug="n2", name="N2", entity_type="concept", scope="user", actor_user_id=user_a
    )
    n3 = svc.create_entity(
        slug="n3", name="N3", entity_type="concept", scope="user", actor_user_id=user_a
    )
    n4 = svc.create_entity(
        slug="n4", name="N4", entity_type="concept", scope="user", actor_user_id=user_a
    )

    rel_link = svc.create_relation(
        slug="links-to",
        name="Links To",
        allows_cycles=True,
        scope="user",
        actor_user_id=user_a,
    )
    rel_tag = svc.create_relation(
        slug="has-tag",
        name="Has Tag",
        scope="user",
        actor_user_id=user_a,
    )
    src = svc.create_source(
        source_type="document",
        title="Graph Source",
        scope="user",
        actor_user_id=user_a,
    )

    # Graph with cycle: N1 -> N2 -> N3 -> N1, plus N3 -> N4 and literal on N1.
    svc.create_fact(
        subject_entity_id=n1.id,
        relation_id=rel_link.id,
        object_entity_id=n2.id,
        evidence=[EvidenceInput(source_id=src.id, excerpt="e12", locator="1")],
        scope="user",
        actor_user_id=user_a,
    )
    svc.create_fact(
        subject_entity_id=n2.id,
        relation_id=rel_link.id,
        object_entity_id=n3.id,
        evidence=[EvidenceInput(source_id=src.id, excerpt="e23", locator="2")],
        scope="user",
        actor_user_id=user_a,
    )
    svc.create_fact(
        subject_entity_id=n3.id,
        relation_id=rel_link.id,
        object_entity_id=n1.id,
        evidence=[EvidenceInput(source_id=src.id, excerpt="e31", locator="3")],
        scope="user",
        actor_user_id=user_a,
    )
    svc.create_fact(
        subject_entity_id=n3.id,
        relation_id=rel_link.id,
        object_entity_id=n4.id,
        evidence=[EvidenceInput(source_id=src.id, excerpt="e34", locator="4")],
        scope="user",
        actor_user_id=user_a,
    )
    svc.create_fact(
        subject_entity_id=n1.id,
        relation_id=rel_tag.id,
        object_value="core",
        object_datatype="string",
        evidence=[EvidenceInput(source_id=src.id, excerpt="lit1", locator="5")],
        scope="user",
        actor_user_id=user_a,
    )

    # 1-hop outgoing from N1: reaches N2 + literal fact.
    one_hop = graph_svc.traverse_subgraph(
        GraphTraversalQuery(root_entity_id=n1.id, max_depth=1, direction="outgoing"),
        actor_user_id=user_a,
    )
    assert [n.id for n in one_hop.nodes] == [n1.id, n2.id]
    assert len(one_hop.edges) == 1
    assert len(one_hop.literal_facts) == 1
    assert len(one_hop.edges[0].evidence) == 1
    assert one_hop.edges[0].evidence[0].excerpt == "e12"

    # 2-hop outgoing from N1: reaches N2 and N3, plus literal excluded when include_literals=False.
    two_hop = graph_svc.traverse_subgraph(
        GraphTraversalQuery(
            root_entity_id=n1.id,
            max_depth=2,
            direction="outgoing",
            include_literals=False,
        ),
        actor_user_id=user_a,
    )
    assert {n.id for n in two_hop.nodes} == {n1.id, n2.id, n3.id}
    assert two_hop.literal_facts == ()

    # 3-hop outgoing handles cycle back to N1 without duplicating nodes or edges and reaches N4.
    three_hop = graph_svc.traverse_subgraph(
        GraphTraversalQuery(root_entity_id=n1.id, max_depth=3, direction="outgoing"),
        actor_user_id=user_a,
    )
    assert {n.id for n in three_hop.nodes} == {n1.id, n2.id, n3.id, n4.id}
    assert len({e.id for e in three_hop.edges}) == 4

    # Incoming 1-hop to N1 finds N3 -> N1.
    incoming = graph_svc.traverse_subgraph(
        GraphTraversalQuery(
            root_entity_id=n1.id,
            max_depth=1,
            direction="incoming",
            include_literals=False,
        ),
        actor_user_id=user_a,
    )
    assert {n.id for n in incoming.nodes} == {n1.id, n3.id}
    assert len(incoming.edges) == 1

    # Bidirectional 1-hop from N1 finds N2 (outgoing) and N3 (incoming).
    bidir = graph_svc.traverse_subgraph(
        GraphTraversalQuery(
            root_entity_id=n1.id,
            max_depth=1,
            direction="both",
            include_literals=False,
        ),
        actor_user_id=user_a,
    )
    assert {n.id for n in bidir.nodes} == {n1.id, n2.id, n3.id}


def test_limits_shortest_path_and_filters(
    graph_env: tuple[KnowledgeService, KnowledgeGraphService, uuid.UUID, uuid.UUID],
) -> None:
    svc, graph_svc, user_a, _ = graph_env

    a = svc.create_entity(
        slug="pa", name="PA", entity_type="concept", scope="user", actor_user_id=user_a
    )
    b = svc.create_entity(
        slug="pb", name="PB", entity_type="concept", scope="user", actor_user_id=user_a
    )
    c = svc.create_entity(
        slug="pc", name="PC", entity_type="concept", scope="user", actor_user_id=user_a
    )
    d = svc.create_entity(
        slug="pd", name="PD", entity_type="concept", scope="user", actor_user_id=user_a
    )

    r1 = svc.create_relation(slug="r1", name="R1", scope="user", actor_user_id=user_a)
    r2 = svc.create_relation(slug="r2", name="R2", scope="user", actor_user_id=user_a)
    src = svc.create_source(source_type="manual", title="S", scope="user", actor_user_id=user_a)

    t0 = datetime(2026, 6, 1, tzinfo=UTC)
    svc.create_fact(
        subject_entity_id=a.id,
        relation_id=r1.id,
        object_entity_id=b.id,
        confidence=0.9,
        verification_status="verified",
        valid_from=t0,
        valid_until=t0 + timedelta(days=5),
        evidence=[EvidenceInput(source_id=src.id, locator="1")],
        scope="user",
        actor_user_id=user_a,
    )
    svc.create_fact(
        subject_entity_id=b.id,
        relation_id=r2.id,
        object_entity_id=c.id,
        confidence=0.4,
        verification_status="unverified",
        evidence=[EvidenceInput(source_id=src.id, locator="2")],
        scope="user",
        actor_user_id=user_a,
    )
    svc.create_fact(
        subject_entity_id=a.id,
        relation_id=r2.id,
        object_entity_id=c.id,
        polarity="negated",
        confidence=0.95,
        verification_status="verified",
        evidence=[EvidenceInput(source_id=src.id, locator="3")],
        scope="user",
        actor_user_id=user_a,
    )

    # Node limit truncation.
    node_capped = graph_svc.traverse_subgraph(
        GraphTraversalQuery(root_entity_id=a.id, max_depth=3, max_nodes=2, direction="outgoing"),
        actor_user_id=user_a,
    )
    assert node_capped.truncated is True
    assert len(node_capped.nodes) <= 2

    # Edge limit truncation.
    edge_capped = graph_svc.traverse_subgraph(
        GraphTraversalQuery(root_entity_id=a.id, max_depth=3, max_edges=1, direction="outgoing"),
        actor_user_id=user_a,
    )
    assert edge_capped.truncated is True
    assert len(edge_capped.edges) == 1

    # Shortest path (affirmed) A -> B -> C; D is unreachable.
    path_ac = graph_svc.find_shortest_path(
        GraphPathQuery(source_entity_id=a.id, target_entity_id=c.id, direction="outgoing"),
        actor_user_id=user_a,
    )
    assert path_ac.found is True
    assert len(path_ac.path) == 2
    assert [n.id for n in path_ac.nodes] == [a.id, b.id, c.id]

    path_ad = graph_svc.find_shortest_path(
        GraphPathQuery(source_entity_id=a.id, target_entity_id=d.id, direction="outgoing"),
        actor_user_id=user_a,
    )
    assert path_ad.found is False
    assert path_ad.truncated is False

    # Confidence & verification filters block B -> C (confidence=0.4, unverified).
    filtered_path = graph_svc.find_shortest_path(
        GraphPathQuery(
            source_entity_id=a.id,
            target_entity_id=c.id,
            min_confidence=0.8,
            verification_statuses=("verified",),
        ),
        actor_user_id=user_a,
    )
    assert filtered_path.found is False

    # Temporal filter excludes A -> B outside [valid_from, valid_until].
    expired = graph_svc.traverse_subgraph(
        GraphTraversalQuery(
            root_entity_id=a.id,
            max_depth=2,
            as_of=t0 + timedelta(days=10),
        ),
        actor_user_id=user_a,
    )
    assert {e.relation_id for e in expired.edges} == {r2.id}

    # Relation & polarity filter selects only negated r2.
    negated = graph_svc.traverse_subgraph(
        GraphTraversalQuery(
            root_entity_id=a.id,
            max_depth=1,
            relation_ids=(r2.id,),
            polarity="negated",
        ),
        actor_user_id=user_a,
    )
    assert len(negated.edges) == 1
    assert negated.edges[0].polarity == "negated"


def test_user_isolation_shared_system_entities_and_entity_search(
    graph_env: tuple[KnowledgeService, KnowledgeGraphService, uuid.UUID, uuid.UUID],
) -> None:
    svc, graph_svc, user_a, user_b = graph_env

    sys_hub = svc.create_entity(
        slug="shared-hub",
        name="Shared Hub",
        entity_type="concept",
        scope="system",
        is_admin=True,
    )
    sys_rel = svc.create_relation(
        slug="connected-to",
        name="Connected To",
        scope="system",
        is_admin=True,
    )
    priv_a = svc.create_entity(
        slug="secret-alpha-100-pct",
        name="Secret Alpha 100%",
        entity_type="concept",
        scope="user",
        actor_user_id=user_a,
    )
    priv_b = svc.create_entity(
        slug="secret-beta",
        name="Secret Beta",
        entity_type="concept",
        scope="user",
        actor_user_id=user_b,
    )
    src_a = svc.create_source(source_type="manual", title="SA", scope="user", actor_user_id=user_a)
    src_b = svc.create_source(source_type="manual", title="SB", scope="user", actor_user_id=user_b)

    svc.create_fact(
        subject_entity_id=sys_hub.id,
        relation_id=sys_rel.id,
        object_entity_id=priv_a.id,
        evidence=[EvidenceInput(source_id=src_a.id)],
        scope="user",
        actor_user_id=user_a,
    )
    svc.create_fact(
        subject_entity_id=sys_hub.id,
        relation_id=sys_rel.id,
        object_entity_id=priv_b.id,
        evidence=[EvidenceInput(source_id=src_b.id)],
        scope="user",
        actor_user_id=user_b,
    )

    # Traversing from shared system hub as User A only reveals User A's branch, never User B's.
    sub_a = graph_svc.traverse_subgraph(
        GraphTraversalQuery(root_entity_id=sys_hub.id, max_depth=2, direction="outgoing"),
        actor_user_id=user_a,
    )
    assert {n.id for n in sub_a.nodes} == {sys_hub.id, priv_a.id}

    # Inaccessible root or target raises NotFoundError (anti-enumeration).
    with pytest.raises(NotFoundError):
        graph_svc.traverse_subgraph(
            GraphTraversalQuery(root_entity_id=priv_a.id),
            actor_user_id=user_b,
        )
    with pytest.raises(NotFoundError):
        graph_svc.find_shortest_path(
            GraphPathQuery(source_entity_id=sys_hub.id, target_entity_id=priv_a.id),
            actor_user_id=user_b,
        )

    # Entity search escapes '%' wildcard and isolates user entities.
    search_a = graph_svc.search_entities(query="100%", actor_user_id=user_a, limit=10, offset=0)
    assert search_a.total == 1
    assert search_a.items[0].id == priv_a.id

    search_b = graph_svc.search_entities(query="Alpha", actor_user_id=user_b, limit=10, offset=0)
    assert search_b.total == 0


def test_shortest_path_edge_budget_truncation_directions_and_seen_facts(
    graph_env: tuple[KnowledgeService, KnowledgeGraphService, uuid.UUID, uuid.UUID],
) -> None:
    svc, graph_svc, user_a, _ = graph_env

    s = svc.create_entity(
        slug="s", name="S", entity_type="concept", scope="user", actor_user_id=user_a
    )
    b = svc.create_entity(
        slug="b", name="B", entity_type="concept", scope="user", actor_user_id=user_a
    )
    t = svc.create_entity(
        slug="t", name="T", entity_type="concept", scope="user", actor_user_id=user_a
    )
    d = svc.create_entity(
        slug="d", name="D", entity_type="concept", scope="user", actor_user_id=user_a
    )
    e = svc.create_entity(
        slug="e", name="E", entity_type="concept", scope="user", actor_user_id=user_a
    )

    rel = svc.create_relation(slug="step", name="Step", scope="user", actor_user_id=user_a)
    src = svc.create_source(source_type="manual", title="Src", scope="user", actor_user_id=user_a)

    # S -> B, S -> T, S -> D (3 outgoing edges from S), plus B -> E.
    f_sb = svc.create_fact(
        subject_entity_id=s.id,
        relation_id=rel.id,
        object_entity_id=b.id,
        evidence=[EvidenceInput(source_id=src.id, locator="1")],
        scope="user",
        actor_user_id=user_a,
    )
    f_st = svc.create_fact(
        subject_entity_id=s.id,
        relation_id=rel.id,
        object_entity_id=t.id,
        evidence=[EvidenceInput(source_id=src.id, locator="2")],
        scope="user",
        actor_user_id=user_a,
    )
    f_sd = svc.create_fact(
        subject_entity_id=s.id,
        relation_id=rel.id,
        object_entity_id=d.id,
        evidence=[EvidenceInput(source_id=src.id, locator="3")],
        scope="user",
        actor_user_id=user_a,
    )
    f_be = svc.create_fact(
        subject_entity_id=b.id,
        relation_id=rel.id,
        object_entity_id=e.id,
        evidence=[EvidenceInput(source_id=src.id, locator="4")],
        scope="user",
        actor_user_id=user_a,
    )

    # Assign strictly increasing timestamps so (created_at ASC, id ASC) is deterministic.
    base_ts = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    with svc._uow_factory() as uow:
        for offset_sec, fid in enumerate((f_sb.id, f_st.id, f_sd.id, f_be.id)):
            orm_fact = uow.session.get(KnowledgeFact, fid)
            assert orm_fact is not None
            orm_fact.created_at = base_ts + timedelta(seconds=offset_sec)
        uow.commit()

    # source == target returns found=True immediately.
    self_path = graph_svc.find_shortest_path(
        GraphPathQuery(source_entity_id=s.id, target_entity_id=s.id),
        actor_user_id=user_a,
    )
    assert self_path.found is True
    assert self_path.path == ()
    assert [n.id for n in self_path.nodes] == [s.id]

    # Regression for HIGH finding: max_edges=2 with 3 outgoing edges MUST still inspect S -> T.
    found_within_budget = graph_svc.find_shortest_path(
        GraphPathQuery(source_entity_id=s.id, target_entity_id=t.id, max_edges=2),
        actor_user_id=user_a,
    )
    assert found_within_budget.found is True
    assert [n.id for n in found_within_budget.nodes] == [s.id, t.id]

    # Truncation by max_depth, max_nodes, and max_edges.
    depth_trunc = graph_svc.find_shortest_path(
        GraphPathQuery(source_entity_id=s.id, target_entity_id=e.id, max_depth=1),
        actor_user_id=user_a,
    )
    assert depth_trunc.found is False
    assert depth_trunc.truncated is True

    node_trunc = graph_svc.find_shortest_path(
        GraphPathQuery(source_entity_id=s.id, target_entity_id=e.id, max_nodes=2),
        actor_user_id=user_a,
    )
    assert node_trunc.found is False
    assert node_trunc.truncated is True

    edge_trunc = graph_svc.find_shortest_path(
        GraphPathQuery(source_entity_id=s.id, target_entity_id=e.id, max_edges=1),
        actor_user_id=user_a,
    )
    assert edge_trunc.found is False
    assert edge_trunc.truncated is True

    # Incoming and bidirectional shortest paths.
    incoming_path = graph_svc.find_shortest_path(
        GraphPathQuery(source_entity_id=e.id, target_entity_id=s.id, direction="incoming"),
        actor_user_id=user_a,
    )
    assert incoming_path.found is True
    assert [n.id for n in incoming_path.nodes] == [e.id, b.id, s.id]

    bidir_path = graph_svc.find_shortest_path(
        GraphPathQuery(source_entity_id=e.id, target_entity_id=t.id, direction="both"),
        actor_user_id=user_a,
    )
    assert bidir_path.found is True
    assert [n.id for n in bidir_path.nodes] == [e.id, b.id, s.id, t.id]

    # Regression for MEDIUM finding: bidirectional traversal at depth 2 with max_edges=4
    # must exclude depth-1 seen facts in SQL and collect all 4 edges without premature truncation.
    bidir_sub = graph_svc.traverse_subgraph(
        GraphTraversalQuery(
            root_entity_id=s.id,
            max_depth=2,
            max_edges=4,
            direction="both",
        ),
        actor_user_id=user_a,
    )
    assert len(bidir_sub.edges) == 4
    assert bidir_sub.truncated is False


def test_anonymous_system_visibility_deleted_neighbors_and_search_edge_cases(
    graph_env: tuple[KnowledgeService, KnowledgeGraphService, uuid.UUID, uuid.UUID],
) -> None:
    svc, graph_svc, user_a, _ = graph_env

    sys_a = svc.create_entity(
        slug="sys-a-under",
        name="Sys A_Under",
        entity_type="concept",
        scope="system",
        is_admin=True,
    )
    sys_b = svc.create_entity(
        slug="sys-b-slash",
        name="Sys B\\Slash",
        entity_type="concept",
        scope="system",
        is_admin=True,
    )
    sys_rel = svc.create_relation(
        slug="sys-rel",
        name="Sys Rel",
        scope="system",
        is_admin=True,
    )
    sys_src = svc.create_source(
        source_type="system_seed",
        title="Sys Seed",
        scope="system",
        is_admin=True,
    )
    priv_deleted = svc.create_entity(
        slug="priv-del",
        name="Priv Del",
        entity_type="concept",
        scope="user",
        actor_user_id=user_a,
    )
    priv_src = svc.create_source(
        source_type="manual",
        title="Priv Src",
        scope="user",
        actor_user_id=user_a,
    )

    svc.create_fact(
        subject_entity_id=sys_a.id,
        relation_id=sys_rel.id,
        object_entity_id=sys_b.id,
        evidence=[EvidenceInput(source_id=sys_src.id, locator="1")],
        scope="system",
        is_admin=True,
    )
    svc.create_fact(
        subject_entity_id=sys_a.id,
        relation_id=sys_rel.id,
        object_entity_id=priv_deleted.id,
        evidence=[EvidenceInput(source_id=priv_src.id, locator="2")],
        scope="user",
        actor_user_id=user_a,
    )
    svc.delete_entity(priv_deleted.id, expected_version=1, actor_user_id=user_a)

    # Deleted neighbor entity is excluded; invisible/deleted endpoint does not consume edge budget.
    anon_sub = graph_svc.traverse_subgraph(
        GraphTraversalQuery(root_entity_id=sys_a.id, max_depth=1, max_edges=1),
        actor_user_id=None,
    )
    assert {n.id for n in anon_sub.nodes} == {sys_a.id, sys_b.id}
    assert len(anon_sub.edges) == 1

    user_sub = graph_svc.traverse_subgraph(
        GraphTraversalQuery(root_entity_id=sys_a.id, max_depth=1, max_edges=1),
        actor_user_id=user_a,
    )
    assert {n.id for n in user_sub.nodes} == {sys_a.id, sys_b.id}
    assert user_sub.truncated is False

    # Search escaping for '_' and '\\', pagination, empty page, and NUL/length/surrogate rejection.
    under_res = graph_svc.search_entities(query="_under", actor_user_id=None)
    assert [i.id for i in under_res.items] == [sys_a.id]

    slash_res = graph_svc.search_entities(query="\\", actor_user_id=None)
    assert [i.id for i in slash_res.items] == [sys_b.id]

    page_1 = graph_svc.search_entities(query="Sys", actor_user_id=None, limit=1, offset=0)
    page_2 = graph_svc.search_entities(query="Sys", actor_user_id=None, limit=1, offset=1)
    page_empty = graph_svc.search_entities(query="Sys", actor_user_id=None, limit=1, offset=5)
    assert page_1.total == 2
    assert len(page_1.items) == 1
    assert len(page_2.items) == 1
    assert page_1.items[0].id != page_2.items[0].id
    assert page_empty.items == ()

    for bad_q in ("bad\x00query", "bad\ud800query", "x" * 201):
        with pytest.raises(ValidationError):
            graph_svc.search_entities(query=bad_q, actor_user_id=None)


def test_sql_endpoint_filtering_skips_deleted_neighbors_before_limit(
    graph_env: tuple[KnowledgeService, KnowledgeGraphService, uuid.UUID, uuid.UUID],
) -> None:
    svc, graph_svc, user_a, _ = graph_env

    rel = svc.create_relation(slug="rel-del-filter", name="Rel", scope="user", actor_user_id=user_a)
    src = svc.create_source(source_type="manual", title="Src", scope="user", actor_user_id=user_a)
    root = svc.create_entity(
        slug="root-del-filter",
        name="Root",
        entity_type="concept",
        scope="user",
        actor_user_id=user_a,
    )
    del_1 = svc.create_entity(
        slug="del-1",
        name="Del 1",
        entity_type="concept",
        scope="user",
        actor_user_id=user_a,
    )
    del_2 = svc.create_entity(
        slug="del-2",
        name="Del 2",
        entity_type="concept",
        scope="user",
        actor_user_id=user_a,
    )
    act_1 = svc.create_entity(
        slug="act-1",
        name="Act 1",
        entity_type="concept",
        scope="user",
        actor_user_id=user_a,
    )

    svc.create_fact(
        subject_entity_id=root.id,
        relation_id=rel.id,
        object_entity_id=del_1.id,
        evidence=[EvidenceInput(source_id=src.id, locator="d1")],
        scope="user",
        actor_user_id=user_a,
    )
    svc.create_fact(
        subject_entity_id=root.id,
        relation_id=rel.id,
        object_entity_id=del_2.id,
        evidence=[EvidenceInput(source_id=src.id, locator="d2")],
        scope="user",
        actor_user_id=user_a,
    )
    f_act = svc.create_fact(
        subject_entity_id=root.id,
        relation_id=rel.id,
        object_entity_id=act_1.id,
        evidence=[EvidenceInput(source_id=src.id, locator="a1")],
        scope="user",
        actor_user_id=user_a,
    )
    svc.delete_entity(del_1.id, expected_version=1, actor_user_id=user_a)
    svc.delete_entity(del_2.id, expected_version=1, actor_user_id=user_a)

    sub = graph_svc.traverse_subgraph(
        GraphTraversalQuery(root_entity_id=root.id, max_depth=1, max_edges=1),
        actor_user_id=user_a,
    )
    assert [e.id for e in sub.edges] == [f_act.id]
    assert {n.id for n in sub.nodes} == {root.id, act_1.id}
    assert sub.truncated is False

    path = graph_svc.find_shortest_path(
        GraphPathQuery(
            source_entity_id=root.id,
            target_entity_id=act_1.id,
            max_depth=2,
            max_edges=1,
        ),
        actor_user_id=user_a,
    )
    assert path.found is True
    assert path.truncated is False
    assert [e.id for e in path.path] == [f_act.id]
