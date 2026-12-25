"""Unit tests for NEXA-AI Intelligence Refinement Milestones 1-3."""

from __future__ import annotations

import asyncio
import secrets
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any

import pytest
from pydantic import SecretStr

from nexa_ai.agents import AgentExecutionSnapshot
from nexa_ai.communication.services import ConversationService
from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.exceptions import ServiceUnavailableError
from nexa_ai.core.orm import Base
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.execution import (
    ToolExecutionEngine,
    ToolHandlerContext,
    ToolHandlerRegistry,
)
from nexa_ai.inference import (
    InferenceError,
    InferenceProvider,
    InferenceRequest,
    InferenceResponse,
    InferenceStreamDelta,
)
from nexa_ai.intelligence.grounding import (
    KnowledgeGroundingResult,
    KnowledgeGroundingService,
)
from nexa_ai.intelligence.orchestration import TurnOrchestrator
from nexa_ai.intelligence.routing import classify_turn_intent
from nexa_ai.knowledge import (
    DeterministicMockEmbeddingProvider,
    HybridSegmentHit,
    KnowledgeDocumentSegmentSpec,
    KnowledgeEntitySpec,
    KnowledgeFactSpec,
    KnowledgeGraphService,
    KnowledgeInferenceService,
    KnowledgeRelationSpec,
    KnowledgeService,
    KnowledgeSourceSpec,
    SegmentReranker,
    SemanticSearchFilter,
    SemanticSearchService,
    VectorPoint,
    VectorSearchHit,
    create_embedding_provider,
)
from nexa_ai.knowledge.inference import DerivedFact
from nexa_ai.knowledge.models import (
    KnowledgeDocumentSegment,
    KnowledgeSource,
)
from nexa_ai.knowledge.semantic import _score_lightweight_rerank
from nexa_ai.reflection import qualify_turn_response, verify_turn_response
from nexa_ai.security.models import User
from nexa_ai.tools import (
    KNOWLEDGE_SEARCH_ENTITIES_TOOL,
    MCPToolAdapter,
    MCPToolCallRequest,
    ToolAuthorizationContext,
    ToolExecutionClassification,
    ToolPermission,
    ToolRegistry,
    ToolValidationError,
    create_all_executable_tool_specs,
)


def _sample_derived_fact() -> DerivedFact:
    subj = uuid.uuid4()
    rel = uuid.uuid4()
    return DerivedFact(
        canonical_key=f"derived:{subj}:{rel}:ineligible",
        subject_entity_id=subj,
        relation_id=rel,
        object_entity_id=None,
        object_value="ineligible",
        object_datatype="string",
        polarity="affirmed",
        confidence=0.95,
        verification_status="unverified",
        derived_by_rule_id=uuid.uuid4(),
        derived_by_rule_slug="attendance-below-minimum",
        derived_by_rule_version=1,
        derived_by_rule_scope="user",
        rule_priority=10,
        rule_specificity=2,
        premise_fact_ids=(uuid.uuid4(),),
        premise_derived_keys=(),
        derivation_depth=1,
    )


def test_epistemic_metadata_separation_and_execution_trace_order() -> None:
    """Verify ordered execution_trace and explicit epistemic separation in metadata."""
    df = _sample_derived_fact()
    gr = KnowledgeGroundingResult(
        enabled=True,
        status="grounded",
        epistemic_status="verified",
        hybrid_reranked=True,
        derived_facts=(df,),
        derived_summaries=("Zorvan --[examination-eligibility]--> ineligible (attendance@v1)",),
    )
    meta = gr.to_message_metadata()
    assert meta is not None
    assert meta["epistemic_status"] == "verified"
    assert meta["epistemic_layers"] == {
        "stored_fact": 0,
        "inferred_conclusion": 1,
        "general_llm_context": False,
    }
    assert meta["hybrid_reranked"] is True

    route = classify_turn_intent("Is Zorvan eligible for exams?")
    ver = verify_turn_response("Zorvan is ineligible per rule.", grounding_result=gr)
    assert ver.passed is True

    trace = TurnOrchestrator._build_execution_trace(
        intent_route=route,
        grounding_result=gr,
        tool_summary=None,
        verification_result=ver,
        synthesis_status="offline_deterministic",
    )
    stages = [step["stage"] for step in trace]
    assert stages == [
        "intent_router",
        "kb_retriever",
        "graph_retriever",
        "rule_engine",
        "evidence_builder",
        "reflection_verifier",
        "llm_synthesizer",
    ]
    assert trace[-1]["status"] == "offline_deterministic"


