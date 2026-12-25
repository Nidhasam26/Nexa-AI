"""Comprehensive unit tests for Phase 4.3a: Controlled Tool Registry & Typed Tool Contracts."""

from __future__ import annotations

import ast
import math
import uuid
from pathlib import Path

import pytest

from nexa_ai.tools import (
    INITIAL_TOOL_DEFINITIONS,
    KNOWLEDGE_LOOKUP_RECORD_TOOL,
    KNOWLEDGE_QUERY_GRAPH_TOOL,
    KNOWLEDGE_RETRIEVE_DOCUMENTS_TOOL,
    KNOWLEDGE_RUN_INFERENCE_TOOL,
    KNOWLEDGE_SEARCH_ENTITIES_TOOL,
    DuplicateToolError,
    ToolApprovalRequiredError,
    ToolAuthorizationContext,
    ToolAvailability,
    ToolCategory,
    ToolDisabledError,
    ToolExecutionClassification,
    ToolExecutionLimits,
    ToolFieldSchema,
    ToolNotFoundError,
    ToolObjectSchema,
    ToolPermission,
    ToolPermissionDeniedError,
    ToolRegistry,
    ToolResult,
    ToolSpec,
    ToolValidationError,
    create_default_tool_registry,
)


def _make_sample_tool(
    *,
    name: str = "knowledge.sample_tool",
    version: str = "1.0.0",
    category: ToolCategory = ToolCategory.KNOWLEDGE,
    classification: ToolExecutionClassification = ToolExecutionClassification.READ_ONLY,
    permissions: frozenset[ToolPermission] = frozenset({ToolPermission.KNOWLEDGE_READ}),
    availability: ToolAvailability = ToolAvailability.AVAILABLE,
    max_input_bytes: int = 1024,
    max_output_bytes: int = 2048,
) -> ToolSpec:
    return ToolSpec(
        name=name,
        version=version,
        title="Sample Tool",
        description="Deterministic sample tool for contract verification.",
        category=category,
        classification=classification,
        required_permissions=permissions,
        input_schema=ToolObjectSchema(
            properties={
                "query": ToolFieldSchema(
                    value_type="string",
                    description="Query string.",
                    min_length=1,
                    max_length=100,
                ),
                "limit": ToolFieldSchema(
                    value_type="integer",
                    description="Max results.",
                    required=False,
                    minimum=1,
                    maximum=50,
                ),
                "score": ToolFieldSchema(
                    value_type="number",
                    description="Threshold.",
                    required=False,
                    minimum=0.0,
                    maximum=1.0,
                ),
                "target_id": ToolFieldSchema(
                    value_type="uuid",
                    description="Target UUID.",
                    required=False,
                ),
            }
        ),
        output_schema=ToolObjectSchema(
            properties={
                "count": ToolFieldSchema(
                    value_type="integer",
                    description="Result count.",
                    minimum=0,
                ),
                "summary": ToolFieldSchema(
                    value_type="string",
                    description="Summary text.",
                    max_length=200,
                ),
            }
        ),
        limits=ToolExecutionLimits(
            timeout_seconds=3.0,
            max_input_bytes=max_input_bytes,
            max_output_bytes=max_output_bytes,
        ),
        availability=availability,
        supports_execution=False,
        tags=("sample",),
    )


