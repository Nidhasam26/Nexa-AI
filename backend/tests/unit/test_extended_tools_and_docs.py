"""Unit tests for Milestone 10/11 extended tools, math, code/doc analysis, and turns."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from pydantic import SecretStr

from nexa_ai.communication import ConversationService
from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.orm import Base
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.execution import (
    ToolExecutionRequest,
    analyze_code_snippet,
    analyze_document_text,
    create_full_tool_execution_engine,
    safe_evaluate_math_expression,
)
from nexa_ai.inference import MockInferenceProvider
from nexa_ai.intelligence import TurnOrchestrator
from nexa_ai.knowledge import KnowledgeGraphService, KnowledgeInferenceService, KnowledgeService
from nexa_ai.memory import MemoryService
from nexa_ai.security.models import User
from nexa_ai.tools import (
    ToolAuthorizationContext,
    ToolExecutionClassification,
    ToolPermission,
    ToolValidationError,
)

pytestmark = pytest.mark.unit


def test_safe_math_evaluator_computes_deterministically_and_blocks_code_injection() -> None:
    out = safe_evaluate_math_expression("(15 + 5) * 2 - sqrt(16)")
    assert out["result"] == 36.0
    assert out["formatted"] == "36"

    for unsafe in (
        "__import__('os').system('whoami')",
        "[x for x in range(10)]",
        "2 ** 5000",
        "10 / 0",
    ):
        with pytest.raises(ToolValidationError):
            safe_evaluate_math_expression(unsafe)


def test_static_code_and_document_analyzers_work_without_execution() -> None:
    py_ok = analyze_code_snippet(
        language="python",
        code="def add(a: int, b: int) -> int:\n    return a + b\n",
    )
    assert py_ok["syntax_valid"] is True
    assert py_ok["symbols"] == ["add"]
    assert py_ok["warnings"] == []

    py_bad = analyze_code_snippet(
        language="python",
        code="def broken(:\n    eval('1+1')\n",
    )
    assert py_bad["syntax_valid"] is False
    assert len(py_bad["warnings"]) >= 1

    py_unsafe = analyze_code_snippet(
        language="python",
        code="def run(cmd):\n    return eval(cmd)\n",
    )
    assert py_unsafe["syntax_valid"] is True
    assert any("eval()" in w for w in py_unsafe["warnings"])

    doc = analyze_document_text(
        title="Deployment Guide",
        content=(
            "# Architecture\n"
            "PostgreSQL stores all authoritative structured knowledge records.\n"
            "## Safety\n"
            "Always validate URLs before outbound fetches.\n"
        ),
    )
    assert doc["title"] == "Deployment Guide"
    assert doc["headings"] == ["Architecture", "Safety"]
    assert len(doc["highlights"]) == 2


@pytest.mark.anyio
async def test_full_engine_approval_gating_and_turn_orchestrator_tools(tmp_path: Path) -> None:
    db_url = f"sqlite+pysqlite:///{(tmp_path / 'tools_m10.db').as_posix()}"
    mgr = create_database_manager(
        Settings.model_construct(env="testing", database_url=SecretStr(db_url))
    )
    Base.metadata.create_all(mgr.get_engine())
    uid = uuid.uuid4()
    sf = mgr.get_session_factory()
    with sf() as session:
        session.add(
            User(
                id=uid,
                email="tools_m10@example.com",
                display_name="Tool User",
                role="user",
                status="active",
            )
        )
        session.commit()

    uow_factory = lambda: create_unit_of_work(mgr)  # noqa: E731
    mem_svc = MemoryService(uow_factory)
    engine = create_full_tool_execution_engine(
        knowledge_service=KnowledgeService(uow_factory),
        graph_service=KnowledgeGraphService(uow_factory),
        inference_service=KnowledgeInferenceService(uow_factory),
        memory_service=mem_svc,
    )
    conv_svc = ConversationService(db_manager=mgr)
    conv = await conv_svc.create_conversation(
        owner_id=uid,
        title="M10 Math & Code",
        metadata={"unified_assistant": True},
    )
    provider = MockInferenceProvider()
    orch = TurnOrchestrator(
        conversation_service=conv_svc,
        inference_provider=provider,
        tool_execution_engine=engine,
        memory_service=mem_svc,
    )
    try:
        # 1. REQUIRES_APPROVAL memory.propose_save fails closed without approval
        unapproved = await engine.execute(
            ToolExecutionRequest(
                tool_name="memory.propose_save",
                arguments={"category": "preference", "memory_key": "fmt", "content": "JSON"},
            ),
            context=ToolAuthorizationContext.standard_user(
                uid,
                extra_permissions={ToolPermission.KNOWLEDGE_WRITE},
            ),
        )
        assert unapproved.record.status == "denied"

        # With explicit approval -> succeeds & persists
        approved = await engine.execute(
            ToolExecutionRequest(
                tool_name="memory.propose_save",
                arguments={"category": "preference", "memory_key": "fmt", "content": "JSON"},
            ),
            context=ToolAuthorizationContext(
                actor_user_id=uid,
                granted_permissions=frozenset({ToolPermission.KNOWLEDGE_WRITE}),
                allowed_classifications=frozenset(
                    {
                        ToolExecutionClassification.READ_ONLY,
                        ToolExecutionClassification.REQUIRES_APPROVAL,
                    }
                ),
                approved_tool_names=frozenset({"memory.propose_save"}),
            ),
        )
        assert approved.record.status == "succeeded"

        # 2. Orchestrated turn executes math.evaluate_expression automatically
        math_res = await orch.execute_turn(
            conversation_id=conv.id,
            owner_id=uid,
            content="Calculate 12 * 8 + 4",
        )
        math_tools = math_res.assistant_message.metadata_json.get("tool_executions", [])
        assert any(
            t["tool"] == "math.evaluate_expression" and t["status"] == "succeeded"
            for t in math_tools
        )

        # 3. Orchestrated turn executes code.analyze_snippet automatically on fenced code
        code_res = await orch.execute_turn(
            conversation_id=conv.id,
            owner_id=uid,
            content="Review this code:\n```python\ndef greet(name):\n    return f'hi {name}'\n```",
        )
        code_tools = code_res.assistant_message.metadata_json.get("tool_executions", [])
        assert any(
            t["tool"] == "code.analyze_snippet" and t["status"] == "succeeded" for t in code_tools
        )
    finally:
        engine.shutdown(wait=False)
        await provider.aclose()
        mgr.dispose()


@pytest.mark.anyio
async def test_research_inspect_url_fails_closed_when_disabled(tmp_path: Path) -> None:
    from nexa_ai.research import ResearchIntelligenceService

    db_url = f"sqlite+pysqlite:///{(tmp_path / 'tools_research_disabled.db').as_posix()}"
    mgr = create_database_manager(
        Settings.model_construct(env="testing", database_url=SecretStr(db_url))
    )
    Base.metadata.create_all(mgr.get_engine())
    uid = uuid.uuid4()
    uow_factory = lambda: create_unit_of_work(mgr)  # noqa: E731

    engine_none = create_full_tool_execution_engine(
        knowledge_service=KnowledgeService(uow_factory),
        graph_service=KnowledgeGraphService(uow_factory),
        inference_service=KnowledgeInferenceService(uow_factory),
        research_service=None,
    )
    disabled_svc = ResearchIntelligenceService(enabled=False)
    engine_disabled = create_full_tool_execution_engine(
        knowledge_service=KnowledgeService(uow_factory),
        graph_service=KnowledgeGraphService(uow_factory),
        inference_service=KnowledgeInferenceService(uow_factory),
        research_service=disabled_svc,
    )
    try:
        ctx = ToolAuthorizationContext.standard_user(uid)
        req = ToolExecutionRequest(
            tool_name="research.inspect_url",
            arguments={"url": "https://example.org/docs"},
        )
        out_none = await engine_none.execute(req, context=ctx)
        assert out_none.record.status == "denied"
        assert out_none.record.error_category == "tool_disabled"

        out_disabled = await engine_disabled.execute(req, context=ctx)
        assert out_disabled.record.status == "denied"
        assert out_disabled.record.error_category == "tool_disabled"
    finally:
        engine_none.shutdown(wait=False)
        engine_disabled.shutdown(wait=False)
        await disabled_svc.aclose()
        mgr.dispose()
