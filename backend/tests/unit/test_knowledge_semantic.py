"""Unit tests for Phase 4.0b-2b SemanticIndexWorker, SemanticSearchService, and reindex."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Generator, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from types import MappingProxyType
from typing import Any

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from nexa_ai.core.exceptions import ConflictError, ValidationError
from nexa_ai.core.orm import Base, utc_now
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.acquisition import (
    DocumentIngestionInput,
    KnowledgeAcquisitionService,
    SemanticIndexingPolicy,
)
from nexa_ai.knowledge.contracts import KnowledgeScope
from nexa_ai.knowledge.embeddings import (
    DeterministicMockEmbeddingProvider,
    EmbeddingConfigurationError,
    EmbeddingProvider,
    EmbeddingRequest,
    EmbeddingResponse,
)
from nexa_ai.knowledge.models import (  # noqa: F401
    KnowledgeDocumentSegment,
    KnowledgeEntity,
    KnowledgeFact,
    KnowledgeFactEvidence,
    KnowledgeRelation,
    KnowledgeSemanticOutbox,
    KnowledgeSource,
)
from nexa_ai.knowledge.qdrant import (
    SemanticIndex,
    SemanticIndexAuthError,
    SemanticIndexResponseError,
    SemanticIndexUnavailableError,
    SemanticSearchFilter,
    VectorDistance,
    VectorPoint,
    VectorSearchHit,
)
from nexa_ai.knowledge.repositories import (
    KnowledgeSemanticOutboxRepository,
    KnowledgeSourceRepository,
)
from nexa_ai.knowledge.semantic import (
    SemanticIndexWorker,
    SemanticSearchService,
    enqueue_historical_collection_cleanup,
    enqueue_reindex_from_postgres,
)
from nexa_ai.knowledge.services import KnowledgeService
from nexa_ai.security.models import User

pytestmark = pytest.mark.unit


@dataclass
class InMemorySemanticIndex(SemanticIndex):
    """Fake SemanticIndex recording collections, points, and simulating failures."""

    collections: dict[str, dict[uuid.UUID, VectorPoint]] = field(default_factory=dict)
    ready_result: bool = True
    fail_upsert: Exception | None = None
    fail_delete: Exception | None = None
    fail_search: Exception | None = None
    search_delay_seconds: float = 0.0
    on_upsert: Any = None
    search_hits_override: list[VectorSearchHit] | None = None

    async def ready(self) -> bool:
        return self.ready_result

    async def ensure_collection(
        self,
        collection_name: str,
        *,
        vector_size: int,
        distance: VectorDistance = "Cosine",
    ) -> None:
        del vector_size, distance
        self.collections.setdefault(collection_name, {})

    async def upsert_points(
        self,
        collection_name: str,
        points: Sequence[VectorPoint],
        *,
        expected_dimensions: int,
    ) -> None:
        del expected_dimensions
        if self.on_upsert is not None:
            self.on_upsert(collection_name, points)
        if self.fail_upsert is not None:
            raise self.fail_upsert
        col = self.collections.setdefault(collection_name, {})
        for pt in points:
            col[pt.point_id] = pt

    async def delete_points(
        self,
        collection_name: str,
        point_ids: Sequence[uuid.UUID],
    ) -> None:
        if self.fail_delete is not None:
            raise self.fail_delete
        if collection_name not in self.collections:
            raise SemanticIndexResponseError("Qdrant point delete failed with status 404.")
        col = self.collections[collection_name]
        for pid in point_ids:
            col.pop(pid, None)

    async def search(
        self,
        collection_name: str,
        *,
        query_vector: Sequence[float],
        search_filter: SemanticSearchFilter,
        limit: int = 10,
        score_threshold: float | None = None,
    ) -> tuple[VectorSearchHit, ...]:
        del query_vector, score_threshold
        if self.search_delay_seconds > 0.0:
            await asyncio.sleep(self.search_delay_seconds)
        if self.fail_search is not None:
            raise self.fail_search
        if self.search_hits_override is not None:
            return tuple(self.search_hits_override[:limit])
        col = self.collections.get(collection_name, {})
        hits: list[VectorSearchHit] = []
        for idx, pt in enumerate(col.values()):
            pt_scope = pt.payload.get("scope")
            pt_owner = pt.payload.get("owner_id")
            if not search_filter.include_system and pt_scope == "system":
                continue
            if search_filter.actor_user_id is None:
                if pt_scope != "system":
                    continue
            elif pt_scope == "user" and pt_owner != str(search_filter.actor_user_id):
                continue
            if (
                search_filter.source_id is not None
                and pt.payload.get("source_id") != str(search_filter.source_id)
            ):
                continue
            hits.append(
                VectorSearchHit(
                    point_id=pt.point_id,
                    score=1.0 - (idx * 0.01),
                    payload=MappingProxyType(dict(pt.payload)),
                )
            )
        return tuple(hits[:limit])

    async def aclose(self) -> None:
        return None


@dataclass
class FailingEmbeddingProvider(EmbeddingProvider):
    """Fake embedding provider raising a configured exception."""

    error: Exception
    provider_name: str = "failing-mock"
    model_id: str = "nexa-mock-embed-v1"
    dimensions: int = 16

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        del request
        raise self.error

    async def aclose(self) -> None:
        return None


@pytest.fixture
def semantic_env() -> Generator[
    tuple[
        sessionmaker[Session],
        KnowledgeAcquisitionService,
        KnowledgeService,
        DeterministicMockEmbeddingProvider,
        InMemorySemanticIndex,
        uuid.UUID,
        uuid.UUID,
    ],
    None,
    None,
]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_conn: object, _record: object) -> None:
        cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine,
        class_=Session,
        expire_on_commit=False,
        autoflush=False,
    )
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    with session_factory() as session:
        session.add_all(
            [
                User(
                    id=user_a,
                    email="a@example.com",
                    display_name="User A",
                    role="user",
                    status="active",
                ),
                User(
                    id=user_b,
                    email="b@example.com",
                    display_name="User B",
                    role="user",
                    status="active",
                ),
            ]
        )
        session.commit()

    def uow_factory() -> UnitOfWork:
        return UnitOfWork(session_factory=session_factory)

    embedder = DeterministicMockEmbeddingProvider(dimensions=16)
    policy = SemanticIndexingPolicy(
        enabled=True,
        embedding_model=embedder.model_id,
        embedding_dimensions=16,
    )
    acquisition = KnowledgeAcquisitionService(uow_factory, indexing_policy=policy)
    knowledge = KnowledgeService(uow_factory)
    qdrant = InMemorySemanticIndex()
    try:
        yield session_factory, acquisition, knowledge, embedder, qdrant, user_a, user_b
    finally:
        engine.dispose()


def _ingest_doc(
    acquisition: KnowledgeAcquisitionService,
    *,
    owner_id: uuid.UUID | None,
    title: str,
    content: str,
    scope: KnowledgeScope = "user",
) -> uuid.UUID:
    result = acquisition.ingest_document(
        DocumentIngestionInput(
            title=title,
            source_type="document",
            content=content,
            format="plain_text",
        ),
        scope=scope,
        actor_user_id=owner_id,
        is_admin=(scope == "system"),
    )
    return result.source.id


def test_outbox_claim_lease_expiry_crash_cap_and_fencing(
    semantic_env: tuple[
        sessionmaker[Session],
        KnowledgeAcquisitionService,
        KnowledgeService,
        DeterministicMockEmbeddingProvider,
        InMemorySemanticIndex,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    session_factory, acquisition, _, _, _, user_a, _ = semantic_env
    source_id = _ingest_doc(
        acquisition,
        owner_id=user_a,
        title="Doc 1",
        content="Deterministic knowledge graph persistence and outbox.",
    )
    t0 = utc_now()

    with UnitOfWork(session_factory=session_factory) as uow:
        repo = KnowledgeSemanticOutboxRepository(uow.session)
        claimed_a = repo.claim_batch(worker_id="worker-a", now=t0, lease_seconds=30.0, batch_size=5)
        assert len(claimed_a) == 1
        job = claimed_a[0]
        assert job.source_id == source_id
        assert job.status == "processing"
        assert job.lease_owner == "worker-a"
        assert job.attempt_count == 0

        # Second worker cannot claim while lease is valid.
        claimed_b = repo.claim_batch(
            worker_id="worker-b",
            now=t0 + timedelta(seconds=10),
            lease_seconds=30.0,
            batch_size=5,
        )
        assert claimed_b == ()
        uow.commit()

    # Once lease expires, worker-b reclaims the job and increments attempt_count.
    t_expired = t0 + timedelta(seconds=31)
    with UnitOfWork(session_factory=session_factory) as uow:
        repo = KnowledgeSemanticOutboxRepository(uow.session)
        reclaimed = repo.claim_batch(
            worker_id="worker-b",
            now=t_expired,
            lease_seconds=30.0,
            batch_size=5,
        )
        assert len(reclaimed) == 1
        assert reclaimed[0].lease_owner == "worker-b"
        assert reclaimed[0].attempt_count == 1

        # Stale worker-a cannot complete or fail the job.
        ok_stale, _ = repo.complete_leased(job.id, lease_owner="worker-a", completed_at=t_expired)
        assert ok_stale is False
        ok_fail_stale, _ = repo.fail_leased(
            job.id,
            lease_owner="worker-a",
            next_attempt_at=t_expired + timedelta(seconds=5),
            error_code="TransientError",
            error_detail="stale",
        )
        assert ok_fail_stale is False

        # Current lease owner worker-b completes it cleanly.
        ok_valid, completed_job = repo.complete_leased(
            job.id,
            lease_owner="worker-b",
            completed_at=t_expired,
        )
        assert ok_valid is True
        assert completed_job is not None
        assert completed_job.status == "completed"
        uow.commit()

    # Repeated crash recovery hitting max_attempts transitions to dead_letter cleanly.
    with UnitOfWork(session_factory=session_factory) as uow:
        repo = KnowledgeSemanticOutboxRepository(uow.session)
        crash_job, _ = repo.enqueue(
            operation="upsert",
            source_id=source_id,
            scope="user",
            owner_id=user_a,
            embedding_model="nexa-mock-embed-v1",
            embedding_dimensions=16,
            collection_name="nexa_segments_crash_16d",
            point_ids=[uuid.uuid4()],
            max_attempts=1,
            next_attempt_at=t0,
        )
        first_claim = repo.claim_batch(worker_id="crash-w1", now=t0, lease_seconds=5.0)
        assert [j.id for j in first_claim] == [crash_job.id]
        uow.commit()

    with UnitOfWork(session_factory=session_factory) as uow:
        repo = KnowledgeSemanticOutboxRepository(uow.session)
        after_crash = repo.claim_batch(
            worker_id="crash-w2",
            now=t0 + timedelta(seconds=10),
            lease_seconds=5.0,
        )
        assert after_crash == ()
        dead = repo.get_by_id(crash_job.id)
        assert dead is not None
        assert dead.status == "dead_letter"
        assert dead.last_error_code == "lease_expired_max_attempts"
        uow.commit()


def test_fail_leased_coalesces_with_existing_pending_sibling(
    semantic_env: tuple[
        sessionmaker[Session],
        KnowledgeAcquisitionService,
        KnowledgeService,
        DeterministicMockEmbeddingProvider,
        InMemorySemanticIndex,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    session_factory, acquisition, _, embedder, _, user_a, _ = semantic_env
    source_id = _ingest_doc(
        acquisition,
        owner_id=user_a,
        title="Coalesce Doc",
        content="Sibling pending coalesce test.",
    )
    t0 = utc_now()
    extra_pid = uuid.uuid4()

    with UnitOfWork(session_factory=session_factory) as uow:
        repo = KnowledgeSemanticOutboxRepository(uow.session)
        claimed = repo.claim_batch(worker_id="w1", now=t0, lease_seconds=30.0)
        assert len(claimed) == 1
        processing_job = claimed[0]
        # Enqueue a new pending job for the exact same (source_id, collection_name, operation).
        pending_job, created = repo.enqueue(
            operation="upsert",
            source_id=source_id,
            scope="user",
            owner_id=user_a,
            embedding_model=embedder.model_id,
            embedding_dimensions=16,
            collection_name=processing_job.collection_name,
            point_ids=[extra_pid],
            next_attempt_at=t0,
        )
        assert created is True
        assert pending_job.id != processing_job.id

        # Failing the processing job coalesces cleanly without hitting unique constraint violation.
        ok, updated = repo.fail_leased(
            processing_job.id,
            lease_owner="w1",
            next_attempt_at=t0 + timedelta(seconds=5),
            error_code="qdrant_unavailable",
            error_detail="transient",
        )
        assert ok is True
        assert updated is not None
        assert updated.status == "completed"
        assert updated.last_error_code == "superseded_on_retry"
        refreshed_pending = repo.get_by_id(pending_job.id)
        assert refreshed_pending is not None
        assert str(extra_pid) in refreshed_pending.point_ids_json
        uow.commit()


def test_worker_upsert_delete_and_archive_race_safety_even_on_lost_lease(
    semantic_env: tuple[
        sessionmaker[Session],
        KnowledgeAcquisitionService,
        KnowledgeService,
        DeterministicMockEmbeddingProvider,
        InMemorySemanticIndex,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    session_factory, acquisition, knowledge, embedder, qdrant, user_a, _ = semantic_env

    # 1. Valid-lease archival during Qdrant upsert_points.
    source_id = _ingest_doc(
        acquisition,
        owner_id=user_a,
        title="Race Doc",
        content="Knowledge facts must not linger after archival.",
    )

    def _archive_during_upsert(_col: str, _pts: object) -> None:
        knowledge.archive_source(source_id, actor_user_id=user_a, is_admin=False)

    qdrant.on_upsert = _archive_during_upsert
    worker = SemanticIndexWorker(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=embedder,
        qdrant_index=qdrant,
        worker_id="worker-race",
    )

    assert asyncio.run(worker.run_once()) == 1
    qdrant.on_upsert = None
    assert asyncio.run(worker.run_once()) == 1
    assert all(len(pts) == 0 for pts in qdrant.collections.values())

    # 2. Lost-lease race: source deleted AND worker lease stolen/expired mid-upsert.
    source_id_lost = _ingest_doc(
        acquisition,
        owner_id=user_a,
        title="Lost Lease Race Doc",
        content="Stale lease worker must still enqueue cleanup if it wrote vectors.",
    )

    def _delete_and_steal_lease(_col: str, _pts: object) -> None:
        knowledge.delete_source(source_id_lost, actor_user_id=user_a, is_admin=False)
        with UnitOfWork(session_factory=session_factory) as uow:
            repo = KnowledgeSemanticOutboxRepository(uow.session)
            for job in repo.list_for_source(source_id_lost):
                if job.operation == "upsert" and job.status == "processing":
                    job.lease_owner = "other-worker"
            uow.commit()

    qdrant.on_upsert = _delete_and_steal_lease
    assert asyncio.run(worker.run_once()) == 1
    qdrant.on_upsert = None
    # Drain follow-up delete job; Qdrant ends empty.
    assert asyncio.run(worker.run_once()) >= 1
    assert all(len(pts) == 0 for pts in qdrant.collections.values())


def test_worker_404_delete_and_retry_dead_letter_semantics(
    semantic_env: tuple[
        sessionmaker[Session],
        KnowledgeAcquisitionService,
        KnowledgeService,
        DeterministicMockEmbeddingProvider,
        InMemorySemanticIndex,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    session_factory, acquisition, knowledge, embedder, qdrant, user_a, _ = semantic_env

    # 1. Delete job on missing collection succeeds idempotently (404 treated as no-op).
    source_del = _ingest_doc(
        acquisition,
        owner_id=user_a,
        title="Delete 404 Doc",
        content="Will be archived before collection exists.",
    )
    knowledge.archive_source(source_del, actor_user_id=user_a, is_admin=False)

    worker = SemanticIndexWorker(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=embedder,
        qdrant_index=qdrant,
        worker_id="worker-1",
    )
    assert asyncio.run(worker.run_once()) == 1

    with UnitOfWork(session_factory=session_factory) as uow:
        counts = KnowledgeSemanticOutboxRepository(uow.session).count_by_status()
        # 1 superseded upsert (marked completed) + 1 completed 404 delete.
        assert counts.get("completed", 0) == 2
        assert counts.get("dead_letter", 0) == 0

    # 2. Retryable Qdrant unavailability transitions job back to pending with backoff.
    _ingest_doc(
        acquisition,
        owner_id=user_a,
        title="Retry Doc",
        content="Transient Qdrant outage test.",
    )
    qdrant.fail_upsert = SemanticIndexUnavailableError("Qdrant down")
    assert asyncio.run(worker.run_once()) == 1
    with UnitOfWork(session_factory=session_factory) as uow:
        counts = KnowledgeSemanticOutboxRepository(uow.session).count_by_status()
        assert counts.get("pending", 0) == 1

    # 3. Non-retryable error dead-letters ONLY affected job and lets healthy worker continue.
    qdrant.fail_upsert = None
    _ingest_doc(
        acquisition,
        owner_id=user_a,
        title="Dead Letter Doc",
        content="Non-retryable embedding failure.",
    )
    _ingest_doc(
        acquisition,
        owner_id=user_a,
        title="Healthy Doc After",
        content="Still processed after dead letter.",
    )
    bad_worker = SemanticIndexWorker(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=FailingEmbeddingProvider(
            error=EmbeddingConfigurationError("Invalid key")
        ),
        qdrant_index=qdrant,
        worker_id="worker-bad",
        batch_size=1,
    )
    assert asyncio.run(bad_worker.run_once()) == 1
    assert asyncio.run(worker.run_once()) == 1
    with UnitOfWork(session_factory=session_factory) as uow:
        counts = KnowledgeSemanticOutboxRepository(uow.session).count_by_status()
        assert counts.get("dead_letter", 0) == 1
        assert counts.get("completed", 0) == 3


def test_semantic_search_revalidates_postgres_visibility_and_degrades_gracefully(
    semantic_env: tuple[
        sessionmaker[Session],
        KnowledgeAcquisitionService,
        KnowledgeService,
        DeterministicMockEmbeddingProvider,
        InMemorySemanticIndex,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    session_factory, acquisition, knowledge, embedder, qdrant, user_a, user_b = semantic_env

    src_sys = _ingest_doc(
        acquisition,
        owner_id=None,
        scope="system",
        title="System Knowledge",
        content="Structured knowledge baseline rules.",
    )
    src_a1 = _ingest_doc(
        acquisition,
        owner_id=user_a,
        title="Alpha",
        content="Structured knowledge graphs enable deterministic reasoning.",
    )
    src_a2 = _ingest_doc(
        acquisition,
        owner_id=user_a,
        title="Archived Beta",
        content="Structured knowledge graphs also support provenance.",
    )
    src_b = _ingest_doc(
        acquisition,
        owner_id=user_b,
        title="User B Secret",
        content="Private User B structured knowledge.",
    )

    worker = SemanticIndexWorker(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=embedder,
        qdrant_index=qdrant,
        worker_id="worker-search",
    )
    assert asyncio.run(worker.run_once()) == 4

    # Archive src_a2 directly in DB without running worker delete so Qdrant has stale points.
    knowledge.archive_source(src_a2, actor_user_id=user_a, is_admin=False)

    search_service = SemanticSearchService(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=embedder,
        qdrant_index=qdrant,
        timeout_seconds=0.2,
    )

    # Even if Qdrant tries to return ALL points (ignoring filter), PostgreSQL revalidates:
    all_points = [
        VectorSearchHit(point_id=pt.point_id, score=0.9, payload=MappingProxyType(dict(pt.payload)))
        for col in qdrant.collections.values()
        for pt in col.values()
    ]
    qdrant.search_hits_override = all_points

    res_a = asyncio.run(
        search_service.search(
            query="structured knowledge graphs",
            actor_user_id=user_a,
            include_system=True,
            limit=10,
        )
    )
    assert res_a.semantic_available is True
    assert {hit.source.id for hit in res_a.hits} == {src_sys, src_a1}

    # include_system=False excludes system docs even if returned by Qdrant override.
    res_no_sys = asyncio.run(
        search_service.search(
            query="structured knowledge",
            actor_user_id=user_a,
            include_system=False,
            limit=10,
        )
    )
    assert [hit.source.id for hit in res_no_sys.hits] == [src_a1]

    # source_id filter enforced in PostgreSQL even if override returns other sources.
    res_single = asyncio.run(
        search_service.search(
            query="structured knowledge",
            actor_user_id=user_a,
            include_system=True,
            source_id=src_sys,
            limit=10,
        )
    )
    assert [hit.source.id for hit in res_single.hits] == [src_sys]

    # User B cannot see User A's docs even when returned by Qdrant override.
    res_b = asyncio.run(
        search_service.search(
            query="structured knowledge",
            actor_user_id=user_b,
            include_system=False,
            limit=10,
        )
    )
    assert [hit.source.id for hit in res_b.hits] == [src_b]
    qdrant.search_hits_override = None

    # Unconfigured search degrades gracefully without raising.
    unconfigured = SemanticSearchService(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=None,
        qdrant_index=None,
    )
    res_unconf = asyncio.run(unconfigured.search(query="test", actor_user_id=user_a))
    assert res_unconf.semantic_available is False
    assert res_unconf.degraded_reason == "not_configured"
    assert res_unconf.hits == ()

    # Qdrant auth/unavailable error degrades gracefully.
    qdrant.fail_search = SemanticIndexAuthError("bad key")
    res_err = asyncio.run(search_service.search(query="test", actor_user_id=user_a))
    assert res_err.semantic_available is False
    assert res_err.degraded_reason == "unavailable"
    assert res_err.hits == ()

    # Qdrant timeout degrades gracefully.
    qdrant.fail_search = None
    qdrant.search_delay_seconds = 0.5
    res_timeout = asyncio.run(search_service.search(query="test", actor_user_id=user_a))
    assert res_timeout.semantic_available is False
    assert res_timeout.degraded_reason == "unavailable"


def test_reindex_pagination_resumability_and_safe_historical_cleanup(
    semantic_env: tuple[
        sessionmaker[Session],
        KnowledgeAcquisitionService,
        KnowledgeService,
        DeterministicMockEmbeddingProvider,
        InMemorySemanticIndex,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    session_factory, acquisition, knowledge, embedder, qdrant, user_a, _ = semantic_env

    # Create 3 document sources and archive 1.
    ids = [
        _ingest_doc(acquisition, owner_id=user_a, title=f"Doc {i}", content=f"Content {i}")
        for i in range(3)
    ]
    knowledge.archive_source(ids[1], actor_user_id=user_a, is_admin=False)

    worker = SemanticIndexWorker(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=embedder,
        qdrant_index=qdrant,
        worker_id="worker-drain",
    )
    assert asyncio.run(worker.run_once()) == 3
    old_collection = SemanticIndexingPolicy(
        enabled=True,
        embedding_model=embedder.model_id,
        embedding_dimensions=16,
    ).collection_name
    assert old_collection is not None

    # Reindex into new 32-dim collection using resumable cursor (1 source per page).
    new_embedder = DeterministicMockEmbeddingProvider(dimensions=32)
    new_policy = SemanticIndexingPolicy(
        enabled=True,
        embedding_model=new_embedder.model_id,
        embedding_dimensions=32,
    )
    assert new_policy.collection_name is not None

    page1 = enqueue_reindex_from_postgres(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        policy=new_policy,
        batch_size=1,
        max_sources=1,
    )
    assert page1.sources_scanned == 1
    assert page1.jobs_enqueued == 1
    assert page1.has_more is True
    assert page1.last_source_id is not None

    new_worker = SemanticIndexWorker(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=new_embedder,
        qdrant_index=qdrant,
        worker_id="worker-new",
    )

    # Drain page 1 completely so unfinished==0 and completed==1 in replacement collection.
    assert asyncio.run(new_worker.run_once()) == 1

    # Partial-pagination guard: page 2 active source is not yet indexed -> still ConflictError!
    with pytest.raises(ConflictError) as exc_info:
        enqueue_historical_collection_cleanup(
            uow_factory=lambda: UnitOfWork(session_factory=session_factory),
            historical_collection_name=old_collection,
            replacement_collection_name=new_policy.collection_name,
        )
    assert exc_info.value.error_code == "reindex_replacement_not_ready"

    page2 = enqueue_reindex_from_postgres(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        policy=new_policy,
        batch_size=1,
        after_id=page1.last_source_id,
    )
    assert page2.sources_scanned == 1
    assert page2.jobs_enqueued == 1
    assert page2.has_more is False

    # Process page 2 into replacement collection.
    assert asyncio.run(new_worker.run_once()) == 1
    assert len(qdrant.collections[old_collection]) == 2
    assert len(qdrant.collections[new_policy.collection_name]) == 2

    # Now replacement is ready -> historical cleanup succeeds safely.
    cleanup = enqueue_historical_collection_cleanup(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        historical_collection_name=old_collection,
        replacement_collection_name=new_policy.collection_name,
        batch_size=2,
    )
    assert cleanup.sources_scanned == 3
    assert cleanup.delete_jobs_enqueued == 3
    assert asyncio.run(worker.run_once()) == 3
    assert len(qdrant.collections[old_collection]) == 0
    assert len(qdrant.collections[new_policy.collection_name]) == 2

    with UnitOfWork(session_factory=session_factory) as uow:
        active = KnowledgeSourceRepository(uow.session).list_active_document_sources_after(limit=10)
        assert {s.id for s in active} == {ids[0], ids[2]}


def test_worker_stop_exits_run_loop_promptly_and_releases_remaining_leases(
    semantic_env: tuple[
        sessionmaker[Session],
        KnowledgeAcquisitionService,
        KnowledgeService,
        DeterministicMockEmbeddingProvider,
        InMemorySemanticIndex,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    session_factory, acquisition, _, embedder, qdrant, user_a, _ = semantic_env
    for i in range(2):
        _ingest_doc(acquisition, owner_id=user_a, title=f"Stop Doc {i}", content=f"Body {i}")

    worker = SemanticIndexWorker(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=embedder,
        qdrant_index=qdrant,
        poll_interval_seconds=0.05,
        batch_size=2,
    )

    def _stop_during_first(_col: str, _pts: object) -> None:
        worker.stop()

    qdrant.on_upsert = _stop_during_first
    asyncio.run(worker.run_once())
    qdrant.on_upsert = None

    with UnitOfWork(session_factory=session_factory) as uow:
        counts = KnowledgeSemanticOutboxRepository(uow.session).count_by_status()
        assert counts.get("completed", 0) == 1
        assert counts.get("pending", 0) == 1
        assert counts.get("processing", 0) == 0

    worker2 = SemanticIndexWorker(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=embedder,
        qdrant_index=qdrant,
        poll_interval_seconds=0.05,
    )

    async def _run_and_stop() -> None:
        task = asyncio.create_task(worker2.run_loop())
        await asyncio.sleep(0.06)
        assert worker2.is_running is True
        worker2.stop()
        await asyncio.wait_for(task, timeout=1.0)
        assert worker2.is_running is False

    asyncio.run(_run_and_stop())


def test_semantic_search_missing_collection_404_anonymous_and_score_threshold_validation(
    semantic_env: tuple[
        sessionmaker[Session],
        KnowledgeAcquisitionService,
        KnowledgeService,
        DeterministicMockEmbeddingProvider,
        InMemorySemanticIndex,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    session_factory, acquisition, _, embedder, qdrant, user_a, _ = semantic_env

    # Upfront score_threshold validation even when unconfigured or anonymous/no-system.
    unconfigured = SemanticSearchService(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=None,
        qdrant_index=None,
    )
    with pytest.raises(ValidationError):
        asyncio.run(
            unconfigured.search(query="test", actor_user_id=None, score_threshold=float("nan"))
        )
    with pytest.raises(ValidationError):
        asyncio.run(
            unconfigured.search(query="test", actor_user_id=user_a, score_threshold=True)  # type: ignore[arg-type]
        )

    # Missing Qdrant collection (404 response) returns empty non-degraded result.
    search_service = SemanticSearchService(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=embedder,
        qdrant_index=qdrant,
    )
    qdrant.fail_search = SemanticIndexResponseError("Qdrant search failed with status 404.")
    res_404 = asyncio.run(search_service.search(query="empty store", actor_user_id=user_a))
    assert res_404.semantic_available is True
    assert res_404.degraded_reason is None
    assert res_404.hits == ()
    qdrant.fail_search = None

    # Anonymous user: include_system=False returns empty; include_system=True returns system docs.
    src_sys = _ingest_doc(
        acquisition,
        owner_id=None,
        scope="system",
        title="Public Sys",
        content="System knowledge visible to anonymous query.",
    )
    _ingest_doc(
        acquisition,
        owner_id=user_a,
        title="Private User",
        content="User knowledge hidden from anonymous query.",
    )
    worker = SemanticIndexWorker(
        uow_factory=lambda: UnitOfWork(session_factory=session_factory),
        embedding_provider=embedder,
        qdrant_index=qdrant,
    )
    assert asyncio.run(worker.run_once()) == 2

    res_anon_none = asyncio.run(
        search_service.search(query="knowledge", actor_user_id=None, include_system=False)
    )
    assert res_anon_none.semantic_available is True
    assert res_anon_none.hits == ()

    res_anon_sys = asyncio.run(
        search_service.search(query="knowledge", actor_user_id=None, include_system=True)
    )
    assert [h.source.id for h in res_anon_sys.hits] == [src_sys]


def test_worker_id_length_validation_and_release_leased_coalescing(
    semantic_env: tuple[
        sessionmaker[Session],
        KnowledgeAcquisitionService,
        KnowledgeService,
        DeterministicMockEmbeddingProvider,
        InMemorySemanticIndex,
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    session_factory, acquisition, _, embedder, qdrant, user_a, _ = semantic_env

    with pytest.raises(ValidationError):
        SemanticIndexWorker(
            uow_factory=lambda: UnitOfWork(session_factory=session_factory),
            embedding_provider=embedder,
            qdrant_index=qdrant,
            worker_id="w" * 65,
        )

    source_id = _ingest_doc(
        acquisition,
        owner_id=user_a,
        title="Release Coalesce",
        content="Test release_leased with pending sibling.",
    )
    extra_pid = uuid.uuid4()
    t0 = utc_now()

    with UnitOfWork(session_factory=session_factory) as uow:
        repo = KnowledgeSemanticOutboxRepository(uow.session)
        with pytest.raises(ValidationError):
            repo.claim_batch(worker_id="w" * 65, now=t0)

        claimed = repo.claim_batch(worker_id="w-rel", now=t0, lease_seconds=30.0)
        assert len(claimed) == 1
        job = claimed[0]

        sibling, created = repo.enqueue(
            operation="upsert",
            source_id=source_id,
            scope="user",
            owner_id=user_a,
            embedding_model=embedder.model_id,
            embedding_dimensions=16,
            collection_name=job.collection_name,
            point_ids=[extra_pid],
            next_attempt_at=t0,
        )
        assert created is True

        assert repo.release_leased(job.id, lease_owner="w-rel") is True
        rel_job = repo.get_by_id(job.id)
        assert rel_job is not None
        assert rel_job.status == "completed"
        assert rel_job.last_error_code == "superseded_on_release"
        refreshed_sib = repo.get_by_id(sibling.id)
        assert refreshed_sib is not None
        assert str(extra_pid) in refreshed_sib.point_ids_json
        uow.commit()
