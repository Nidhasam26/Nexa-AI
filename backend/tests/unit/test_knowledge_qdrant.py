"""Unit tests for Phase 4.0b-2b-1 embedding providers and Qdrant REST adapter."""

from __future__ import annotations

import json
import math
import uuid

import httpx
import pytest

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ValidationError
from nexa_ai.knowledge.embeddings import (
    MAX_EMBEDDING_TEXTS,
    DeterministicMockEmbeddingProvider,
    EmbeddingAuthenticationError,
    EmbeddingConfigurationError,
    EmbeddingRateLimitError,
    EmbeddingRequest,
    EmbeddingResponse,
    EmbeddingResponseError,
    EmbeddingTimeoutError,
    EmbeddingUnavailableError,
    GeminiEmbeddingProvider,
    create_embedding_provider,
)
from nexa_ai.knowledge.qdrant import (
    MAX_DELETE_POINTS,
    MAX_SEARCH_LIMIT,
    MAX_UPSERT_POINTS,
    QdrantSemanticIndex,
    SemanticIndexAuthError,
    SemanticIndexConfigError,
    SemanticIndexDimensionError,
    SemanticIndexTimeoutError,
    SemanticIndexUnavailableError,
    SemanticSearchFilter,
    VectorPoint,
    build_qdrant_collection_name,
    create_qdrant_semantic_index,
)

pytestmark = pytest.mark.unit


def test_embedding_request_and_response_validation() -> None:
    with pytest.raises(ValidationError):
        EmbeddingRequest(texts=())
    with pytest.raises(ValidationError):
        EmbeddingRequest(texts=("   ",))
    with pytest.raises(ValidationError):
        EmbeddingRequest(texts=("bad\x00text",))
    with pytest.raises(ValidationError):
        EmbeddingRequest(texts=("bad\ud800text",))
    with pytest.raises(ValidationError):
        EmbeddingRequest(texts=("ok",) * (MAX_EMBEDDING_TEXTS + 1))
    with pytest.raises(ValidationError):
        EmbeddingRequest(texts=("ok",), dimensions=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        EmbeddingRequest(texts=("ok",), dimensions=8)

    with pytest.raises(ValidationError):
        EmbeddingResponse(
            vectors=((0.1, float("nan")),),
            provider="mock",
            model="m",
            dimensions=16,
        )
    with pytest.raises(ValidationError):
        EmbeddingResponse(
            vectors=((0.1,) * 15,),
            provider="mock",
            model="m",
            dimensions=16,
        )


async def test_mock_embedding_provider_determinism_and_factory_guards() -> None:
    provider = DeterministicMockEmbeddingProvider(dimensions=32)
    req = EmbeddingRequest(texts=("alpha", "beta"))
    res1 = await provider.embed(req)
    res2 = await provider.embed(req)
    assert res1 == res2
    assert res1.dimensions == 32
    assert len(res1.vectors) == 2
    assert res1.vectors[0] != res1.vectors[1]
    assert math.isclose(sum(x * x for x in res1.vectors[0]), 1.0, rel_tol=1e-6)

    q_res = await provider.embed(
        EmbeddingRequest(texts=("alpha",), task_type="retrieval_query")
    )
    assert q_res.vectors[0] != res1.vectors[0]

    assert create_embedding_provider(Settings(embedding_provider="none")) is None
    with pytest.raises(EmbeddingConfigurationError):
        create_embedding_provider(Settings(env="production", embedding_provider="mock"))
    with pytest.raises(EmbeddingConfigurationError):
        create_embedding_provider(Settings(embedding_provider="gemini", gemini_api_key=None))


async def test_gemini_embedding_provider_with_mock_transport() -> None:
    captured_headers: dict[str, str] = {}
    captured_body: dict[str, object] = {}

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        captured_body.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "embeddings": [
                    {"values": [0.1] * 16},
                    {"values": [0.2] * 16},
                ]
            },
        )

    provider = GeminiEmbeddingProvider(
        api_key="test-gem-key",
        dimensions=16,
        transport=httpx.MockTransport(_ok_handler),
    )
    res = await provider.embed(EmbeddingRequest(texts=("doc one", "doc two")))
    await provider.aclose()
    assert res.provider == "gemini"
    assert res.dimensions == 16
    assert len(res.vectors) == 2
    assert captured_headers.get("x-goog-api-key") == "test-gem-key"
    assert len(captured_body["requests"]) == 2  # type: ignore[arg-type]

    for status, exc_cls in (
        (401, EmbeddingAuthenticationError),
        (429, EmbeddingRateLimitError),
        (503, EmbeddingUnavailableError),
        (400, EmbeddingResponseError),
    ):
        err_provider = GeminiEmbeddingProvider(
            api_key="k",
            dimensions=16,
            transport=httpx.MockTransport(lambda _req, s=status: httpx.Response(s)),
        )
        with pytest.raises(exc_cls):
            await err_provider.embed(EmbeddingRequest(texts=("x",)))
        await err_provider.aclose()

    bad_key_provider = GeminiEmbeddingProvider(
        api_key="secret-embed-key",
        dimensions=16,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                400,
                json={
                    "error": {
                        "code": 400,
                        "message": "API key not valid. Please pass a valid API key.",
                        "details": [{"reason": "API_KEY_INVALID"}],
                    }
                },
            )
        ),
    )
    with pytest.raises(EmbeddingAuthenticationError) as emb_auth_err:
        await bad_key_provider.embed(EmbeddingRequest(texts=("x",)))
    assert "secret-embed-key" not in str(emb_auth_err.value)
    assert emb_auth_err.value.__cause__ is None
    await bad_key_provider.aclose()

    redir_provider = GeminiEmbeddingProvider(
        api_key="secret-embed-key",
        dimensions=16,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(302, headers={"location": "https://evil.example/leak"})
        ),
    )
    with pytest.raises(EmbeddingResponseError):
        await redir_provider.embed(EmbeddingRequest(texts=("x",)))
    assert "secret-embed-key" not in repr(redir_provider)
    await redir_provider.aclose()

    def _timeout_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    to_provider = GeminiEmbeddingProvider(
        api_key="k",
        dimensions=16,
        transport=httpx.MockTransport(_timeout_handler),
    )
    with pytest.raises(EmbeddingTimeoutError):
        await to_provider.embed(EmbeddingRequest(texts=("x",)))
    await to_provider.aclose()

    bad_dim_provider = GeminiEmbeddingProvider(
        api_key="k",
        dimensions=16,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, json={"embeddings": [{"values": [0.1] * 15}]})
        ),
    )
    with pytest.raises(EmbeddingResponseError):
        await bad_dim_provider.embed(EmbeddingRequest(texts=("x",)))
    await bad_dim_provider.aclose()


