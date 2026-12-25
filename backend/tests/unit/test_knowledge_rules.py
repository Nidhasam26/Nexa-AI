"""Unit tests for Phase 4.1a declarative rule AST, variable safety, and KnowledgeRuleService."""

from __future__ import annotations

import math
import uuid
from collections.abc import Generator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine, event, update
from sqlalchemy.orm import Session, sessionmaker

from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from nexa_ai.core.orm import Base
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge import (
    MAX_RULE_AST_BYTES,
    MAX_RULE_AST_DEPTH,
    MAX_RULE_CONCLUSIONS,
    MAX_RULE_CONDITIONS,
    MAX_RULE_LIST_ITEMS,
    MAX_RULE_VARIABLES,
    AndNode,
    AssertFactConclusion,
    ComparisonNode,
    EmitFlagConclusion,
    EntityRefTerm,
    EntityTypeNode,
    FactPatternNode,
    KnowledgeRuleService,
    KnowledgeRuleSpec,
    KnowledgeService,
    LiteralListTerm,
    LiteralTerm,
    NotNode,
    OrNode,
    VarTerm,
    compute_rule_specificity,
    parse_conclusions_ast,
    parse_condition_ast,
    serialize_conclusions_ast,
    serialize_condition_ast,
    validate_rule_ast,
)
from nexa_ai.knowledge.models import KnowledgeRule
from nexa_ai.knowledge.repositories import KnowledgeRuleRepository, KnowledgeSourceRepository
from nexa_ai.knowledge.rules import normalize_rule_source_locator
from nexa_ai.security.models import User

pytestmark = pytest.mark.unit


@pytest.fixture
def rule_service_and_users() -> Generator[
    tuple[KnowledgeRuleService, KnowledgeService, uuid.UUID, uuid.UUID],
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
                    email="rule_a@example.com",
                    display_name="Rule User A",
                    role="user",
                    status="active",
                ),
                User(
                    id=user_b,
                    email="rule_b@example.com",
                    display_name="Rule User B",
                    role="user",
                    status="active",
                ),
            ]
        )
        session.commit()

    def _uow() -> UnitOfWork:
        return UnitOfWork(session_factory=session_factory)

    yield KnowledgeRuleService(_uow), KnowledgeService(_uow), user_a, user_b
    engine.dispose()


def _sample_valid_condition() -> AndNode:
    return AndNode(
        children=(
            FactPatternNode(
                subject=VarTerm("?x"),
                relation_slug="has-risk-score",
                object=VarTerm("?score"),
                min_confidence=0.8,
            ),
            EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
            ComparisonNode(
                left=VarTerm("?score"),
                operator="gte",
                right=LiteralTerm(value="80", datatype="number"),
            ),
            NotNode(
                child=FactPatternNode(
                    subject=VarTerm("?x"),
                    relation_slug="approved-by",
                    object=EntityRefTerm(entity_slug="security-board", scope="system"),
                )
            ),
        )
    )


def _sample_valid_conclusions() -> tuple[AssertFactConclusion, EmitFlagConclusion]:
    return (
        AssertFactConclusion(
            subject=VarTerm("?x"),
            relation_slug="requires-review",
            object=LiteralTerm(value="true", datatype="boolean"),
            confidence_mode="min_premise",
            confidence_value=0.95,
        ),
        EmitFlagConclusion(
            flag_code="high-risk-unapproved",
            target=VarTerm("?x"),
            severity="warning",
            message_template="Service ?x has risk score ?score without approval.",
        ),
    )


def test_rule_ast_serialization_roundtrip_and_immutability() -> None:
    cond = _sample_valid_condition()
    concls = _sample_valid_conclusions()

    validated = validate_rule_ast(cond, concls, rule_scope="user")
    assert validated.bound_variables == frozenset({"?x", "?score"})
    assert validated.all_variables == frozenset({"?x", "?score"})
    assert validated.specificity > 0

    raw_cond = serialize_condition_ast(cond)
    raw_concls = serialize_conclusions_ast(concls)
    reparsed_cond = parse_condition_ast(raw_cond)
    reparsed_concls = parse_conclusions_ast(raw_concls)
    assert reparsed_cond == cond
    assert reparsed_concls == concls

    with pytest.raises(AttributeError):
        cond.children = ()  # type: ignore[misc]


def test_rule_ast_rejects_unknown_fields_and_invalid_structures() -> None:
    bad_term_cases: list[dict[str, Any]] = [
        {"kind": "var", "name": "?x", "extra": 1},
        {"kind": "entity_ref", "entity_slug": "svc", "id": "unexpected"},
        {"kind": "literal", "value": "1", "datatype": "number", "eval": "1+1"},
        {
            "kind": "literal_list",
            "datatype": "string",
            "values": ["a"],
            "unknown": True,
        },
        {"kind": "python_expr", "code": "__import__('os')"},
    ]
    for term_dict in bad_term_cases:
        with pytest.raises(ValidationError):
            parse_condition_ast(
                {
                    "node_type": "entity_type",
                    "entity": term_dict,
                    "entity_type": "concept",
                }
            )

    with pytest.raises(ValidationError):
        parse_condition_ast(
            {
                "node_type": "fact_pattern",
                "subject": {"kind": "var", "name": "?x"},
                "relation_slug": "uses",
                "object": {"kind": "var", "name": "?y"},
                "unexpected_flag": True,
            }
        )

    with pytest.raises(ValidationError):
        parse_conclusions_ast([])

    with pytest.raises(ValidationError):
        parse_conclusions_ast(
            [
                {
                    "conclusion_type": "emit_flag",
                    "flag_code": "f1",
                    "target": {"kind": "var", "name": "?x"},
                    "script": "alert(1)",
                }
            ]
        )

    # Cyclic Python containers rejected cleanly without RecursionError.
    cyclic: dict[str, Any] = {"node_type": "and", "children": []}
    cyclic["children"].append(cyclic)
    with pytest.raises(ValidationError):
        parse_condition_ast(cyclic)


