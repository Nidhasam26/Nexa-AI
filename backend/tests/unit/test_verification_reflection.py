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
from nexa_ai.research import ResearchComparison, ResearchResult, ResearchSourceHit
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


def test_verify_turn_response_catches_unretrieved_url_even_when_real_sources_exist() -> None:
    retrieved = ResearchResult(
        enabled=True,
        status="researched",
        query="retrieval augmented generation",
        sources=(
            ResearchSourceHit(
                url="https://en.wikipedia.org/wiki/Raft_(algorithm)?utm_source=nexa",
                title="Raft (algorithm)",
                snippet="Raft achieves consensus across replicated logs.",
                domain="en.wikipedia.org",
                content_hash="abc123def456",
                reliability_tier="high",
            ),
        ),
        comparison=ResearchComparison(
            compared_count=1,
            shared_terms=(),
            contradictions=(),
            summary="Single retrieved Wikipedia source.",
        ),
    )
    ok_res = verify_turn_response(
        "See (https://en.wikipedia.org/wiki/Raft_(algorithm)) for details.",
        research_result=retrieved,
    )
    assert ok_res.passed is True

    bad_res = verify_turn_response(
        "Verified at https://en.wikipedia.org/wiki/Raft_(algorithm) "
        "and https://invented.example.org/fake-paper.",
        research_result=retrieved,
    )
    assert bad_res.passed is False
    assert any(issue.code == "fabricated_web_citation" for issue in bad_res.issues)


class _AlwaysWrongMathProvider(InferenceProvider):
    provider_name = "test-wrong-math"
    default_model = "test-model-v1"

    async def generate(self, _request: InferenceRequest) -> InferenceResponse:
        return InferenceResponse(
            provider=self.provider_name,
            model=self.default_model,
            content="Incorrect calculation result: 99.",
            finish_reason="stop",
            latency_ms=1.0,
            usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )

    async def aclose(self) -> None:
        return None


@pytest.mark.anyio
async def test_orchestrator_unrepaired_qualified_draft_keeps_warnings_status(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+pysqlite:///{(tmp_path / 'warn_qualify.db').as_posix()}"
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
                email="warn_qualify@example.com",
                display_name="Warning Verifier",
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
        title="Warn Qualify",
        metadata={"unified_assistant": True},
    )
    provider = _AlwaysWrongMathProvider()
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
        assert "[Verification Notice:" in res.assistant_message.content
        ver = res.assistant_message.metadata_json["verification"]
        assert ver["status"] == "warnings"
        assert ver["passed"] is False
        assert ver["corrected"] is False
    finally:
        engine.shutdown(wait=False)
        await provider.aclose()
        mgr.dispose()


def test_metadata_budget_eviction_preserves_verification_badge() -> None:
    from nexa_ai.intelligence.cognitive import build_execution_plan
    from nexa_ai.intelligence.grounding import KnowledgeGroundingResult
    from nexa_ai.reflection.verification import TurnVerificationResult, VerificationIssue

    cognitive_plan = build_execution_plan(
        analyze_turn_cognition("Compare policy rules and calculate 25 * 4 + 10")
    )
    meta = TurnOrchestrator._build_assistant_metadata(
        provider="mock",
        model="mock-v1",
        user_message_id=uuid.uuid4(),
        finish_reason="stop",
        latency_ms=10.0,
        usage=TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
        grounding_result=KnowledgeGroundingResult(
            enabled=True,
            status="grounded",
            fact_ids=tuple(str(uuid.uuid4()) for _ in range(40)),
            source_ids=tuple(str(uuid.uuid4()) for _ in range(30)),
            rule_refs=tuple(f"rule-{i}" for i in range(40)),
            flag_codes=tuple(f"flag-{i}" for i in range(40)),
            derived_summaries=tuple(
                f"derived item {i}: " + ("x" * 180) for i in range(60)
            ),
            flag_summaries=tuple(f"flag item {i}: " + ("y" * 180) for i in range(30)),
        ),
        cognitive_plan=cognitive_plan,
        verification_result=TurnVerificationResult(
            status="warnings",
            passed=False,
            issues=(
                VerificationIssue(
                    code="math_result_mismatch",
                    severity="high",
                    message="Mismatch detected",
                ),
            ),
            corrected=False,
            attempts=2,
        ),
    )
    assert meta["verification"]["status"] == "warnings"
    assert meta["verification"]["passed"] is False