def test_collection_naming_and_search_filter() -> None:
    name = build_qdrant_collection_name(
        prefix="nexa_segments",
        model_id="gemini-embedding-001",
        dimensions=768,
    )
    assert name == "nexa_segments_gemini_embedding_001_768d"

    long_name = build_qdrant_collection_name(
        prefix="nexa_segments",
        model_id="m" * 128,
        dimensions=1536,
    )
    assert len(long_name) <= 128
    assert long_name.endswith("_1536d")

    with pytest.raises(SemanticIndexConfigError):
        build_qdrant_collection_name(prefix="Invalid-Prefix", model_id="m", dimensions=16)

    uid = uuid.uuid4()
    user_filter = SemanticSearchFilter(actor_user_id=uid).to_qdrant_filter()
    assert len(user_filter["should"]) == 2
    anon_filter = SemanticSearchFilter(actor_user_id=None).to_qdrant_filter()
    assert anon_filter == {"should": [{"key": "scope", "match": {"value": "system"}}]}
    with pytest.raises(ValidationError):
        SemanticSearchFilter(actor_user_id=None, include_system=False)


async def test_qdrant_semantic_index_operations_and_error_handling() -> None:
    assert create_qdrant_semantic_index(Settings(qdrant_url=None)) is None

    calls: list[tuple[str, str]] = []
    collection_exists = False
    p1 = uuid.uuid4()

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal collection_exists
        calls.append((request.method, request.url.path))
        assert request.headers.get("api-key") == "qdrant-secret"
        if request.url.path == "/readyz":
            return httpx.Response(200, text="all shards are ready")
        if request.url.path == "/collections/col_16d" and request.method == "GET":
            if not collection_exists:
                return httpx.Response(404, json={"status": "error"})
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "result": {
                        "config": {"params": {"vectors": {"size": 16, "distance": "Cosine"}}}
                    },
                },
            )
        if request.url.path == "/collections/col_16d" and request.method == "PUT":
            collection_exists = True
            return httpx.Response(200, json={"status": "ok", "result": True})
        if request.url.path == "/collections/col_16d/points" and request.method == "PUT":
            return httpx.Response(200, json={"status": "ok", "result": {"status": "completed"}})
        if request.url.path == "/collections/col_16d/points/search" and request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "result": [
                        {
                            "id": str(p1),
                            "score": 0.91,
                            "payload": {"scope": "user", "owner_id": str(p1)},
                        }
                    ],
                },
            )
        if request.url.path == "/collections/col_16d/points/delete" and request.method == "POST":
            return httpx.Response(200, json={"status": "ok", "result": {"status": "completed"}})
        return httpx.Response(404)

    idx = QdrantSemanticIndex(
        base_url="http://127.0.0.1:6333",
        api_key="qdrant-secret",
        transport=httpx.MockTransport(_handler),
    )
    assert await idx.ready() is True
    await idx.ensure_collection("col_16d", vector_size=16, distance="Cosine")
    await idx.ensure_collection("col_16d", vector_size=16, distance="Cosine")
    await idx.upsert_points(
        "col_16d",
        [VectorPoint(point_id=p1, vector=(0.1,) * 16, payload={"scope": "system"})],
        expected_dimensions=16,
    )
    hits = await idx.search(
        "col_16d",
        query_vector=[0.1] * 16,
        search_filter=SemanticSearchFilter(actor_user_id=p1),
        limit=5,
    )
    assert len(hits) == 1
    assert hits[0].point_id == p1
    assert math.isclose(hits[0].score, 0.91)
    await idx.delete_points("col_16d", [p1, p1])
    await idx.aclose()

    # Dimension mismatch on existing collection raises SemanticIndexDimensionError.
    mismatch_idx = QdrantSemanticIndex(
        base_url="http://127.0.0.1:6333",
        api_key="qdrant-secret",
        transport=httpx.MockTransport(_handler),
    )
    with pytest.raises(SemanticIndexDimensionError):
        await mismatch_idx.ensure_collection("col_16d", vector_size=32, distance="Cosine")
    await mismatch_idx.aclose()

    # Batch limits and error mapping.
    with pytest.raises(ValidationError):
        await idx.upsert_points(
            "col_16d",
            [
                VectorPoint(point_id=uuid.uuid4(), vector=(0.1,) * 16)
                for _ in range(MAX_UPSERT_POINTS + 1)
            ],
            expected_dimensions=16,
        )
    with pytest.raises(ValidationError):
        await idx.delete_points("col_16d", [uuid.uuid4() for _ in range(MAX_DELETE_POINTS + 1)])
    with pytest.raises(ValidationError):
        await idx.search(
            "col_16d",
            query_vector=[0.1] * 16,
            search_filter=SemanticSearchFilter(),
            limit=MAX_SEARCH_LIMIT + 1,
        )

    auth_err_idx = QdrantSemanticIndex(
        base_url="http://127.0.0.1:6333",
        transport=httpx.MockTransport(lambda _r: httpx.Response(401)),
    )
    with pytest.raises(SemanticIndexAuthError):
        await auth_err_idx.ensure_collection("col_16d", vector_size=16)
    assert await auth_err_idx.ready() is False
    await auth_err_idx.aclose()

    unavail_idx = QdrantSemanticIndex(
        base_url="http://127.0.0.1:6333",
        transport=httpx.MockTransport(lambda _r: httpx.Response(503)),
    )
    with pytest.raises(SemanticIndexUnavailableError):
        await unavail_idx.ensure_collection("col_16d", vector_size=16)
    await unavail_idx.aclose()

    def _timeout(_r: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    to_idx = QdrantSemanticIndex(
        base_url="http://127.0.0.1:6333",
        api_key="SuperSecretQdrantKeyDoNotLeak_1234567890",
        transport=httpx.MockTransport(_timeout),
    )
    with pytest.raises(SemanticIndexTimeoutError) as to_exc:
        await to_idx.search(
            "col_16d",
            query_vector=[0.1] * 16,
            search_filter=SemanticSearchFilter(),
        )
    assert "SuperSecretQdrantKeyDoNotLeak" not in str(to_exc.value)
    await to_idx.aclose()

    from pydantic import SecretStr

    cfg_idx = create_qdrant_semantic_index(
        Settings(
            _env_file=None,
            qdrant_url="http://127.0.0.1:6333",
            qdrant_api_key=SecretStr("ConfiguredQdrantSecretKey_9876543210"),
        )
    )
    assert cfg_idx is not None
    assert cfg_idx._client.headers.get("api-key") == "ConfiguredQdrantSecretKey_9876543210"
    await cfg_idx.aclose()
