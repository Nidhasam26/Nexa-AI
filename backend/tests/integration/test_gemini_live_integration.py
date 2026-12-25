"""Live Google Gemini inference and embedding integration tests (credential-gated).

These tests execute REAL HTTP requests against Google Gemini REST endpoints
(``generateContent``, ``streamGenerateContent?alt=sse``, ``batchEmbedContents``)
ONLY when genuine, non-placeholder ``NEXA_GEMINI_API_KEY`` credentials are present.
They NEVER mock or fabricate live Gemini success.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from alembic import command
from pydantic import SecretStr

from nexa_ai.core.config import Settings, get_settings
from nexa_ai.core.exceptions import ValidationError
from nexa_ai.core.migrations import build_alembic_config
from nexa_ai.inference.contracts import (
    GenerationConfig,
    InferenceMessage,
    InferenceRequest,
)
from nexa_ai.inference.errors import (
    InferenceAuthenticationError,
    InferenceTimeoutError,
)
from nexa_ai.inference.providers.gemini import (
    DEFAULT_GEMINI_MODEL,
    GeminiInferenceProvider,
)
from nexa_ai.knowledge.embeddings import (
    DEFAULT_GEMINI_EMBEDDING_MODEL,
    EmbeddingAuthenticationError,
    EmbeddingRequest,
    EmbeddingTimeoutError,
    GeminiEmbeddingProvider,
)
from nexa_ai.knowledge.qdrant import QdrantSemanticIndex, build_qdrant_collection_name

pytestmark = pytest.mark.integration

_PLACEHOLDER_MARKERS = (
    "change_me",
    "changeme",
    "replace_me",
    "replaceme",
    "placeholder",
    "your_api_key",
    "your-api-key",
    "dummy",
)


def _resolve_live_gemini_key() -> str:
    env_val = os.environ.get("NEXA_GEMINI_API_KEY", "").strip()
    if env_val and not any(m in env_val.lower() for m in _PLACEHOLDER_MARKERS):
        return env_val
    settings_key = get_settings().gemini_api_key
    raw = settings_key.get_secret_value().strip() if settings_key is not None else ""
    if raw and not any(m in raw.lower() for m in _PLACEHOLDER_MARKERS):
        return raw
    pytest.skip(
        "Live Gemini integration skipped: NEXA_GEMINI_API_KEY is not configured "
        "(missing external credentials; never mocked)."
    )


def _cosine_similarity(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


@pytest.mark.anyio
async def test_live_gemini_generate_and_stream() -> None:
    """Validate live Gemini non-streaming and SSE streaming generation."""
    api_key = _resolve_live_gemini_key()
    settings = get_settings()
    model = (
        settings.inference_default_model.strip()
        if settings.inference_default_model and settings.inference_default_model.strip()
        else DEFAULT_GEMINI_MODEL
    )
    provider = GeminiInferenceProvider(
        api_key=api_key,
        default_model=model,
        base_url=settings.gemini_base_url,
        timeout_seconds=min(30.0, settings.inference_timeout_seconds),
    )
    try:
        req = InferenceRequest(
            messages=(
                InferenceMessage(
                    role="user",
                    content="Reply concisely with the exact word READY_OK and nothing else.",
                ),
            ),
            config=GenerationConfig(
                model=model,
                temperature=0.0,
                max_output_tokens=32,
                system_instruction="You are a precise automated verification probe.",
            ),
        )
        resp = await provider.generate(req)
        assert resp.provider == "gemini"
        assert resp.model == model
        assert resp.content.strip()
        assert resp.finish_reason is not None

        deltas = [d async for d in provider.stream(req)]
        streamed_text = "".join(d.text for d in deltas)
        assert streamed_text.strip()
        assert any(d.finish_reason is not None for d in deltas)
    finally:
        await provider.aclose()


@pytest.mark.anyio
async def test_live_gemini_embeddings_semantic_equivalence() -> None:
    """Validate live Gemini embeddings distinguish paraphrased vs unrelated meaning."""
    api_key = _resolve_live_gemini_key()
    settings = get_settings()
    embed_model = (
        settings.embedding_model.strip()
        if settings.embedding_model and settings.embedding_model.strip()
        else DEFAULT_GEMINI_EMBEDDING_MODEL
    )
    dims = settings.embedding_dimensions
    provider = GeminiEmbeddingProvider(
        api_key=api_key,
        model_id=embed_model,
        dimensions=dims,
        base_url=settings.gemini_base_url,
        timeout_seconds=min(30.0, settings.inference_timeout_seconds),
    )
    try:
        doc_resp = await provider.embed(
            EmbeddingRequest(
                texts=(
                    "Aurora Edge Gateway maintains 99.95% regional uptime with automated failover.",
                    "Friday cafeteria catering menu serves grilled vegetables and pasta.",
                ),
                dimensions=dims,
                task_type="retrieval_document",
            )
        )
        query_resp = await provider.embed(
            EmbeddingRequest(
                texts=("What is the reliability SLA for our perimeter routing service?",),
                dimensions=dims,
                task_type="retrieval_query",
            )
        )
        assert len(doc_resp.vectors) == 2
        assert len(query_resp.vectors) == 1
        sim_relevant = _cosine_similarity(query_resp.vectors[0], doc_resp.vectors[0])
        sim_unrelated = _cosine_similarity(query_resp.vectors[0], doc_resp.vectors[1])
        assert sim_relevant > sim_unrelated
    finally:
        await provider.aclose()


@pytest.mark.anyio
async def test_live_gemini_multiturn_conversation() -> None:
    """Validate live Gemini multi-turn history handling (strictly key-gated)."""
    api_key = _resolve_live_gemini_key()
    settings = get_settings()
    model = (
        settings.inference_default_model.strip()
        if settings.inference_default_model and settings.inference_default_model.strip()
        else DEFAULT_GEMINI_MODEL
    )
    provider = GeminiInferenceProvider(
        api_key=api_key,
        default_model=model,
        base_url=settings.gemini_base_url,
        timeout_seconds=min(30.0, settings.inference_timeout_seconds),
    )
    try:
        req = InferenceRequest(
            messages=(
                InferenceMessage(role="user", content="Remember the project code: AURORA-742."),
                InferenceMessage(role="assistant", content="Understood, noted AURORA-742."),
                InferenceMessage(role="user", content="What project code did I just share?"),
            ),
            config=GenerationConfig(
                model=model,
                temperature=0.0,
                max_output_tokens=32,
                system_instruction="Answer concisely using exact codes from the conversation.",
            ),
        )
        resp = await provider.generate(req)
        assert "AURORA-742" in resp.content
    finally:
        await provider.aclose()


def _parse_sse_events(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    normalized = raw_text.replace("\r\n", "\n")
    for block in normalized.split("\n\n"):
        evt_name = ""
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                evt_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if not data_lines:
            continue
        try:
            parsed = json.loads("\n".join(data_lines))
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            if evt_name and "event" not in parsed:
                parsed["event"] = evt_name
            events.append(parsed)
    return events


async def _register_and_login(
    client: httpx.AsyncClient,
    *,
    email: str,
    password: str = "GeminiLiveAudit!2026",
) -> dict[str, str]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "display_name": email.split("@", 1)[0],
        },
    )
    assert reg.status_code == 201, reg.text
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def _require_live_qdrant_url() -> str:
    url = os.environ.get("NEXA_QDRANT_URL", "").strip() or (
        get_settings().qdrant_url or ""
    ).strip() or "http://127.0.0.1:6333"
    idx = QdrantSemanticIndex(base_url=url, timeout_seconds=3.0)
    try:
        ready = await idx.ready()
    finally:
        await idx.aclose()
    if not ready:
        pytest.skip(f"Live Qdrant unavailable at {url}.")
    return url


@pytest.mark.anyio
async def test_live_gemini_error_timeout_validation_and_stream_cancel(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify invalid-key auth mapping, secret redaction, timeouts, and stream cancel."""
    api_key = _resolve_live_gemini_key()
    settings = get_settings()
    model = (
        settings.inference_default_model.strip()
        if settings.inference_default_model and settings.inference_default_model.strip()
        else DEFAULT_GEMINI_MODEL
    )
    fake_key = "AIzaInvalidProbeKey00000000000000000000"

    # 1. Invalid key -> clean AuthenticationError with zero secret exposure
    bad_llm = GeminiInferenceProvider(
        api_key=fake_key,
        default_model=model,
        base_url=settings.gemini_base_url,
        timeout_seconds=15.0,
    )
    bad_embed = GeminiEmbeddingProvider(
        api_key=fake_key,
        model_id=DEFAULT_GEMINI_EMBEDDING_MODEL,
        dimensions=settings.embedding_dimensions,
        base_url=settings.gemini_base_url,
        timeout_seconds=15.0,
    )
    try:
        probe_req = InferenceRequest(
            messages=(InferenceMessage(role="user", content="Hello"),),
            config=GenerationConfig(model=model, temperature=0.0, max_output_tokens=16),
        )
        with pytest.raises(InferenceAuthenticationError) as llm_err:
            await bad_llm.generate(probe_req)
        assert fake_key not in str(llm_err.value)

        with pytest.raises(InferenceAuthenticationError) as stream_err:
            async for _ in bad_llm.stream(probe_req):
                pass
        assert fake_key not in str(stream_err.value)

        with pytest.raises(EmbeddingAuthenticationError) as emb_err:
            await bad_embed.embed(
                EmbeddingRequest(texts=("hello",), dimensions=settings.embedding_dimensions)
            )
        assert fake_key not in str(emb_err.value)
        assert fake_key not in caplog.text
    finally:
        await bad_llm.aclose()
        await bad_embed.aclose()

    # 2. Validation and ultra-short timeout handling against live endpoint
    with pytest.raises(ValidationError):
        EmbeddingRequest(texts=("   ",), dimensions=settings.embedding_dimensions)

    short_llm = GeminiInferenceProvider(
        api_key=api_key,
        default_model=model,
        base_url=settings.gemini_base_url,
        timeout_seconds=0.001,
    )
    short_embed = GeminiEmbeddingProvider(
        api_key=api_key,
        model_id=DEFAULT_GEMINI_EMBEDDING_MODEL,
        dimensions=settings.embedding_dimensions,
        base_url=settings.gemini_base_url,
        timeout_seconds=0.001,
    )
    try:
        with pytest.raises(InferenceTimeoutError):
            await short_llm.generate(
                InferenceRequest(
                    messages=(InferenceMessage(role="user", content="Hi"),),
                    config=GenerationConfig(model=model, max_output_tokens=16),
                )
            )
        with pytest.raises(EmbeddingTimeoutError):
            await short_embed.embed(
                EmbeddingRequest(texts=("timeout probe",), dimensions=settings.embedding_dimensions)
            )
    finally:
        await short_llm.aclose()
        await short_embed.aclose()

    # 3. Incremental multi-chunk streaming + mid-stream cancellation cleanup
    live_llm = GeminiInferenceProvider(
        api_key=api_key,
        default_model=model,
        base_url=settings.gemini_base_url,
        timeout_seconds=min(30.0, settings.inference_timeout_seconds),
    )
    try:
        long_req = InferenceRequest(
            messages=(
                InferenceMessage(
                    role="user",
                    content=(
                        "Write four distinct numbered sentences explaining "
                        "ACID database properties."
                    ),
                ),
            ),
            config=GenerationConfig(model=model, temperature=0.1, max_output_tokens=200),
        )
        stream_chunks: list[str] = []
        async for delta in live_llm.stream(long_req):
            if delta.text:
                stream_chunks.append(delta.text)
        assert len(stream_chunks) >= 2
        assert any(kw in "".join(stream_chunks).lower() for kw in ("atomicity", "durability"))

        # Mid-stream cancellation must stop cleanly on first delta
        async def _cancel_early() -> None:
            async for delta in live_llm.stream(long_req):
                if delta.text:
                    raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await _cancel_early()
    finally:
        await live_llm.aclose()