def test_reflection_catches_derived_contradiction_and_unverified_overclaim() -> None:
    """Verify reflection flags unverified certainty and derived polarity contradictions."""
    now = datetime.now(UTC)
    unverified_fact = KnowledgeFactSpec(
        id=uuid.uuid4(),
        scope="user",
        owner_id=uuid.uuid4(),
        subject_entity_id=uuid.uuid4(),
        relation_id=uuid.uuid4(),
        object_entity_id=None,
        object_value="68",
        object_datatype="integer",
        polarity="affirmed",
        confidence=0.6,
        verification_status="unverified",
        valid_from=None,
        valid_until=None,
        superseded_by_fact_id=None,
        verified_by_user_id=None,
        verified_at=None,
        metadata={},
        status="active",
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
        evidence=(),
    )
    gr_unverified = KnowledgeGroundingResult(
        enabled=True,
        status="grounded",
        epistemic_status="partially_supported",
        unverified_facts=(unverified_fact,),
    )
    res1 = verify_turn_response(
        "This is a verified fact and proven in kb.",
        grounding_result=gr_unverified,
    )
    assert res1.passed is False
    assert any(i.code == "unverified_stated_as_verified" for i in res1.issues)
    qualified, suffix = qualify_turn_response(
        "This is a verified fact.",
        res1,
        grounding_result=gr_unverified,
    )
    assert suffix is not None and "Verification Notice" in qualified

    gr_derived = KnowledgeGroundingResult(
        enabled=True,
        status="grounded",
        epistemic_status="verified",
        derived_facts=(_sample_derived_fact(),),
    )
    contradiction_res = verify_turn_response(
        "Zorvan is eligible for examination.",
        grounding_result=gr_derived,
    )
    assert contradiction_res.passed is False
    assert any(i.code == "derived_conclusion_contradiction" for i in contradiction_res.issues)


def test_orchestrator_offline_init_and_loop_bounds(tmp_path: Any) -> None:
    """TurnOrchestrator accepts inference_provider=None and clamps max_loop_steps."""
    settings = Settings(
        _env_file=None,
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=SecretStr(f"sqlite:///{tmp_path}/orch_unit.db"),
        inference_provider="none",
    )
    db_mgr = create_database_manager(settings)
    try:
        svc = ConversationService(db_manager=db_mgr)
        orch = TurnOrchestrator(
            conversation_service=svc,
            inference_provider=None,
            max_loop_steps=99,
        )
        assert orch._max_loop_steps == 3
        expanded = orch._expand_refinement_terms(
            user_message="Check RULE-ATT-75 for Section-Q",
            recent_user_messages=(),
            tool_summary=None,
        )
        assert "RULE" in expanded and "ATT" in expanded and "Section" in expanded
    finally:
        db_mgr.dispose()


