"""Unit tests for Phase 4.3b controlled tool execution engine and knowledge handlers."""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import inspect
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from nexa_ai.core.orm import Base
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.execution import (
    DuplicateToolHandlerError,
    ToolExecutionEngine,
    ToolExecutionRecord,
    ToolExecutionRequest,
    ToolHandlerContext,
    ToolHandlerRegistry,
    ToolNotExecutableError,
    create_executable_knowledge_tool_specs,
    create_knowledge_tool_execution_engine,
)
from nexa_ai.knowledge.contracts import EvidenceInput
from nexa_ai.knowledge.graph import KnowledgeGraphService
from nexa_ai.knowledge.inference_service import KnowledgeInferenceService
from nexa_ai.knowledge.rule_service import KnowledgeRuleService
from nexa_ai.knowledge.semantic import SemanticHit, SemanticSearchResult
from nexa_ai.knowledge.services import KnowledgeService
from nexa_ai.tools import (
    INITIAL_TOOL_DEFINITIONS,
    ToolAuthorizationContext,
    ToolAvailability,
    ToolCategory,
    ToolExecutionClassification,
    ToolExecutionLimits,
    ToolFieldSchema,
    ToolNotFoundError,
    ToolObjectSchema,
    ToolPermission,
    ToolRegistry,
    ToolSpec,
    ToolValidationError,
    create_default_tool_registry,
)

# ---------------------------------------------------------------------------
# Helpers & fixtures
# ---------------------------------------------------------------------------


def _make_echo_spec(
    *,
    name: str = "knowledge.echo",
    supports_execution: bool = True,
    availability: ToolAvailability = ToolAvailability.AVAILABLE,
    classification: ToolExecutionClassification = ToolExecutionClassification.READ_ONLY,
    required_permissions: frozenset[ToolPermission] = frozenset({ToolPermission.KNOWLEDGE_READ}),
    timeout_seconds: float = 2.0,
    max_input_bytes: int = 512,
    max_output_bytes: int = 512,
) -> ToolSpec:
    return ToolSpec(
        name=name,
        version="1.0.0",
        title="Echo Tool",
        description="Controlled echo tool for execution engine testing.",
        category=ToolCategory.KNOWLEDGE,
        classification=classification,
        required_permissions=required_permissions,
        input_schema=ToolObjectSchema(
            description="Echo input.",
            properties={
                "text": ToolFieldSchema(
                    value_type="string",
                    description="Input text.",
                    min_length=1,
                    max_length=200,
                ),
            },
        ),
        output_schema=ToolObjectSchema(
            description="Echo output.",
            properties={
                "echo": ToolFieldSchema(
                    value_type="string",
                    description="Echoed text.",
                    max_length=400,
                ),
            },
        ),
        limits=ToolExecutionLimits(
            timeout_seconds=timeout_seconds,
            max_input_bytes=max_input_bytes,
            max_output_bytes=max_output_bytes,
        ),
        availability=availability,
        supports_execution=supports_execution,
    )


async def _echo_handler(
    validated_input: Mapping[str, Any],
    ctx: ToolHandlerContext,
) -> Mapping[str, Any]:
    return {"echo": validated_input["text"]}


@pytest.fixture()
def sqlite_uow_factory() -> Callable[[], UnitOfWork]:
    """Create an isolated in-memory SQLite database with all ORM tables."""
    import nexa_ai.knowledge.models  # noqa: F401
    import nexa_ai.security.models  # noqa: F401

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    return lambda: UnitOfWork(factory)


# ---------------------------------------------------------------------------
# 1. Handler registration & fail-closed registry separation
# ---------------------------------------------------------------------------


def test_handler_registration_validation_and_isolation() -> None:
    non_exec_spec = _make_echo_spec(name="knowledge.non_exec", supports_execution=False)
    exec_spec = _make_echo_spec(name="knowledge.exec", supports_execution=True)
    registry = ToolRegistry([non_exec_spec, exec_spec])
    handlers = ToolHandlerRegistry(registry)

    # Unregistered tool -> ToolNotFoundError
    with pytest.raises(ToolNotFoundError):
        handlers.register_handler("knowledge.unknown", _echo_handler)

    # supports_execution=False -> ToolNotExecutableError
    with pytest.raises(ToolNotExecutableError):
        handlers.register_handler("knowledge.non_exec", _echo_handler)

    # Sync callable -> ToolValidationError (must be async)
    def sync_handler(data: Mapping[str, Any], ctx: ToolHandlerContext) -> Mapping[str, Any]:
        return {"echo": data["text"]}

    with pytest.raises(ToolValidationError):
        handlers.register_handler("knowledge.exec", sync_handler)  # type: ignore[arg-type]

    # Valid registration succeeds
    handlers.register_handler("knowledge.exec", _echo_handler)
    assert handlers.has_handler("knowledge.exec") is True
    assert handlers.registered_handler_names() == ("knowledge.exec",)

    # Duplicate registration -> DuplicateToolHandlerError
    with pytest.raises(DuplicateToolHandlerError):
        handlers.register_handler("knowledge.exec", _echo_handler)

    # Discovery never exposes handler callables
    engine = ToolExecutionEngine(registry, handler_registry=handlers)
    ctx = ToolAuthorizationContext.standard_user(uuid.uuid4())
    discovered = engine.discover_for_agent(ctx)
    for desc in discovered:
        assert not callable(desc)
        payload = desc.to_dict()
        assert "handler" not in payload


