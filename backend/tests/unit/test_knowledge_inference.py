"""Unit tests for Phase 4.1b Deterministic Inference Engine and KnowledgeInferenceService."""

from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from nexa_ai.core.exceptions import PermissionDeniedError, ValidationError
from nexa_ai.core.orm import Base
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge import (
    AndNode,
    AssertFactConclusion,
    BackwardChainQuery,
    ComparisonNode,
    EmitFlagConclusion,
    EntityRefTerm,
    EntityTypeNode,
    EvidenceInput,
    FactPatternNode,
    InferenceLimits,
    KnowledgeInferenceService,
    KnowledgeRuleService,
    KnowledgeService,
    KnowledgeSnapshot,
    LiteralListTerm,
    LiteralTerm,
    NotNode,
    OrNode,
    VarTerm,
    run_backward_chaining,
    run_forward_chaining,
)
from nexa_ai.security.models import User

pytestmark = pytest.mark.unit


@pytest.fixture
def inference_services_and_users() -> Generator[
    tuple[
        KnowledgeService,
        KnowledgeRuleService,
        KnowledgeInferenceService,
        uuid.UUID,
        uuid.UUID,
    ],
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
    session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)

    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    with session_factory() as session:
        session.add_all(
            [
                User(
                    id=user_a,
                    email="inf_a@example.com",
                    display_name="Inference User A",
                    role="user",
                    status="active",
                ),
                User(
                    id=user_b,
                    email="inf_b@example.com",
                    display_name="Inference User B",
                    role="user",
                    status="active",
                ),
            ]
        )
        session.commit()

    def _uow() -> UnitOfWork:
        return UnitOfWork(session_factory=session_factory)

    yield (
        KnowledgeService(_uow),
        KnowledgeRuleService(_uow),
        KnowledgeInferenceService(_uow),
        user_a,
        user_b,
    )
    engine.dispose()


def test_forward_chaining_all_ast_conditions_confidence_flags_and_determinism(
    inference_services_and_users: tuple[
        KnowledgeService,
        KnowledgeRuleService,
        KnowledgeInferenceService,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    kb_svc, rule_svc, inf_svc, user_a, _ = inference_services_and_users

    src = kb_svc.create_source(
        source_type="manual",
        title="Ops Catalog",
        scope="user",
        actor_user_id=user_a,
    )
    svc_api = kb_svc.create_entity(
        slug="prod-api",
        name="Prod API",
        entity_type="service",
        actor_user_id=user_a,
    )
    svc_dev = kb_svc.create_entity(
        slug="dev-api",
        name="Dev API",
        entity_type="service",
        actor_user_id=user_a,
    )
    rel_score = kb_svc.create_relation(
        slug="has-risk-score",
        name="Has Risk Score",
        actor_user_id=user_a,
    )
    rel_tier = kb_svc.create_relation(
        slug="has-tier",
        name="Has Tier",
        actor_user_id=user_a,
    )
    rel_env = kb_svc.create_relation(
        slug="has-env",
        name="Has Env",
        actor_user_id=user_a,
    )
    rel_review = kb_svc.create_relation(
        slug="requires-review",
        name="Requires Review",
        actor_user_id=user_a,
    )
    rel_escalate = kb_svc.create_relation(
        slug="escalate-to-ciso",
        name="Escalate to CISO",
        actor_user_id=user_a,
    )

    f_score = kb_svc.create_fact(
        subject_entity_id=svc_api.id,
        relation_id=rel_score.id,
        object_value="85",
        object_datatype="number",
        confidence=0.9,
        evidence=[EvidenceInput(source_id=src.id, locator="r1")],
        actor_user_id=user_a,
    )
    f_tier = kb_svc.create_fact(
        subject_entity_id=svc_api.id,
        relation_id=rel_tier.id,
        object_value="critical",
        object_datatype="string",
        confidence=0.8,
        evidence=[EvidenceInput(source_id=src.id, locator="r2")],
        actor_user_id=user_a,
    )
    kb_svc.create_fact(
        subject_entity_id=svc_api.id,
        relation_id=rel_env.id,
        object_value="prod-us-east",
        object_datatype="string",
        confidence=1.0,
        evidence=[EvidenceInput(source_id=src.id, locator="r3")],
        actor_user_id=user_a,
    )
    # Dev service has low score and should not trigger.
    kb_svc.create_fact(
        subject_entity_id=svc_dev.id,
        relation_id=rel_score.id,
        object_value="20",
        object_datatype="number",
        confidence=0.9,
        evidence=[EvidenceInput(source_id=src.id, locator="r4")],
        actor_user_id=user_a,
    )

    # Rule 1 (order-independent AND + ComparisonNode + OrNode + min_premise + flag)
    r1 = rule_svc.create_rule(
        slug="high-risk-review",
        name="High Risk Review",
        priority=50,
        condition=AndNode(
            children=(
                ComparisonNode(
                    left=VarTerm("?score"),
                    operator="gte",
                    right=LiteralTerm("80", "number"),
                ),
                ComparisonNode(
                    left=VarTerm("?tier"),
                    operator="in",
                    right=LiteralListTerm(datatype="string", values=("critical", "high")),
                ),
                ComparisonNode(
                    left=VarTerm("?env"),
                    operator="starts_with",
                    right=LiteralTerm("prod-", "string"),
                ),
                EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
                FactPatternNode(
                    subject=VarTerm("?x"),
                    relation_slug="has-risk-score",
                    object=VarTerm("?score"),
                    min_confidence=0.7,
                ),
                OrNode(
                    children=(
                        FactPatternNode(
                            subject=VarTerm("?x"),
                            relation_slug="has-tier",
                            object=VarTerm("?tier"),
                        ),
                        FactPatternNode(
                            subject=VarTerm("?x"),
                            relation_slug="has-tier",
                            object=VarTerm("?tier"),
                        ),
                    )
                ),
                FactPatternNode(
                    subject=VarTerm("?x"),
                    relation_slug="has-env",
                    object=VarTerm("?env"),
                ),
            )
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="requires-review",
                object=LiteralTerm("true", "boolean"),
                confidence_mode="min_premise",
                confidence_value=0.9,
            ),
            EmitFlagConclusion(
                flag_code="review-needed",
                target=VarTerm("?x"),
                severity="warning",
                message_template="Service ?x in ?env scored ?score (tier ?tier).",
            ),
        ],
        actor_user_id=user_a,
    )

    # Rule 2 (multi-step chaining from Rule 1's derived fact + product_premise)
    r2 = rule_svc.create_rule(
        slug="escalate-review",
        name="Escalate Review",
        priority=20,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="requires-review",
            object=LiteralTerm("true", "boolean"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="escalate-to-ciso",
                object=LiteralTerm("true", "boolean"),
                confidence_mode="product_premise",
                confidence_value=0.5,
            )
        ],
        actor_user_id=user_a,
    )

    res1 = inf_svc.run_forward(actor_user_id=user_a)
    res2 = inf_svc.run_forward(actor_user_id=user_a)

    # Bit-for-bit determinism across repeated runs (no random trace IDs).
    assert res1 == res2
    assert res1.trace == res2.trace
    assert res1.complete is True
    assert res1.truncated is False
    assert res1.termination_reason == "fixpoint"
    assert len(res1.derived_facts) == 2

    by_rel = {d.relation_id: d for d in res1.derived_facts}
    d_review = by_rel[rel_review.id]
    d_escalate = by_rel[rel_escalate.id]

    assert d_review.subject_entity_id == svc_api.id
    assert d_review.derived_by_rule_id == r1.id
    assert d_review.confidence == round(min(0.9, 0.8, 1.0) * 0.9, 6)
    assert f_score.id in d_review.premise_fact_ids
    assert f_tier.id in d_review.premise_fact_ids
    assert d_review.derivation_depth == 1

    assert d_escalate.subject_entity_id == svc_api.id
    assert d_escalate.derived_by_rule_id == r2.id
    assert d_escalate.confidence == round(d_review.confidence * 0.5, 6)
    assert d_review.canonical_key in d_escalate.premise_derived_keys
    assert d_escalate.derivation_depth == 2

    assert len(res1.emitted_flags) == 1
    flag = res1.emitted_flags[0]
    assert flag.flag_code == "review-needed"
    assert flag.target_entity_id == svc_api.id
    assert flag.message == "Service prod-api in prod-us-east scored 85 (tier critical)."

    # Default persist_derived=False leaves DB fact count unchanged.
    assert kb_svc.list_facts(actor_user_id=user_a).total == 4


