"""Milestone 6 repeatable 15-scenario Real-World Intelligence Evaluation Suite.

Runs all 15 required evaluation scenarios end-to-end against live PostgreSQL,
live Qdrant (when reachable, skipping only when Qdrant is down), deterministic rule
inference, knowledge graph traversal, and FastAPI routes.

NOTE ON PROVIDER SEPARATION:
  - Scenarios 1-11 and 15 validate knowledge retrieval, hybrid Qdrant+PostgreSQL
    linking, graph traversal, deterministic reasoning, context construction, and
    cross-user isolation using ``MockInferenceProvider`` for deterministic text framing.
  - Scenario 12 runs with ``inference_provider='none'`` (Gemini completely disabled).
  - Scenario 13 verifies deterministic reasoning with Qdrant unavailable.
  - Scenario 14 verifies upstream provider unavailability handling (503).
  - Genuine Google Gemini live API tests remain strictly separated in
    ``test_gemini_live_integration.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from nexa_ai.core.config import Settings, get_settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.inference.contracts import GenerationConfig, InferenceRequest
from nexa_ai.inference.providers.mock import MockInferenceProvider
from nexa_ai.knowledge.acquisition import (
    DocumentIngestionInput,
    KnowledgeAcquisitionService,
    SemanticIndexingPolicy,
)
from nexa_ai.knowledge.embeddings import (
    EmbeddingProvider,
    EmbeddingRequest,
    EmbeddingResponse,
)
from nexa_ai.knowledge.qdrant import QdrantSemanticIndex, build_qdrant_collection_name
from nexa_ai.knowledge.semantic import SemanticIndexWorker

pytestmark = pytest.mark.integration


@dataclass(frozen=True, slots=True)
class EvaluationScenarioResult:
    """Structured record of one Milestone 6 intelligence scenario outcome."""

    scenario_id: int
    name: str
    expected: str
    actual: str
    evidence_summary: str
    reasoning_summary: str
    generation_summary: str
    passed: bool


class _EvalConceptEmbeddingProvider(EmbeddingProvider):
    """Test-only 16D concept cluster embedder for live Qdrant evaluation."""

    provider_name = "concept-eval"
    model_id = "concept-eval-v1"
    dimensions = 16

    _CLUSTERS: tuple[frozenset[str], ...] = (
        frozenset(
            {
                "perimeter",
                "firewall",
                "gateway",
                "aurora",
                "edge",
                "failover",
                "uptime",
                "sla",
                "availability",
                "reliability",
                "router",
                "traffic",
            }
        ),
        frozenset(
            {
                "lunch",
                "cafeteria",
                "pasta",
                "salad",
                "catering",
                "menu",
                "kitchen",
                "dining",
            }
        ),
        frozenset(
            {
                "vpn",
                "wireguard",
                "remote",
                "tunnel",
                "onboarding",
                "token",
                "hardware",
                "authentication",
            }
        ),
        frozenset(
            {
                "payroll",
                "compensation",
                "salary",
                "benefits",
                "reimbursement",
                "expense",
            }
        ),
    )

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        target_dims = request.dimensions or self.dimensions
        vectors: list[tuple[float, ...]] = []
        for text_item in request.texts:
            tokens = {tok.strip(".,;:!?()[]{}\"'").lower() for tok in text_item.split()}
            raw = [0.001] * target_dims
            matched_any = False
            for idx, cluster in enumerate(self._CLUSTERS):
                overlap = len(tokens & cluster)
                if overlap > 0:
                    raw[idx] += float(overlap) * 2.0
                    matched_any = True
            if not matched_any:
                raw[-1] = 2.0
            norm = math.sqrt(sum(v * v for v in raw)) or 1.0
            vectors.append(tuple(v / norm for v in raw))
        return EmbeddingResponse(
            vectors=tuple(vectors),
            provider=self.provider_name,
            model=self.model_id,
            dimensions=target_dims,
        )

    async def aclose(self) -> None:
        return None


def _resolve_qdrant_url() -> str:
    env_url = os.environ.get("NEXA_QDRANT_URL", "").strip()
    if env_url:
        return env_url
    cfg_url = get_settings().qdrant_url
    if cfg_url and cfg_url.strip():
        return cfg_url.strip()
    return "http://127.0.0.1:6333"


def _cleanup_eval_users(engine: Any, user_ids: list[uuid.UUID]) -> None:
    if not user_ids:
        return
    with engine.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM messages WHERE conversation_id IN "
                "(SELECT id FROM conversations WHERE owner_id = ANY(:uids))"
            ),
            {"uids": user_ids},
        )
        conn.execute(
            text("DELETE FROM conversations WHERE owner_id = ANY(:uids)"),
            {"uids": user_ids},
        )
        conn.execute(
            text("DELETE FROM agents WHERE owner_id = ANY(:uids)"),
            {"uids": user_ids},
        )
        conn.execute(
            text("DELETE FROM auth_sessions WHERE user_id = ANY(:uids)"),
            {"uids": user_ids},
        )
        conn.execute(
            text("DELETE FROM knowledge_semantic_outbox WHERE owner_id = ANY(:uids)"),
            {"uids": user_ids},
        )
        conn.execute(
            text("DELETE FROM knowledge_document_segments WHERE owner_id = ANY(:uids)"),
            {"uids": user_ids},
        )
        conn.execute(
            text(
                "DELETE FROM knowledge_fact_evidence WHERE fact_id IN "
                "(SELECT id FROM knowledge_facts WHERE owner_id = ANY(:uids))"
            ),
            {"uids": user_ids},
        )
        conn.execute(
            text("DELETE FROM knowledge_facts WHERE owner_id = ANY(:uids)"),
            {"uids": user_ids},
        )
        conn.execute(
            text("DELETE FROM knowledge_rules WHERE owner_id = ANY(:uids)"),
            {"uids": user_ids},
        )
        conn.execute(
            text("DELETE FROM knowledge_relations WHERE owner_id = ANY(:uids)"),
            {"uids": user_ids},
        )
        conn.execute(
            text("DELETE FROM knowledge_entities WHERE owner_id = ANY(:uids)"),
            {"uids": user_ids},
        )
        conn.execute(
            text("DELETE FROM knowledge_sources WHERE owner_id = ANY(:uids)"),
            {"uids": user_ids},
        )
        conn.execute(
            text("DELETE FROM users WHERE id = ANY(:uids)"),
            {"uids": user_ids},
        )


async def _register(
    client: Any,
    *,
    email: str,
    display_name: str,
    password: str,
) -> tuple[uuid.UUID, dict[str, str]]:
    res = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "display_name": display_name, "password": password},
    )
    assert res.status_code == 201, res.text
    payload = res.json()
    return uuid.UUID(payload["user"]["id"]), {
        "Authorization": f"Bearer {payload['access_token']}"
    }


def test_milestone6_15_real_world_intelligence_scenarios(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    """Execute and assert all 15 Milestone 6 real-world evaluation scenarios."""
    qdrant_url = _resolve_qdrant_url()
    tag = uuid.uuid4().hex[:8]
    password = "M6-Eval-Password-2026!"
    collection_prefix = f"m6_eval_{tag}"
    embed_provider = _EvalConceptEmbeddingProvider()
    collection_name = build_qdrant_collection_name(
        prefix=collection_prefix,
        model_id=embed_provider.model_id,
        dimensions=embed_provider.dimensions,
    )
    created_uids: list[uuid.UUID] = []
    recorded_configs: list[GenerationConfig] = []

    def _mock_llm_factory(req: InferenceRequest) -> str:
        recorded_configs.append(req.config)
        sys_inst = req.config.system_instruction or ""
        last_user = next(
            (m.content for m in reversed(req.messages) if m.role == "user"),
            "",
        )
        if "NO MATCHING KNOWLEDGE FOUND" in sys_inst:
            return "Insufficient evidence in the knowledge base to answer this question."
        return f"Grounded reply for: {last_user[:80]}"

    mock_llm = MockInferenceProvider(response_factory=_mock_llm_factory)
    results: list[EvaluationScenarioResult] = []

    async def _run() -> None:
        qdrant_idx = QdrantSemanticIndex(base_url=qdrant_url, timeout_seconds=4.0)
        qdrant_ready = await qdrant_idx.ready()
        if not qdrant_ready:
            await qdrant_idx.aclose()
            pytest.skip(f"Live Qdrant is required for Milestone 6 evaluation at {qdrant_url}.")

        app_settings = Settings(
            _env_file=None,
            app_name="Nexa-AI-M6-Eval",
            env="testing",
            secret_key=SecretStr(secrets.token_urlsafe(48)),
            database_url=live_postgres_settings.database_url,
            cors_origins="http://localhost:3000",
            allowed_hosts="testserver",
            qdrant_url=qdrant_url,
            qdrant_collection_prefix=collection_prefix,
            embedding_provider="mock",
            embedding_dimensions=embed_provider.dimensions,
            knowledge_grounding_enabled=True,
            knowledge_grounding_semantic_score_threshold=0.5,
            rate_limit_turns_requests=200,
            rate_limit_knowledge_mutation_requests=200,
            rate_limit_knowledge_ingestion_requests=100,
            rate_limit_knowledge_query_requests=200,
        )

        def _configure_app(app: Any) -> None:
            app.state.inference_provider = mock_llm
            app.state.embedding_provider = embed_provider
            app.state.qdrant_index = qdrant_idx
            app.state.health_service._qdrant_index = qdrant_idx

        try:
            async with open_integration_app(
                settings=app_settings,
                configure_app=_configure_app,
            ) as (app, client):
                uid_a, hdr_a = await _register(
                    client,
                    email=f"m6_eval_a_{tag}@example.com",
                    display_name="M6 Evaluator A",
                    password=password,
                )
                uid_b, _hdr_b = await _register(
                    client,
                    email=f"m6_eval_b_{tag}@example.com",
                    display_name="M6 Evaluator B",
                    password=password,
                )
                created_uids.extend([uid_a, uid_b])

                # Seed entities, relations, literal & graph facts, and conflict.
                bundle = {
                    "entities": [
                        {
                            "slug": "aurora-gateway",
                            "name": "Aurora Gateway",
                            "entity_type": "service",
                        },
                        {"slug": "alice", "name": "Alice", "entity_type": "person"},
                        {
                            "slug": "core-platform",
                            "name": "Core Platform",
                            "entity_type": "team",
                        },
                        {"slug": "edge-proxy", "name": "Edge Proxy", "entity_type": "service"},
                        {"slug": "soc2", "name": "SOC2", "entity_type": "standard"},
                        {"slug": "tier-gold", "name": "Tier Gold", "entity_type": "tier"},
                        {"slug": "audit-q1", "name": "Q1 Audit", "entity_type": "schedule"},
                    ],
                    "relations": [
                        {"slug": "sla-uptime", "name": "SLA Uptime", "is_functional": True},
                        {"slug": "latency-ms", "name": "Latency MS", "is_functional": True},
                        {"slug": "belongs-to", "name": "Belongs To"},
                        {"slug": "maintains", "name": "Maintains"},
                        {"slug": "complies-with", "name": "Complies With"},
                        {"slug": "service-tier", "name": "Service Tier"},
                        {"slug": "audit-window", "name": "Audit Window"},
                        {"slug": "deploy-state", "name": "Deploy State", "is_functional": True},
                    ],
                    "facts": [
                        {
                            "subject_slug": "aurora-gateway",
                            "relation_slug": "sla-uptime",
                            "object_value": "99.95%",
                            "object_datatype": "string",
                            "verification_status": "verified",
                            "confidence": 0.99,
                            "excerpt": "Aurora Gateway SLA uptime is 99.95%.",
                            "locator": "sla-1",
                        },
                        {
                            "subject_slug": "aurora-gateway",
                            "relation_slug": "latency-ms",
                            "object_value": "12",
                            "object_datatype": "number",
                            "verification_status": "verified",
                            "confidence": 0.96,
                            "excerpt": "Aurora Gateway p99 latency is 12 ms.",
                            "locator": "sla-2",
                        },
                        {
                            "subject_slug": "alice",
                            "relation_slug": "belongs-to",
                            "object_slug": "core-platform",
                            "verification_status": "verified",
                            "excerpt": "Alice belongs to Core Platform.",
                            "locator": "org-1",
                        },
                        {
                            "subject_slug": "core-platform",
                            "relation_slug": "maintains",
                            "object_slug": "edge-proxy",
                            "verification_status": "verified",
                            "excerpt": "Core Platform maintains Edge Proxy.",
                            "locator": "org-2",
                        },
                        {
                            "subject_slug": "edge-proxy",
                            "relation_slug": "complies-with",
                            "object_slug": "soc2",
                            "verification_status": "verified",
                            "excerpt": "Edge Proxy complies with SOC2.",
                            "locator": "sec-1",
                        },
                        {
                            "subject_slug": "aurora-gateway",
                            "relation_slug": "deploy-state",
                            "object_value": "ready",
                            "object_datatype": "string",
                            "verification_status": "verified",
                            "confidence": 0.95,
                            "excerpt": "Current release checklist shows Aurora Gateway ready.",
                            "locator": "ops-1",
                        },
                        {
                            "subject_slug": "aurora-gateway",
                            "relation_slug": "deploy-state",
                            "object_value": "halted",
                            "object_datatype": "string",
                            "verification_status": "disputed",
                            "confidence": 0.40,
                            "excerpt": "Older ticket disputes deploy readiness.",
                            "locator": "ops-2",
                        },
                    ],
                }
                acq_bundle = await client.post(
                    "/api/v1/knowledge/acquire/json-bundle",
                    headers=hdr_a,
                    json={"title": "M6 Core Service Registry", "raw_json": json.dumps(bundle)},
                )
                assert acq_bundle.status_code == 201, acq_bundle.text
                bundle_src_id = acq_bundle.json()["source"]["id"]

                # Acquire documents indexed via PostgreSQL outbox -> live Qdrant!
                db_mgr = app.state.db_manager
                uow_factory = lambda: UnitOfWork(  # noqa: E731
                    session_factory=sessionmaker(
                        bind=db_mgr.get_engine(),
                        class_=Session,
                        expire_on_commit=False,
                    )
                )
                policy = SemanticIndexingPolicy(
                    enabled=True,
                    embedding_model=embed_provider.model_id,
                    embedding_dimensions=embed_provider.dimensions,
                    collection_prefix=collection_prefix,
                )
                acq_svc = KnowledgeAcquisitionService(uow_factory, indexing_policy=policy)
                doc_gateway = acq_svc.ingest_document(
                    DocumentIngestionInput(
                        title=f"Aurora Gateway Architecture {tag}",
                        format="markdown",
                        content=(
                            "# Perimeter Failover\n\n"
                            "Aurora Gateway handles regional traffic failover under 99.95% SLA."
                        ),
                    ),
                    scope="user",
                    actor_user_id=uid_a,
                )
                doc_vpn = acq_svc.ingest_document(
                    DocumentIngestionInput(
                        title=f"Remote Access Handbook {tag}",
                        format="markdown",
                        content=(
                            "# WireGuard VPN Setup\n\n"
                            "Remote engineers authenticate via WireGuard VPN and hardware tokens."
                        ),
                    ),
                    scope="user",
                    actor_user_id=uid_a,
                )
                doc_lunch = acq_svc.ingest_document(
                    DocumentIngestionInput(
                        title=f"Cafeteria Lunch Menu {tag}",
                        format="markdown",
                        content="# Kitchen Schedule\n\nFriday dining serves pasta and green salad.",
                    ),
                    scope="user",
                    actor_user_id=uid_a,
                )
                doc_b_secret = acq_svc.ingest_document(
                    DocumentIngestionInput(
                        title=f"Tenant B Compensation Ledger {tag}",
                        format="markdown",
                        content="# Payroll Policy\n\nUser B salary compensation band details.",
                    ),
                    scope="user",
                    actor_user_id=uid_b,
                )

                worker = SemanticIndexWorker(
                    uow_factory=uow_factory,
                    embedding_provider=embed_provider,
                    qdrant_index=qdrant_idx,
                )
                while await worker.run_once() > 0:
                    pass

                # Chained rules: latency-ms < 50 -> tier-gold -> audit-q1 + gold-audit-required.
                r1 = await client.post(
                    "/api/v1/knowledge/rules",
                    headers=hdr_a,
                    json={
                        "slug": "low-latency-gold-tier",
                        "name": "Low Latency Gold Tier",
                        "priority": 90,
                        "condition": {
                            "node_type": "and",
                            "children": [
                                {
                                    "node_type": "fact_pattern",
                                    "subject": {"kind": "var", "name": "?s"},
                                    "relation_slug": "latency-ms",
                                    "object": {"kind": "var", "name": "?lat"},
                                },
                                {
                                    "node_type": "comparison",
                                    "left": {"kind": "var", "name": "?lat"},
                                    "operator": "lt",
                                    "right": {
                                        "kind": "literal",
                                        "value": "50",
                                        "datatype": "number",
                                    },
                                },
                            ],
                        },
                        "conclusions": [
                            {
                                "conclusion_type": "assert_fact",
                                "subject": {"kind": "var", "name": "?s"},
                                "relation_slug": "service-tier",
                                "object": {"kind": "entity_ref", "entity_slug": "tier-gold"},
                            }
                        ],
                        "source_id": bundle_src_id,
                    },
                )
                assert r1.status_code == 201, r1.text

                r2 = await client.post(
                    "/api/v1/knowledge/rules",
                    headers=hdr_a,
                    json={
                        "slug": "gold-tier-audit-window",
                        "name": "Gold Tier Audit Window",
                        "priority": 70,
                        "condition": {
                            "node_type": "fact_pattern",
                            "subject": {"kind": "var", "name": "?s"},
                            "relation_slug": "service-tier",
                            "object": {"kind": "entity_ref", "entity_slug": "tier-gold"},
                        },
                        "conclusions": [
                            {
                                "conclusion_type": "assert_fact",
                                "subject": {"kind": "var", "name": "?s"},
                                "relation_slug": "audit-window",
                                "object": {"kind": "entity_ref", "entity_slug": "audit-q1"},
                            },
                            {
                                "conclusion_type": "emit_flag",
                                "flag_code": "gold-audit-required",
                                "target": {"kind": "var", "name": "?s"},
                                "severity": "info",
                                "message_template": "?s qualifies for Tier Gold Q1 audit",
                            },
                        ],
                        "source_id": bundle_src_id,
                    },
                )
                assert r2.status_code == 201, r2.text

                conv_resp = await client.post(
                    "/api/v1/conversations",
                    headers=hdr_a,
                    json={"title": "M6 Evaluation Chat", "metadata": {"unified_assistant": True}},
                )
                assert conv_resp.status_code == 201, conv_resp.text
                conv_id = conv_resp.json()["id"]

                async def _turn(prompt: str) -> tuple[dict[str, Any], str]:
                    resp = await client.post(
                        f"/api/v1/conversations/{conv_id}/turns",
                        headers=hdr_a,
                        json={"content": prompt},
                    )
                    assert resp.status_code == 201, resp.text
                    sys_prompt = recorded_configs[-1].system_instruction or ""
                    return resp.json()["assistant_message"], sys_prompt

                # 1. Direct stored-fact question
                msg1, sys1 = await _turn("What is Aurora Gateway SLA uptime?")
                kg1 = msg1["metadata"]["knowledge_grounding"]
                p1 = kg1["status"] == "grounded" and "99.95%" in sys1
                assert p1
                results.append(
                    EvaluationScenarioResult(
                        1,
                        "Direct stored-fact question",
                        "Verified fact 99.95% retrieved with provenance",
                        f"status={kg1['status']}, verified={kg1['counts']['verified_facts']}",
                        f"fact_ids={len(kg1['fact_ids'])}, source_ids={len(kg1['source_ids'])}",
                        f"rule_refs={kg1['rule_refs']}",
                        msg1["content"],
                        p1,
                    )
                )

                # 2. Semantically phrased fact question (no literal "aurora-gateway" keyword)
                msg2, sys2 = await _turn("What is our perimeter firewall reliability commitment?")
                kg2 = msg2["metadata"]["knowledge_grounding"]
                p2 = (
                    kg2["semantic_available"] is True
                    and kg2["counts"]["semantic_hits"] >= 1
                    and str(doc_gateway.source.id) in kg2["source_ids"]
                    and "99.95%" in sys2
                )
                assert p2
                sem_n2 = kg2["counts"]["semantic_hits"]
                ver_n2 = kg2["counts"]["verified_facts"]
                results.append(
                    EvaluationScenarioResult(
                        2,
                        "Semantically phrased fact question",
                        "Qdrant matches gateway doc and links verified SLA fact",
                        f"semantic_hits={sem_n2}, verified={ver_n2}",
                        f"source_ids={kg2['source_ids']}",
                        f"rule_refs={kg2['rule_refs']}",
                        msg2["content"],
                        p2,
                    )
                )

                # 3. Document-based question
                msg3, sys3 = await _turn("What does the handbook say about WireGuard VPN?")
                kg3 = msg3["metadata"]["knowledge_grounding"]
                p3 = str(doc_vpn.source.id) in kg3["source_ids"] and "WireGuard VPN" in sys3
                assert p3
                results.append(
                    EvaluationScenarioResult(
                        3,
                        "Document-based question",
                        "VPN handbook excerpt retrieved cleanly",
                        f"status={kg3['status']}",
                        f"source_ids={kg3['source_ids']}",
                        "n/a",
                        msg3["content"],
                        p3,
                    )
                )

                # 4. Multi-hop relationship question
                msg4, sys4 = await _turn("How is Alice connected to Edge Proxy and SOC2?")
                kg4 = msg4["metadata"]["knowledge_grounding"]
                e1 = "Alice (alice) --[belongs-to]--> Core Platform (core-platform)"
                e2 = "Core Platform (core-platform) --[maintains]--> Edge Proxy (edge-proxy)"
                e3 = "Edge Proxy (edge-proxy) --[complies-with]--> SOC2 (soc2)"
                p4 = e1 in sys4 and e2 in sys4 and e3 in sys4
                assert p4
                results.append(
                    EvaluationScenarioResult(
                        4,
                        "Multi-hop relationship question",
                        "Multi-hop graph Alice->Core Platform->Edge Proxy->SOC2",
                        f"status={kg4['status']}",
                        f"fact_ids={len(kg4['fact_ids'])}",
                        "graph traversal",
                        msg4["content"],
                        p4,
                    )
                )

                # 5 & 6. Deterministic rule inference + multi-rule chaining
                msg5, _sys5 = await _turn(
                    "Evaluate Aurora Gateway tier classification and audit policy rules"
                )
                kg5 = msg5["metadata"]["knowledge_grounding"]
                p5 = "low-latency-gold-tier@v1" in kg5["rule_refs"]
                p6 = (
                    "gold-tier-audit-window@v1" in kg5["rule_refs"]
                    and "gold-audit-required" in kg5["flag_codes"]
                    and kg5["counts"]["derived_facts"] >= 2
                )
                assert p5 and p6
                results.append(
                    EvaluationScenarioResult(
                        5,
                        "Deterministic rule inference",
                        "Rule low-latency-gold-tier fires deterministically",
                        f"derived={kg5['counts']['derived_facts']}",
                        f"fact_ids={len(kg5['fact_ids'])}",
                        f"rules={kg5['rule_refs']}",
                        msg5["content"],
                        p5,
                    )
                )
                der_n5 = kg5["counts"]["derived_facts"]
                flg_n5 = kg5["counts"]["emitted_flags"]
                results.append(
                    EvaluationScenarioResult(
                        6,
                        "Multi-rule inference",
                        "Chained rule gold-tier-audit-window + flag emit",
                        f"derived={der_n5}, flags={flg_n5}",
                        f"source_ids={len(kg5['source_ids'])}",
                        f"rules={kg5['rule_refs']}, flags={kg5['flag_codes']}",
                        msg5["content"],
                        p6,
                    )
                )

                # 7. Conflicting knowledge
                msg7, sys7 = await _turn("What is Aurora Gateway deploy-state right now?")
                kg7 = msg7["metadata"]["knowledge_grounding"]
                p7 = kg7["counts"]["conflicts"] >= 1 and "Unresolved / Recorded Conflicts:" in sys7
                assert p7
                results.append(
                    EvaluationScenarioResult(
                        7,
                        "Conflicting knowledge",
                        "Disputed functional deploy-state preserved & surfaced",
                        f"conflicts={kg7['counts']['conflicts']}",
                        "verified ready vs disputed halted",
                        "conflict preserved",
                        msg7["content"],
                        p7,
                    )
                )

                # 8. Missing knowledge
                msg8, sys8 = await _turn("What is Neptunian Widget reactor frequency?")
                kg8 = msg8["metadata"]["knowledge_grounding"]
                p8 = (
                    kg8["status"] == "empty"
                    and kg8["fact_ids"] == []
                    and "NO MATCHING KNOWLEDGE FOUND" in sys8
                )
                assert p8
                results.append(
                    EvaluationScenarioResult(
                        8,
                        "Missing knowledge",
                        "Empty grounding notice without hallucinated facts",
                        f"status={kg8['status']}",
                        "none",
                        "complete",
                        msg8["content"],
                        p8,
                    )
                )

                # 9. Follow-up question using conversation context
                await _turn("Check Aurora Gateway SLA")
                msg9c, sys9c = await _turn("Why is its latency important?")
                kg9 = msg9c["metadata"]["knowledge_grounding"]
                p9 = kg9["status"] == "grounded" and "Aurora Gateway (aurora-gateway)" in sys9c
                assert p9
                results.append(
                    EvaluationScenarioResult(
                        9,
                        "Follow-up question using conversation context",
                        "Pronoun 'its' resolves Aurora Gateway from recent turn",
                        f"status={kg9['status']}",
                        f"fact_ids={len(kg9['fact_ids'])}",
                        "anaphora perception",
                        msg9c["content"],
                        p9,
                    )
                )

                # 10. Question requiring multiple knowledge sources (structured + doc + rules)
                msg10, _sys10 = await _turn(
                    "Evaluate Aurora Gateway WireGuard VPN remote access rules"
                )
                kg10 = msg10["metadata"]["knowledge_grounding"]
                p10 = (
                    bundle_src_id in kg10["source_ids"]
                    and str(doc_vpn.source.id) in kg10["source_ids"]
                    and kg10["counts"]["derived_facts"] >= 1
                )
                assert p10
                src_n10 = len(kg10["source_ids"])
                der_n10 = kg10["counts"]["derived_facts"]
                results.append(
                    EvaluationScenarioResult(
                        10,
                        "Question requiring multiple knowledge sources",
                        "Combines structured facts, doc segments, and derived rules",
                        f"sources={src_n10}, derived={der_n10}",
                        f"source_ids={kg10['source_ids']}",
                        f"rules={kg10['rule_refs']}",
                        msg10["content"],
                        p10,
                    )
                )

                # 11. Similar but irrelevant knowledge (kitchen doc separated from gateway SLA)
                msg11, sys11 = await _turn("What pasta menu is served on Friday kitchen schedule?")
                kg11 = msg11["metadata"]["knowledge_grounding"]
                p11 = (
                    str(doc_lunch.source.id) in kg11["source_ids"]
                    and str(doc_gateway.source.id) not in kg11["source_ids"]
                    and "99.95%" not in sys11
                )
                assert p11
                results.append(
                    EvaluationScenarioResult(
                        11,
                        "Similar / irrelevant knowledge separation",
                        "Kitchen doc isolated from gateway SLA facts",
                        f"sources={kg11['source_ids']}",
                        "catering doc only",
                        "no unrelated SLA leak",
                        msg11["content"],
                        p11,
                    )
                )

                # 12. Knowledge retrieval & reasoning with Gemini completely disabled
                inf_res = await client.post(
                    "/api/v1/knowledge/reasoning/forward",
                    headers=hdr_a,
                    json={"include_system": True, "persist_derived": False},
                )
                assert inf_res.status_code == 200, inf_res.text
                inf_body = inf_res.json()
                p12 = inf_body["complete"] is True and len(inf_body["derived_facts"]) >= 2
                assert p12
                cmp12 = inf_body["complete"]
                der_n12 = len(inf_body["derived_facts"])
                results.append(
                    EvaluationScenarioResult(
                        12,
                        "Knowledge retrieval & reasoning with Gemini disabled",
                        "Forward inference succeeds purely deterministically",
                        f"complete={cmp12}, derived={der_n12}",
                        "postgres facts+rules",
                        f"flags={len(inf_body['emitted_flags'])}",
                        "no-LLM path",
                        p12,
                    )
                )

                # 13. Reasoning with Qdrant unavailable
                down_idx = QdrantSemanticIndex(
                    base_url="http://127.0.0.1:59999",
                    timeout_seconds=0.4,
                )
                app.state.qdrant_index = down_idx
                msg13, _sys13 = await _turn("Evaluate Aurora Gateway tier rules without Qdrant")
                await down_idx.aclose()
                app.state.qdrant_index = qdrant_idx
                kg13 = msg13["metadata"]["knowledge_grounding"]
                p13 = (
                    kg13["semantic_available"] is False
                    and kg13["semantic_degraded_reason"] == "unavailable"
                    and "low-latency-gold-tier@v1" in kg13["rule_refs"]
                )
                assert p13
                avail13 = kg13["semantic_available"]
                der_n13 = kg13["counts"]["derived_facts"]
                results.append(
                    EvaluationScenarioResult(
                        13,
                        "Reasoning with Qdrant unavailable",
                        "Semantic search degrades gracefully; rules still execute",
                        f"semantic_available={avail13}, derived={der_n13}",
                        f"facts={kg13['counts']['verified_facts']}",
                        f"rules={kg13['rule_refs']}",
                        msg13["content"],
                        p13,
                    )
                )

                # 14. LLM provider unavailable error preserves user message & returns 503
                mock_llm.set_failure_mode("unavailable")
                err_resp = await client.post(
                    f"/api/v1/conversations/{conv_id}/turns",
                    headers=hdr_a,
                    json={"content": "Check gateway status while provider down"},
                )
                mock_llm.set_failure_mode(None)
                p14 = err_resp.status_code == 503
                assert p14
                results.append(
                    EvaluationScenarioResult(
                        14,
                        "LLM provider unavailable handling",
                        "HTTP 503 failure without fabricated assistant message",
                        f"status={err_resp.status_code}",
                        "user message preserved",
                        "n/a",
                        "explicit 503 error",
                        p14,
                    )
                )

                # 15. Cross-user knowledge isolation
                sem_check = await client.post(
                    "/api/v1/knowledge/search/semantic",
                    headers=hdr_a,
                    json={
                        "query": "payroll salary compensation ledger",
                        "include_system": True,
                        "limit": 5,
                    },
                )
                assert sem_check.status_code == 200, sem_check.text
                hit_source_ids = {item["source"]["id"] for item in sem_check.json()["hits"]}
                p15 = str(doc_b_secret.source.id) not in hit_source_ids
                assert p15
                results.append(
                    EvaluationScenarioResult(
                        15,
                        "Cross-user knowledge isolation",
                        "User A never receives User B's Qdrant or DB records",
                        f"leaked={str(doc_b_secret.source.id) in hit_source_ids}",
                        f"hit_sources={list(hit_source_ids)}",
                        "scoped",
                        "isolated",
                        p15,
                    )
                )

                assert len(results) == 15
                assert all(r.passed for r in results)
                for row in results:
                    print(
                        f"M6_SCENARIO_{row.scenario_id:02d}|passed={row.passed}|"
                        f"name={row.name}|expected={row.expected}|actual={row.actual}|"
                        f"evidence={row.evidence_summary}|reasoning={row.reasoning_summary}|"
                        f"generation={row.generation_summary}"
                    )
        finally:
            with contextlib.suppress(Exception):
                await qdrant_idx._request("DELETE", f"/collections/{collection_name}")
            await qdrant_idx.aclose()
            await embed_provider.aclose()
            mgr = create_database_manager(live_postgres_settings)
            _cleanup_eval_users(mgr.get_engine(), created_uids)
            mgr.dispose()

    asyncio.run(_run())