# ---------------------------------------------------------------------------
# 2. Core execution lifecycle, unknown/disabled/missing-handler fail-closed
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_successful_execution_and_telemetry_record() -> None:
    spec = _make_echo_spec()
    registry = ToolRegistry([spec])
    records: list[ToolExecutionRecord] = []
    engine = ToolExecutionEngine(registry, on_execution_record=records.append)
    engine.register_handler(spec.name, _echo_handler)

    user_id = uuid.uuid4()
    ctx = ToolAuthorizationContext.standard_user(user_id)
    outcome = await engine.execute(
        ToolExecutionRequest(
            tool_name=spec.name,
            arguments={"text": "hello world"},
            request_id="req-123",
        ),
        context=ctx,
    )

    assert outcome.result.ok is True
    assert outcome.result.data == {"echo": "hello world"}
    assert outcome.record.status == "succeeded"
    assert outcome.record.tool_name == spec.name
    assert outcome.record.tool_version == "1.0.0"
    assert outcome.record.request_id == "req-123"
    assert outcome.record.actor_user_id == user_id
    assert len(records) == 1

    # Telemetry log dict must never contain raw inputs or outputs
    log_dict = outcome.record.to_log_dict()
    assert "hello world" not in str(log_dict)
    assert "arguments" not in log_dict
    assert "data" not in log_dict


@pytest.mark.asyncio
async def test_fail_closed_unknown_disabled_non_executable_and_missing_handler() -> None:
    disabled_spec = _make_echo_spec(
        name="knowledge.disabled",
        availability=ToolAvailability.DISABLED,
    )
    non_exec_spec = _make_echo_spec(
        name="knowledge.non_exec",
        supports_execution=False,
    )
    unwired_spec = _make_echo_spec(
        name="knowledge.unwired",
        supports_execution=True,
    )
    registry = ToolRegistry([disabled_spec, non_exec_spec, unwired_spec])
    engine = ToolExecutionEngine(registry)
    ctx = ToolAuthorizationContext.standard_user(uuid.uuid4())

    # Unknown tool (including hostile path-like name)
    unknown = await engine.execute(
        ToolExecutionRequest(tool_name="../../etc/passwd", arguments={}),
        context=ctx,
    )
    assert unknown.result.ok is False
    assert unknown.result.error_code == "tool_not_found"
    assert unknown.record.status == "failed"

    # Disabled tool
    disabled = await engine.execute(
        ToolExecutionRequest(tool_name="knowledge.disabled", arguments={"text": "hi"}),
        context=ctx,
    )
    assert disabled.result.ok is False
    assert disabled.result.error_code == "tool_disabled"
    assert disabled.record.status == "denied"

    # Non-executable spec (supports_execution=False)
    non_exec = await engine.execute(
        ToolExecutionRequest(tool_name="knowledge.non_exec", arguments={"text": "hi"}),
        context=ctx,
    )
    assert non_exec.result.ok is False
    assert non_exec.result.error_code == "tool_not_executable"
    assert non_exec.record.status == "failed"

    # Executable spec with missing handler
    unwired = await engine.execute(
        ToolExecutionRequest(tool_name="knowledge.unwired", arguments={"text": "hi"}),
        context=ctx,
    )
    assert unwired.result.ok is False
    assert unwired.result.error_code == "tool_handler_not_found"
    assert unwired.record.status == "failed"

    # Default Phase 4.3a registry still keeps supports_execution=False
    default_registry = create_default_tool_registry()
    default_engine = ToolExecutionEngine(default_registry)
    default_res = await default_engine.execute(
        ToolExecutionRequest(tool_name="knowledge.search_entities", arguments={}),
        context=ctx,
    )
    assert default_res.result.ok is False
    assert default_res.result.error_code == "tool_not_executable"