def test_contract_validation_rejects_malformed_and_misclassified_specs() -> None:
    # Invalid name / version / description.
    with pytest.raises(ToolValidationError):
        _make_sample_tool(name="INVALID UPPERCASE")
    with pytest.raises(ToolValidationError):
        _make_sample_tool(version="v1")
    with pytest.raises(ToolValidationError):
        ToolSpec(
            name="knowledge.bad_desc",
            version="1.0.0",
            title="Bad",
            description="Contains\x00control",
            category=ToolCategory.KNOWLEDGE,
            classification=ToolExecutionClassification.READ_ONLY,
            required_permissions=frozenset({ToolPermission.KNOWLEDGE_READ}),
            input_schema=ToolObjectSchema(properties={}),
            output_schema=ToolObjectSchema(properties={}),
        )

    # Empty required_permissions fails closed.
    with pytest.raises(ToolValidationError):
        _make_sample_tool(permissions=frozenset())

    # Unknown permission fails closed.
    with pytest.raises(ToolValidationError):
        _make_sample_tool(permissions=frozenset({"unknown:perm"}))  # type: ignore[arg-type]

    # Write/admin permissions CANNOT be classified as READ_ONLY.
    with pytest.raises(ToolValidationError):
        _make_sample_tool(
            classification=ToolExecutionClassification.READ_ONLY,
            permissions=frozenset({ToolPermission.KNOWLEDGE_WRITE}),
        )
    with pytest.raises(ToolValidationError):
        _make_sample_tool(
            classification=ToolExecutionClassification.READ_ONLY,
            permissions=frozenset({ToolPermission.SYSTEM_KNOWLEDGE_WRITE}),
        )

    # Execution limits reject bool-as-int, NaN, out-of-range timeouts.
    with pytest.raises(ToolValidationError):
        ToolExecutionLimits(timeout_seconds=math.nan)
    with pytest.raises(ToolValidationError):
        ToolExecutionLimits(timeout_seconds=True)  # type: ignore[arg-type]
    with pytest.raises(ToolValidationError):
        ToolExecutionLimits(timeout_seconds=99.0)
    with pytest.raises(ToolValidationError):
        ToolExecutionLimits(max_input_bytes=True)  # type: ignore[arg-type]

    # Schema depth limit enforced (> 4 levels rejected).
    lvl5 = ToolFieldSchema(value_type="string", description="Leaf")
    lvl4 = ToolFieldSchema(value_type="object", description="L4", properties={"a": lvl5})
    lvl3 = ToolFieldSchema(value_type="object", description="L3", properties={"a": lvl4})
    lvl2 = ToolFieldSchema(value_type="object", description="L2", properties={"a": lvl3})
    with pytest.raises(ToolValidationError):
        ToolFieldSchema(value_type="object", description="L1", properties={"a": lvl2})


def test_input_and_output_validation_and_tool_result_invariants() -> None:
    spec = _make_sample_tool(max_input_bytes=120, max_output_bytes=120)

    uid = str(uuid.uuid4())
    valid_in = spec.validate_input({"query": "billing", "limit": 5, "score": 0.5, "target_id": uid})
    assert valid_in["query"] == "billing"
    assert valid_in["limit"] == 5
    # Validated output is immutable.
    with pytest.raises(TypeError):
        valid_in["query"] = "mutated"  # type: ignore[index]

    # Reject unknown fields, missing required fields, bool-as-int, NaN,
    # invalid UUID, and oversized payloads.
    with pytest.raises(ToolValidationError):
        spec.validate_input({"query": "ok", "unexpected": 1})
    with pytest.raises(ToolValidationError):
        spec.validate_input({})
    with pytest.raises(ToolValidationError):
        spec.validate_input({"query": "ok", "limit": True})
    with pytest.raises(ToolValidationError):
        spec.validate_input({"query": "ok", "score": math.inf})
    with pytest.raises(ToolValidationError):
        spec.validate_input({"query": "ok", "target_id": "not-a-uuid"})
    with pytest.raises(ToolValidationError):
        spec.validate_input({"query": "x" * 100, "target_id": uid})  # > 120 bytes

    # Output validation & ToolResult envelopes.
    ok_res = ToolResult.success(spec, {"count": 2, "summary": "Found 2 items"}, duration_ms=12.5)
    assert ok_res.ok is True
    assert ok_res.data is not None
    assert ok_res.data["count"] == 2

    with pytest.raises(ToolValidationError):
        ToolResult.success(spec, {"count": -1, "summary": "Bad count"})
    with pytest.raises(ToolValidationError):
        ToolResult.success(spec, {"count": 1, "summary": "x" * 150})  # > 120 output bytes

    fail_res = ToolResult.failure(
        spec,
        error_code="tool_timeout",
        error_message="Execution timed out.",
        duration_ms=3000.0,
    )
    assert fail_res.ok is False
    assert fail_res.data is None
    assert fail_res.error_code == "tool_timeout"

    with pytest.raises(ToolValidationError):
        ToolResult(
            tool_name=spec.name,
            tool_version=spec.version,
            ok=True,
            data={"count": 1},
            error_code="should_not_exist",
        )


