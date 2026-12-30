"""Live Qdrant v1.13.4 + Live PostgreSQL integration tests for Milestone 6.

Verifies real HTTP REST operations against the running Qdrant instance at
``NEXA_QDRANT_URL`` combined with authoritative PostgreSQL persistence:
  - Readiness probe and FastAPI /api/v1/health Qdrant reporting.
  - Collection creation, vector dimension & distance verification, and mismatch rejection.
  - Transactional document acquisition -> outbox enqueue -> SemanticIndexWorker upsert -> search.
  - Semantic synonym/paraphrase vector search without shared literal keywords.
  - Source archival and deletion cascading cleanly to Qdrant vector deletion.
  - Multi-user and system/user scope isolation (both Qdrant pre-filter and PG reauthorization).
  - Hybrid TurnOrchestrator grounding with live Qdrant and safe Qdrant-unavailable degradation.
"""

from __future__ import annotations

import contextlib
import math
import os
import secrets
import uuid
from collections.abc import Callable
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
    EntityDraft,
    FactDraft,
    KnowledgeAcquisitionService,
    RelationDraft,
    SemanticIndexingPolicy,
    StructuredBundleInput,
)
from nexa_ai.knowledge.embeddings import (
    DeterministicMockEmbeddingProvider,
    EmbeddingProvider,
    EmbeddingRequest,
    EmbeddingResponse,
)
from nexa_ai.knowledge.qdrant import (
    QdrantSemanticIndex,
    SemanticIndexDimensionError,
    SemanticSearchFilter,
    VectorPoint,
    build_qdrant_collection_name,
)
from nexa_ai.knowledge.repositories import KnowledgeSemanticOutboxRepository
from nexa_ai.knowledge.semantic import (
    SemanticIndexWorker,
    SemanticSearchService,
)
from nexa_ai.knowledge.services import KnowledgeService
from nexa_ai.security.models import User

pytestmark = pytest.mark.integration


def _resolve_live_qdrant_url() -> str:
    env_url = os.environ.get("NEXA_QDRANT_URL", "").strip()
    if env_url:
        return env_url
    cfg_url = get_settings().qdrant_url
    if cfg_url and cfg_url.strip():
        return cfg_url.strip()
    return "http://127.0.0.1:6333"


async def _require_live_qdrant() -> str:
    url = _resolve_live_qdrant_url()
    idx = QdrantSemanticIndex(base_url=url, timeout_seconds=3.0)
    try:
        is_ready = await idx.ready()
    finally:
        await idx.aclose()
    if not is_ready:
        pytest.skip(f"Live Qdrant is not reachable at {url}.")
    return url


class _ConceptClusterEmbeddingProvider(EmbeddingProvider):
    """Test-only normalized 16D semantic concept projector for live Qdrant cosine ranking.

    Maps domain synonym clusters onto shared orthogonal basis dimensions so live
    Qdrant cosine similarity can be verified deterministically without external
    embedding credentials. Clearly separated from production Gemini embeddings.
    """

    provider_name = "concept-test"
    model_id = "concept-cluster-v1"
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


def _cleanup_postgres_users(engine: Any, user_ids: list[uuid.UUID]) -> None:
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
            text(
                "DELETE FROM knowledge_semantic_outbox WHERE owner_id = ANY(:uids)"
            ),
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