def test_stratified_negation_unstratifiable_cycle_and_truncated_snapshot_safety(
    inference_services_and_users: tuple[
        KnowledgeService,
        KnowledgeRuleService,
        KnowledgeInferenceService,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    kb_svc, rule_svc, inf_svc, user_a, _ = inference_services_and_users
    src = kb_svc.create_source(
        source_type="manual",
        title="Stratification Src",
        actor_user_id=user_a,
    )
    svc = kb_svc.create_entity(
        slug="svc-a",
        name="Service A",
        entity_type="service",
        actor_user_id=user_a,
    )
    board = kb_svc.create_entity(
        slug="sec-board",
        name="Security Board",
        entity_type="team",
        actor_user_id=user_a,
    )
    rel_reviewed = kb_svc.create_relation(slug="reviewed-by", name="Reviewed", actor_user_id=user_a)
    kb_svc.create_relation(slug="approved-by", name="Approved", actor_user_id=user_a)
    kb_svc.create_relation(slug="unapproved", name="Unapproved", actor_user_id=user_a)

    kb_svc.create_fact(
        subject_entity_id=svc.id,
        relation_id=rel_reviewed.id,
        object_entity_id=board.id,
        evidence=[EvidenceInput(source_id=src.id, locator="s1")],
        actor_user_id=user_a,
    )

    # High-priority rule (priority 100) uses NOT approved-by -> unapproved (Stratum 1).
    # Low-priority rule (priority 10) derives approved-by from reviewed-by (Stratum 0).
    # Stratification MUST run Stratum 0 to fixpoint BEFORE Stratum 1, so unapproved is NOT derived!
    rule_svc.create_rule(
        slug="flag-unapproved",
        name="Flag Unapproved",
        priority=100,
        condition=AndNode(
            children=(
                EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
                NotNode(
                    child=FactPatternNode(
                        subject=VarTerm("?x"),
                        relation_slug="approved-by",
                        object=EntityRefTerm("sec-board"),
                    )
                ),
            )
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="unapproved",
                object=LiteralTerm("true", "boolean"),
            )
        ],
        actor_user_id=user_a,
    )
    rule_svc.create_rule(
        slug="derive-approved",
        name="Derive Approved",
        priority=10,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="reviewed-by",
            object=EntityRefTerm("sec-board"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="approved-by",
                object=EntityRefTerm("sec-board"),
            )
        ],
        actor_user_id=user_a,
    )

    res = inf_svc.run_forward(actor_user_id=user_a)
    assert res.complete is True
    assert res.termination_reason == "fixpoint"
    assert res.trace.stats.strata_evaluated == 2
    derived_rel_ids = {d.relation_id for d in res.derived_facts}
    # Only approved-by was derived; unapproved must NOT be derived from temporary absence.
    assert len(derived_rel_ids) == 1
    assert all(d.derived_by_rule_slug == "derive-approved" for d in res.derived_facts)

    # Truncated snapshot MUST block negation from treating absence as proof.
    snap = inf_svc._load_snapshot(
        actor_user_id=user_a,
        include_system=True,
        as_of=None,
        rule_ids=None,
        limits=InferenceLimits(),
    )
    # Remove reviewed-by fact and mark snapshot truncated.
    trunc_snap = KnowledgeSnapshot(
        entities=snap.entities,
        relations=snap.relations,
        facts=(),
        rules=snap.rules,
        truncated=True,
    )
    trunc_res = run_forward_chaining(trunc_snap)
    assert trunc_res.complete is False
    assert trunc_res.truncated is True
    assert trunc_res.termination_reason == "snapshot_truncated"
    assert trunc_res.derived_facts == ()

    # Unstratifiable negative cycle (NOT p -> q, NOT q -> p) must be rejected cleanly.
    kb_svc.create_relation(slug="pred-p", name="P", actor_user_id=user_a)
    kb_svc.create_relation(slug="pred-q", name="Q", actor_user_id=user_a)
    cyc1 = rule_svc.create_rule(
        slug="cyc-not-p",
        name="Not P -> Q",
        condition=AndNode(
            children=(
                EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
                NotNode(
                    child=FactPatternNode(
                        subject=VarTerm("?x"),
                        relation_slug="pred-p",
                        object=LiteralTerm("true", "boolean"),
                    )
                ),
            )
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="pred-q",
                object=LiteralTerm("true", "boolean"),
            )
        ],
        actor_user_id=user_a,
    )
    cyc2 = rule_svc.create_rule(
        slug="cyc-not-q",
        name="Not Q -> P",
        condition=AndNode(
            children=(
                EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
                NotNode(
                    child=FactPatternNode(
                        subject=VarTerm("?x"),
                        relation_slug="pred-q",
                        object=LiteralTerm("true", "boolean"),
                    )
                ),
            )
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="pred-p",
                object=LiteralTerm("true", "boolean"),
            )
        ],
        actor_user_id=user_a,
    )
    cyc_res = inf_svc.run_forward(actor_user_id=user_a, rule_ids=[cyc1.id, cyc2.id])
    assert cyc_res.complete is False
    assert cyc_res.termination_reason == "unstratifiable_negation"
    assert cyc_res.derived_facts == ()