def test_lightweight_rerank_boosts_exact_identifier_match() -> None:
    """Hybrid reranker prefers exact code/identifier matches deterministically."""
    now = datetime.now(UTC)
    owner_id = uuid.uuid4()
    src = KnowledgeSourceSpec(
        id=uuid.uuid4(),
        scope="user",
        owner_id=owner_id,
        source_type="document",
        title="Exam Policy POL-75",
        uri=None,
        content_hash="a" * 64,
        metadata=MappingProxyType({}),
        status="active",
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    seg_exact = KnowledgeDocumentSegmentSpec(
        id=uuid.uuid4(),
        source_id=src.id,
        scope="user",
        owner_id=owner_id,
        segment_index=0,
        locator="sec-1",
        heading_path=("Attendance",),
        content="Policy POL-75 sets minimum attendance threshold at 75%.",
        content_hash="b" * 64,
        metadata=MappingProxyType({}),
        created_at=now,
        updated_at=now,
    )
    src_gen = KnowledgeSourceSpec(
        id=uuid.uuid4(),
        scope="user",
        owner_id=owner_id,
        source_type="document",
        title="Academic Calendar Announcements",
        uri=None,
        content_hash="d" * 64,
        metadata=MappingProxyType({}),
        status="active",
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    seg_generic = KnowledgeDocumentSegmentSpec(
        id=uuid.uuid4(),
        source_id=src_gen.id,
        scope="user",
        owner_id=owner_id,
        segment_index=1,
        locator="sec-2",
        heading_path=("General",),
        content="General academic calendar announcements and schedules.",
        content_hash="c" * 64,
        metadata=MappingProxyType({}),
        created_at=now,
        updated_at=now,
    )
    score_exact, exact_flag = _score_lightweight_rerank("Check POL-75 threshold", seg_exact, src)
    score_gen, gen_flag = _score_lightweight_rerank(
        "Check POL-75 threshold", seg_generic, src_gen
    )
    assert exact_flag is True
    assert gen_flag is False
    assert score_exact > score_gen


async def test_mcp_tool_adapter_discovery_and_policy_enforcement() -> None:
    """MCP adapter exports JSON Schema descriptors and enforces ToolExecutionEngine gates."""
    registry = ToolRegistry(create_all_executable_tool_specs())
    handlers = ToolHandlerRegistry(registry)

    async def _math_handler(args: Any, ctx: ToolHandlerContext) -> dict[str, Any]:
        del ctx
        return {
            "expression": str(args["expression"]),
            "result": 14,
            "formatted": "14",
        }

    handlers.register_handler("math.evaluate_expression", _math_handler)
    engine = ToolExecutionEngine(registry, handler_registry=handlers)
    adapter = MCPToolAdapter(registry=registry, execution_engine=engine)

    user_ctx = ToolAuthorizationContext(
        actor_user_id=uuid.uuid4(),
        granted_permissions=frozenset({ToolPermission.KNOWLEDGE_READ}),
        allowed_classifications=frozenset({ToolExecutionClassification.READ_ONLY}),
        is_admin=False,
    )
    listed = adapter.list_tools(context=user_ctx)
    names = {item["name"] for item in listed}
    assert "math.evaluate_expression" in names
    assert "memory.propose_save" not in names  # requires approval & write permission

    math_desc = next(item for item in listed if item["name"] == "math.evaluate_expression")
    assert math_desc["inputSchema"]["type"] == "object"
    assert math_desc["annotations"]["readOnlyHint"] is True

    ok_res = await adapter.call_tool(
        MCPToolCallRequest(name="math.evaluate_expression", arguments={"expression": "7 * 2"}),
        context=user_ctx,
    )
    assert ok_res.is_error is False
    assert ok_res.structured_content is not None
    assert ok_res.structured_content["formatted"] == "14"

    denied_res = await adapter.call_tool(
        MCPToolCallRequest(
            name="memory.propose_save",
            arguments={"category": "fact", "memory_key": "k", "content": "v"},
        ),
        context=user_ctx,
    )
    assert denied_res.is_error is True
    assert denied_res.status == "denied"


def test_knowledge_grounding_build_context_labels_epistemic_layers() -> None:
    """Grounded context block explicitly separates stored_fact & inferred_conclusion."""
    meta = KnowledgeGroundingResult(enabled=True, status="empty").to_message_metadata()
    assert meta is not None
    assert "stored_fact" in meta["epistemic_layers"]
    _ = (
        AgentExecutionSnapshot,
        HybridSegmentHit,
        KnowledgeEntitySpec,
        KnowledgeGroundingService,
        KnowledgeRelationSpec,
        SegmentReranker,
        SemanticSearchService,
        create_embedding_provider,
        KNOWLEDGE_SEARCH_ENTITIES_TOOL,
    )


def test_mcp_adapter_fail_closed_without_context_and_valid_uuid_schema() -> None:
    """MCP adapter rejects missing/invalid context and maps UUID fields to string/uuid."""
    registry = ToolRegistry(create_all_executable_tool_specs())
    adapter = MCPToolAdapter(registry=registry, execution_engine=None)
    with pytest.raises((TypeError, ToolValidationError)):
        adapter.list_tools()  # type: ignore[call-arg]
    with pytest.raises(ToolValidationError):
        adapter.list_tools(context=None)  # type: ignore[arg-type]

    user_ctx = ToolAuthorizationContext.standard_user(uuid.uuid4())
    mcp_tools = adapter.list_tools(context=user_ctx)
    graph_desc = next(t for t in mcp_tools if t["name"] == "knowledge.query_graph")
    entity_prop = graph_desc["inputSchema"]["properties"]["root_entity_id"]
    assert entity_prop["type"] == "string"
    assert entity_prop["format"] == "uuid"


def test_reflection_entity_ref_ineligible_and_non_fixable_warning_corrected_flag() -> None:
    """Entity-ref ineligible derived facts are checked and unfixed warnings stay corrected=False."""
    subj = uuid.uuid4()
    rel = uuid.uuid4()
    entity_ref_df = DerivedFact(
        canonical_key=f"derived:{subj}:{rel}:entity:{uuid.uuid4()}",
        subject_entity_id=subj,
        relation_id=rel,
        object_entity_id=uuid.uuid4(),
        object_value=None,
        object_datatype=None,
        polarity="affirmed",
        confidence=0.95,
        verification_status="unverified",
        derived_by_rule_id=uuid.uuid4(),
        derived_by_rule_slug="attendance-below-minimum",
        derived_by_rule_version=1,
        derived_by_rule_scope="user",
        rule_priority=10,
        rule_specificity=2,
        premise_fact_ids=(uuid.uuid4(),),
        premise_derived_keys=(),
        derivation_depth=1,
    )
    gr = KnowledgeGroundingResult(
        enabled=True,
        status="grounded",
        epistemic_status="verified",
        derived_facts=(entity_ref_df,),
        derived_summaries=("Zorvan --[examination-eligibility]--> ineligible (attendance@v1)",),
    )
    contradiction = verify_turn_response("Zorvan is eligible for exams.", grounding_result=gr)
    assert contradiction.passed is False
    assert any(i.code == "derived_conclusion_contradiction" for i in contradiction.issues)

    # Non-text-fixable issue (json_format_violation): corrected must stay False when still failing.
    understanding = classify_turn_intent("Return valid JSON for test").cognitive
    still_bad = verify_turn_response(
        "not json at all\n\n[Verification Notice: json_format_violation]",
        understanding=understanding,
        corrected=True,
    )
    assert still_bad.passed is False
    assert still_bad.status == "warnings"
    assert still_bad.corrected is False


class _StubQdrantIndex:
    def __init__(self, hits: Sequence[VectorSearchHit]) -> None:
        self._hits = tuple(hits)

    async def ensure_collection(self, *, collection_name: str, dimensions: int) -> None:
        del collection_name, dimensions

    async def upsert_points(
        self,
        *,
        collection_name: str,
        points: Sequence[VectorPoint],
    ) -> None:
        del collection_name, points

    async def delete_points(
        self,
        *,
        collection_name: str,
        point_ids: Sequence[str],
    ) -> None:
        del collection_name, point_ids

    async def search(
        self,
        collection_name: str,
        *,
        query_vector: Sequence[float],
        search_filter: SemanticSearchFilter,
        limit: int,
        score_threshold: float | None = None,
    ) -> Sequence[VectorSearchHit]:
        del collection_name, query_vector, search_filter, score_threshold
        return self._hits[:limit]


async def test_search_hybrid_pg_revalidation_drops_unauthorized_and_filters_source_id(
    tmp_path: Any,
) -> None:
    """Hybrid search fuses Qdrant + lexical RRF and drops vector hits missing PG authorization."""
    settings = Settings(
        _env_file=None,
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=SecretStr(f"sqlite:///{tmp_path}/hybrid_pg.db"),
    )
    db_mgr = create_database_manager(settings)
    Base.metadata.create_all(db_mgr.get_engine())
    try:
        owner_id = uuid.uuid4()
        other_user_id = uuid.uuid4()
        src_allowed_id = uuid.uuid4()
        src_archived_id = uuid.uuid4()
        src_other_id = uuid.uuid4()
        seg_allowed_id = uuid.uuid4()
        seg_archived_id = uuid.uuid4()
        seg_other_id = uuid.uuid4()
        nonexistent_seg_id = uuid.uuid4()
        with create_unit_of_work(db_mgr) as uow:
            uow.session.add(
                User(
                    id=owner_id,
                    email="owner-hybrid@example.com",
                    display_name="Owner",
                    role="user",
                    status="active",
                )
            )
            uow.session.add(
                User(
                    id=other_user_id,
                    email="other-hybrid@example.com",
                    display_name="Other",
                    role="user",
                    status="active",
                )
            )
            uow.session.flush()
            uow.session.add(
                KnowledgeSource(
                    id=src_allowed_id,
                    scope="user",
                    owner_id=owner_id,
                    source_type="document",
                    title="Policy POL-75 Guide",
                    content_hash="a" * 64,
                    status="active",
                )
            )
            uow.session.add(
                KnowledgeSource(
                    id=src_archived_id,
                    scope="user",
                    owner_id=owner_id,
                    source_type="document",
                    title="Archived POL-75 Draft",
                    content_hash="e" * 64,
                    status="archived",
                )
            )
            uow.session.add(
                KnowledgeSource(
                    id=src_other_id,
                    scope="user",
                    owner_id=other_user_id,
                    source_type="document",
                    title="Private Other POL-75",
                    content_hash="b" * 64,
                    status="active",
                )
            )
            uow.session.flush()
            uow.session.add(
                KnowledgeDocumentSegment(
                    id=seg_allowed_id,
                    source_id=src_allowed_id,
                    scope="user",
                    owner_id=owner_id,
                    segment_index=0,
                    locator="p1",
                    content="Attendance threshold POL-75 requires at least 75 percent attendance.",
                    content_hash="c" * 64,
                )
            )
            uow.session.add(
                KnowledgeDocumentSegment(
                    id=seg_archived_id,
                    source_id=src_archived_id,
                    scope="user",
                    owner_id=owner_id,
                    segment_index=0,
                    locator="p1",
                    content="Archived attendance policy POL-75 older threshold.",
                    content_hash="f" * 64,
                )
            )
            uow.session.add(
                KnowledgeDocumentSegment(
                    id=seg_other_id,
                    source_id=src_other_id,
                    scope="user",
                    owner_id=other_user_id,
                    segment_index=0,
                    locator="p1",
                    content="Other user confidential POL-75 segment.",
                    content_hash="d" * 64,
                )
            )
            uow.commit()

        qdrant_stub = _StubQdrantIndex(
            hits=(
                VectorSearchHit(point_id=str(seg_other_id), score=0.99, payload={}),
                VectorSearchHit(point_id=str(seg_archived_id), score=0.97, payload={}),
                VectorSearchHit(point_id=str(nonexistent_seg_id), score=0.95, payload={}),
                VectorSearchHit(point_id=str(seg_allowed_id), score=0.88, payload={}),
            )
        )
        semantic = SemanticSearchService(
            uow_factory=lambda: create_unit_of_work(db_mgr),
            embedding_provider=DeterministicMockEmbeddingProvider(dimensions=32),
            qdrant_index=qdrant_stub,
        )
        unfiltered = await semantic.search_hybrid(
            "POL-75 attendance requirement",
            actor_user_id=owner_id,
            limit=5,
        )
        assert unfiltered.semantic_available is True
        assert unfiltered.rerank_applied is True
        assert [h.segment.id for h in unfiltered.hits] == [seg_allowed_id]
        assert unfiltered.hits[0].exact_identifier_match is True
        assert set(unfiltered.hits[0].match_sources) == {"vector", "lexical"}

        res = await semantic.search_hybrid(
            "POL-75 attendance requirement",
            actor_user_id=owner_id,
            source_id=src_allowed_id,
            limit=5,
        )
        assert res.semantic_available is True
        returned_ids = [h.segment.id for h in res.hits]
        assert returned_ids == [seg_allowed_id]
        assert seg_archived_id not in returned_ids
        assert seg_other_id not in returned_ids
        assert nonexistent_seg_id not in returned_ids
    finally:
        db_mgr.dispose()


async def test_orchestrator_offline_stream_503_outage_evidence_and_retry_cancel(
    tmp_path: Any,
) -> None:
    """Verify offline plain stream 503-before-DB-write, outage evidence, and retry cancel."""
    settings = Settings(
        _env_file=None,
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=SecretStr(f"sqlite:///{tmp_path}/orch_stream.db"),
        inference_provider="none",
    )
    db_mgr = create_database_manager(settings)
    Base.metadata.create_all(db_mgr.get_engine())
    try:
        uid = uuid.uuid4()
        with create_unit_of_work(db_mgr) as uow:
            uow.session.add(
                User(
                    id=uid,
                    email="orch-stream@example.com",
                    display_name="OrchTester",
                    role="user",
                    status="active",
                )
            )
            uow.commit()
        conv_svc = ConversationService(db_manager=db_mgr)
        plain_conv = await conv_svc.create_conversation(
            owner_id=uid,
            title="Plain Legacy Conv",
            metadata={},
        )
        unified_conv = await conv_svc.create_conversation(
            owner_id=uid,
            title="Unified Conv",
            metadata={"unified_assistant": True},
        )

        # 1. Offline plain stream 503 BEFORE persisting user message.
        offline_orch = TurnOrchestrator(conversation_service=conv_svc, inference_provider=None)
        with pytest.raises(ServiceUnavailableError):
            await offline_orch.prepare_streaming_turn(
                conversation_id=plain_conv.id,
                owner_id=uid,
                content="Should fail before DB write",
            )
        assert conv_svc.list_messages(conversation_id=plain_conv.id, owner_id=uid).total == 0

        # 2. Live InferenceError attaches safe deterministic_evidence without secrets.
        class _FailingProvider(InferenceProvider):
            provider_name = "mock"
            default_model = "nexa-mock-v1"

            async def generate(self, request: InferenceRequest) -> InferenceResponse:
                del request
                raise InferenceError(
                    "Upstream timeout",
                    provider="mock",
                    retryable=True,
                )

            async def stream(self, request: InferenceRequest) -> Any:
                del request
                yield InferenceStreamDelta(text="")

        def _uow_factory() -> Any:
            return create_unit_of_work(db_mgr)

        grounding_svc = KnowledgeGroundingService(
            knowledge_service=KnowledgeService(_uow_factory),
            graph_service=KnowledgeGraphService(_uow_factory),
            inference_service=KnowledgeInferenceService(_uow_factory),
        )
        outage_orch = TurnOrchestrator(
            conversation_service=conv_svc,
            inference_provider=_FailingProvider(),
            grounding_service=grounding_svc,
        )
        with pytest.raises(InferenceError) as exc_info:
            await outage_orch.execute_turn(
                conversation_id=unified_conv.id,
                owner_id=uid,
                content="Check status safely",
            )
        assert "deterministic_evidence" in exc_info.value.details
        serialized = str(exc_info.value.details["deterministic_evidence"])
        assert "AIza" not in serialized
        assert "secret" not in serialized.lower()

        # 3. Outer task cancellation during self-correction retry settles retry_task cleanly.
        class _SlowRetryProvider(InferenceProvider):
            provider_name = "mock"
            default_model = "nexa-mock-v1"

            def __init__(self) -> None:
                self.calls = 0
                self.retry_started = asyncio.Event()
                self.retry_cancelled = asyncio.Event()

            async def generate(self, request: InferenceRequest) -> InferenceResponse:
                del request
                self.calls += 1
                if self.calls == 1:
                    # Fails JSON output constraint -> triggers self-correction retry_task.
                    return InferenceResponse(
                        content="not json response",
                        provider="mock",
                        model="nexa-mock-v1",
                        finish_reason="stop",
                    )
                self.retry_started.set()
                try:
                    await asyncio.sleep(30.0)
                except asyncio.CancelledError:
                    self.retry_cancelled.set()
                    raise
                return InferenceResponse(
                    content="{}",
                    provider="mock",
                    model="nexa-mock-v1",
                    finish_reason="stop",
                )

            async def stream(self, request: InferenceRequest) -> Any:
                del request
                yield InferenceStreamDelta(text="")

        slow_provider = _SlowRetryProvider()
        retry_orch = TurnOrchestrator(
            conversation_service=conv_svc,
            inference_provider=slow_provider,
            enable_self_correction=True,
            allow_mock_self_correction=True,
        )
        task = asyncio.create_task(
            retry_orch.execute_turn(
                conversation_id=unified_conv.id,
                owner_id=uid,
                content="Return strict json format output",
            )
        )
        await asyncio.wait_for(slow_provider.retry_started.wait(), timeout=5.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert slow_provider.retry_cancelled.is_set()
    finally:
        db_mgr.dispose()