@pytest.mark.anyio
async def test_qdrant_live_collection_indexing_isolation_and_deletion(
    live_postgres_settings: Settings,
) -> None:
    """Verify full Qdrant REST lifecycle against live Qdrant + live PostgreSQL."""
    qdrant_url = await _require_live_qdrant()
    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()
    session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    uow_factory = lambda: UnitOfWork(session_factory=session_factory)  # noqa: E731

    tag = uuid.uuid4().hex[:8]
    collection_prefix = f"m6_live_{tag}"
    embed_provider = _ConceptClusterEmbeddingProvider()
    collection_name = build_qdrant_collection_name(
        prefix=collection_prefix,
        model_id=embed_provider.model_id,
        dimensions=embed_provider.dimensions,
    )
    qdrant_index = QdrantSemanticIndex(base_url=qdrant_url, timeout_seconds=5.0)
    policy = SemanticIndexingPolicy(
        enabled=True,
        embedding_model=embed_provider.model_id,
        embedding_dimensions=embed_provider.dimensions,
        collection_prefix=collection_prefix,
    )
    acq = KnowledgeAcquisitionService(uow_factory, indexing_policy=policy)
    ks = KnowledgeService(uow_factory)
    worker = SemanticIndexWorker(
        uow_factory=uow_factory,
        embedding_provider=embed_provider,
        qdrant_index=qdrant_index,
        batch_size=10,
    )
    search_svc = SemanticSearchService(
        uow_factory=uow_factory,
        embedding_provider=embed_provider,
        qdrant_index=qdrant_index,
        collection_prefix=collection_prefix,
        timeout_seconds=5.0,
    )

    uid_a = uuid.uuid4()
    uid_b = uuid.uuid4()
    created_uids = [uid_a, uid_b]

    try:
        with session_factory() as session:
            session.add_all(
                [
                    User(
                        id=uid_a,
                        email=f"qdrant_a_{tag}@example.com",
                        display_name="Qdrant User A",
                        role="user",
                        status="active",
                    ),
                    User(
                        id=uid_b,
                        email=f"qdrant_b_{tag}@example.com",
                        display_name="Qdrant User B",
                        role="user",
                        status="active",
                    ),
                ]
            )
            session.commit()

        # 1. Collection creation and dimension mismatch protection on real Qdrant.
        await qdrant_index.ensure_collection(
            collection_name,
            vector_size=embed_provider.dimensions,
            distance="Cosine",
        )
        with pytest.raises(SemanticIndexDimensionError):
            await qdrant_index.ensure_collection(
                collection_name,
                vector_size=embed_provider.dimensions + 8,
                distance="Cosine",
            )

        # 2. Acquire User A documents (Gateway SLA vs Cafeteria) and User B secret document.
        doc_sla = acq.ingest_document(
            DocumentIngestionInput(
                title=f"Aurora Gateway Failover Handbook {tag}",
                format="markdown",
                content=(
                    "# Perimeter Traffic SLA\n\n"
                    "Aurora gateway maintains 99.95% regional uptime with automated failover."
                ),
            ),
            scope="user",
            actor_user_id=uid_a,
        )
        doc_lunch = acq.ingest_document(
            DocumentIngestionInput(
                title=f"Campus Catering Schedule {tag}",
                format="markdown",
                content="# Dining\n\nCafeteria kitchen serves pasta and salad on Fridays.",
            ),
            scope="user",
            actor_user_id=uid_a,
        )
        doc_b = acq.ingest_document(
            DocumentIngestionInput(
                title=f"User B Confidential Perimeter Notes {tag}",
                format="markdown",
                content=(
                    "# Private Perimeter Firewall\n\n"
                    "Confidential aurora router uptime secret belonging strictly to User B."
                ),
            ),
            scope="user",
            actor_user_id=uid_b,
        )
        assert doc_sla.segments_created >= 1
        assert doc_lunch.segments_created >= 1
        assert doc_b.segments_created >= 1
        scoped_source_ids = (doc_sla.source.id, doc_lunch.source.id, doc_b.source.id)
        with uow_factory() as uow:
            pre_counts = KnowledgeSemanticOutboxRepository(uow.session).count_by_status(
                source_ids=scoped_source_ids
            )
            assert pre_counts.get("pending", 0) >= 3

        # 3. Drain outbox to live Qdrant via SemanticIndexWorker.
        claimed_total = 0
        while True:
            claimed = await worker.run_once()
            claimed_total += claimed
            if claimed == 0:
                break
        assert claimed_total >= 3

        with uow_factory() as uow:
            counts = KnowledgeSemanticOutboxRepository(uow.session).count_by_status(
                source_ids=scoped_source_ids
            )
            assert counts.get("dead_letter", 0) == 0
            assert counts.get("pending", 0) == 0

        # 4. Paraphrased query without exact SLA doc keywords.
        paraphrase_res = await search_svc.search(
            "What is our perimeter firewall reliability commitment?",
            actor_user_id=uid_a,
            include_system=False,
            limit=5,
        )
        assert paraphrase_res.semantic_available is True
        assert len(paraphrase_res.hits) >= 1
        assert paraphrase_res.hits[0].source.id == doc_sla.source.id
        # Cross-user isolation: User B's document MUST NOT appear in User A's search!
        returned_source_ids = {hit.source.id for hit in paraphrase_res.hits}
        assert doc_b.source.id not in returned_source_ids

        # Verify User B only sees User B's document when include_system=False.
        user_b_res = await search_svc.search(
            "perimeter firewall reliability",
            actor_user_id=uid_b,
            include_system=False,
            limit=5,
        )
        assert {hit.source.id for hit in user_b_res.hits} == {doc_b.source.id}

        # 5. Tampered payload in Qdrant (falsified owner_id=uid_a on User B's segment ID)
        # Spoofed payload (falsified owner_id=uid_a on User B's segment ID)
        # MUST still be blocked by PostgreSQL authoritative reauthorization!
        spoof_target = doc_b.segments[0]
        spoof_emb = await embed_provider.embed(EmbeddingRequest(texts=("aurora firewall",)))
        spoof_vec = spoof_emb.vectors[0]
        await qdrant_index.upsert_points(
            collection_name,
            [
                VectorPoint(
                    point_id=spoof_target.id,
                    vector=spoof_vec,
                    payload={
                        "segment_id": str(spoof_target.id),
                        "source_id": str(doc_b.source.id),
                        "scope": "user",
                        "owner_id": str(uid_a),  # Spoofed ownership in Qdrant!
                    },
                )
            ],
            expected_dimensions=embed_provider.dimensions,
        )
        spoof_res = await search_svc.search(
            "aurora firewall",
            actor_user_id=uid_a,
            include_system=False,
            limit=5,
        )
        assert all(hit.source.id != doc_b.source.id for hit in spoof_res.hits)

        # 6. Archiving doc_sla enqueues Qdrant deletion and removes points from live Qdrant.
        ks.archive_source(
            doc_sla.source.id,
            actor_user_id=uid_a,
        )
        while await worker.run_once() > 0:
            pass

        after_archive = await search_svc.search(
            "perimeter firewall reliability",
            actor_user_id=uid_a,
            include_system=False,
            limit=5,
        )
        assert all(hit.source.id != doc_sla.source.id for hit in after_archive.hits)
        # Also confirm raw Qdrant no longer holds doc_sla segment points.
        raw_hits = await qdrant_index.search(
            collection_name,
            query_vector=spoof_vec,
            search_filter=SemanticSearchFilter(
                actor_user_id=uid_a,
                include_system=False,
                source_id=doc_sla.source.id,
            ),
            limit=5,
        )
        assert len(raw_hits) == 0

        # Also validate DeterministicMockEmbeddingProvider works against live Qdrant.
        mock_emb = DeterministicMockEmbeddingProvider(dimensions=32)
        mock_col = build_qdrant_collection_name(
            prefix=collection_prefix,
            model_id=mock_emb.model_id,
            dimensions=32,
        )
        await qdrant_index.ensure_collection(mock_col, vector_size=32, distance="Cosine")
        mvec_resp = await mock_emb.embed(
            EmbeddingRequest(texts=("exact smoke text",), dimensions=32)
        )
        mvec = mvec_resp.vectors[0]
        await qdrant_index.upsert_points(
            mock_col,
            [
                VectorPoint(
                    point_id=uuid.uuid4(),
                    vector=mvec,
                    payload={"scope": "system"},
                )
            ],
            expected_dimensions=32,
        )
        await qdrant_index._request("DELETE", f"/collections/{mock_col}")
        await mock_emb.aclose()
    finally:
        with contextlib.suppress(Exception):
            await qdrant_index._request("DELETE", f"/collections/{collection_name}")
        await qdrant_index.aclose()
        await embed_provider.aclose()
        _cleanup_postgres_users(engine, created_uids)
        manager.dispose()