def test_order_independent_conflict_resolution_and_cascading_retraction(
    inference_services_and_users: tuple[
        KnowledgeService,
        KnowledgeRuleService,
        KnowledgeInferenceService,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    kb_svc, rule_svc, inf_svc, user_a, _ = inference_services_and_users
    src = kb_svc.create_source(source_type="manual", title="Policy", actor_user_id=user_a)
    svc = kb_svc.create_entity(
        slug="svc-conflict",
        name="Svc Conflict",
        entity_type="service",
        actor_user_id=user_a,
    )
    rel_trigger = kb_svc.create_relation(slug="has-trigger", name="Trigger", actor_user_id=user_a)
    kb_svc.create_relation(slug="has-mid", name="Mid", actor_user_id=user_a)
    rel_status = kb_svc.create_relation(
        slug="compliance-status",
        name="Compliance Status",
        is_functional=True,
        actor_user_id=user_a,
    )
    rel_downstream = kb_svc.create_relation(
        slug="downstream-effect",
        name="Downstream Effect",
        actor_user_id=user_a,
    )

    kb_svc.create_fact(
        subject_entity_id=svc.id,
        relation_id=rel_trigger.id,
        object_value="yes",
        object_datatype="string",
        evidence=[EvidenceInput(source_id=src.id, locator="c1")],
        actor_user_id=user_a,
    )

    # Iteration 1: low-priority rule (priority 10) fires immediately -> compliance-status = "pass"
    # Iteration 1: mid rule derives has-mid = "yes"
    # Iteration 1/2: downstream rule derives downstream-effect from compliance-status = "pass"
    # Iteration 2: high-priority rule (priority 100) fires from has-mid -> "fail"
    rule_svc.create_rule(
        slug="low-prio-pass",
        name="Low Prio Pass",
        priority=10,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="has-trigger",
            object=LiteralTerm("yes", "string"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="compliance-status",
                object=LiteralTerm("pass", "string"),
            )
        ],
        actor_user_id=user_a,
    )
    rule_svc.create_rule(
        slug="derive-mid",
        name="Derive Mid",
        priority=5,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="has-trigger",
            object=LiteralTerm("yes", "string"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="has-mid",
                object=LiteralTerm("yes", "string"),
            )
        ],
        actor_user_id=user_a,
    )
    rule_svc.create_rule(
        slug="downstream-from-pass",
        name="Downstream From Pass",
        priority=1,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="compliance-status",
            object=LiteralTerm("pass", "string"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="downstream-effect",
                object=LiteralTerm("auto-deploy", "string"),
            )
        ],
        actor_user_id=user_a,
    )
    rule_svc.create_rule(
        slug="high-prio-fail",
        name="High Prio Fail",
        priority=100,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="has-mid",
            object=LiteralTerm("yes", "string"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="compliance-status",
                object=LiteralTerm("fail", "string"),
            )
        ],
        actor_user_id=user_a,
    )

    # 1. priority_wins_record_conflict: high-prio "fail" MUST supersede "pass" AND retract
    # downstream-effect("auto-deploy") that depended on "pass"!
    res_prio = inf_svc.run_forward(
        actor_user_id=user_a,
        conflict_policy="priority_wins_record_conflict",
    )
    assert res_prio.complete is True
    assert len(res_prio.conflicts) >= 1
    assert any(c.resolution == "superseded_existing" for c in res_prio.conflicts)
    status_facts = [d for d in res_prio.derived_facts if d.relation_id == rel_status.id]
    assert [d.object_value for d in status_facts] == ["fail"]
    downstream_facts = [d for d in res_prio.derived_facts if d.relation_id == rel_downstream.id]
    assert downstream_facts == []

    # 2. mark_disputed (default): BOTH "pass" and "fail" marked disputed; downstream retracted!
    res_disp = inf_svc.run_forward(actor_user_id=user_a, conflict_policy="mark_disputed")
    assert res_disp.complete is True
    disp_status = [d for d in res_disp.derived_facts if d.relation_id == rel_status.id]
    assert {d.object_value for d in disp_status} == {"pass", "fail"}
    assert all(d.verification_status == "disputed" for d in disp_status)
    assert [d for d in res_disp.derived_facts if d.relation_id == rel_downstream.id] == []

    # 3. reject_conflicting: neither conflicting status fact nor downstream fact remains.
    res_rej = inf_svc.run_forward(actor_user_id=user_a, conflict_policy="reject_conflicting")
    assert res_rej.complete is True
    assert [d for d in res_rej.derived_facts if d.relation_id == rel_status.id] == []
    assert [d for d in res_rej.derived_facts if d.relation_id == rel_downstream.id] == []
    assert len(res_rej.conflicts) >= 1