def test_registry_registration_uniqueness_deterministic_listing_disabled_and_immutability() -> None:
    t_b = _make_sample_tool(
        name="knowledge.beta",
        category=ToolCategory.KNOWLEDGE,
    )
    t_a = _make_sample_tool(
        name="knowledge.alpha",
        category=ToolCategory.KNOWLEDGE,
    )
    t_disabled = _make_sample_tool(
        name="knowledge.disabled_tool",
        availability=ToolAvailability.DISABLED,
    )
    t_side = _make_sample_tool(
        name="workflow.mutate_record",
        category=ToolCategory.WORKFLOW,
        classification=ToolExecutionClassification.SIDE_EFFECT,
        permissions=frozenset({ToolPermission.KNOWLEDGE_WRITE}),
    )

    # Register in reverse order; listing must remain deterministic.
    reg = ToolRegistry([t_side, t_b, t_disabled, t_a])
    assert reg.count == 4
    assert reg.is_registered("knowledge.alpha") is True
    assert reg.is_registered("knowledge.nonexistent") is False

    # Duplicate registration rejected.
    with pytest.raises(DuplicateToolError):
        reg.register(t_a)

    # Unknown lookup raises ToolNotFoundError.
    with pytest.raises(ToolNotFoundError):
        reg.get("knowledge.unknown")

    # Disabled tool hidden from default list and rejected by get_descriptor.
    listed = reg.list_tools()
    assert [d.name for d in listed] == [
        "knowledge.alpha",
        "knowledge.beta",
        "workflow.mutate_record",
    ]
    with pytest.raises(ToolDisabledError):
        reg.get_descriptor("knowledge.disabled_tool")

    # Filtering by category, classification, and permission.
    assert [d.name for d in reg.list_tools(category=ToolCategory.KNOWLEDGE)] == [
        "knowledge.alpha",
        "knowledge.beta",
    ]
    assert [
        d.name for d in reg.list_tools(classification=ToolExecutionClassification.SIDE_EFFECT)
    ] == ["workflow.mutate_record"]
    assert [
        d.name for d in reg.list_tools(required_permission=ToolPermission.KNOWLEDGE_WRITE)
    ] == ["workflow.mutate_record"]

    # Mutating a descriptor's exported dict cannot mutate registry state.
    desc_dict = reg.get_descriptor("knowledge.alpha").to_dict()
    desc_dict["input_schema"]["properties"]["injected"] = {"type": "string"}
    fresh_dict = reg.get_descriptor("knowledge.alpha").to_dict()
    assert "injected" not in fresh_dict["input_schema"]["properties"]