@pytest.mark.anyio
async def test_live_gemini_embeddings_qdrant_indexing_isolation_and_cleanup(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    """Verify real 768d Gemini embeddings -> Qdrant indexing -> isolation -> deletion cleanup."""
    api_key = _resolve_live_gemini_key()
    qdrant_url = await _require_live_qdrant_url()
    assert live_postgres_settings.database_url is not None
    command.upgrade(
        build_alembic_config(database_url=live_postgres_settings.database_url.get_secret_value()),
        "head",
    )

    async with httpx.AsyncClient(base_url=qdrant_url, timeout=5.0) as qclient:
        col_resp = await qclient.get("/collections")
        assert col_resp.status_code == 200
        collections_before = [
            c["name"] for c in col_resp.json().get("result", {}).get("collections", [])
        ]

    settings = live_postgres_settings.model_copy(
        update={
            "env": "testing",
            "inference_provider": "gemini",
            "inference_default_model": DEFAULT_GEMINI_MODEL,
            "embedding_provider": "gemini",
            "embedding_model": DEFAULT_GEMINI_EMBEDDING_MODEL,
            "embedding_dimensions": 768,
            "gemini_api_key": SecretStr(api_key),
            "qdrant_url": qdrant_url,
            "knowledge_grounding_enabled": True,
            "rate_limit_enabled": False,
            "research_enabled": False,
        }
    )

    tag = uuid.uuid4().hex[:8]
    async with open_integration_app(settings=settings) as (app, client):
        headers_a = await _register_and_login(client, email=f"qdrant_gem_a_{tag}@example.com")
        headers_b = await _register_and_login(client, email=f"qdrant_gem_b_{tag}@example.com")

        doc_a1 = await client.post(
            "/api/v1/knowledge/acquire/document",
            headers=headers_a,
            json={
                "title": f"Polaris Regional Failover Runbook {tag}",
                "format": "markdown",
                "content": (
                    "# Polaris Regional Continuity\n\n"
                    f"Subsystem Polaris-{tag} executes automated cross-region database failover "
                    "within 30 seconds under heavy load."
                ),
            },
        )
        assert doc_a1.status_code == 201, doc_a1.text
        src_a1 = doc_a1.json()["source"]["id"]

        doc_a2 = await client.post(
            "/api/v1/knowledge/acquire/document",
            headers=headers_a,
            json={
                "title": f"Polaris Snapshot Retention {tag}",
                "format": "markdown",
                "content": (
                    f"# Polaris Backup Retention {tag}\n\n"
                    "Encrypted daily immutable snapshots are retained for 90 days."
                ),
            },
        )
        assert doc_a2.status_code == 201, doc_a2.text
        src_a2 = doc_a2.json()["source"]["id"]

        doc_b = await client.post(
            "/api/v1/knowledge/acquire/document",
            headers=headers_b,
            json={
                "title": f"Private Tenant B Spec {tag}",
                "format": "markdown",
                "content": (
                    f"TenantB-{tag} secret regional recovery key runs on isolated hardware."
                ),
            },
        )
        assert doc_b.status_code == 201, doc_b.text
        src_b = doc_b.json()["source"]["id"]

        worker = app.state.semantic_worker
        assert worker is not None

        # Drain outbox using real Gemini 768d embeddings into Qdrant
        hits_a: list[dict[str, Any]] = []
        for _ in range(8):
            await worker.run_once()
            sr = await client.post(
                "/api/v1/knowledge/search/semantic",
                headers=headers_a,
                json={
                    "query": f"cross-region continuity failover window for Polaris-{tag}",
                    "limit": 5,
                },
            )
            assert sr.status_code == 200, sr.text
            hits_a = sr.json()["hits"]
            if any(h["source"]["id"] == src_a1 for h in hits_a):
                break
            await asyncio.sleep(0.25)

        assert any(h["source"]["id"] == src_a1 for h in hits_a)
        assert all(h["source"]["id"] != src_b for h in hits_a)

        # User B isolation: cannot retrieve User A's indexed Gemini vectors
        sr_b = await client.post(
            "/api/v1/knowledge/search/semantic",
            headers=headers_b,
            json={"query": f"Polaris-{tag} cross-region failover", "limit": 5},
        )
        assert sr_b.status_code == 200, sr_b.text
        assert all(h["source"]["id"] not in {src_a1, src_a2} for h in sr_b.json()["hits"])

        # Existing collections preserved untouched; Gemini 768d collection created safely
        async with httpx.AsyncClient(base_url=qdrant_url, timeout=5.0) as qclient:
            after_col_resp = await qclient.get("/collections")
            assert after_col_resp.status_code == 200
            collections_after = [
                c["name"]
                for c in after_col_resp.json().get("result", {}).get("collections", [])
            ]
            expected_col = build_qdrant_collection_name(
                prefix=settings.qdrant_collection_prefix,
                model_id=DEFAULT_GEMINI_EMBEDDING_MODEL,
                dimensions=768,
            )
            assert expected_col in collections_after
            for existing_col in collections_before:
                assert existing_col in collections_after

        # Archival + deletion cleanup propagates cleanly to Qdrant
        arch = await client.post(
            f"/api/v1/knowledge/sources/{src_a1}/archive",
            headers=headers_a,
        )
        assert arch.status_code == 200
        d_a2 = await client.delete(f"/api/v1/knowledge/sources/{src_a2}", headers=headers_a)
        assert d_a2.status_code == 204
        d_b = await client.delete(f"/api/v1/knowledge/sources/{src_b}", headers=headers_b)
        assert d_b.status_code == 204

        for _ in range(6):
            await worker.run_once()
            after_del = await client.post(
                "/api/v1/knowledge/search/semantic",
                headers=headers_a,
                json={"query": f"Polaris-{tag} failover backup retention", "limit": 5},
            )
            assert after_del.status_code == 200
            rem = {h["source"]["id"] for h in after_del.json()["hits"]}
            if src_a1 not in rem and src_a2 not in rem:
                break
            await asyncio.sleep(0.25)

        after_del = await client.post(
            "/api/v1/knowledge/search/semantic",
            headers=headers_a,
            json={"query": f"Polaris-{tag} failover backup retention", "limit": 5},
        )
        assert after_del.status_code == 200
        rem_ids = {h["source"]["id"] for h in after_del.json()["hits"]}
        assert src_a1 not in rem_ids
        assert src_a2 not in rem_ids


@pytest.mark.anyio
async def test_live_gemini_e2e_unified_intelligence_scenarios(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    """Validate end-to-end unified intelligence with real Gemini LLM + Embeddings + Qdrant + PG."""
    api_key = _resolve_live_gemini_key()
    qdrant_url = await _require_live_qdrant_url()
    assert live_postgres_settings.database_url is not None
    command.upgrade(
        build_alembic_config(database_url=live_postgres_settings.database_url.get_secret_value()),
        "head",
    )

    settings = live_postgres_settings.model_copy(
        update={
            "env": "testing",
            "inference_provider": "gemini",
            "inference_default_model": DEFAULT_GEMINI_MODEL,
            "embedding_provider": "gemini",
            "embedding_model": DEFAULT_GEMINI_EMBEDDING_MODEL,
            "embedding_dimensions": 768,
            "gemini_api_key": SecretStr(api_key),
            "qdrant_url": qdrant_url,
            "knowledge_grounding_enabled": True,
            "rate_limit_enabled": False,
            "research_enabled": False,
        }
    )

    tag = uuid.uuid4().hex[:8]
    async with open_integration_app(settings=settings) as (app, client):
        headers = await _register_and_login(client, email=f"e2e_gemini_{tag}@example.com")

        # Source 1: Graph chain + tier + functional conflict
        b1 = await client.post(
            "/api/v1/knowledge/acquire/json-bundle",
            headers=headers,
            json={
                "title": f"Aurora Topology & Conflict {tag}",
                "raw_json": json.dumps(
                    {
                        "entities": [
                            {
                                "slug": "aurora-edge",
                                "name": "aurora-edge",
                                "entity_type": "service",
                            },
                            {
                                "slug": "aurora-pg-cluster",
                                "name": "aurora-pg-cluster",
                                "entity_type": "database",
                            },
                            {
                                "slug": "eu-central-1",
                                "name": "eu-central-1",
                                "entity_type": "region",
                            },
                            {
                                "slug": "tier-critical",
                                "name": "tier-critical",
                                "entity_type": "tier",
                            },
                        ],
                        "relations": [
                            {"slug": "uses-store", "name": "uses store"},
                            {"slug": "hosted-in", "name": "hosted in"},
                            {"slug": "assigned-tier", "name": "assigned tier"},
                            {"slug": "requires-audit", "name": "requires audit"},
                            {
                                "slug": "has-latency-budget",
                                "name": "has latency budget",
                                "is_functional": True,
                            },
                        ],
                        "facts": [
                            {
                                "subject_slug": "aurora-edge",
                                "relation_slug": "uses-store",
                                "object_slug": "aurora-pg-cluster",
                                "verification_status": "verified",
                                "excerpt": "aurora-edge stores primary state in aurora-pg-cluster.",
                            },
                            {
                                "subject_slug": "aurora-pg-cluster",
                                "relation_slug": "hosted-in",
                                "object_slug": "eu-central-1",
                                "verification_status": "verified",
                                "excerpt": "aurora-pg-cluster runs in region eu-central-1.",
                            },
                            {
                                "subject_slug": "aurora-edge",
                                "relation_slug": "assigned-tier",
                                "object_slug": "tier-critical",
                                "verification_status": "verified",
                                "excerpt": "aurora-edge is assigned to tier-critical.",
                            },
                            {
                                "subject_slug": "aurora-edge",
                                "relation_slug": "has-latency-budget",
                                "object_value": "25ms",
                                "object_datatype": "string",
                                "verification_status": "verified",
                                "excerpt": "SLO spec A sets aurora-edge latency budget to 25ms.",
                            },
                            {
                                "subject_slug": "aurora-edge",
                                "relation_slug": "has-latency-budget",
                                "object_value": "90ms",
                                "object_datatype": "string",
                                "verification_status": "verified",
                                "excerpt": "SLO spec B sets aurora-edge latency budget to 90ms.",
                            },
                        ],
                    }
                ),
            },
        )
        assert b1.status_code == 201, b1.text

        # Source 2: Multi-source ownership fact
        b2 = await client.post(
            "/api/v1/knowledge/acquire/json-bundle",
            headers=headers,
            json={
                "title": f"Aurora Ownership Registry {tag}",
                "raw_json": json.dumps(
                    {
                        "entities": [
                            {
                                "slug": "aurora-edge",
                                "name": "aurora-edge",
                                "entity_type": "service",
                            },
                            {
                                "slug": "platform-core",
                                "name": "Platform Core",
                                "entity_type": "team",
                            },
                        ],
                        "relations": [{"slug": "owned-by", "name": "owned by"}],
                        "facts": [
                            {
                                "subject_slug": "aurora-edge",
                                "relation_slug": "owned-by",
                                "object_slug": "platform-core",
                                "verification_status": "verified",
                                "excerpt": "aurora-edge is maintained by Platform Core.",
                            }
                        ],
                    }
                ),
            },
        )
        assert b2.status_code == 201, b2.text

        # Deterministic Rule: assigned-tier tier-critical => requires-audit soc2-strict
        rule_r = await client.post(
            "/api/v1/knowledge/rules",
            headers=headers,
            json={
                "slug": f"critical-audit-rule-{tag}",
                "name": "Critical Tier Audit Policy",
                "condition": {
                    "node_type": "fact_pattern",
                    "subject": {"kind": "var", "name": "?svc"},
                    "relation_slug": "assigned-tier",
                    "object": {"kind": "entity_ref", "entity_slug": "tier-critical"},
                },
                "conclusions": [
                    {
                        "conclusion_type": "assert_fact",
                        "subject": {"kind": "var", "name": "?svc"},
                        "relation_slug": "requires-audit",
                        "object": {"kind": "literal", "value": "soc2-strict", "datatype": "string"},
                        "confidence_mode": "min_premise",
                        "confidence_value": 0.95,
                    }
                ],
                "priority": 100,
                "is_enabled": True,
            },
        )
        assert rule_r.status_code == 201, rule_r.text

        # Source 3: Document indexed in Qdrant with live Gemini embeddings
        doc_orion = await client.post(
            "/api/v1/knowledge/acquire/document",
            headers=headers,
            json={
                "title": f"Orion Failover Architecture {tag}",
                "format": "markdown",
                "content": (
                    f"# Orion-{tag} Continuity Spec\n\n"
                    f"Subsystem Orion-{tag} executes automated multi-zone active-active recovery "
                    "within 45 seconds without human intervention."
                ),
            },
        )
        assert doc_orion.status_code == 201, doc_orion.text
        orion_src_id = doc_orion.json()["source"]["id"]

        worker = app.state.semantic_worker
        assert worker is not None
        for _ in range(8):
            await worker.run_once()
            probe = await client.post(
                "/api/v1/knowledge/search/semantic",
                headers=headers,
                json={"query": f"Orion-{tag} disaster recovery duration", "limit": 3},
            )
            assert probe.status_code == 200
            if any(h["source"]["id"] == orion_src_id for h in probe.json()["hits"]):
                break
            await asyncio.sleep(0.25)

        conv_r = await client.post(
            "/api/v1/conversations",
            headers=headers,
            json={
                "title": "Live Gemini Intelligence Validation",
                "metadata": {"unified_assistant": True},
            },
        )
        assert conv_r.status_code == 201
        conv_id = conv_r.json()["id"]

        # 1. Direct facts + multi-source + graph traversal
        t1 = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers,
            json={
                "content": (
                    "For aurora-edge, which database stores its data, in what region is that "
                    "cluster hosted, and which team owns aurora-edge?"
                )
            },
        )
        assert t1.status_code == 201, t1.text
        t1_body = t1.json()
        t1_meta = t1_body["assistant_message"]["metadata"]
        t1_txt = t1_body["assistant_message"]["content"].lower()
        assert t1_meta["knowledge_grounding"]["status"] == "grounded"
        assert len(t1_meta["knowledge_grounding"]["source_ids"]) >= 2
        assert "eu-central-1" in t1_txt
        assert "platform core" in t1_txt

        # 2. Deterministic rule inference + combined facts
        t2 = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers,
            json={
                "content": (
                    "Evaluate applicable knowledge rules for aurora-edge and "
                    "explain the required audit status."
                )
            },
        )
        assert t2.status_code == 201, t2.text
        t2_body = t2.json()
        t2_meta = t2_body["assistant_message"]["metadata"]
        assert t2_meta["knowledge_grounding"]["counts"]["derived_facts"] >= 1
        assert "soc2-strict" in t2_body["assistant_message"]["content"].lower()

        # 3. Live semantic document retrieval via Qdrant (paraphrase query)
        t3 = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers,
            json={"content": f"What is Orion-{tag}'s disaster recovery benchmark duration?"},
        )
        assert t3.status_code == 201, t3.text
        t3_body = t3.json()
        t3_meta = t3_body["assistant_message"]["metadata"]
        assert t3_meta["knowledge_grounding"]["counts"]["semantic_hits"] >= 1
        assert "45" in t3_body["assistant_message"]["content"]

        # 4. Conflicting facts disclosure
        t4 = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers,
            json={"content": "What is the latency budget for aurora-edge?"},
        )
        assert t4.status_code == 201, t4.text
        t4_body = t4.json()
        t4_meta = t4_body["assistant_message"]["metadata"]
        t4_txt = t4_body["assistant_message"]["content"].lower()
        assert t4_meta["knowledge_grounding"]["counts"]["conflicts"] >= 1
        assert "25" in t4_txt and "90" in t4_txt

        # 5. Missing / insufficient knowledge handling
        # Case A: User with unrelated KB facts does not fabricate missing Project Nebulon data
        t5_a = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers,
            json={
                "content": (
                    "What is the cafeteria lunch menu for confidential "
                    f"Project Nebulon-{tag}?"
                )
            },
        )
        assert t5_a.status_code == 201, t5_a.text
        t5_a_txt = t5_a.json()["assistant_message"]["content"].lower()
        assert not any(
            food in t5_a_txt for food in ("pizza", "salad", "pasta", "sandwich", "burger")
        ), t5_a_txt

        # Case B: Fresh user with empty KB receives empty grounding + honest missing-info response
        headers_c = await _register_and_login(client, email=f"e2e_empty_{tag}@example.com")
        conv_missing_r = await client.post(
            "/api/v1/conversations",
            headers=headers_c,
            json={
                "title": "Missing Knowledge Check",
                "metadata": {"unified_assistant": True},
            },
        )
        assert conv_missing_r.status_code == 201
        conv_missing_id = conv_missing_r.json()["id"]

        t5 = await client.post(
            f"/api/v1/conversations/{conv_missing_id}/turns",
            headers=headers_c,
            json={
                "content": (
                    "What is the cafeteria lunch menu for confidential "
                    f"Project Nebulon-{tag}?"
                )
            },
        )
        assert t5.status_code == 201, t5.text
        t5_body = t5.json()
        t5_meta = t5_body["assistant_message"]["metadata"]
        t5_txt = t5_body["assistant_message"]["content"].lower()
        assert t5_meta["knowledge_grounding"]["counts"]["verified_facts"] == 0, t5_meta
        assert t5_meta["knowledge_grounding"]["counts"]["derived_facts"] == 0, t5_meta
        assert not any(
            food in t5_txt for food in ("pizza", "salad", "pasta", "sandwich", "burger")
        ), t5_txt
        assert any(
            phrase in t5_txt
            for phrase in (
                "do not have",
                "don't have",
                "no information",
                "not available",
                "insufficient",
                "cannot find",
                "can't find",
                "no knowledge",
                "no record",
                "not contain",
                "does not contain",
                "doesn't contain",
                "not mention",
                "cannot answer",
                "can't answer",
                "unable to",
                "not specified",
                "no data",
                "unknown",
                "not found",
                "were found",
                "not matching",
                "no matching",
                "cannot confirm",
                "can't confirm",
                "not covered",
                "does not cover",
                "no verified",
                "not provided",
                "missing",
            )
        ), f"Unexpected insufficient-knowledge response: {t5_txt!r}"

        # 6. Multi-turn conversational follow-up via SSE streaming + persistence parity
        async with client.stream(
            "POST",
            f"/api/v1/conversations/{conv_id}/turns/stream",
            headers=headers,
            json={
                "content": (
                    "Wait, based on the earlier aurora-edge topology we discussed, "
                    "remind me in one sentence which team owns it."
                )
            },
        ) as sse_resp:
            assert sse_resp.status_code == 200
            raw_sse = (await sse_resp.aread()).decode("utf-8")
        events = _parse_sse_events(raw_sse)
        event_names = [e.get("event") for e in events]
        assert "turn.started" in event_names
        assert "turn.completed" in event_names
        completed = next(e for e in events if e.get("event") == "turn.completed")
        streamed_msg_id = completed["assistant_message"]["id"]
        assert "platform core" in completed["assistant_message"]["content"].lower()

        msgs_resp = await client.get(f"/api/v1/conversations/{conv_id}/messages", headers=headers)
        assert msgs_resp.status_code == 200
        msg_ids = [m["id"] for m in msgs_resp.json()["items"]]
        assert msg_ids.count(streamed_msg_id) == 1

        # 7. Controlled tool permissions remain strictly enforced
        calc_ok = await client.post(
            "/api/v1/tools/execute",
            headers=headers,
            json={"tool_name": "math.evaluate_expression", "arguments": {"expression": "15 * 3"}},
        )
        assert calc_ok.status_code == 200
        assert calc_ok.json()["data"]["formatted"] == "45"

        mem_denied = await client.post(
            "/api/v1/tools/execute",
            headers=headers,
            json={
                "tool_name": "memory.propose_save",
                "arguments": {
                    "category": "constraint",
                    "memory_key": f"perm_check_{tag}",
                    "content": "Must enforce approvals.",
                },
                "approved": False,
            },
        )
        assert mem_denied.status_code == 403

        # Cleanup document source outbox in Qdrant
        await client.delete(f"/api/v1/knowledge/sources/{orion_src_id}", headers=headers)
        for _ in range(4):
            if await worker.run_once() == 0:
                break
            await asyncio.sleep(0.2)