def test_backward_chaining_proof_cycles_conflicts_and_truncation(
    inference_services_and_users: tuple[
        KnowledgeService,
        KnowledgeRuleService,
        KnowledgeInferenceService,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    kb_svc, rule_svc, inf_svc, user_a, _ = inference_services_and_users
    src = kb_svc.create_source(source_type="manual", title="BC Src", actor_user_id=user_a)
    a = kb_svc.create_entity(slug="node-a", name="Node A", entity_type="node", actor_user_id=user_a)
    b = kb_svc.create_entity(slug="node-b", name="Node B", entity_type="node", actor_user_id=user_a)
    c = kb_svc.create_entity(slug="node-c", name="Node C", entity_type="node", actor_user_id=user_a)
    rel_edge = kb_svc.create_relation(slug="edge", name="Edge", actor_user_id=user_a)
    rel_reach = kb_svc.create_relation(slug="reaches", name="Reaches", actor_user_id=user_a)
    rel_loop = kb_svc.create_relation(slug="loop-rel", name="Loop", actor_user_id=user_a)

    f_ab = kb_svc.create_fact(
        subject_entity_id=a.id,
        relation_id=rel_edge.id,
        object_entity_id=b.id,
        confidence=0.9,
        evidence=[EvidenceInput(source_id=src.id, locator="e1")],
        actor_user_id=user_a,
    )
    f_bc = kb_svc.create_fact(
        subject_entity_id=b.id,
        relation_id=rel_edge.id,
        object_entity_id=c.id,
        confidence=0.8,
        evidence=[EvidenceInput(source_id=src.id, locator="e2")],
        actor_user_id=user_a,
    )

    # Rule 1: edge(?x, ?y) -> reaches(?x, ?y)
    rule_svc.create_rule(
        slug="reach-base",
        name="Reach Base",
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="edge",
            object=VarTerm("?y"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="reaches",
                object=VarTerm("?y"),
                confidence_mode="min_premise",
                confidence_value=1.0,
            )
        ],
        actor_user_id=user_a,
    )
    # Rule 2: edge(?x, ?y) AND reaches(?y, ?z) -> reaches(?x, ?z)
    rule_svc.create_rule(
        slug="reach-step",
        name="Reach Step",
        condition=AndNode(
            children=(
                FactPatternNode(
                    subject=VarTerm("?x"),
                    relation_slug="edge",
                    object=VarTerm("?y"),
                ),
                FactPatternNode(
                    subject=VarTerm("?y"),
                    relation_slug="reaches",
                    object=VarTerm("?z"),
                ),
            )
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="reaches",
                object=VarTerm("?z"),
                confidence_mode="product_premise",
                confidence_value=1.0,
            )
        ],
        actor_user_id=user_a,
    )
    # Cyclic rule: loop-rel(?x, ?y) -> loop-rel(?x, ?y)
    rule_svc.create_rule(
        slug="loop-cycle",
        name="Loop Cycle",
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="loop-rel",
            object=VarTerm("?y"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="loop-rel",
                object=VarTerm("?y"),
            )
        ],
        actor_user_id=user_a,
    )

    # 1. Direct fact proof
    direct = inf_svc.prove_fact(
        BackwardChainQuery(
            subject_entity_id=a.id,
            relation_id=rel_edge.id,
            object_entity_id=b.id,
        ),
        actor_user_id=user_a,
    )
    assert direct.proved is True
    assert direct.status == "proved"
    assert direct.proof_tree is not None and direct.proof_tree.kind == "fact"
    assert direct.supporting_fact_ids == (f_ab.id,)

    # 2. Multi-hop rule proof: reaches(a, c)
    multi = inf_svc.prove_fact(
        BackwardChainQuery(
            subject_entity_id=a.id,
            relation_id=rel_reach.id,
            object_entity_id=c.id,
        ),
        actor_user_id=user_a,
    )
    assert multi.proved is True
    assert multi.status == "proved"
    assert multi.complete is True
    assert multi.proof_tree is not None and multi.proof_tree.kind == "rule"
    assert set(multi.supporting_fact_ids) == {f_ab.id, f_bc.id}
    assert multi.confidence == round(0.9 * 0.8, 6)

    # 3. Cycle detection terminates cleanly as not_proved
    cyc = inf_svc.prove_fact(
        BackwardChainQuery(
            subject_entity_id=a.id,
            relation_id=rel_loop.id,
            object_entity_id=b.id,
        ),
        actor_user_id=user_a,
    )
    assert cyc.proved is False
    assert cyc.status == "not_proved"
    assert cyc.complete is True

    # 4. Depth truncation marks incomplete & truncated
    shallow = inf_svc.prove_fact(
        BackwardChainQuery(
            subject_entity_id=a.id,
            relation_id=rel_reach.id,
            object_entity_id=c.id,
        ),
        actor_user_id=user_a,
        limits=InferenceLimits(max_recursion_depth=1),
    )
    assert shallow.proved is False
    assert shallow.status == "truncated"
    assert shallow.complete is False
    assert shallow.truncated is True

    # 5. Direct contradicting base fact -> disproved_by_conflict
    kb_svc.create_fact(
        subject_entity_id=a.id,
        relation_id=rel_reach.id,
        object_entity_id=c.id,
        polarity="negated",
        evidence=[EvidenceInput(source_id=src.id, locator="neg-ac")],
        actor_user_id=user_a,
    )
    conflicted = inf_svc.prove_fact(
        BackwardChainQuery(
            subject_entity_id=a.id,
            relation_id=rel_reach.id,
            object_entity_id=c.id,
        ),
        actor_user_id=user_a,
    )
    assert conflicted.proved is False
    assert conflicted.status == "disproved_by_conflict"
    assert len(conflicted.conflicts) == 1

    # 6. Truncated snapshot with NotNode in backward chaining never falsely proves negation
    snap = inf_svc._load_snapshot(
        actor_user_id=user_a,
        include_system=True,
        as_of=None,
        rule_ids=None,
        limits=InferenceLimits(),
    )
    trunc_snap = KnowledgeSnapshot(
        entities=snap.entities,
        relations=snap.relations,
        facts=(),
        rules=snap.rules,
        truncated=True,
    )
    bc_trunc = run_backward_chaining(
        trunc_snap,
        BackwardChainQuery(
            subject_entity_id=a.id,
            relation_id=rel_reach.id,
            object_entity_id=c.id,
        ),
    )
    assert bc_trunc.proved is False
    assert bc_trunc.complete is False
    assert bc_trunc.truncated is True