def test_authorization_fail_closed_classification_approval_and_agent_narrowing() -> None:
    read_tool = _make_sample_tool(
        name="knowledge.read_item",
        classification=ToolExecutionClassification.READ_ONLY,
        permissions=frozenset({ToolPermission.KNOWLEDGE_READ}),
    )
    side_tool = _make_sample_tool(
        name="knowledge.write_item",
        classification=ToolExecutionClassification.SIDE_EFFECT,
        permissions=frozenset({ToolPermission.KNOWLEDGE_WRITE}),
    )
    approval_tool = _make_sample_tool(
        name="knowledge.approve_action",
        classification=ToolExecutionClassification.REQUIRES_APPROVAL,
        permissions=frozenset({ToolPermission.KNOWLEDGE_WRITE}),
    )
    admin_tool = _make_sample_tool(
        name="knowledge.admin_write",
        classification=ToolExecutionClassification.SIDE_EFFECT,
        permissions=frozenset({ToolPermission.SYSTEM_KNOWLEDGE_WRITE}),
    )
    disabled_tool = _make_sample_tool(
        name="knowledge.off",
        availability=ToolAvailability.DISABLED,
    )

    reg = ToolRegistry([read_tool, side_tool, approval_tool, admin_tool, disabled_tool])
    uid = uuid.uuid4()

    # Unknown permission or classification in context fails closed at construction.
    with pytest.raises(ToolValidationError):
        ToolAuthorizationContext(
            actor_user_id=uid,
            granted_permissions=frozenset({"fake:perm"}),  # type: ignore[arg-type]
        )
    with pytest.raises(ToolValidationError):
        ToolAuthorizationContext(
            actor_user_id=uid,
            allowed_classifications=frozenset({"super_root"}),  # type: ignore[arg-type]
        )

    # Standard user requesting side-effect/admin tools CANNOT escalate permissions!
    user_ctx = ToolAuthorizationContext.standard_user(
        uid,
        agent_requested_tools=[
            "knowledge.read_item",
            "knowledge.write_item",
            "knowledge.admin_write",
            "knowledge.off",
        ],
    )
    discovered = reg.discover_for_agent(user_ctx)
    assert [d.name for d in discovered] == ["knowledge.read_item"]
    assert reg.authorize_execution("knowledge.read_item", user_ctx).name == "knowledge.read_item"

    with pytest.raises(ToolPermissionDeniedError):
        reg.authorize_execution("knowledge.write_item", user_ctx)
    with pytest.raises(ToolPermissionDeniedError):
        reg.authorize_execution("knowledge.admin_write", user_ctx)
    with pytest.raises(ToolDisabledError):
        reg.authorize_execution("knowledge.off", user_ctx)

    # REQUIRES_APPROVAL: visible when permitted, but execution blocked until explicitly approved!
    approval_ctx_unapproved = ToolAuthorizationContext(
        actor_user_id=uid,
        granted_permissions=frozenset({ToolPermission.KNOWLEDGE_WRITE}),
        allowed_classifications=frozenset({ToolExecutionClassification.REQUIRES_APPROVAL}),
        approved_tool_names=frozenset(),
    )
    decision = reg.evaluate_authorization("knowledge.approve_action", approval_ctx_unapproved)
    assert decision.visible is True
    assert decision.authorized_to_execute is False
    assert decision.requires_approval is True
    with pytest.raises(ToolApprovalRequiredError):
        reg.authorize_execution("knowledge.approve_action", approval_ctx_unapproved)

    approval_ctx_approved = ToolAuthorizationContext(
        actor_user_id=uid,
        granted_permissions=frozenset({ToolPermission.KNOWLEDGE_WRITE}),
        allowed_classifications=frozenset({ToolExecutionClassification.REQUIRES_APPROVAL}),
        approved_tool_names=frozenset({"knowledge.approve_action"}),
    )
    assert (
        reg.authorize_execution("knowledge.approve_action", approval_ctx_approved).name
        == "knowledge.approve_action"
    )

    # Admin-only permission requires is_admin=True even if granted_permissions includes it!
    non_admin_with_perm = ToolAuthorizationContext(
        actor_user_id=uid,
        granted_permissions=frozenset({ToolPermission.SYSTEM_KNOWLEDGE_WRITE}),
        allowed_classifications=frozenset({ToolExecutionClassification.SIDE_EFFECT}),
        is_admin=False,
    )
    with pytest.raises(ToolPermissionDeniedError):
        reg.authorize_execution("knowledge.admin_write", non_admin_with_perm)

    admin_ctx = ToolAuthorizationContext(
        actor_user_id=uid,
        granted_permissions=frozenset({ToolPermission.SYSTEM_KNOWLEDGE_WRITE}),
        allowed_classifications=frozenset({ToolExecutionClassification.SIDE_EFFECT}),
        is_admin=True,
    )
    assert (
        reg.authorize_execution("knowledge.admin_write", admin_ctx).name
        == "knowledge.admin_write"
    )


def test_default_knowledge_tool_definitions_and_contracts() -> None:
    reg = create_default_tool_registry()
    assert reg.count == len(INITIAL_TOOL_DEFINITIONS) == 5

    # All initial tools are strictly READ_ONLY and honestly mark supports_execution=False.
    for desc in reg.list_tools():
        assert desc.classification == ToolExecutionClassification.READ_ONLY
        assert desc.supports_execution is False

    # Validate realistic payloads for each initial tool.
    uid = str(uuid.uuid4())
    KNOWLEDGE_SEARCH_ENTITIES_TOOL.validate_input({"query": "billing-svc", "limit": 10})
    KNOWLEDGE_QUERY_GRAPH_TOOL.validate_input({"root_entity_id": uid, "max_depth": 2})
    KNOWLEDGE_LOOKUP_RECORD_TOOL.validate_input({"record_type": "fact", "record_id": uid})
    KNOWLEDGE_RUN_INFERENCE_TOOL.validate_input(
        {"include_system": True, "conflict_policy": "mark_disputed", "max_execution_seconds": 2.0}
    )
    KNOWLEDGE_RETRIEVE_DOCUMENTS_TOOL.validate_input({"query": "deployment policy", "limit": 5})

    # Standard user discovers all 5 initial read-only knowledge tools.
    ctx = ToolAuthorizationContext.standard_user(uuid.uuid4())
    discovered = reg.discover_for_agent(ctx)
    assert len(discovered) == 5