def test_rule_ast_enforces_depth_count_list_var_and_byte_limits() -> None:
    # 1. Depth > MAX_RULE_AST_DEPTH (4).
    deep: dict[str, Any] = {
        "node_type": "entity_type",
        "entity": {"kind": "var", "name": "?x"},
        "entity_type": "concept",
    }
    for _ in range(MAX_RULE_AST_DEPTH):
        deep = {"node_type": "and", "children": [deep]}
    with pytest.raises(ValidationError):
        parse_condition_ast(deep)

    # 2. Leaf conditions > MAX_RULE_CONDITIONS (16): both flat AndNode and nested AndNode.
    with pytest.raises(ValidationError):
        AndNode(
            children=tuple(
                EntityTypeNode(entity=VarTerm(f"?v{i}"), entity_type="concept")
                for i in range(MAX_RULE_CONDITIONS + 1)
            )
        )
    nested_too_many = AndNode(
        children=(
            AndNode(
                children=tuple(
                    EntityTypeNode(entity=VarTerm(f"?l{i}"), entity_type="concept")
                    for i in range(9)
                )
            ),
            AndNode(
                children=tuple(
                    EntityTypeNode(entity=VarTerm(f"?r{i}"), entity_type="concept")
                    for i in range(8)
                )
            ),
        )
    )
    with pytest.raises(ValidationError):
        parse_condition_ast(nested_too_many)

    # 3. Conclusions > MAX_RULE_CONCLUSIONS (8).
    with pytest.raises(ValidationError):
        parse_conclusions_ast(
            [
                EmitFlagConclusion(flag_code=f"flag-{i}", target=EntityRefTerm("sys-node"))
                for i in range(MAX_RULE_CONCLUSIONS + 1)
            ]
        )

    # 4. LiteralListTerm > MAX_RULE_LIST_ITEMS (32).
    with pytest.raises(ValidationError):
        LiteralListTerm(
            datatype="string",
            values=tuple(f"v{i}" for i in range(MAX_RULE_LIST_ITEMS + 1)),
        )

    # 5. Distinct variables > MAX_RULE_VARIABLES (16).
    too_many_vars = AndNode(
        children=tuple(
            FactPatternNode(
                subject=VarTerm(f"?a{i}"),
                relation_slug="links-to",
                object=VarTerm(f"?b{i}"),
            )
            for i in range((MAX_RULE_VARIABLES // 2) + 1)
        )
    )
    with pytest.raises(ValidationError):
        validate_rule_ast(
            too_many_vars,
            [EmitFlagConclusion(flag_code="ok", target=VarTerm("?a0"))],
        )

    # 6. Serialized UTF-8 size > MAX_RULE_AST_BYTES (32_768).
    huge_patterns = AndNode(
        children=tuple(
            FactPatternNode(
                subject=VarTerm("?x"),
                relation_slug="has-blob",
                object=LiteralTerm(value="z" * 4500, datatype="string"),
            )
            for _ in range(8)
        )
    )
    assert len(huge_patterns.children) <= MAX_RULE_CONDITIONS
    est_bytes = len(str(serialize_condition_ast(huge_patterns)).encode("utf-8"))
    assert est_bytes > MAX_RULE_AST_BYTES
    with pytest.raises(ValidationError):
        validate_rule_ast(
            huge_patterns,
            [EmitFlagConclusion(flag_code="big", target=VarTerm("?x"))],
        )


def test_rule_ast_comparison_types_nan_inf_and_bool_int_rejection() -> None:
    # NaN / Infinity rejected in min_confidence, confidence_value, and LiteralTerm number.
    for bad_num in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError):
            FactPatternNode(
                subject=VarTerm("?x"),
                relation_slug="uses",
                object=VarTerm("?y"),
                min_confidence=bad_num,
            )
        with pytest.raises(ValidationError):
            AssertFactConclusion(
                subject=VarTerm("?x"),
                relation_slug="uses",
                object=VarTerm("?y"),
                confidence_value=bad_num,
            )
    with pytest.raises(ValidationError):
        LiteralTerm(value="NaN", datatype="number")
    with pytest.raises(ValidationError):
        LiteralTerm(value="Infinity", datatype="number")

    # Unsupported comparison operator / datatype pairings.
    with pytest.raises(ValidationError):
        ComparisonNode(
            left=VarTerm("?x"),
            operator="gt",
            right=LiteralTerm(value="true", datatype="boolean"),
        )
    with pytest.raises(ValidationError):
        ComparisonNode(
            left=VarTerm("?x"),
            operator="contains",
            right=LiteralTerm(value="12", datatype="number"),
        )
    with pytest.raises(ValidationError):
        ComparisonNode(
            left=VarTerm("?x"),
            operator="eq",
            right=LiteralTerm(value='{"k": 1}', datatype="json"),
        )
    with pytest.raises(ValidationError):
        ComparisonNode(
            left=VarTerm("?x"),
            operator="in",
            right=LiteralTerm(value="a", datatype="string"),
        )
    with pytest.raises(ValidationError):
        ComparisonNode(
            left=VarTerm("?x"),
            operator="eq",
            right=LiteralListTerm(datatype="string", values=("a", "b")),
        )
    with pytest.raises(ValidationError):
        ComparisonNode(
            left=LiteralTerm(value="1", datatype="number"),
            operator="eq",
            right=LiteralTerm(value="1", datatype="number"),
        )
    with pytest.raises(ValidationError):
        LiteralListTerm(datatype="json", values=('{"a": 1}',))  # type: ignore[arg-type]


def test_rule_variable_safety_and_scope_validation() -> None:
    # 1. Order-independent AND binding is valid (Comparison / NOT before FactPattern).
    reordered = AndNode(
        children=(
            ComparisonNode(
                left=VarTerm("?x"),
                operator="starts_with",
                right=LiteralTerm("prod-", "string"),
            ),
            NotNode(
                child=FactPatternNode(
                    subject=VarTerm("?x"),
                    relation_slug="deprecated-by",
                    object=EntityRefTerm("governance", scope="system"),
                )
            ),
            FactPatternNode(
                subject=VarTerm("?x"),
                relation_slug="is-service",
                object=LiteralTerm("true", "boolean"),
            ),
        )
    )
    res_ok = validate_rule_ast(
        reordered,
        [EmitFlagConclusion(flag_code="ok", target=VarTerm("?x"))],
    )
    assert res_ok.bound_variables == frozenset({"?x"})

    # 2. OR branch intersection: ?x bound in both branches is safe; ?y only in branch 1 is unsafe.
    or_partial = OrNode(
        children=(
            FactPatternNode(
                subject=VarTerm("?x"),
                relation_slug="has-owner",
                object=VarTerm("?y"),
            ),
            FactPatternNode(
                subject=VarTerm("?x"),
                relation_slug="has-backup",
                object=VarTerm("?z"),
            ),
        )
    )
    res_or = validate_rule_ast(
        or_partial,
        [EmitFlagConclusion(flag_code="ok-x", target=VarTerm("?x"))],
    )
    assert res_or.bound_variables == frozenset({"?x"})

    with pytest.raises(ValidationError) as exc_head_y:
        validate_rule_ast(
            or_partial,
            [EmitFlagConclusion(flag_code="bad-y", target=VarTerm("?y"))],
        )
    assert exc_head_y.value.details.get("unbound_variables") == ["?y"]

    # 3. Single OR branch variable cannot satisfy comparison outside OR.
    or_leak = AndNode(
        children=(
            or_partial,
            ComparisonNode(
                left=VarTerm("?y"),
                operator="ne",
                right=LiteralTerm("none", "string"),
            ),
        )
    )
    with pytest.raises(ValidationError):
        validate_rule_ast(
            or_leak,
            [EmitFlagConclusion(flag_code="bad", target=VarTerm("?x"))],
        )

    # 4. Inside one OR branch's own AND, branch-local variable CAN be compared safely.
    or_local_safe = OrNode(
        children=(
            AndNode(
                children=(
                    FactPatternNode(
                        subject=VarTerm("?x"),
                        relation_slug="has-score",
                        object=VarTerm("?y"),
                    ),
                    ComparisonNode(
                        left=VarTerm("?y"),
                        operator="gt",
                        right=LiteralTerm("10", "number"),
                    ),
                )
            ),
            FactPatternNode(
                subject=VarTerm("?x"),
                relation_slug="force-alert",
                object=LiteralTerm("true", "boolean"),
            ),
        )
    )
    assert validate_rule_ast(
        or_local_safe,
        [EmitFlagConclusion(flag_code="local-ok", target=VarTerm("?x"))],
    ).bound_variables == frozenset({"?x"})

    # 5. NOT with unbound inner variable must fail even if another branch binds it inside NOT.
    not_unbound = AndNode(
        children=(
            EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
            NotNode(
                child=FactPatternNode(
                    subject=VarTerm("?x"),
                    relation_slug="blocked-by",
                    object=VarTerm("?z"),
                )
            ),
        )
    )
    with pytest.raises(ValidationError) as exc_not:
        validate_rule_ast(
            not_unbound,
            [EmitFlagConclusion(flag_code="bad-not", target=VarTerm("?x"))],
        )
    assert exc_not.value.details.get("unbound_variables") == ["?z"]

    # 6. Message template checks: unbound/malformed rejected, trailing '?' allowed.
    base_pattern = EntityTypeNode(entity=VarTerm("?x"), entity_type="service")
    validate_rule_ast(
        base_pattern,
        [
            EmitFlagConclusion(
                flag_code="q-ok",
                target=VarTerm("?x"),
                message_template="Review ?x?",
            )
        ],
    )
    with pytest.raises(ValidationError):
        validate_rule_ast(
            base_pattern,
            [
                EmitFlagConclusion(
                    flag_code="bad-tmpl",
                    target=VarTerm("?x"),
                    message_template="Missing ?unknown_var",
                )
            ],
        )
    with pytest.raises(ValidationError):
        EmitFlagConclusion(
            flag_code="bad-token",
            target=VarTerm("?x"),
            message_template="Malformed ?1bad var",
        )

    # 7. System rules cannot reference scope='user' entities or relations.
    with pytest.raises(ValidationError):
        validate_rule_ast(
            EntityTypeNode(
                entity=EntityRefTerm("priv-ent", scope="user"),
                entity_type="service",
            ),
            [EmitFlagConclusion(flag_code="bad-sys", target=EntityRefTerm("sys-ent"))],
            rule_scope="system",
        )
    with pytest.raises(ValidationError):
        validate_rule_ast(
            EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
            [
                AssertFactConclusion(
                    subject=VarTerm("?x"),
                    relation_slug="uses-priv",
                    relation_scope="user",
                    object=EntityRefTerm("sys-ent", scope="system"),
                )
            ],
            rule_scope="system",
        )


def test_rule_specificity_determinism() -> None:
    general = FactPatternNode(
        subject=VarTerm("?x"),
        relation_slug="depends-on",
        object=VarTerm("?y"),
    )
    grounded = AndNode(
        children=(
            FactPatternNode(
                subject=EntityRefTerm("api-gateway"),
                relation_slug="depends-on",
                object=VarTerm("?y"),
                min_confidence=0.9,
            ),
            EntityTypeNode(entity=VarTerm("?y"), entity_type="database"),
        )
    )
    s_gen_1 = compute_rule_specificity(general)
    s_gen_2 = compute_rule_specificity(general)
    s_grd = compute_rule_specificity(grounded)
    assert s_gen_1 == s_gen_2 == 10
    assert s_grd == (10 + 5 + 2) + 5
    assert s_grd > s_gen_1


def test_knowledge_rule_service_crud_isolation_versioning_and_provenance(
    rule_service_and_users: tuple[KnowledgeRuleService, KnowledgeService, uuid.UUID, uuid.UUID],
) -> None:
    rule_svc, knowledge_svc, user_a, user_b = rule_service_and_users

    sys_src = knowledge_svc.create_source(
        source_type="system_seed",
        title="System Policy Manual",
        scope="system",
        is_admin=True,
    )
    src_a = knowledge_svc.create_source(
        source_type="manual",
        title="User A Spec",
        scope="user",
        actor_user_id=user_a,
    )
    src_b = knowledge_svc.create_source(
        source_type="manual",
        title="User B Spec",
        scope="user",
        actor_user_id=user_b,
    )

    cond = _sample_valid_condition()
    concls = _sample_valid_conclusions()

    # 1. Create user rule with provenance + system rule with system provenance.
    r_user = rule_svc.create_rule(
        slug="user-risk-rule",
        name="User Risk Rule",
        description="Flags unapproved high-risk services.",
        condition=cond,
        conclusions=concls,
        priority=50,
        source_id=src_a.id,
        source_locator="sec-2.1",
        metadata={"owner_team": "platform"},
        scope="user",
        actor_user_id=user_a,
    )
    assert isinstance(r_user, KnowledgeRuleSpec)
    assert r_user.version == 1
    assert r_user.specificity == compute_rule_specificity(cond)
    assert r_user.is_enabled is True
    assert r_user.source_id == src_a.id
    assert r_user.source_locator == "sec-2.1"

    r_sys = rule_svc.create_rule(
        slug="sys-baseline-rule",
        name="System Baseline Rule",
        condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
        conclusions=[EmitFlagConclusion(flag_code="sys-checked", target=VarTerm("?x"))],
        priority=100,
        source_id=sys_src.id,
        source_locator="clause-1",
        scope="system",
        is_admin=True,
    )
    assert r_sys.scope == "system"
    assert r_sys.owner_id is None

    # Non-admin blocked from system rules; admin cannot bind private source to system rule.
    with pytest.raises(PermissionDeniedError):
        rule_svc.create_rule(
            slug="forb-sys",
            name="Forbidden System Rule",
            condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
            conclusions=[EmitFlagConclusion(flag_code="x", target=VarTerm("?x"))],
            scope="system",
            actor_user_id=user_a,
            is_admin=False,
        )
    # Admin's private source -> ValidationError; other user's -> NotFoundError.
    with pytest.raises(ValidationError):
        rule_svc.create_rule(
            slug="sys-bad-src",
            name="System Bad Src",
            condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
            conclusions=[EmitFlagConclusion(flag_code="x", target=VarTerm("?x"))],
            source_id=src_a.id,
            scope="system",
            actor_user_id=user_a,
            is_admin=True,
        )
    with pytest.raises(NotFoundError):
        rule_svc.create_rule(
            slug="sys-other-src",
            name="System Other Src",
            condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
            conclusions=[EmitFlagConclusion(flag_code="x", target=VarTerm("?x"))],
            source_id=src_b.id,
            scope="system",
            actor_user_id=user_a,
            is_admin=True,
        )
    with pytest.raises(ValidationError):
        rule_svc.create_rule(
            slug="bad-loc-no-src",
            name="Bad Locator",
            condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
            conclusions=[EmitFlagConclusion(flag_code="x", target=VarTerm("?x"))],
            source_locator="orphan",
            scope="user",
            actor_user_id=user_a,
        )

    # Cross-user source provenance rejected with NotFoundError (anti-enumeration).
    with pytest.raises(NotFoundError):
        rule_svc.create_rule(
            slug="bad-cross-src",
            name="Cross User Src",
            condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
            conclusions=[EmitFlagConclusion(flag_code="x", target=VarTerm("?x"))],
            source_id=src_b.id,
            scope="user",
            actor_user_id=user_a,
        )

    # Duplicate active slug in scope -> ConflictError; other user allowed.
    with pytest.raises(ConflictError) as slug_exc:
        rule_svc.create_rule(
            slug="user-risk-rule",
            name="Duplicate",
            condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
            conclusions=[EmitFlagConclusion(flag_code="x", target=VarTerm("?x"))],
            scope="user",
            actor_user_id=user_a,
        )
    assert slug_exc.value.error_code == "knowledge_rule_slug_conflict"

    r_b = rule_svc.create_rule(
        slug="user-risk-rule",
        name="User B Same Slug",
        condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
        conclusions=[EmitFlagConclusion(flag_code="b-flag", target=VarTerm("?x"))],
        scope="user",
        actor_user_id=user_b,
    )
    assert r_b.owner_id == user_b

    # 2. Visibility, anti-enumeration, and required_scope="system".
    assert rule_svc.get_rule(r_sys.id, actor_user_id=user_a).id == r_sys.id
    with pytest.raises(NotFoundError):
        rule_svc.get_rule(r_user.id, actor_user_id=user_b)
    with pytest.raises(NotFoundError):
        rule_svc.update_rule(
            r_user.id,
            expected_version=1,
            name="Hijack",
            actor_user_id=user_b,
        )
    with pytest.raises(NotFoundError):
        rule_svc.update_rule(
            r_user.id,
            expected_version=1,
            name="Admin Hijack",
            is_admin=True,
            required_scope="system",
        )
    with pytest.raises(PermissionDeniedError):
        rule_svc.update_rule(
            r_sys.id,
            expected_version=1,
            name="User Tamper",
            actor_user_id=user_a,
            is_admin=False,
        )

    # 3. Listing & list_runnable_rules ordering (priority DESC, specificity DESC).
    listed_a = rule_svc.list_rules(actor_user_id=user_a, query="risk")
    assert [item.id for item in listed_a.items] == [r_user.id]
    runnable_a = rule_svc.list_runnable_rules(actor_user_id=user_a, include_system=True)
    assert [item.id for item in runnable_a] == [r_sys.id, r_user.id]

    # 4. Idempotent no-op update preserves version; actual update bumps version + specificity.
    noop = rule_svc.update_rule(
        r_user.id,
        expected_version=1,
        name="User Risk Rule",
        priority=50,
        actor_user_id=user_a,
    )
    assert noop.version == 1

    simpler_cond = EntityTypeNode(entity=VarTerm("?x"), entity_type="service")
    simpler_concls = [EmitFlagConclusion(flag_code="f-simple", target=VarTerm("?x"))]
    v2 = rule_svc.update_rule(
        r_user.id,
        expected_version=1,
        condition=simpler_cond,
        conclusions=simpler_concls,
        source_id=None,
        actor_user_id=user_a,
    )
    assert v2.version == 2
    assert v2.specificity == compute_rule_specificity(simpler_cond)
    assert v2.source_id is None
    assert v2.source_locator == ""

    # Stale expected_version -> ConflictError.
    with pytest.raises(ConflictError) as ver_exc:
        rule_svc.set_rule_enabled(
            r_user.id,
            expected_version=1,
            is_enabled=False,
            actor_user_id=user_a,
        )
    assert ver_exc.value.error_code == "knowledge_version_conflict"

    # Disable removes from list_runnable_rules; idempotent second disable preserves version.
    v3 = rule_svc.set_rule_enabled(
        r_user.id,
        expected_version=2,
        is_enabled=False,
        actor_user_id=user_a,
    )
    assert v3.version == 3
    assert v3.is_enabled is False
    runnable_u = rule_svc.list_runnable_rules(actor_user_id=user_a, include_system=False)
    assert [r.id for r in runnable_u] == []
    v3_noop = rule_svc.set_rule_enabled(
        r_user.id,
        expected_version=3,
        is_enabled=False,
        actor_user_id=user_a,
    )
    assert v3_noop.version == 3

    # 5. Archive forces is_enabled=False, blocks re-enabling, and is idempotent.
    v4 = rule_svc.archive_rule(r_user.id, expected_version=3, actor_user_id=user_a)
    assert v4.version == 4
    assert v4.status == "archived"
    assert v4.is_enabled is False
    assert (
        rule_svc.archive_rule(r_user.id, expected_version=4, actor_user_id=user_a).version == 4
    )
    with pytest.raises(ValidationError):
        rule_svc.set_rule_enabled(
            r_user.id,
            expected_version=4,
            is_enabled=True,
            actor_user_id=user_a,
        )

    # 6. Soft-delete frees slug for reuse and hides rule from reads.
    v5 = rule_svc.delete_rule(r_user.id, expected_version=4, actor_user_id=user_a)
    assert v5.status == "deleted"
    assert v5.is_enabled is False
    assert v5.deleted_at is not None
    with pytest.raises(NotFoundError):
        rule_svc.get_rule(r_user.id, actor_user_id=user_a)

    recreated = rule_svc.create_rule(
        slug="user-risk-rule",
        name="Recreated Risk Rule",
        condition=simpler_cond,
        conclusions=simpler_concls,
        scope="user",
        actor_user_id=user_a,
    )
    assert recreated.id != r_user.id


def test_rule_json_constants_and_strict_json_number_literals() -> None:
    # M1 & F2: Reject non-finite JSON constants and overflowing floats (top-level & nested).
    for bad_json in (
        "NaN",
        "Infinity",
        "-Infinity",
        '{"a": NaN}',
        "[Infinity]",
        "1e400",
        "-1e400",
        '{"a": 1e400}',
        "[-1e400]",
    ):
        with pytest.raises(ValidationError) as exc:
            LiteralTerm(value=bad_json, datatype="json")
        assert exc.value.details.get("field") == "value"

    valid_json_exp = '{"a": 1e5, "b": [-2.5e-10, 1.7976931348623157e+308]}'
    assert LiteralTerm(value=valid_json_exp, datatype="json").value == valid_json_exp

    # I1: Enforce strict RFC 8259 JSON number grammar in LiteralTerm and LiteralListTerm.
    for bad_num in ("1_000", "+1", "01", ".5", "5."):
        with pytest.raises(ValidationError) as exc:
            LiteralTerm(value=bad_num, datatype="number")
        assert exc.value.details.get("field") == "value"
        with pytest.raises(ValidationError) as list_exc:
            LiteralListTerm(datatype="number", values=("1", bad_num))
        assert list_exc.value.details.get("field") == "values"

    for non_finite in ("NaN", "Infinity", "-Infinity", "1e400", "-1e400"):
        with pytest.raises(ValidationError) as exc:
            LiteralTerm(value=non_finite, datatype="number")
        assert exc.value.details.get("field") in {"value", "object_value"}
        with pytest.raises(ValidationError) as list_exc:
            LiteralListTerm(datatype="number", values=("1", non_finite))
        assert list_exc.value.details.get("field") in {"values", "object_value"}

    for good_num in ("0", "-0", "42", "-3.14", "1e5", "2.5E-3"):
        lit = LiteralTerm(value=good_num, datatype="number")
        assert lit.value == good_num
    lit_list = LiteralListTerm(datatype="number", values=("0", "-0", "42", "2.5E-3"))
    assert lit_list.values == ("0", "-0", "42", "2.5E-3")


def test_rule_locator_control_char_normalization_and_ast_bounds(
    rule_service_and_users: tuple[KnowledgeRuleService, KnowledgeService, uuid.UUID, uuid.UUID],
) -> None:
    rule_svc, knowledge_svc, user_a, _ = rule_service_and_users
    src = knowledge_svc.create_source(
        source_type="manual",
        title="Locator Source",
        scope="user",
        actor_user_id=user_a,
    )
    cond = EntityTypeNode(entity=VarTerm("?x"), entity_type="service")
    concls = [EmitFlagConclusion(flag_code="ok", target=VarTerm("?x"))]

    # M4: Control characters rejected before trimming across helper, Spec, create, and update.
    assert normalize_rule_source_locator("  section 2  ") == "section 2"
    assert normalize_rule_source_locator(None) == ""
    for bad_loc in ("\nsec", "sec\n", "sec\t1", "sec\r", "sec\x00", "sec\x1f", "sec\x7f"):
        with pytest.raises(ValidationError) as exc:
            normalize_rule_source_locator(bad_loc)
        assert exc.value.details.get("field") == "source_locator"
        with pytest.raises(ValidationError):
            rule_svc.create_rule(
                slug="bad-loc-rule",
                name="Bad Loc",
                condition=cond,
                conclusions=concls,
                source_id=src.id,
                source_locator=bad_loc,
                actor_user_id=user_a,
            )

    created = rule_svc.create_rule(
        slug="good-loc-rule",
        name="Good Loc",
        condition=cond,
        conclusions=concls,
        source_id=src.id,
        source_locator="  section 2  ",
        actor_user_id=user_a,
    )
    assert created.source_locator == "section 2"

    # Reject control characters across all update_rule branches, including source_id=None.
    for bad_loc in ("\nsec", "sec\t1", "sec\r"):
        with pytest.raises(ValidationError):
            rule_svc.update_rule(
                created.id,
                expected_version=1,
                source_locator=bad_loc,
                actor_user_id=user_a,
            )
        with pytest.raises(ValidationError):
            rule_svc.update_rule(
                created.id,
                expected_version=1,
                source_id=src.id,
                source_locator=bad_loc,
                actor_user_id=user_a,
            )
        with pytest.raises(ValidationError):
            rule_svc.update_rule(
                created.id,
                expected_version=1,
                source_id=None,
                source_locator=bad_loc,
                actor_user_id=user_a,
            )

    # L1: Reject oversized/undersized collections before AST materialization or recursion.
    with pytest.raises(ValidationError) as list_exc:
        parse_condition_ast(
            {
                "node_type": "comparison",
                "left": {"kind": "var", "name": "?x"},
                "operator": "in",
                "right": {
                    "kind": "literal_list",
                    "datatype": "string",
                    "values": [f"v{i}" for i in range(MAX_RULE_LIST_ITEMS + 1)],
                },
            }
        )
    assert list_exc.value.details.get("field") == "values"

    with pytest.raises(ValidationError) as and_exc:
        parse_condition_ast({"node_type": "and", "children": []})
    assert and_exc.value.details.get("field") == "children"

    single_leaf = {
        "node_type": "entity_type",
        "entity": {"kind": "var", "name": "?x"},
        "entity_type": "svc",
    }
    with pytest.raises(ValidationError) as or_small_exc:
        parse_condition_ast({"node_type": "or", "children": [single_leaf]})
    assert or_small_exc.value.details.get("field") == "children"

    with pytest.raises(ValidationError) as and_big_exc:
        parse_condition_ast({"node_type": "and", "children": [single_leaf] * 17})
    assert and_big_exc.value.details.get("field") == "children"

    with pytest.raises(ValidationError) as ver_parse_exc:
        parse_condition_ast(
            {
                "node_type": "fact_pattern",
                "subject": {"kind": "var", "name": "?x"},
                "relation_slug": "uses",
                "object": {"kind": "var", "name": "?y"},
                "verification_statuses": ["verified"] * 5,
            }
        )
    assert ver_parse_exc.value.details.get("field") == "verification_statuses"

    with pytest.raises(ValidationError) as ver_dc_exc:
        FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="uses",
            object=VarTerm("?y"),
            verification_statuses=("verified",) * 5,
        )
    assert ver_dc_exc.value.details.get("field") == "verification_statuses"

    # L4: Normalize -0.0 in FactPatternNode.min_confidence to positive 0.0.
    neg_zero = FactPatternNode(
        subject=VarTerm("?x"),
        relation_slug="uses",
        object=VarTerm("?y"),
        min_confidence=-0.0,
    )
    assert neg_zero.min_confidence == 0.0
    assert math.copysign(1.0, neg_zero.min_confidence) == 1.0