def test_qdrant_live_hybrid_turn_and_unavailable_degradation(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    """Verify FastAPI /health live Qdrant probe, hybrid turn grounding, and safe degradation."""
    import asyncio

    qdrant_url = asyncio.run(_require_live_qdrant())
    tag = uuid.uuid4().hex[:8]
    collection_prefix = f"m6_turn_{tag}"
    embed_provider = _ConceptClusterEmbeddingProvider()
    collection_name = build_qdrant_collection_name(
        prefix=collection_prefix,
        model_id=embed_provider.model_id,
        dimensions=embed_provider.dimensions,
    )
    created_uids: list[uuid.UUID] = []
    recorded_configs: list[GenerationConfig] = []

    def _response_factory(req: InferenceRequest) -> str:
        recorded_configs.append(req.config)
        return "Synthesized response grounded in Qdrant + PostgreSQL evidence."

    mock_llm = MockInferenceProvider(response_factory=_response_factory)

    async def _run() -> None:
        qdrant_idx = QdrantSemanticIndex(base_url=qdrant_url, timeout_seconds=5.0)
        app_settings = Settings(
            _env_file=None,
            app_name="Nexa-AI-M6-LiveQdrant",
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
            rate_limit_turns_requests=100,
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
                # 1. Verify /api/v1/health reports live PostgreSQL & live Qdrant healthy.
                health = await client.get("/api/v1/health")
                assert health.status_code == 200, health.text
                comps = {c["name"]: c for c in health.json()["components"]}
                assert comps["postgresql"]["state"] == "healthy"
                assert comps["qdrant"]["state"] == "healthy"

                # Register user.
                reg = await client.post(
                    "/api/v1/auth/register",
                    json={
                        "email": f"m6_turn_{tag}@example.com",
                        "display_name": "M6 Hybrid User",
                        "password": "M6-Strong-Password-2026!",
                    },
                )
                assert reg.status_code == 201, reg.text
                uid = uuid.UUID(reg.json()["user"]["id"])
                created_uids.append(uid)
                hdr = {"Authorization": f"Bearer {reg.json()['access_token']}"}

                # Seed structured entity + fact + rule via KnowledgeAcquisitionService.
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
                acq = KnowledgeAcquisitionService(uow_factory, indexing_policy=policy)
                acq.ingest_structured(
                    StructuredBundleInput(
                        title=f"Edge SLA Ledger {tag}",
                        entities=(
                            EntityDraft(
                                slug="aurora-gateway",
                                name="Aurora Gateway",
                                entity_type="service",
                            ),
                        ),
                        relations=(
                            RelationDraft(
                                slug="uptime-target",
                                name="Uptime Target",
                                is_functional=True,
                            ),
                        ),
                        facts=(
                            FactDraft(
                                subject_slug="aurora-gateway",
                                relation_slug="uptime-target",
                                object_value="99.95%",
                                object_datatype="string",
                                verification_status="verified",
                                confidence=0.98,
                                excerpt="Aurora Gateway verified regional uptime target is 99.95%.",
                                locator="sla-row-1",
                            ),
                        ),
                    ),
                    scope="user",
                    actor_user_id=uid,
                )
                doc_res = acq.ingest_document(
                    DocumentIngestionInput(
                        title=f"Aurora Gateway Runbook {tag}",
                        format="markdown",
                        content=(
                            "# Failover Architecture\n\n"
                            "Aurora Gateway handles perimeter failover with 99.95% SLA reliability."
                        ),
                    ),
                    scope="user",
                    actor_user_id=uid,
                )
                worker = SemanticIndexWorker(
                    uow_factory=uow_factory,
                    embedding_provider=embed_provider,
                    qdrant_index=qdrant_idx,
                )
                while await worker.run_once() > 0:
                    pass

                conv_resp = await client.post(
                    "/api/v1/conversations",
                    headers=hdr,
                    json={"title": "M6 Hybrid Chat", "metadata": {"unified_assistant": True}},
                )
                assert conv_resp.status_code == 201, conv_resp.text
                conv_id = conv_resp.json()["id"]

                # Ask paraphrased question lacking "aurora-gateway" keyword ->
                # Qdrant matches runbook -> links Aurora Gateway fact!
                turn_resp = await client.post(
                    f"/api/v1/conversations/{conv_id}/turns",
                    headers=hdr,
                    json={"content": "What is our perimeter firewall reliability commitment?"},
                )
                assert turn_resp.status_code == 201, turn_resp.text
                kg = turn_resp.json()["assistant_message"]["metadata"]["knowledge_grounding"]
                assert kg["status"] == "grounded"
                assert kg["semantic_available"] is True
                assert kg["counts"]["semantic_hits"] >= 1
                assert kg["counts"]["verified_facts"] >= 1
                assert str(doc_res.source.id) in kg["source_ids"]
                sys_inst = recorded_configs[-1].system_instruction or ""
                assert "semantic_match" in sys_inst
                assert "NOT verified fact" in sys_inst
                assert "Aurora Gateway (aurora-gateway) --[uptime-target]--> 99.95%" in sys_inst

                # 2. Simulate Qdrant outage -> safe degradation (semantic_available=False).
                bad_qdrant = QdrantSemanticIndex(
                    base_url="http://127.0.0.1:59999",
                    timeout_seconds=0.5,
                )
                app.state.qdrant_index = bad_qdrant
                degraded_turn = await client.post(
                    f"/api/v1/conversations/{conv_id}/turns",
                    headers=hdr,
                    json={"content": "What is Aurora Gateway uptime target?"},
                )
                await bad_qdrant.aclose()
                assert degraded_turn.status_code == 201, degraded_turn.text
                deg_body = degraded_turn.json()
                deg_kg = deg_body["assistant_message"]["metadata"]["knowledge_grounding"]
                assert deg_kg["semantic_available"] is False
                assert deg_kg["semantic_degraded_reason"] == "unavailable"
                assert deg_kg["counts"]["verified_facts"] >= 1
        finally:
            with contextlib.suppress(Exception):
                await qdrant_idx._request("DELETE", f"/collections/{collection_name}")
            await qdrant_idx.aclose()
            await embed_provider.aclose()
            mgr = create_database_manager(live_postgres_settings)
            _cleanup_postgres_users(mgr.get_engine(), created_uids)
            mgr.dispose()

    asyncio.run(_run())