def test_tools_module_preserves_architectural_and_security_boundaries() -> None:
    tools_dir = Path(__file__).resolve().parents[2] / "src" / "nexa_ai" / "tools"
    forbidden_prefixes = (
        "nexa_ai.communication",
        "nexa_ai.agents",
        "fastapi",
        "sqlalchemy",
        "subprocess",
        "shutil",
        "socket",
    )
    forbidden_calls = {"eval", "exec", "compile", "__import__"}

    for py_file in sorted(tools_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden_prefixes), (
                        f"{py_file.name} imports forbidden module {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden_prefixes), (
                    f"{py_file.name} imports forbidden module {node.module}"
                )
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in forbidden_calls, (
                    f"{py_file.name} calls forbidden builtin {node.func.id}"
                )
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr != "system", f"{py_file.name} calls .system()"


def test_review_remediation_edge_cases() -> None:
    # 1. enum rejects bare str and freezes list -> tuple.
    with pytest.raises(ToolValidationError):
        ToolFieldSchema(
            value_type="string",
            description="Bad bare str enum",
            enum="user",  # type: ignore[arg-type]
        )
    mutable_enum = ["user", "system"]
    frozen_field = ToolFieldSchema(
        value_type="string",
        description="Nullable enum",
        nullable=True,
        enum=mutable_enum,  # type: ignore[arg-type]
    )
    mutable_enum.append("hacked")
    assert frozen_field.enum == ("user", "system")
    # 4. Nullable enum JSON Schema includes None.
    assert frozen_field.to_json_schema()["enum"] == ["user", "system", None]

    # 2. Bare str rejected in ToolAuthorizationContext & standard_user.
    uid = uuid.uuid4()
    with pytest.raises(ToolValidationError):
        ToolAuthorizationContext(
            actor_user_id=uid,
            approved_tool_names="knowledge.search_entities",  # type: ignore[arg-type]
        )
    with pytest.raises(ToolValidationError):
        ToolAuthorizationContext.standard_user(
            uid,
            agent_requested_tools="knowledge.search_entities",  # type: ignore[arg-type]
        )
    with pytest.raises(ToolValidationError):
        ToolAuthorizationContext.standard_user(None)  # type: ignore[arg-type]

    # 3. Non-string mixed keys raise ToolValidationError (not TypeError).
    spec = _make_sample_tool()
    with pytest.raises(ToolValidationError):
        spec.validate_input({1: "x", "bad": "y"})  # type: ignore[dict-item]

    # 5. ToolObjectSchema description validated; cross-type properties/item_schema rejected.
    with pytest.raises(ToolValidationError):
        ToolObjectSchema(properties={}, description="bad\x00desc")
    with pytest.raises(ToolValidationError):
        ToolFieldSchema(
            value_type="string",
            description="Cannot have properties",
            properties={"a": ToolFieldSchema(value_type="string", description="Sub")},
        )

    # 6. Unpaired surrogates rejected in UTF-8 payload measurement.
    with pytest.raises(ToolValidationError):
        spec.validate_input({"query": "\ud800"})

    # 7. Huge int overflow on number field -> ToolValidationError (not OverflowError),
    #    bare str tags rejected, direct ToolResult validates JSON-serializability.
    with pytest.raises(ToolValidationError):
        spec.validate_input({"query": "ok", "score": 10**400})
    with pytest.raises(ToolValidationError):
        ToolSpec(
            name="knowledge.bad_tags",
            version="1.0.0",
            title="Bad Tags",
            description="Rejects bare string tags.",
            category=ToolCategory.KNOWLEDGE,
            classification=ToolExecutionClassification.READ_ONLY,
            required_permissions=frozenset({ToolPermission.KNOWLEDGE_READ}),
            input_schema=ToolObjectSchema(properties={}),
            output_schema=ToolObjectSchema(properties={}),
            tags="read",  # type: ignore[arg-type]
        )
    with pytest.raises(ToolValidationError):
        ToolResult(
            tool_name="knowledge.sample_tool",
            tool_version="1.0.0",
            ok=True,
            data={"bad": math.nan},
        )
