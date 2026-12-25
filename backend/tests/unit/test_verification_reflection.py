"""Unit tests for Milestone 12 Verification & Self-Correction Engine."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr

from nexa_ai.communication import ConversationService
from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.orm import Base
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.execution import (
    ToolExecutionOutcome,
    ToolExecutionRecord,
    create_full_tool_execution_engine,
)
from nexa_ai.inference import (
    InferenceProvider,
    InferenceRequest,
    InferenceResponse,
    TokenUsage,
)
from nexa_ai.intelligence import TurnOrchestrator, analyze_turn_cognition
from nexa_ai.intelligence.grounding import KnowledgeGroundingResult
from nexa_ai.intelligence.tool_integration import TurnToolExecutionSummary
from nexa_ai.knowledge import (
    InferenceConflict,
    KnowledgeGraphService,
    KnowledgeInferenceService,
    KnowledgeService,
)
from nexa_ai.reflection import verify_turn_response
from nexa_ai.security.models import User
from nexa_ai.tools import ToolExecutionClassification, ToolResult

pytestmark = pytest.mark.unit


def test_verify_turn_response_catches_math_conflicts_code_and_json_issues() -> None:
    # 1. Exact math verification mismatch vs match
    outcome_math = ToolExecutionOutcome(
        result=ToolResult(
            tool_name="math.evaluate_expression",
            tool_version="1.0.0",
            ok=True,
            data={"expression": "12 * 8 + 4", "result": 100.0, "formatted": "100"},
        ),
        record=ToolExecutionRecord(
            execution_id=uuid.uuid4(),
            tool_name="math.evaluate_expression",
            tool_version="1.0.0",
            classification=ToolExecutionClassification.READ_ONLY,
            status="succeeded",
            started_at=datetime.now(UTC),
            ended_at=datetime.now(UTC),
            duration_ms=0.5,
        ),
    )
    tool_sum = TurnToolExecutionSummary(enabled=True, outcomes=(outcome_math,))
    bad_math = verify_turn_response("The total equals 99.", tool_summary=tool_sum)
    assert bad_math.passed is False
    assert any(i.code == "math_result_mismatch" for i in bad_math.issues)

    good_math = verify_turn_response("The verified answer is 100.", tool_summary=tool_sum)
    assert good_math.passed is True
    assert good_math.status == "verified"

    # 2. Unresolved conflict disclosure check
    grounding_conf = KnowledgeGroundingResult(
        enabled=True,
        status="grounded",
        conflicts=(
            InferenceConflict(
                conflict_type="functional_target_mismatch",
                resolution="marked_disputed",
                subject_entity_id=uuid.uuid4(),
                relation_id=uuid.uuid4(),
                candidate_key="5",
                existing_key="8",
                candidate_rule_id=None,
                existing_fact_id=None,
                existing_rule_id=None,
            ),
        ),
    )
    undisclosed = verify_turn_response("Headcount is 5.", grounding_result=grounding_conf)
    assert undisclosed.passed is False
    assert any(i.code == "undisclosed_conflict" for i in undisclosed.issues)

    disclosed = verify_turn_response(
        "Sources show conflicting counts (5 vs 8).",
        grounding_result=grounding_conf,
    )
    assert disclosed.passed is True

    # 3. Output-format JSON validation
    cog_json = analyze_turn_cognition("Explain Aurora policy in JSON")
    bad_json = verify_turn_response("Aurora is an API gateway.", understanding=cog_json)
    assert any(i.code == "json_format_violation" for i in bad_json.issues)
    good_json = verify_turn_response('{"gateway": "Aurora"}', understanding=cog_json)
    assert good_json.passed is True


class _SelfCorrectingProvider(InferenceProvider):
    provider_name = "test-corrector"
    default_model = "test-model-v1"

    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        self.calls += 1
        sys_txt = request.config.system_instruction or ""
        if self.calls == 1:
            return InferenceResponse(
                provider=self.provider_name,
                model=self.default_model,
                content="Wrong arithmetic draft: 99.",
                finish_reason="stop",
                latency_ms=1.0,
                usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )
        assert "[Verification Critique" in sys_txt
        return InferenceResponse(
            provider=self.provider_name,
            model=self.default_model,
            content="Corrected verified result: 110.",
            finish_reason="stop",
            latency_ms=1.0,
            usage=TokenUsage(prompt_tokens=20, completion_tokens=8, total_tokens=28),
        )

    async def aclose(self) -> None:
        return None


@pytest.mark.anyio
async def test_orchestrator_performs_bounded_single_retry_self_correction(tmp_path: Path) -> None:
    db_url = f"sqlite+pysqlite:///{(tmp_path / 'verify_m12.db').as_posix()}"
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
                email="verify12@example.com",
                display_name="Verifier",
                role="user",
                status="active",
            )
        )
        session.commit()

    uow_factory = lambda: create_unit_of_work(mgr)  # noqa: E731
    engine = create_full_tool_execution_engine(
        knowledge_service=KnowledgeService(uow_factory),
        graph_service=KnowledgeGraphService(uow_factory),
        inference_service=KnowledgeInferenceService(uow_factory),
    )
    conv_svc = ConversationService(db_manager=mgr)
    conv = await conv_svc.create_conversation(
        owner_id=uid,
        title="Verify Turn",
        metadata={"unified_assistant": True},
    )
    provider = _SelfCorrectingProvider()
    orch = TurnOrchestrator(
        conversation_service=conv_svc,
        inference_provider=provider,
        tool_execution_engine=engine,
    )
    try:
        res = await orch.execute_turn(
            conversation_id=conv.id,
            owner_id=uid,
            content="Calculate 25 * 4 + 10",
        )
        assert provider.calls == 2
        assert "110" in res.assistant_message.content
        ver = res.assistant_message.metadata_json["verification"]
        assert ver["status"] == "corrected"
        assert ver["passed"] is True
        assert ver["corrected"] is True
        assert ver["attempts"] == 2
    finally:
        engine.shutdown(wait=False)
        await provider.aclose()
        mgr.dispose()