def test_knowledge_rule_spec_invariants_and_schema_version_guards(
    rule_service_and_users: tuple[KnowledgeRuleService, KnowledgeService, uuid.UUID, uuid.UUID],
) -> None:
    rule_svc, _, user_a, _ = rule_service_and_users
    now = datetime.now(UTC)
    cond = EntityTypeNode(entity=VarTerm("?x"), entity_type="service")
    concls = (EmitFlagConclusion(flag_code="ok", target=VarTerm("?x")),)

    base_kwargs: dict[str, Any] = {
        "id": uuid.uuid4(),
        "scope": "user",
        "owner_id": user_a,
        "slug": "spec-rule",
        "name": "Spec Rule",
        "description": "",
        "status": "active",
        "is_enabled": True,
        "priority": 0,
        "specificity": 5,
        "ast_schema_version": 1,
        "condition": cond,
        "conclusions": concls,
        "source_id": None,
        "source_locator": "",
        "version": 1,
        "metadata": {},
        "deleted_at": None,
        "created_at": now,
        "updated_at": now,
    }
    assert KnowledgeRuleSpec(**base_kwargs).version == 1

    # M3: Direct Spec rejects invalid schema versions, specificity, version, locator, deleted_at.
    bad_spec_cases: list[tuple[dict[str, Any], str]] = [
        ({"ast_schema_version": 2}, "ast_schema_version"),
        ({"ast_schema_version": 0}, "ast_schema_version"),
        ({"ast_schema_version": True}, "ast_schema_version"),
        ({"specificity": -1}, "specificity"),
        ({"specificity": 10_001}, "specificity"),
        ({"specificity": True}, "specificity"),
        ({"version": 0}, "version"),
        ({"version": -1}, "version"),
        ({"version": False}, "version"),
        ({"is_enabled": 1}, "is_enabled"),
        ({"source_id": None, "source_locator": "orphan"}, "source_locator"),
        ({"source_id": uuid.uuid4(), "source_locator": "bad\nloc"}, "source_locator"),
        ({"status": "deleted", "is_enabled": False, "deleted_at": None}, "deleted_at"),
        ({"status": "active", "deleted_at": now}, "deleted_at"),
    ]
    for overrides, expected_field in bad_spec_cases:
        params = dict(base_kwargs)
        params.update(overrides)
        with pytest.raises(ValidationError) as exc:
            KnowledgeRuleSpec(**params)
        assert exc.value.details.get("field") == expected_field

    # M3: from_orm_model checks ast_schema_version BEFORE parsing stored AST payloads.
    garbage_orm = SimpleNamespace(
        id=uuid.uuid4(),
        scope="user",
        owner_id=user_a,
        slug="legacy-rule",
        name="Legacy",
        description="",
        status="active",
        is_enabled=True,
        priority=0,
        specificity=5,
        ast_schema_version=99,
        condition_ast={"node_type": "unsupported_future_node"},
        conclusions_ast=[{"conclusion_type": "future_action"}],
        source_id=None,
        source_locator="",
        version=1,
        metadata_json={},
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    with pytest.raises(ValidationError) as orm_exc:
        KnowledgeRuleSpec.from_orm_model(garbage_orm)
    assert orm_exc.value.details.get("field") == "ast_schema_version"

    bool_ver_orm = SimpleNamespace(**{**garbage_orm.__dict__, "ast_schema_version": True})
    with pytest.raises(ValidationError) as bool_orm_exc:
        KnowledgeRuleSpec.from_orm_model(bool_ver_orm)
    assert bool_orm_exc.value.details.get("field") == "ast_schema_version"

    # M3: update_rule checks ast_schema_version before partial AST parsing or mutation.
    persisted = rule_svc.create_rule(
        slug="future-ver-rule",
        name="Future Ver Rule",
        condition=cond,
        conclusions=concls,
        actor_user_id=user_a,
    )
    with rule_svc._uow_factory() as uow:
        uow.session.execute(
            update(KnowledgeRule)
            .where(KnowledgeRule.id == persisted.id)
            .values(ast_schema_version=99, condition_ast={"node_type": "future_node"})
        )
        uow.commit()

    with pytest.raises(ValidationError) as upd_partial_exc:
        rule_svc.update_rule(
            persisted.id,
            expected_version=1,
            conclusions=concls,
            actor_user_id=user_a,
        )
    assert upd_partial_exc.value.details.get("field") == "ast_schema_version"

    with pytest.raises(ValidationError) as upd_meta_exc:
        rule_svc.update_rule(
            persisted.id,
            expected_version=1,
            name="Should Not Mutate",
            actor_user_id=user_a,
        )
    assert upd_meta_exc.value.details.get("field") == "ast_schema_version"

    # F1: archive_rule and delete_rule reject unsupported ast_schema_version without mutating DB.
    with pytest.raises(ValidationError) as archive_exc:
        rule_svc.archive_rule(
            persisted.id,
            expected_version=1,
            actor_user_id=user_a,
        )
    assert archive_exc.value.details.get("field") == "ast_schema_version"
    with rule_svc._uow_factory() as uow:
        row_after_archive = uow.session.get(KnowledgeRule, persisted.id)
        assert row_after_archive is not None
        assert row_after_archive.status == "active"
        assert row_after_archive.is_enabled is True
        assert row_after_archive.deleted_at is None
        assert row_after_archive.version == 1

    with pytest.raises(ValidationError) as delete_exc:
        rule_svc.delete_rule(
            persisted.id,
            expected_version=1,
            actor_user_id=user_a,
        )
    assert delete_exc.value.details.get("field") == "ast_schema_version"
    with rule_svc._uow_factory() as uow:
        row = uow.session.get(KnowledgeRule, persisted.id)
        assert row is not None
        assert row.name == "Future Ver Rule"
        assert row.status == "active"
        assert row.is_enabled is True
        assert row.deleted_at is None
        assert row.version == 1


def test_update_rule_precheck_lock_order_and_identity_refresh(
    rule_service_and_users: tuple[KnowledgeRuleService, KnowledgeService, uuid.UUID, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule_svc, knowledge_svc, user_a, user_b = rule_service_and_users
    sys_src = knowledge_svc.create_source(
        source_type="system_seed",
        title="System Source",
        scope="system",
        is_admin=True,
    )
    src_a = knowledge_svc.create_source(
        source_type="manual",
        title="User A Source",
        scope="user",
        actor_user_id=user_a,
    )
    cond = EntityTypeNode(entity=VarTerm("?x"), entity_type="service")
    concls = [EmitFlagConclusion(flag_code="ok", target=VarTerm("?x"))]

    r_sys = rule_svc.create_rule(
        slug="sys-precheck-rule",
        name="System Rule",
        condition=cond,
        conclusions=concls,
        scope="system",
        is_admin=True,
    )
    r_user = rule_svc.create_rule(
        slug="user-precheck-rule",
        name="User Rule",
        condition=cond,
        conclusions=concls,
        scope="user",
        actor_user_id=user_a,
    )

    events: list[str] = []
    orig_src_lock = KnowledgeSourceRepository.get_visible_by_ids_for_update
    orig_rule_get = KnowledgeRuleRepository.get_visible_by_id

    def spy_src_lock(self: KnowledgeSourceRepository, source_ids: Any, **kwargs: Any) -> Any:
        events.append("lock_source")
        return orig_src_lock(self, source_ids, **kwargs)

    def spy_rule_get(self: KnowledgeRuleRepository, rule_id: uuid.UUID, **kwargs: Any) -> Any:
        for_update = bool(kwargs.get("for_update", False))
        events.append("lock_rule" if for_update else "precheck_rule")
        return orig_rule_get(self, rule_id, **kwargs)

    monkeypatch.setattr(KnowledgeSourceRepository, "get_visible_by_ids_for_update", spy_src_lock)
    monkeypatch.setattr(KnowledgeRuleRepository, "get_visible_by_id", spy_rule_get)

    # M2: Missing rule with missing source_id raises NotFoundError without locking source.
    events.clear()
    with pytest.raises(NotFoundError, match="Knowledge rule not found."):
        rule_svc.update_rule(
            uuid.uuid4(),
            expected_version=1,
            source_id=uuid.uuid4(),
            actor_user_id=user_a,
        )
    assert events == ["precheck_rule"]

    # M2: Non-admin updating system rule gets PermissionDeniedError without locking source.
    events.clear()
    with pytest.raises(PermissionDeniedError):
        rule_svc.update_rule(
            r_sys.id,
            expected_version=1,
            source_id=sys_src.id,
            actor_user_id=user_a,
            is_admin=False,
        )
    assert events == ["precheck_rule"]

    events.clear()
    with pytest.raises(PermissionDeniedError):
        rule_svc.update_rule(
            r_sys.id,
            expected_version=1,
            source_id=uuid.uuid4(),
            actor_user_id=user_a,
            is_admin=False,
        )
    assert events == ["precheck_rule"]

    # M2: Wrong required_scope or cross-user target fails precheck before locking source.
    events.clear()
    with pytest.raises(NotFoundError, match="Knowledge rule not found."):
        rule_svc.update_rule(
            r_user.id,
            expected_version=1,
            source_id=sys_src.id,
            is_admin=True,
            required_scope="system",
        )
    assert events == ["precheck_rule"]

    events.clear()
    with pytest.raises(NotFoundError, match="Knowledge rule not found."):
        rule_svc.update_rule(
            r_user.id,
            expected_version=1,
            source_id=sys_src.id,
            actor_user_id=user_b,
        )
    assert events == ["precheck_rule"]

    # M2: Authorized update with source_id executes precheck_rule -> lock_source -> lock_rule.
    events.clear()
    updated = rule_svc.update_rule(
        r_user.id,
        expected_version=1,
        source_id=src_a.id,
        source_locator="clause-9",
        actor_user_id=user_a,
    )
    assert updated.version == 2
    assert events == ["precheck_rule", "lock_source", "lock_rule"]

    # M2: Stale identity-map state refreshed on for_update=True after concurrent version bump.
    def bump_between_precheck_and_lock(
        self: KnowledgeSourceRepository,
        source_ids: Any,
        **kwargs: Any,
    ) -> Any:
        with rule_svc._uow_factory() as other_uow:
            other_uow.session.execute(
                update(KnowledgeRule).where(KnowledgeRule.id == r_user.id).values(version=3)
            )
            other_uow.commit()
        return orig_src_lock(self, source_ids, **kwargs)

    monkeypatch.setattr(
        KnowledgeSourceRepository,
        "get_visible_by_ids_for_update",
        bump_between_precheck_and_lock,
    )
    with pytest.raises(ConflictError) as conflict_exc:
        rule_svc.update_rule(
            r_user.id,
            expected_version=2,
            source_id=src_a.id,
            source_locator="clause-10",
            actor_user_id=user_a,
        )
    assert conflict_exc.value.error_code == "knowledge_version_conflict"


def test_partial_ast_updates_negated_polarity_pagination_and_repository_guards(
    rule_service_and_users: tuple[KnowledgeRuleService, KnowledgeService, uuid.UUID, uuid.UUID],
) -> None:
    rule_svc, _, user_a, _ = rule_service_and_users

    # I3: Negated FactPatternNode roundtrip & validation.
    neg_pattern = FactPatternNode(
        subject=VarTerm("?x"),
        relation_slug="exempt-from",
        object=LiteralTerm("audit", "string"),
        polarity="negated",
    )
    assert neg_pattern.polarity == "negated"
    assert parse_condition_ast(serialize_condition_ast(neg_pattern)) == neg_pattern
    with pytest.raises(ValidationError):
        FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="exempt-from",
            object=VarTerm("?y"),
            polarity="unknown",  # type: ignore[arg-type]
        )

    # I3: Partial AST updates (condition-only and conclusions-only) enforce safety & scope.
    r_user = rule_svc.create_rule(
        slug="partial-ast-user",
        name="Partial AST User",
        condition=FactPatternNode(
            subject=VarTerm("?x"),
            relation_slug="has-score",
            object=VarTerm("?score"),
        ),
        conclusions=[
            EmitFlagConclusion(
                flag_code="score-flag",
                target=VarTerm("?x"),
                message_template="Entity ?x scored ?score",
            )
        ],
        scope="user",
        actor_user_id=user_a,
    )
    # Updating only condition that drops ?score breaks existing message_template reference.
    with pytest.raises(ValidationError) as drop_var_exc:
        rule_svc.update_rule(
            r_user.id,
            expected_version=1,
            condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
            actor_user_id=user_a,
        )
    assert drop_var_exc.value.details.get("unbound_variables") == ["?score"]

    # Updating only conclusions with bound ?x succeeds and preserves condition.
    v2 = rule_svc.update_rule(
        r_user.id,
        expected_version=1,
        conclusions=[EmitFlagConclusion(flag_code="only-x", target=VarTerm("?x"))],
        actor_user_id=user_a,
    )
    assert v2.version == 2
    assert v2.condition == r_user.condition
    assert v2.conclusions[0].flag_code == "only-x"  # type: ignore[union-attr]

    # Now updating only condition to simpler pattern succeeds against updated conclusions.
    v3 = rule_svc.update_rule(
        r_user.id,
        expected_version=2,
        condition=neg_pattern,
        actor_user_id=user_a,
    )
    assert v3.version == 3
    assert v3.condition == neg_pattern
    assert v3.conclusions == v2.conclusions

    r_sys = rule_svc.create_rule(
        slug="partial-ast-sys",
        name="Partial AST Sys",
        condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
        conclusions=[EmitFlagConclusion(flag_code="sys-ok", target=VarTerm("?x"))],
        scope="system",
        is_admin=True,
    )
    with pytest.raises(ValidationError):
        rule_svc.update_rule(
            r_sys.id,
            expected_version=1,
            conclusions=[
                EmitFlagConclusion(
                    flag_code="sys-bad",
                    target=EntityRefTerm("priv-ent", scope="user"),
                )
            ],
            is_admin=True,
            required_scope="system",
        )

    # I3: list_rules pagination (limit, offset, total) and filters.
    r_disabled = rule_svc.create_rule(
        slug="disabled-alpha",
        name="Alpha Disabled",
        condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
        conclusions=[EmitFlagConclusion(flag_code="d", target=VarTerm("?x"))],
        is_enabled=False,
        priority=10,
        actor_user_id=user_a,
    )
    r_archived = rule_svc.create_rule(
        slug="archived-alpha",
        name="Alpha Archived",
        condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
        conclusions=[EmitFlagConclusion(flag_code="a", target=VarTerm("?x"))],
        priority=20,
        actor_user_id=user_a,
    )
    rule_svc.archive_rule(r_archived.id, expected_version=1, actor_user_id=user_a)

    page1 = rule_svc.list_rules(actor_user_id=user_a, limit=1, offset=0)
    page2 = rule_svc.list_rules(actor_user_id=user_a, limit=1, offset=1)
    assert page1.total == 4
    assert len(page1.items) == 1
    assert len(page2.items) == 1
    assert page1.items[0].id != page2.items[0].id

    sys_only = rule_svc.list_rules(actor_user_id=user_a, scope="system")
    assert [r.id for r in sys_only.items] == [r_sys.id]
    archived_only = rule_svc.list_rules(actor_user_id=user_a, status="archived")
    assert [r.id for r in archived_only.items] == [r_archived.id]
    disabled_only = rule_svc.list_rules(actor_user_id=user_a, is_enabled=False, query="disabled")
    assert [r.id for r in disabled_only.items] == [r_disabled.id]

    # L2: list_runnable rejects non-bool include_system.
    with rule_svc._uow_factory() as uow:
        repo = KnowledgeRuleRepository(uow.session)
        for bad_bool in (1, "true", None):
            with pytest.raises(ValidationError) as exc:
                repo.list_runnable(actor_user_id=user_a, include_system=bad_bool)  # type: ignore[arg-type]
            assert exc.value.details.get("field") == "include_system"

        # L3: get_by_slug(..., include_deleted=True) returns latest deleted row deterministically.
        d1 = rule_svc.create_rule(
            slug="reused-slug",
            name="Deleted First",
            condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
            conclusions=[EmitFlagConclusion(flag_code="d1", target=VarTerm("?x"))],
            actor_user_id=user_a,
        )
        rule_svc.delete_rule(d1.id, expected_version=1, actor_user_id=user_a)
        d2 = rule_svc.create_rule(
            slug="reused-slug",
            name="Deleted Second",
            condition=EntityTypeNode(entity=VarTerm("?x"), entity_type="service"),
            conclusions=[EmitFlagConclusion(flag_code="d2", target=VarTerm("?x"))],
            actor_user_id=user_a,
        )
        rule_svc.delete_rule(d2.id, expected_version=1, actor_user_id=user_a)

        uow.session.execute(
            update(KnowledgeRule)
            .where(KnowledgeRule.id == d1.id)
            .values(updated_at=datetime(2026, 1, 1, tzinfo=UTC))
        )
        uow.session.execute(
            update(KnowledgeRule)
            .where(KnowledgeRule.id == d2.id)
            .values(updated_at=datetime(2026, 1, 2, tzinfo=UTC))
        )
        uow.commit()

        latest = repo.get_by_slug(
            slug="reused-slug",
            scope="user",
            owner_id=user_a,
            include_deleted=True,
        )
        assert latest is not None
        assert latest.id == d2.id