def test_persistence_idempotency_tenant_isolation_limits_and_cancellation(
    inference_services_and_users: tuple[
        KnowledgeService,
        KnowledgeRuleService,
        KnowledgeInferenceService,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    kb_svc, rule_svc, inf_svc, user_a, user_b = inference_services_and_users
    src_a = kb_svc.create_source(source_type="manual", title="Src A", actor_user_id=user_a)
    src_b = kb_svc.create_source(source_type="manual", title="Src B", actor_user_id=user_b)

    ent_a = kb_svc.create_entity(
        slug="alpha",
        name="Alpha",
        entity_type="service",
        actor_user_id=user_a,
    )
    ent_b = kb_svc.create_entity(
        slug="secret-beta",
        name="Secret Beta",
        entity_type="service",
        actor_user_id=user_b,
    )
    rel_in = kb_svc.create_relation(slug="flagged-in", name="In", actor_user_id=user_a)
    rel_out = kb_svc.create_relation(slug="flagged-out", name="Out", actor_user_id=user_a)
    rel_in_b = kb_svc.create_relation(slug="flagged-in", name="In B", actor_user_id=user_b)

    kb_svc.create_fact(
        subject_entity_id=ent_a.id,
        relation_id=rel_in.id,
        object_value="yes",
        object_datatype="string",
        evidence=[EvidenceInput(source_id=src_a.id, locator="a1")],
        actor_user_id=user_a,
    )
    kb_svc.create_fact(
        subject_entity_id=ent_b.id,
        relation_id=rel_in_b.id,
        object_value="yes",
        object_datatype="string",
        evidence=[EvidenceInput(source_id=src_b.id, locator="b1")],
        actor_user_id=user_b,
    )

    rule_svc.create_rule(
        slug="propagate-flag",
        name="Propagate Flag",
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="flagged-in",
            object=LiteralTerm("yes", "string"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="flagged-out",
                object=LiteralTerm("derived", "string"),
            )
        ],
        actor_user_id=user_a,
    )

    # Non-admin cannot persist into system scope.
    with pytest.raises(PermissionDeniedError):
        inf_svc.run_forward(
            actor_user_id=user_a,
            is_admin=False,
            persist_derived=True,
            persist_scope="system",
        )

    # Persist derived facts for User A; confirm provenance and idempotent re-run.
    p1 = inf_svc.run_forward(actor_user_id=user_a, persist_derived=True)
    assert len(p1.derived_facts) == 1
    persisted_id = p1.derived_facts[0].persisted_fact_id
    assert persisted_id is not None

    persisted_fact = kb_svc.get_fact(persisted_id, actor_user_id=user_a)
    assert persisted_fact.relation_id == rel_out.id
    assert persisted_fact.metadata.get("derived_by_rule_slug") == "propagate-flag"
    assert len(persisted_fact.evidence) == 1
    assert persisted_fact.evidence[0].locator == "rule:propagate-flag:v1"

    # Re-run: fact is already in base KB so zero new derivations and DB count unchanged.
    p2 = inf_svc.run_forward(actor_user_id=user_a, persist_derived=True)
    assert p2.derived_facts == ()
    assert kb_svc.list_facts(actor_user_id=user_a).total == 2

    # Tenant isolation: User B's entity/fact never appears in User A's trace, and User B cannot
    # see User A's derived fact.
    for step in p1.trace.steps:
        for binding_group in step.bindings:
            assert all("secret-beta" not in val for _, val in binding_group)
    assert kb_svc.list_facts(actor_user_id=user_b).total == 1

    # Cancellation check stops reasoning cleanly.
    cancelled = inf_svc.run_forward(
        actor_user_id=user_a,
        cancel_check=lambda: True,
    )
    assert cancelled.complete is False
    assert cancelled.truncated is True
    assert cancelled.termination_reason == "cancelled"

    # Invalid limits rejected cleanly.
    with pytest.raises(ValidationError):
        InferenceLimits(max_iterations=0)
    with pytest.raises(ValidationError):
        InferenceLimits(max_execution_seconds=float("nan"))
    with pytest.raises(ValidationError):
        InferenceLimits(max_rules=True)  # type: ignore[arg-type]

    # Temporal as_of filter respected.
    future = datetime(2099, 1, 1, tzinfo=UTC)
    assert inf_svc.run_forward(actor_user_id=user_a, as_of=future).complete is True


def test_remediation_flag_retraction_stratification_backward_negation_and_edge_cases(
    inference_services_and_users: tuple[
        KnowledgeService,
        KnowledgeRuleService,
        KnowledgeInferenceService,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    kb_svc, rule_svc, inf_svc, user_a, _ = inference_services_and_users
    src = kb_svc.create_source(source_type="manual", title="Rem Src", actor_user_id=user_a)
    svc = kb_svc.create_entity(
        slug="svc-rem",
        name="Svc Rem",
        entity_type="service",
        actor_user_id=user_a,
    )
    rel_trig = kb_svc.create_relation(slug="rem-trig", name="Trig", actor_user_id=user_a)
    kb_svc.create_relation(slug="rem-mid", name="Mid", actor_user_id=user_a)
    rel_stat = kb_svc.create_relation(
        slug="rem-status",
        name="Status",
        is_functional=True,
        actor_user_id=user_a,
    )
    kb_svc.create_relation(slug="rem-approved", name="Approved", actor_user_id=user_a)
    kb_svc.create_relation(slug="rem-unapproved", name="Unapproved", actor_user_id=user_a)
    rel_paradox = kb_svc.create_relation(slug="rem-paradox", name="Paradox", actor_user_id=user_a)
    rel_bool = kb_svc.create_relation(slug="rem-bool", name="Bool", actor_user_id=user_a)
    rel_bool_out = kb_svc.create_relation(
        slug="rem-bool-out",
        name="Bool Out",
        actor_user_id=user_a,
    )
    kb_svc.create_relation(slug="rem-deep", name="Deep", actor_user_id=user_a)
    rel_goal = kb_svc.create_relation(slug="rem-goal", name="Goal", actor_user_id=user_a)

    kb_svc.create_fact(
        subject_entity_id=svc.id,
        relation_id=rel_trig.id,
        object_value="yes",
        object_datatype="string",
        evidence=[EvidenceInput(source_id=src.id, locator="rem-1")],
        actor_user_id=user_a,
    )

    # HIGH-1 & HIGH-4:
    # r_low (prio 10, iter 1): rem-trig=yes -> rem-status="pass"
    # r_flag (prio 1): rem-status="pass" -> EmitFlag("safe-to-deploy")
    # r_mid (prio 5, iter 1): rem-trig=yes -> rem-mid="yes"
    # r_mid_conflict (prio 50, iter 2): rem-mid="yes" -> rem-status="fail"
    # r_high_pass (prio 100, iter 2): rem-mid="yes" -> rem-status="pass"
    r_low = rule_svc.create_rule(
        slug="rem-low-pass",
        name="Low Pass",
        priority=10,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="rem-trig",
            object=LiteralTerm("yes", "string"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="rem-status",
                object=LiteralTerm("pass", "string"),
            )
        ],
        actor_user_id=user_a,
    )
    r_flag = rule_svc.create_rule(
        slug="rem-pass-flag",
        name="Pass Flag",
        priority=1,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="rem-status",
            object=LiteralTerm("pass", "string"),
        ),
        conclusions=[
            EmitFlagConclusion(
                flag_code="safe-to-deploy",
                target=VarTerm("?x"),
                severity="info",
                message_template="Deploy ?x",
            )
        ],
        actor_user_id=user_a,
    )
    r_mid = rule_svc.create_rule(
        slug="rem-derive-mid",
        name="Derive Mid",
        priority=5,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="rem-trig",
            object=LiteralTerm("yes", "string"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="rem-mid",
                object=LiteralTerm("yes", "string"),
            )
        ],
        actor_user_id=user_a,
    )
    r_fail = rule_svc.create_rule(
        slug="rem-mid-fail",
        name="Mid Fail",
        priority=50,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="rem-mid",
            object=LiteralTerm("yes", "string"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="rem-status",
                object=LiteralTerm("fail", "string"),
            )
        ],
        actor_user_id=user_a,
    )

    # HIGH-1: Without r_high_pass, r_fail (prio 50) supersedes r_low (prio 10) -> flag pruned!
    res_h1 = inf_svc.run_forward(
        actor_user_id=user_a,
        rule_ids=[r_low.id, r_flag.id, r_mid.id, r_fail.id],
        conflict_policy="priority_wins_record_conflict",
    )
    assert [d.object_value for d in res_h1.derived_facts if d.relation_id == rel_stat.id] == [
        "fail"
    ]
    assert res_h1.emitted_flags == ()

    # HIGH-4: Adding r_high_pass (prio 100) for same fact "pass" MUST beat prio 50 "fail".
    r_high_pass = rule_svc.create_rule(
        slug="rem-high-pass",
        name="High Pass",
        priority=100,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="rem-mid",
            object=LiteralTerm("yes", "string"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="rem-status",
                object=LiteralTerm("pass", "string"),
            )
        ],
        actor_user_id=user_a,
    )
    res_h4 = inf_svc.run_forward(
        actor_user_id=user_a,
        rule_ids=[r_low.id, r_mid.id, r_fail.id, r_high_pass.id],
        conflict_policy="priority_wins_record_conflict",
    )
    stat_h4 = [d for d in res_h4.derived_facts if d.relation_id == rel_stat.id]
    assert [d.object_value for d in stat_h4] == ["pass"]
    assert stat_h4[0].derived_by_rule_id == r_high_pass.id

    # HIGH-2: Flag-only rule matching a Stratum-1 derived predicate MUST fire.
    r_neg = rule_svc.create_rule(
        slug="rem-not-approved",
        name="Not Approved",
        condition=AndNode(
            children=(
                EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
                NotNode(
                    child=FactPatternNode(
                        subject=VarTerm("?x"),
                        relation_slug="rem-approved",
                        object=LiteralTerm("true", "boolean"),
                    )
                ),
            )
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="rem-unapproved",
                object=LiteralTerm("true", "boolean"),
            )
        ],
        actor_user_id=user_a,
    )
    r_flag_only = rule_svc.create_rule(
        slug="rem-flag-unapproved",
        name="Flag Unapproved",
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="rem-unapproved",
            object=LiteralTerm("true", "boolean"),
        ),
        conclusions=[
            EmitFlagConclusion(
                flag_code="needs-approval",
                target=VarTerm("?x"),
                severity="warning",
                message_template="Needs approval: ?x",
            )
        ],
        actor_user_id=user_a,
    )
    res_h2 = inf_svc.run_forward(actor_user_id=user_a, rule_ids=[r_neg.id, r_flag_only.id])
    assert res_h2.complete is True
    assert [f.flag_code for f in res_h2.emitted_flags] == ["needs-approval"]

    # HIGH-3: Backward chaining rejects negative-cycle paradox (NOT p -> p).
    r_paradox = rule_svc.create_rule(
        slug="rem-paradox-rule",
        name="Paradox",
        condition=AndNode(
            children=(
                EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
                NotNode(
                    child=FactPatternNode(
                        subject=VarTerm("?x"),
                        relation_slug="rem-paradox",
                        object=LiteralTerm("true", "boolean"),
                    )
                ),
            )
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="rem-paradox",
                object=LiteralTerm("true", "boolean"),
            )
        ],
        actor_user_id=user_a,
    )
    bc_paradox = inf_svc.prove_fact(
        BackwardChainQuery(
            subject_entity_id=svc.id,
            relation_id=rel_paradox.id,
            object_value="true",
            object_datatype="boolean",
        ),
        actor_user_id=user_a,
        rule_ids=[r_paradox.id],
    )
    assert bc_paradox.proved is False
    assert bc_paradox.complete is False
    assert bc_paradox.termination_reason == "unstratifiable_negation"

    # MEDIUM-1: Per-branch depth limit on Rule 1 must NOT abort shallower Rule 2 proof.
    r_deep_1 = rule_svc.create_rule(
        slug="rem-deep-goal",
        name="Deep Goal",
        priority=100,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="rem-deep",
            object=LiteralTerm("true", "boolean"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="rem-goal",
                object=LiteralTerm("true", "boolean"),
            )
        ],
        actor_user_id=user_a,
    )
    r_shallow_2 = rule_svc.create_rule(
        slug="rem-shallow-goal",
        name="Shallow Goal",
        priority=50,
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="rem-trig",
            object=LiteralTerm("yes", "string"),
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="rem-goal",
                object=LiteralTerm("true", "boolean"),
            )
        ],
        actor_user_id=user_a,
    )
    bc_m1 = inf_svc.prove_fact(
        BackwardChainQuery(
            subject_entity_id=svc.id,
            relation_id=rel_goal.id,
            object_value="true",
            object_datatype="boolean",
        ),
        actor_user_id=user_a,
        rule_ids=[r_deep_1.id, r_shallow_2.id],
        limits=InferenceLimits(max_recursion_depth=1),
    )
    assert bc_m1.proved is True
    assert bc_m1.status == "proved"
    # LOW-3: Direct premise ProofNode.fact_key uses canonical SPO key, not "fact:<uuid>".
    assert bc_m1.proof_tree is not None and len(bc_m1.proof_tree.children) == 1
    assert not bc_m1.proof_tree.children[0].fact_key.startswith("fact:")

    # LOW-3: verification_statuses=("verified",) rejects unverified rule-derived proofs.
    bc_ver_only = inf_svc.prove_fact(
        BackwardChainQuery(
            subject_entity_id=svc.id,
            relation_id=rel_goal.id,
            object_value="true",
            object_datatype="boolean",
            verification_statuses=("verified",),
        ),
        actor_user_id=user_a,
        rule_ids=[r_shallow_2.id],
    )
    assert bc_ver_only.proved is False
    assert bc_ver_only.status == "not_proved"

    # MEDIUM-2 & LOW-1: Exceeding max_rules flags truncation; exact max_substitutions=1 does not.
    res_rule_trunc = inf_svc.run_forward(
        actor_user_id=user_a,
        rule_ids=[r_low.id, r_mid.id],
        limits=InferenceLimits(max_rules=1),
    )
    assert res_rule_trunc.complete is False
    assert res_rule_trunc.truncated is True

    res_exact_subst = inf_svc.run_forward(
        actor_user_id=user_a,
        rule_ids=[r_low.id],
        limits=InferenceLimits(max_substitutions_per_rule=1),
    )
    assert res_exact_subst.complete is True
    assert res_exact_subst.truncated is False

    # LOW-2: Runtime boolean ordered comparison (?a > ?b) evaluates to False, never True > False.
    kb_svc.create_fact(
        subject_entity_id=svc.id,
        relation_id=rel_bool.id,
        object_value="true",
        object_datatype="boolean",
        evidence=[EvidenceInput(source_id=src.id, locator="b-true")],
        actor_user_id=user_a,
    )
    kb_svc.create_fact(
        subject_entity_id=svc.id,
        relation_id=rel_bool.id,
        object_value="false",
        object_datatype="boolean",
        evidence=[EvidenceInput(source_id=src.id, locator="b-false")],
        actor_user_id=user_a,
    )
    r_bool_gt = rule_svc.create_rule(
        slug="rem-bool-gt",
        name="Bool GT",
        condition=AndNode(
            children=(
                FactPatternNode(
                    subject=VarTerm("?x"),
                    relation_slug="rem-bool",
                    object=VarTerm("?a"),
                ),
                FactPatternNode(
                    subject=VarTerm("?x"),
                    relation_slug="rem-bool",
                    object=VarTerm("?b"),
                ),
                ComparisonNode(left=VarTerm("?a"), operator="gt", right=VarTerm("?b")),
            )
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="rem-bool-out",
                object=LiteralTerm("bad", "string"),
            )
        ],
        actor_user_id=user_a,
    )
    res_bool = inf_svc.run_forward(actor_user_id=user_a, rule_ids=[r_bool_gt.id])
    assert res_bool.complete is True
    assert [d for d in res_bool.derived_facts if d.relation_id == rel_bool_out.id] == []