# ---------------------------------------------------------------------------
# 3. Authorization enforcement: permissions, classification, approval, admin, narrowing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_execution_authorization_enforcement() -> None:
    called = False

    async def tracked_handler(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        nonlocal called
        called = True
        return {"echo": validated_input["text"]}

    approval_spec = _make_echo_spec(
        name="knowledge.approve_me",
        classification=ToolExecutionClassification.REQUIRES_APPROVAL,
    )
    admin_spec = _make_echo_spec(
        name="knowledge.admin_only",
        classification=ToolExecutionClassification.SIDE_EFFECT,
        required_permissions=frozenset({ToolPermission.SYSTEM_KNOWLEDGE_WRITE}),
    )
    read_spec = _make_echo_spec(name="knowledge.read_only")

    registry = ToolRegistry([approval_spec, admin_spec, read_spec])
    engine = ToolExecutionEngine(registry)
    engine.register_handler(approval_spec.name, tracked_handler)
    engine.register_handler(admin_spec.name, tracked_handler)
    engine.register_handler(read_spec.name, tracked_handler)

    user_id = uuid.uuid4()

    # Missing permission -> denied
    no_perm_ctx = ToolAuthorizationContext(actor_user_id=user_id, granted_permissions=frozenset())
    res_no_perm = await engine.execute(
        ToolExecutionRequest(tool_name="knowledge.read_only", arguments={"text": "x"}),
        context=no_perm_ctx,
    )
    assert res_no_perm.result.ok is False
    assert res_no_perm.result.error_code == "tool_permission_denied"
    assert res_no_perm.record.status == "denied"
    assert called is False

    # Classification not allowed -> denied
    std_ctx = ToolAuthorizationContext.standard_user(user_id)
    res_cls = await engine.execute(
        ToolExecutionRequest(tool_name="knowledge.approve_me", arguments={"text": "x"}),
        context=std_ctx,
    )
    assert res_cls.result.ok is False
    assert res_cls.result.error_code == "tool_permission_denied"
    assert called is False

    # REQUIRES_APPROVAL without explicit approval -> tool_approval_required
    unapproved_ctx = ToolAuthorizationContext(
        actor_user_id=user_id,
        granted_permissions=frozenset({ToolPermission.KNOWLEDGE_READ}),
        allowed_classifications=frozenset(
            {
                ToolExecutionClassification.READ_ONLY,
                ToolExecutionClassification.REQUIRES_APPROVAL,
            }
        ),
        approved_tool_names=frozenset(),
    )
    res_unapproved = await engine.execute(
        ToolExecutionRequest(tool_name="knowledge.approve_me", arguments={"text": "x"}),
        context=unapproved_ctx,
    )
    assert res_unapproved.result.ok is False
    assert res_unapproved.result.error_code == "tool_approval_required"
    assert called is False

    # REQUIRES_APPROVAL with explicit approval -> succeeds
    approved_ctx = dataclasses.replace(
        unapproved_ctx,
        approved_tool_names=frozenset({"knowledge.approve_me"}),
    )
    res_approved = await engine.execute(
        ToolExecutionRequest(tool_name="knowledge.approve_me", arguments={"text": "ok"}),
        context=approved_ctx,
    )
    assert res_approved.result.ok is True
    assert called is True

    # Admin-only tool denied for non-admin even if permission is in granted_permissions
    called = False
    non_admin_ctx = ToolAuthorizationContext(
        actor_user_id=user_id,
        granted_permissions=frozenset({ToolPermission.SYSTEM_KNOWLEDGE_WRITE}),
        allowed_classifications=frozenset(
            {
                ToolExecutionClassification.READ_ONLY,
                ToolExecutionClassification.SIDE_EFFECT,
            }
        ),
        is_admin=False,
    )
    res_admin_denied = await engine.execute(
        ToolExecutionRequest(tool_name="knowledge.admin_only", arguments={"text": "x"}),
        context=non_admin_ctx,
    )
    assert res_admin_denied.result.ok is False
    assert res_admin_denied.result.error_code == "tool_permission_denied"
    assert called is False

    # Agent-requested tool narrowing blocks unselected tool
    narrow_ctx = ToolAuthorizationContext.standard_user(
        user_id,
        agent_requested_tools=("knowledge.other",),
    )
    res_narrow = await engine.execute(
        ToolExecutionRequest(tool_name="knowledge.read_only", arguments={"text": "x"}),
        context=narrow_ctx,
    )
    assert res_narrow.result.ok is False
    assert res_narrow.result.error_code == "tool_permission_denied"
    assert called is False


# ---------------------------------------------------------------------------
# 4. Input/output validation, byte limits, and safe error redaction
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_input_output_validation_limits_and_safe_error_redaction() -> None:
    spec = _make_echo_spec(max_input_bytes=80, max_output_bytes=80)
    registry = ToolRegistry([spec])
    engine = ToolExecutionEngine(registry)

    mode = "ok"

    async def dynamic_handler(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        if mode == "bad_output":
            return {"unexpected": 123}
        if mode == "oversized_output":
            return {"echo": "A" * 150}
        if mode == "secret_crash":
            raise RuntimeError("postgresql://admin:super_secret_pw@db/prod traceback")
        return {"echo": validated_input["text"]}

    engine.register_handler(spec.name, dynamic_handler)
    ctx = ToolAuthorizationContext.standard_user(uuid.uuid4())

    # Invalid input (unknown property)
    bad_in = await engine.execute(
        ToolExecutionRequest(tool_name=spec.name, arguments={"text": "ok", "extra": 1}),
        context=ctx,
    )
    assert bad_in.result.ok is False
    assert bad_in.result.error_code == "tool_input_validation_error"

    # Oversized input (> 80 bytes)
    big_in = await engine.execute(
        ToolExecutionRequest(tool_name=spec.name, arguments={"text": "X" * 100}),
        context=ctx,
    )
    assert big_in.result.ok is False
    assert big_in.result.error_code == "tool_input_validation_error"

    # Invalid output schema from handler
    mode = "bad_output"
    bad_out = await engine.execute(
        ToolExecutionRequest(tool_name=spec.name, arguments={"text": "hi"}),
        context=ctx,
    )
    assert bad_out.result.ok is False
    assert bad_out.result.error_code == "tool_output_validation_error"

    # Oversized output (> 80 bytes)
    mode = "oversized_output"
    big_out = await engine.execute(
        ToolExecutionRequest(tool_name=spec.name, arguments={"text": "hi"}),
        context=ctx,
    )
    assert big_out.result.ok is False
    assert big_out.result.error_code == "tool_output_validation_error"

    # Unexpected exception must NOT leak credentials or raw error text
    mode = "secret_crash"
    crashed = await engine.execute(
        ToolExecutionRequest(tool_name=spec.name, arguments={"text": "hi"}),
        context=ctx,
    )
    assert crashed.result.ok is False
    assert crashed.result.error_code == "tool_execution_error"
    assert crashed.result.error_message is not None
    assert "super_secret_pw" not in crashed.result.error_message
    assert "postgresql://" not in crashed.result.error_message


# ---------------------------------------------------------------------------
# 5. Timeout, cooperative cancellation, concurrency & bounded queue saturation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_timeout_and_cooperative_cancellation() -> None:
    spec = _make_echo_spec(timeout_seconds=0.15)
    registry = ToolRegistry([spec])
    engine = ToolExecutionEngine(registry)

    saw_cancel = False

    async def slow_handler(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        nonlocal saw_cancel
        try:
            await asyncio.sleep(2.0)
        finally:
            saw_cancel = ctx.is_cancelled()
        return {"echo": validated_input["text"]}

    engine.register_handler(spec.name, slow_handler)
    ctx = ToolAuthorizationContext.standard_user(uuid.uuid4())

    # Timeout triggers cleanly and signals cancel_event
    timed = await engine.execute(
        ToolExecutionRequest(tool_name=spec.name, arguments={"text": "wait"}),
        context=ctx,
    )
    await asyncio.sleep(0.02)
    assert timed.result.ok is False
    assert timed.result.error_code == "tool_timeout"
    assert timed.record.status == "timed_out"
    assert timed.record.timed_out is True
    assert saw_cancel is True
    assert engine.active_executions == 0

    # External cancel_event cancels execution cleanly
    saw_cancel = False
    cancel_ev = asyncio.Event()

    async def trigger_cancel() -> None:
        await asyncio.sleep(0.03)
        cancel_ev.set()

    canceller = asyncio.create_task(trigger_cancel())
    cancelled = await engine.execute(
        ToolExecutionRequest(tool_name=spec.name, arguments={"text": "cancel-me"}),
        context=ctx,
        cancel_event=cancel_ev,
    )
    await canceller
    assert cancelled.result.ok is False
    assert cancelled.result.error_code == "tool_cancelled"
    assert cancelled.record.status == "cancelled"
    assert cancelled.record.cancelled is True
    assert engine.active_executions == 0


@pytest.mark.asyncio
async def test_concurrency_limit_and_bounded_queue_rejection() -> None:
    spec = _make_echo_spec(timeout_seconds=2.0)
    registry = ToolRegistry([spec])
    engine = ToolExecutionEngine(
        registry,
        max_concurrent_executions=1,
        max_queued_executions=1,
    )

    started = asyncio.Event()
    release = asyncio.Event()

    async def gated_handler(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        started.set()
        await release.wait()
        return {"echo": validated_input["text"]}

    engine.register_handler(spec.name, gated_handler)
    ctx = ToolAuthorizationContext.standard_user(uuid.uuid4())

    # Task 1 occupies the single active slot
    t1 = asyncio.create_task(
        engine.execute(
            ToolExecutionRequest(tool_name=spec.name, arguments={"text": "1"}),
            context=ctx,
        )
    )
    await started.wait()

    # Task 2 occupies the single queue slot
    t2 = asyncio.create_task(
        engine.execute(
            ToolExecutionRequest(tool_name=spec.name, arguments={"text": "2"}),
            context=ctx,
        )
    )
    await asyncio.sleep(0.02)
    assert engine.active_executions == 1
    assert engine.queued_executions == 1

    # Task 3 exceeds active + queued capacity -> rejected immediately
    res3 = await engine.execute(
        ToolExecutionRequest(tool_name=spec.name, arguments={"text": "3"}),
        context=ctx,
    )
    assert res3.result.ok is False
    assert res3.result.error_code == "tool_capacity_exceeded"
    assert res3.record.status == "rejected_capacity"

    # Release tasks 1 and 2
    release.set()
    res1, res2 = await asyncio.gather(t1, t2)
    assert res1.result.ok is True
    assert res2.result.ok is True
    assert engine.active_executions == 0
    assert engine.queued_executions == 0


# ---------------------------------------------------------------------------
# 6. All 5 knowledge tool integrations + tenant isolation + read-only safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_all_five_knowledge_tools_and_tenant_isolation(
    sqlite_uow_factory: Callable[[], UnitOfWork],
) -> None:
    knowledge_svc = KnowledgeService(sqlite_uow_factory)
    graph_svc = KnowledgeGraphService(sqlite_uow_factory)
    rule_svc = KnowledgeRuleService(sqlite_uow_factory)
    inference_svc = KnowledgeInferenceService(sqlite_uow_factory)

    user_a = uuid.uuid4()
    user_b = uuid.uuid4()

    # Seed User A knowledge + shared system entity + rule
    sys_ent = knowledge_svc.create_entity(
        slug="system-policy",
        name="System Policy",
        entity_type="concept",
        scope="system",
        is_admin=True,
    )
    ent_a1 = knowledge_svc.create_entity(
        slug="project-alpha",
        name="Project Alpha",
        entity_type="project",
        scope="user",
        actor_user_id=user_a,
    )
    ent_a2 = knowledge_svc.create_entity(
        slug="team-core",
        name="Team Core",
        entity_type="organization",
        scope="user",
        actor_user_id=user_a,
    )
    rel_owned = knowledge_svc.create_relation(
        slug="owned-by",
        name="Owned By",
        scope="user",
        actor_user_id=user_a,
    )
    knowledge_svc.create_relation(
        slug="requires-review",
        name="Requires Review",
        scope="user",
        actor_user_id=user_a,
    )
    src_a = knowledge_svc.create_source(
        source_type="manual",
        title="Alpha Charter",
        scope="user",
        actor_user_id=user_a,
    )
    fact_a = knowledge_svc.create_fact(
        subject_entity_id=ent_a1.id,
        relation_id=rel_owned.id,
        object_entity_id=ent_a2.id,
        evidence=[EvidenceInput(source_id=src_a.id, excerpt="Owned by Team Core")],
        scope="user",
        actor_user_id=user_a,
    )
    rule_svc.create_rule(
        slug="alpha-review-rule",
        name="Alpha Review Rule",
        description="Derives requires-review when owned-by exists.",
        condition={
            "node_type": "fact_pattern",
            "subject": {"kind": "var", "name": "?x"},
            "relation_slug": "owned-by",
            "object": {"kind": "var", "name": "?y"},
        },
        conclusions=[
            {
                "conclusion_type": "assert_fact",
                "subject": {"kind": "var", "name": "?x"},
                "relation_slug": "requires-review",
                "object": {"kind": "var", "name": "?y"},
            }
        ],
        scope="user",
        actor_user_id=user_a,
    )

    # Seed User B private entity (must be invisible to User A)
    ent_b = knowledge_svc.create_entity(
        slug="secret-beta",
        name="Secret Beta",
        entity_type="project",
        scope="user",
        actor_user_id=user_b,
    )

    engine = create_knowledge_tool_execution_engine(
        knowledge_service=knowledge_svc,
        graph_service=graph_svc,
        inference_service=inference_svc,
        semantic_search_service=None,
    )

    ctx_a = ToolAuthorizationContext.standard_user(user_a)
    ctx_b = ToolAuthorizationContext.standard_user(user_b)

    # 1. knowledge.search_entities: User A sees own + system, never User B
    search_a = await engine.execute(
        ToolExecutionRequest(
            tool_name="knowledge.search_entities",
            arguments={"query": "Secret Beta"},
        ),
        context=ctx_a,
    )
    assert search_a.result.ok is True
    assert search_a.result.data is not None
    assert search_a.result.data["total"] == 0

    search_a_alpha = await engine.execute(
        ToolExecutionRequest(
            tool_name="knowledge.search_entities",
            arguments={"query": "Alpha"},
        ),
        context=ctx_a,
    )
    assert search_a_alpha.result.ok is True
    assert search_a_alpha.result.data is not None
    assert search_a_alpha.result.data["total"] == 1
    assert search_a_alpha.result.data["items"][0]["slug"] == "project-alpha"

    # System entity visible to User B
    search_b_sys = await engine.execute(
        ToolExecutionRequest(
            tool_name="knowledge.search_entities",
            arguments={"query": "System Policy", "scope": "system"},
        ),
        context=ctx_b,
    )
    assert search_b_sys.result.ok is True
    assert search_b_sys.result.data is not None
    assert search_b_sys.result.data["total"] == 1

    # 2. knowledge.query_graph: User A traverses own graph; User B gets not_found
    graph_a = await engine.execute(
        ToolExecutionRequest(
            tool_name="knowledge.query_graph",
            arguments={"root_entity_id": str(ent_a1.id), "max_depth": 2},
        ),
        context=ctx_a,
    )
    assert graph_a.result.ok is True
    assert graph_a.result.data is not None
    assert graph_a.result.data["node_count"] == 2
    assert graph_a.result.data["edge_count"] == 1

    graph_b_cross = await engine.execute(
        ToolExecutionRequest(
            tool_name="knowledge.query_graph",
            arguments={"root_entity_id": str(ent_a1.id)},
        ),
        context=ctx_b,
    )
    assert graph_b_cross.result.ok is False
    assert graph_b_cross.result.error_code == "tool_record_not_found"

    # 3. knowledge.lookup_record: all 4 record types + anti-enumeration cross-user check
    for rec_type, rec_id in (
        ("entity", ent_a1.id),
        ("relation", rel_owned.id),
        ("fact", fact_a.id),
        ("source", src_a.id),
    ):
        lookup = await engine.execute(
            ToolExecutionRequest(
                tool_name="knowledge.lookup_record",
                arguments={"record_type": rec_type, "record_id": str(rec_id)},
            ),
            context=ctx_a,
        )
        assert lookup.result.ok is True
        assert lookup.result.data is not None
        assert lookup.result.data["id"] == str(rec_id)

    lookup_cross = await engine.execute(
        ToolExecutionRequest(
            tool_name="knowledge.lookup_record",
            arguments={"record_type": "entity", "record_id": str(ent_b.id)},
        ),
        context=ctx_a,
    )
    assert lookup_cross.result.ok is False
    assert lookup_cross.result.error_code == "tool_record_not_found"

    # System entity lookup succeeds for User B
    lookup_sys = await engine.execute(
        ToolExecutionRequest(
            tool_name="knowledge.lookup_record",
            arguments={"record_type": "entity", "record_id": str(sys_ent.id)},
        ),
        context=ctx_b,
    )
    assert lookup_sys.result.ok is True
    assert lookup_sys.result.data is not None
    assert lookup_sys.result.data["scope"] == "system"

    # 4. knowledge.run_inference: derives fact strictly in read-only mode (no DB mutation!)
    facts_before = knowledge_svc.list_facts(actor_user_id=user_a).total
    inf_res = await engine.execute(
        ToolExecutionRequest(
            tool_name="knowledge.run_inference",
            arguments={"include_system": True},
        ),
        context=ctx_a,
    )
    assert inf_res.result.ok is True
    assert inf_res.result.data is not None
    assert inf_res.result.data["complete"] is True
    assert inf_res.result.data["derived_fact_count"] == 1
    facts_after = knowledge_svc.list_facts(actor_user_id=user_a).total
    assert facts_after == facts_before  # Strictly read-only!

    # 5. knowledge.retrieve_documents: graceful degradation when unconfigured
    doc_res = await engine.execute(
        ToolExecutionRequest(
            tool_name="knowledge.retrieve_documents",
            arguments={"query": "Alpha charter"},
        ),
        context=ctx_a,
    )
    assert doc_res.result.ok is True
    assert doc_res.result.data is not None
    assert doc_res.result.data["semantic_available"] is False
    assert doc_res.result.data["degraded_reason"] == "not_configured"
    assert doc_res.result.data["hit_count"] == 0


@pytest.mark.asyncio
async def test_retrieve_documents_with_mock_semantic_service(
    sqlite_uow_factory: Callable[[], UnitOfWork],
) -> None:
    knowledge_svc = KnowledgeService(sqlite_uow_factory)
    graph_svc = KnowledgeGraphService(sqlite_uow_factory)
    inference_svc = KnowledgeInferenceService(sqlite_uow_factory)

    user_id = uuid.uuid4()

    class _FakeSource:
        id = uuid.uuid4()
        title = "Runbook\x00Alpha"

    class _FakeSegment:
        content = "Step 1:\nVerify health\x07 before deploy."

    class _FakeSemanticService:
        async def search(self, **kwargs: Any) -> SemanticSearchResult:
            return SemanticSearchResult(
                hits=(
                    SemanticHit(
                        segment=_FakeSegment(),  # type: ignore[arg-type]
                        source=_FakeSource(),  # type: ignore[arg-type]
                        score=1.0002,  # Slight float overshoot must be clamped to 1.0
                    ),
                ),
                semantic_available=True,
                degraded_reason=None,
            )

    engine = create_knowledge_tool_execution_engine(
        knowledge_service=knowledge_svc,
        graph_service=graph_svc,
        inference_service=inference_svc,
        semantic_search_service=_FakeSemanticService(),  # type: ignore[arg-type]
    )
    ctx = ToolAuthorizationContext.standard_user(user_id)
    res = await engine.execute(
        ToolExecutionRequest(
            tool_name="knowledge.retrieve_documents",
            arguments={"query": "health"},
        ),
        context=ctx,
    )
    assert res.result.ok is True
    assert res.result.data is not None
    assert res.result.data["semantic_available"] is True
    assert res.result.data["hit_count"] == 1
    assert res.result.data["hits"][0]["score"] == 1.0
    assert "\x00" not in res.result.data["hits"][0]["source_title"]
    assert "\x07" not in res.result.data["hits"][0]["excerpt"]


# ---------------------------------------------------------------------------
# 7. Security & architecture guardrails (no eval/exec/subprocess/socket)
# ---------------------------------------------------------------------------


def test_execution_package_has_no_unsafe_dynamic_or_os_execution_primitives() -> None:
    """Verify nexa_ai.execution contains no eval/exec/compile/subprocess/os.system/socket."""
    pkg_dir = Path(inspect.getfile(ToolExecutionEngine)).parent
    forbidden_modules = {"subprocess", "socket", "urllib", "http", "shutil", "ctypes", "pickle"}
    forbidden_name_calls = {"eval", "exec", "compile", "__import__"}
    forbidden_attr_calls = {"eval", "exec", "system", "popen"}

    for py_file in pkg_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".")[0]
                    assert root_mod not in forbidden_modules, (
                        f"Forbidden import '{alias.name}' in {py_file.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                root_mod = node.module.split(".")[0]
                assert root_mod not in forbidden_modules, (
                    f"Forbidden import-from '{node.module}' in {py_file.name}"
                )
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    assert node.func.id not in forbidden_name_calls, (
                        f"Forbidden call '{node.func.id}' in {py_file.name}"
                    )
                elif isinstance(node.func, ast.Attribute):
                    assert node.func.attr not in forbidden_attr_calls, (
                        f"Forbidden attr call '{node.func.attr}' in {py_file.name}"
                    )


def test_executable_specs_preserve_initial_tool_definitions_immutability() -> None:
    exec_specs = create_executable_knowledge_tool_specs()
    assert len(exec_specs) == len(INITIAL_TOOL_DEFINITIONS)
    assert all(spec.supports_execution is True for spec in exec_specs)
    assert all(spec.supports_execution is False for spec in INITIAL_TOOL_DEFINITIONS)


def test_engine_rejects_mismatched_handler_registry() -> None:
    reg_a = ToolRegistry([_make_echo_spec(name="knowledge.a")])
    reg_b = ToolRegistry([_make_echo_spec(name="knowledge.b")])
    handlers_a = ToolHandlerRegistry(reg_a)

    with pytest.raises(ToolValidationError):
        ToolExecutionEngine(reg_b, handler_registry=handlers_a)


@pytest.mark.asyncio
async def test_concurrent_slot_cancel_does_not_inflate_semaphore() -> None:
    """Verify cancelling right as a slot frees never double-releases the semaphore."""
    spec = _make_echo_spec(timeout_seconds=1.0)
    registry = ToolRegistry([spec])
    engine = ToolExecutionEngine(
        registry,
        max_concurrent_executions=1,
        max_queued_executions=2,
    )
    ctx = ToolAuthorizationContext.standard_user(uuid.uuid4())

    first_started = asyncio.Event()
    release_first = asyncio.Event()

    async def gated_handler(
        validated_input: Mapping[str, Any],
        handler_ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        if validated_input["text"] == "first":
            first_started.set()
            await release_first.wait()
        return {"echo": validated_input["text"]}

    engine.register_handler(spec.name, gated_handler)

    try:
        t1 = asyncio.create_task(
            engine.execute(
                ToolExecutionRequest(tool_name=spec.name, arguments={"text": "first"}),
                context=ctx,
            )
        )
        await first_started.wait()

        cancel_ev = asyncio.Event()
        t2 = asyncio.create_task(
            engine.execute(
                ToolExecutionRequest(tool_name=spec.name, arguments={"text": "second"}),
                context=ctx,
                cancel_event=cancel_ev,
            )
        )
        await asyncio.sleep(0.02)

        # Trigger both slot release and cancel in the same event-loop turn.
        cancel_ev.set()
        release_first.set()

        res1, res2 = await asyncio.gather(t1, t2)
        assert res1.result.ok is True
        assert res2.result.ok is False
        assert res2.record.status == "cancelled"
        assert engine.active_executions == 0
        assert engine.queued_executions == 0
        # Semaphore value must equal max_concurrent_executions (never > 1).
        assert engine._semaphore._value == 1  # noqa: SLF001
    finally:
        engine.shutdown()


@pytest.mark.asyncio
async def test_external_task_cancel_cleans_up_queued_and_running_handlers() -> None:
    """Verify cancelling an execute() task cleans up running handlers and permits."""
    spec = _make_echo_spec(timeout_seconds=2.0)
    registry = ToolRegistry([spec])
    engine = ToolExecutionEngine(
        registry,
        max_concurrent_executions=1,
        max_queued_executions=1,
    )
    ctx = ToolAuthorizationContext.standard_user(uuid.uuid4())

    started = asyncio.Event()
    saw_cancel = False

    async def blocking_handler(
        validated_input: Mapping[str, Any],
        handler_ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        nonlocal saw_cancel
        started.set()
        try:
            await asyncio.sleep(5.0)
        finally:
            saw_cancel = handler_ctx.is_cancelled()
        return {"echo": "unreachable"}

    engine.register_handler(spec.name, blocking_handler)

    try:
        running_task = asyncio.create_task(
            engine.execute(
                ToolExecutionRequest(tool_name=spec.name, arguments={"text": "run"}),
                context=ctx,
            )
        )
        await started.wait()

        queued_task = asyncio.create_task(
            engine.execute(
                ToolExecutionRequest(tool_name=spec.name, arguments={"text": "queued"}),
                context=ctx,
            )
        )
        await asyncio.sleep(0.02)
        assert engine.active_executions == 1
        assert engine.queued_executions == 1

        # Cancel queued task first, then cancel active running task.
        queued_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued_task
        assert engine.queued_executions == 0

        running_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running_task
        await asyncio.sleep(0.02)

        assert saw_cancel is True
        assert engine.active_executions == 0
        assert engine._semaphore._value == 1  # noqa: SLF001
    finally:
        engine.shutdown()


@pytest.mark.asyncio
async def test_expired_queue_wait_rejects_without_invoking_handler() -> None:
    """Verify a queued request whose timeout expires while waiting never invokes handler."""
    spec = _make_echo_spec(timeout_seconds=2.0)
    registry = ToolRegistry([spec])
    engine = ToolExecutionEngine(
        registry,
        max_concurrent_executions=1,
        max_queued_executions=1,
    )
    ctx = ToolAuthorizationContext.standard_user(uuid.uuid4())

    first_started = asyncio.Event()
    release_first = asyncio.Event()
    second_called = False

    async def handler(
        validated_input: Mapping[str, Any],
        handler_ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        nonlocal second_called
        if validated_input["text"] == "holder":
            first_started.set()
            await release_first.wait()
        else:
            second_called = True
        return {"echo": validated_input["text"]}

    engine.register_handler(spec.name, handler)

    try:
        t1 = asyncio.create_task(
            engine.execute(
                ToolExecutionRequest(tool_name=spec.name, arguments={"text": "holder"}),
                context=ctx,
            )
        )
        await first_started.wait()

        # Short timeout override expires in queue while holder stays blocked.
        res2 = await engine.execute(
            ToolExecutionRequest(
                tool_name=spec.name,
                arguments={"text": "waiter"},
                timeout_override_seconds=0.1,
            ),
            context=ctx,
        )
        assert res2.result.ok is False
        assert res2.result.error_code == "tool_timeout"
        assert res2.record.status == "timed_out"
        assert second_called is False

        release_first.set()
        res1 = await t1
        assert res1.result.ok is True
    finally:
        engine.shutdown()


@pytest.mark.asyncio
async def test_blocking_handler_uses_bounded_engine_executor(
    sqlite_uow_factory: Callable[[], UnitOfWork],
) -> None:
    """Verify ctx.run_blocking executes sync work on the engine's bounded pool."""
    import threading

    spec = _make_echo_spec(timeout_seconds=2.0)
    registry = ToolRegistry([spec])
    engine = ToolExecutionEngine(
        registry,
        max_concurrent_executions=2,
        max_queued_executions=2,
    )
    seen_threads: set[str] = set()

    async def blocking_echo(
        validated_input: Mapping[str, Any],
        handler_ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        def _work() -> str:
            seen_threads.add(threading.current_thread().name)
            return str(validated_input["text"])

        res = await handler_ctx.run_blocking(_work)
        return {"echo": res}

    engine.register_handler(spec.name, blocking_echo)
    ctx = ToolAuthorizationContext.standard_user(uuid.uuid4())
    try:
        outcomes = await asyncio.gather(
            engine.execute(
                ToolExecutionRequest(tool_name=spec.name, arguments={"text": "a"}),
                context=ctx,
            ),
            engine.execute(
                ToolExecutionRequest(tool_name=spec.name, arguments={"text": "b"}),
                context=ctx,
            ),
        )
        assert all(o.result.ok for o in outcomes)
        assert any(name.startswith("nexa-tool-exec") for name in seen_threads)
    finally:
        engine.shutdown(wait=True)


@pytest.mark.asyncio
async def test_knowledge_tools_with_anonymous_system_context(
    sqlite_uow_factory: Callable[[], UnitOfWork],
) -> None:
    """Verify actor_user_id=None only reads system knowledge and fails safely otherwise."""
    knowledge_svc = KnowledgeService(sqlite_uow_factory)
    graph_svc = KnowledgeGraphService(sqlite_uow_factory)
    inference_svc = KnowledgeInferenceService(sqlite_uow_factory)

    owner_id = uuid.uuid4()
    knowledge_svc.create_entity(
        slug="private-only",
        name="Private Only",
        entity_type="concept",
        scope="user",
        actor_user_id=owner_id,
    )
    knowledge_svc.create_entity(
        slug="public-system",
        name="Public System",
        entity_type="concept",
        scope="system",
        is_admin=True,
    )

    engine = create_knowledge_tool_execution_engine(
        knowledge_service=knowledge_svc,
        graph_service=graph_svc,
        inference_service=inference_svc,
    )
    anon_ctx = ToolAuthorizationContext(
        actor_user_id=None,
        granted_permissions=frozenset(
            {
                ToolPermission.KNOWLEDGE_READ,
                ToolPermission.KNOWLEDGE_REASON_READ,
                ToolPermission.SYSTEM_KNOWLEDGE_READ,
            }
        ),
    )

    try:
        # Anonymous context sees system entity, never private user entity
        search_res = await engine.execute(
            ToolExecutionRequest(tool_name="knowledge.search_entities", arguments={"query": ""}),
            context=anon_ctx,
        )
        assert search_res.result.ok is True
        assert search_res.result.data is not None
        assert search_res.result.data["total"] == 1
        assert search_res.result.data["items"][0]["slug"] == "public-system"

        # include_system=False with actor_user_id=None raises ValidationError -> safe failure
        inf_no_sys = await engine.execute(
            ToolExecutionRequest(
                tool_name="knowledge.run_inference",
                arguments={"include_system": False},
            ),
            context=anon_ctx,
        )
        assert inf_no_sys.result.ok is False
        assert inf_no_sys.result.error_code == "tool_validation_error"

        # include_system=True succeeds safely on system knowledge
        inf_sys = await engine.execute(
            ToolExecutionRequest(
                tool_name="knowledge.run_inference",
                arguments={"include_system": True},
            ),
            context=anon_ctx,
        )
        assert inf_sys.result.ok is True
    finally:
        engine.shutdown()