def test_attendance_below_minimum_unresolved_vocabulary_and_numeric_thresholds(
    inference_services_and_users: tuple[
        KnowledgeService,
        KnowledgeRuleService,
        KnowledgeInferenceService,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    """Reproduce attendance-below-minimum root cause & verify 68/80/70 derivation behavior."""
    kb_svc, rule_svc, inf_svc, user_a, user_b = inference_services_and_users

    src = kb_svc.create_source(
        source_type="import",
        title="Section Q Attendance Sheet",
        actor_user_id=user_a,
    )
    zorvan = kb_svc.create_entity(
        slug="zorvan",
        name="Zorvan",
        entity_type="student",
        actor_user_id=user_a,
    )
    sec_q = kb_svc.create_entity(
        slug="section-q",
        name="Section Q",
        entity_type="section",
        actor_user_id=user_a,
    )
    dr_velk = kb_svc.create_entity(
        slug="dr-velk",
        name="Dr. Velk",
        entity_type="faculty",
        actor_user_id=user_a,
    )

    rel_att = kb_svc.create_relation(
        slug="attendance",
        name="Attendance",
        is_functional=True,
        actor_user_id=user_a,
    )
    rel_min = kb_svc.create_relation(
        slug="min-attendance-requirement",
        name="Minimum Attendance Requirement",
        is_functional=True,
        actor_user_id=user_a,
    )
    rel_mentored = kb_svc.create_relation(
        slug="mentored-by",
        name="Mentored By",
        actor_user_id=user_a,
    )
    rel_belongs = kb_svc.create_relation(
        slug="belongs-to",
        name="Belongs To",
        actor_user_id=user_a,
    )

    f_att_68 = kb_svc.create_fact(
        subject_entity_id=zorvan.id,
        relation_id=rel_att.id,
        object_value="68",
        object_datatype="number",
        verification_status="verified",
        evidence=[EvidenceInput(source_id=src.id, locator="att-68")],
        actor_user_id=user_a,
    )
    kb_svc.create_fact(
        subject_entity_id=sec_q.id,
        relation_id=rel_min.id,
        object_value="75",
        object_datatype="number",
        verification_status="verified",
        evidence=[EvidenceInput(source_id=src.id, locator="min-75")],
        actor_user_id=user_a,
    )
    kb_svc.create_fact(
        subject_entity_id=sec_q.id,
        relation_id=rel_mentored.id,
        object_entity_id=dr_velk.id,
        verification_status="verified",
        evidence=[EvidenceInput(source_id=src.id, locator="mentor")],
        actor_user_id=user_a,
    )
    kb_svc.create_fact(
        subject_entity_id=zorvan.id,
        relation_id=rel_belongs.id,
        object_entity_id=sec_q.id,
        verification_status="verified",
        evidence=[EvidenceInput(source_id=src.id, locator="belongs")],
        actor_user_id=user_a,
    )

    rule = rule_svc.create_rule(
        slug="attendance-below-minimum",
        name="Attendance Below Minimum",
        condition=AndNode(
            children=(
                FactPatternNode(
                    subject=VarTerm("?s"),
                    relation_slug="attendance",
                    object=VarTerm("?n"),
                    verification_statuses=("verified", "unverified"),
                ),
                ComparisonNode(
                    left=VarTerm("?n"),
                    operator="lt",
                    right=LiteralTerm("75", "number"),
                ),
            )
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?s"),
                relation_slug="examination-eligibility",
                object=EntityRefTerm("ineligible"),
            )
        ],
        actor_user_id=user_a,
    )

    # 1. Reproduce missing target relation (`examination-eligibility`):
    #    Premise matches (`zorvan`, `68`) and comparison passes, but conclusion skips cleanly.
    res_no_rel = inf_svc.run_forward(actor_user_id=user_a, rule_ids=[rule.id])
    assert res_no_rel.termination_reason == "fixpoint"
    assert res_no_rel.complete is True
    assert res_no_rel.derived_facts == ()
    assert len(res_no_rel.trace.steps) == 1
    assert res_no_rel.trace.steps[0].matched is True
    assert res_no_rel.trace.steps[0].match_count == 1
    assert res_no_rel.trace.steps[0].bindings == ((("?n", "68"), ("?s", "zorvan")),)
    assert res_no_rel.trace.steps[0].skipped_reasons == (
        "unresolved_relation:examination-eligibility",
    )

    # 2. Creating relation without `ineligible` entity skips on `unresolved_entity:ineligible`.
    rel_elig = kb_svc.create_relation(
        slug="examination-eligibility",
        name="Examination Eligibility",
        actor_user_id=user_a,
    )
    res_no_ent = inf_svc.run_forward(actor_user_id=user_a, rule_ids=[rule.id])
    assert res_no_ent.derived_facts == ()
    assert res_no_ent.trace.steps[0].skipped_reasons == ("unresolved_entity:ineligible",)

    # 3. Once `ineligible` entity exists: 68 derives ineligible; tenant user_b sees nothing.
    inelig_ent = kb_svc.create_entity(
        slug="ineligible",
        name="Ineligible",
        entity_type="status",
        actor_user_id=user_a,
    )
    res_68 = inf_svc.run_forward(actor_user_id=user_a, rule_ids=[rule.id])
    assert len(res_68.derived_facts) == 1
    df_68 = res_68.derived_facts[0]
    assert df_68.subject_entity_id == zorvan.id
    assert df_68.relation_id == rel_elig.id
    assert df_68.object_entity_id == inelig_ent.id
    assert df_68.derived_by_rule_slug == "attendance-below-minimum"
    assert df_68.premise_fact_ids == (f_att_68.id,)
    assert inf_svc.run_forward(actor_user_id=user_b).derived_facts == ()

    # 4. Verify 80 does NOT derive ineligible, while 70 DOES derive ineligible.
    kb_svc.update_fact(
        f_att_68.id,
        expected_version=1,
        verification_status="deprecated",
        actor_user_id=user_a,
    )
    student_80 = kb_svc.create_entity(
        slug="student-80",
        name="Student 80",
        entity_type="student",
        actor_user_id=user_a,
    )
    kb_svc.create_fact(
        subject_entity_id=student_80.id,
        relation_id=rel_att.id,
        object_value="80",
        object_datatype="number",
        verification_status="verified",
        evidence=[EvidenceInput(source_id=src.id, locator="att-80")],
        actor_user_id=user_a,
    )
    res_80 = inf_svc.run_forward(actor_user_id=user_a, rule_ids=[rule.id])
    assert res_80.derived_facts == ()

    student_70 = kb_svc.create_entity(
        slug="student-70",
        name="Student 70",
        entity_type="student",
        actor_user_id=user_a,
    )
    f_att_70 = kb_svc.create_fact(
        subject_entity_id=student_70.id,
        relation_id=rel_att.id,
        object_value="70",
        object_datatype="number",
        verification_status="verified",
        evidence=[EvidenceInput(source_id=src.id, locator="att-70")],
        actor_user_id=user_a,
    )
    res_70 = inf_svc.run_forward(actor_user_id=user_a, rule_ids=[rule.id])
    assert len(res_70.derived_facts) == 1
    assert res_70.derived_facts[0].subject_entity_id == student_70.id
    assert res_70.derived_facts[0].object_entity_id == inelig_ent.id
    assert res_70.derived_facts[0].premise_fact_ids == (f_att_70.id,)

    # Conflicting / disputed functional premise on attendance must block arbitrary inference.
    student_conflict = kb_svc.create_entity(
        slug="student-conflict",
        name="Student Conflict",
        entity_type="student",
        actor_user_id=user_a,
    )
    kb_svc.create_fact(
        subject_entity_id=student_conflict.id,
        relation_id=rel_att.id,
        object_value="68",
        object_datatype="number",
        verification_status="unverified",
        evidence=[EvidenceInput(source_id=src.id, locator="att-c1")],
        actor_user_id=user_a,
    )
    kb_svc.create_fact(
        subject_entity_id=student_conflict.id,
        relation_id=rel_att.id,
        object_value="82",
        object_datatype="number",
        verification_status="unverified",
        evidence=[EvidenceInput(source_id=src.id, locator="att-c2")],
        actor_user_id=user_a,
    )
    res_conflict = inf_svc.run_forward(actor_user_id=user_a, rule_ids=[rule.id])
    assert not any(d.subject_entity_id == student_conflict.id for d in res_conflict.derived_facts)
    assert any(
        c.conflict_type == "functional_conflict" and c.subject_entity_id == student_conflict.id
        for c in res_conflict.conflicts
    )

    # NotNode over a conflicted functional relation must NOT treat the conflicted fact as absent.
    missing_att_rule = rule_svc.create_rule(
        slug="missing-attendance-flag",
        name="Missing Attendance Check",
        condition=AndNode(
            children=(
                EntityTypeNode(
                    entity=VarTerm("?s"),
                    entity_type="student",
                ),
                NotNode(
                    child=FactPatternNode(
                        subject=VarTerm("?s"),
                        relation_slug="attendance",
                        object=LiteralTerm("68", "number"),
                    ),
                ),
            )
        ),
        conclusions=[
            AssertFactConclusion(
                subject=VarTerm("?s"),
                relation_slug="examination-eligibility",
                object=EntityRefTerm("ineligible"),
            )
        ],
        actor_user_id=user_a,
    )
    res_not_conflict = inf_svc.run_forward(actor_user_id=user_a, rule_ids=[missing_att_rule.id])
    assert not any(
        d.subject_entity_id == student_conflict.id for d in res_not_conflict.derived_facts
    )

    # Backward-chaining NotNode over a conflicted functional premise must also block false proof.
    res_bk_not = inf_svc.prove_fact(
        BackwardChainQuery(
            subject_entity_id=student_conflict.id,
            relation_id=rel_elig.id,
            object_entity_id=inelig_ent.id,
        ),
        actor_user_id=user_a,
        rule_ids=[missing_att_rule.id],
    )
    assert res_bk_not.status != "proved"
    assert any(
        c.conflict_type == "functional_conflict" and c.subject_entity_id == student_conflict.id
        for c in res_bk_not.conflicts
    )
