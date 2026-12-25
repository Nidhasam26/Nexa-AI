"""Durable semantic indexing worker, authoritative semantic search, and reindexing.

PostgreSQL remains the sole authority for knowledge ownership, visibility,
and lifecycle state. External embedding and Qdrant HTTP calls never execute
inside open database transactions.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final, Literal, Protocol

from sqlalchemy import select

from nexa_ai.core.exceptions import ConfigurationError, ConflictError, ValidationError
from nexa_ai.core.orm import utc_now
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.acquisition import (
    KnowledgeDocumentSegmentSpec,
    SemanticIndexingPolicy,
)
from nexa_ai.knowledge.contracts import (
    KnowledgeScope,
    KnowledgeSourceSpec,
    _require_valid_utf8,
)
from nexa_ai.knowledge.embeddings import (
    MAX_EMBEDDING_TEXTS,
    EmbeddingError,
    EmbeddingProvider,
    EmbeddingRequest,
)
from nexa_ai.knowledge.models import (
    KnowledgeDocumentSegment,
    KnowledgeSource,
)
from nexa_ai.knowledge.qdrant import (
    MAX_DELETE_POINTS,
    MAX_SEARCH_LIMIT,
    MAX_UPSERT_POINTS,
    SemanticIndex,
    SemanticIndexError,
    SemanticIndexResponseError,
    SemanticSearchFilter,
    VectorPoint,
    build_qdrant_collection_name,
)
from nexa_ai.knowledge.repositories import (
    KnowledgeDocumentSegmentRepository,
    KnowledgeSemanticOutboxRepository,
    KnowledgeSourceRepository,
)

logger = logging.getLogger("nexa_ai.knowledge.semantic")

MAX_SEMANTIC_QUERY_CHARS: Final[int] = 2000
MAX_SEMANTIC_SEARCH_RESULTS: Final[int] = 50
MAX_RETRY_BACKOFF_SECONDS: Final[float] = 300.0

DegradedReason = Literal["not_configured", "unavailable"]


@dataclass(frozen=True, slots=True)
class _ClaimedJobSnapshot:
    id: uuid.UUID
    operation: str
    source_id: uuid.UUID
    scope: KnowledgeScope
    owner_id: uuid.UUID | None
    embedding_model: str
    embedding_dimensions: int
    collection_name: str
    point_ids: tuple[str, ...]
    attempt_count: int
    max_attempts: int


@dataclass(frozen=True, slots=True)
class _SegmentPayload:
    segment_id: uuid.UUID
    content: str
    content_hash: str
    locator: str


@dataclass(frozen=True, slots=True)
class SemanticHit:
    """Authoritatively revalidated semantic search hit with source provenance."""

    segment: KnowledgeDocumentSegmentSpec
    source: KnowledgeSourceSpec
    score: float


@dataclass(frozen=True, slots=True)
class SemanticSearchResult:
    """Result container for bounded semantic search with graceful degradation."""

    hits: tuple[SemanticHit, ...]
    semantic_available: bool
    degraded_reason: DegradedReason | None = None


@dataclass(frozen=True, slots=True)
class HybridSegmentHit:
    """Fused vector + lexical segment search hit with provenance and optional rerank score."""

    segment: KnowledgeDocumentSegmentSpec
    source: KnowledgeSourceSpec
    hybrid_score: float
    vector_score: float | None = None
    lexical_score: float | None = None
    exact_identifier_match: bool = False
    rerank_score: float | None = None
    match_sources: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class HybridSearchResult:
    """Result container for hybrid vector + lexical RRF search with graceful fallback."""

    hits: tuple[HybridSegmentHit, ...]
    semantic_available: bool
    degraded_reason: DegradedReason | None = None
    rerank_applied: bool = False


class SegmentReranker(Protocol):
    """Protocol for pluggable lightweight reranking of hybrid candidate segments."""

    def score(self, query: str, hit: HybridSegmentHit) -> float:
        """Return a normalized relevance score in ``[0.0, 1.0]``."""
        ...


_HYBRID_ID_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:[A-Za-z]+[-_]\d+|[A-Za-z0-9]+_[A-Za-z0-9_]+|[A-Z]{2,}(?:[-_][A-Z0-9]+)+)\b"
)
_HYBRID_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "this",
        "with",
        "from",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "how",
        "are",
        "was",
        "were",
        "been",
        "have",
        "has",
        "had",
        "does",
        "did",
        "can",
        "could",
        "should",
        "would",
        "will",
        "about",
        "into",
        "over",
        "under",
        "check",
        "find",
        "show",
        "tell",
        "give",
        "explain",
        "document",
        "documents",
        "doc",
        "docs",
        "file",
        "source",
        "sources",
        "procedure",
        "policy",
        "policies",
        "rule",
        "rules",
        "report",
    }
)


def _extract_hybrid_terms(query: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Extract normalized search tokens (excluding stopwords) and exact identifiers."""
    identifiers: list[str] = []
    seen_ids: set[str] = set()
    for match in _HYBRID_ID_RE.findall(query):
        low = match.lower()
        if low not in seen_ids:
            seen_ids.add(low)
            identifiers.append(match)
    tokens: list[str] = []
    seen_tokens: set[str] = set()
    for raw in re.findall(r"[A-Za-z0-9_-]{2,}", query):
        low = raw.lower()
        if low in _HYBRID_STOPWORDS:
            continue
        if low not in seen_tokens:
            seen_tokens.add(low)
            tokens.append(raw)
    return tuple(tokens[:12]), tuple(identifiers[:8])


def _score_lightweight_rerank(
    query: str,
    segment: KnowledgeDocumentSegmentSpec,
    source: KnowledgeSourceSpec,
) -> tuple[float, bool]:
    """Compute a fast, dependency-free lexical/phrase/identifier rerank score in [0, 1]."""
    haystack = f"{source.title} {segment.locator} {segment.content}".lower()
    tokens, identifiers = _extract_hybrid_terms(query)
    if not tokens and not identifiers:
        return 0.0, False
    check_terms = tokens or identifiers
    matched_tokens = sum(1 for tok in check_terms if tok.lower() in haystack)
    coverage = matched_tokens / float(len(check_terms))
    exact_id = any(ident.lower() in haystack for ident in identifiers)
    clean_q = " ".join(query.strip().lower().split())
    phrase_bonus = 0.25 if len(clean_q) >= 6 and clean_q in haystack else 0.0
    id_bonus = 0.30 if exact_id else 0.0
    score = min(1.0, (0.55 * coverage) + phrase_bonus + id_bonus)
    return round(score, 6), exact_id


@dataclass(frozen=True, slots=True)
class ReindexSummary:
    """Summary of outbox jobs enqueued by ``enqueue_reindex_from_postgres``."""

    collection_name: str
    sources_scanned: int
    jobs_enqueued: int
    jobs_deduplicated: int
    last_source_id: uuid.UUID | None = None
    has_more: bool = False


@dataclass(frozen=True, slots=True)
class HistoricalCleanupSummary:
    """Summary of delete jobs enqueued by ``enqueue_historical_collection_cleanup``."""

    historical_collection_name: str
    replacement_collection_name: str
    sources_scanned: int
    delete_jobs_enqueued: int
    delete_jobs_deduplicated: int
    last_source_id: uuid.UUID | None = None
    has_more: bool = False


def _compute_retry_delay_seconds(attempt_count: int, *, job_id: uuid.UUID) -> float:
    """Compute bounded exponential backoff with deterministic per-job jitter."""
    base = min(MAX_RETRY_BACKOFF_SECONDS, float(2 ** min(attempt_count, 10)))
    jitter_byte = hashlib.sha256(f"{job_id}:{attempt_count}".encode()).digest()[0]
    jitter = (jitter_byte / 255.0) * min(5.0, base * 0.25)
    return base + jitter


def _is_missing_collection_error(exc: SemanticIndexResponseError) -> bool:
    return "status 404" in str(exc)


class SemanticIndexWorker:
    """Lease-fenced durable worker draining ``KnowledgeSemanticOutbox`` to Qdrant."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        embedding_provider: EmbeddingProvider,
        qdrant_index: SemanticIndex,
        worker_id: str | None = None,
        batch_size: int = 10,
        lease_seconds: float = 60.0,
        poll_interval_seconds: float = 5.0,
    ) -> None:
        if worker_id is not None:
            if not isinstance(worker_id, str):
                raise ValidationError(
                    "worker_id must be a string.",
                    details={"field": "worker_id"},
                )
            clean_worker_id = worker_id.strip()
            if not clean_worker_id:
                raise ValidationError(
                    "worker_id cannot be blank.",
                    details={"field": "worker_id"},
                )
            if len(clean_worker_id) > 64:
                raise ValidationError(
                    "worker_id cannot exceed 64 characters.",
                    details={"field": "worker_id"},
                )
        else:
            clean_worker_id = f"worker-{uuid.uuid4().hex[:12]}"

        self._uow_factory = uow_factory
        self._embedding_provider = embedding_provider
        self._qdrant_index = qdrant_index
        self._worker_id = clean_worker_id
        self._batch_size = max(1, batch_size)
        self._lease_seconds = max(5.0, lease_seconds)
        self._poll_interval_seconds = max(0.05, poll_interval_seconds)
        self._stop_event = asyncio.Event()
        self._running = False

    @property
    def worker_id(self) -> str:
        """Return unique worker lease identifier."""
        return self._worker_id

    @property
    def is_running(self) -> bool:
        """Return True while ``run_loop`` is actively running."""
        return self._running

    def reset(self) -> None:
        """Clear any prior stop signal so ``run_loop`` can be started again."""
        self._stop_event.clear()

    def stop(self) -> None:
        """Signal the worker loop to stop after finishing the current job."""
        self._stop_event.set()

    def _claim_jobs_sync(self) -> list[_ClaimedJobSnapshot]:
        with self._uow_factory() as uow:
            repo = KnowledgeSemanticOutboxRepository(uow.session)
            claimed = repo.claim_batch(
                worker_id=self._worker_id,
                lease_seconds=self._lease_seconds,
                batch_size=self._batch_size,
            )
            snapshots = [
                _ClaimedJobSnapshot(
                    id=job.id,
                    operation=job.operation,
                    source_id=job.source_id,
                    scope=job.scope,  # type: ignore[arg-type]
                    owner_id=job.owner_id,
                    embedding_model=job.embedding_model,
                    embedding_dimensions=job.embedding_dimensions,
                    collection_name=job.collection_name,
                    point_ids=tuple(job.point_ids_json),
                    attempt_count=job.attempt_count,
                    max_attempts=job.max_attempts,
                )
                for job in claimed
            ]
            uow.commit()
            return snapshots

    def _load_active_segments_sync(
        self,
        source_id: uuid.UUID,
    ) -> tuple[bool, list[_SegmentPayload]]:
        with self._uow_factory() as uow:
            src = uow.session.get(KnowledgeSource, source_id)
            if src is None or src.status != "active":
                return False, []
            stmt = (
                select(KnowledgeDocumentSegment)
                .where(KnowledgeDocumentSegment.source_id == source_id)
                .order_by(KnowledgeDocumentSegment.segment_index.asc())
            )
            segs = list(uow.session.scalars(stmt).all())
            return True, [
                _SegmentPayload(
                    segment_id=seg.id,
                    content=seg.content,
                    content_hash=seg.content_hash,
                    locator=seg.locator,
                )
                for seg in segs
            ]

    def _is_source_active_sync(self, source_id: uuid.UUID) -> bool:
        with self._uow_factory() as uow:
            src = uow.session.get(KnowledgeSource, source_id)
            return src is not None and src.status == "active"

    def _complete_leased_sync(self, job_id: uuid.UUID) -> bool:
        with self._uow_factory() as uow:
            repo = KnowledgeSemanticOutboxRepository(uow.session)
            ok, _job = repo.complete_leased(job_id, lease_owner=self._worker_id)
            uow.commit()
            return ok

    def _release_leased_sync(self, job_ids: list[uuid.UUID]) -> int:
        if not job_ids:
            return 0
        released = 0
        with self._uow_factory() as uow:
            repo = KnowledgeSemanticOutboxRepository(uow.session)
            for job_id in job_ids:
                if repo.release_leased(job_id, lease_owner=self._worker_id):
                    released += 1
            if released:
                uow.commit()
        return released

    def _enqueue_cleanup_if_source_inactive_sync(
        self,
        job: _ClaimedJobSnapshot,
        upserted_ids: list[uuid.UUID],
    ) -> bool:
        """Enqueue a follow-up delete if ``job.source_id`` became inactive."""
        if not upserted_ids:
            return False
        with self._uow_factory() as uow:
            src = uow.session.scalars(
                select(KnowledgeSource)
                .where(KnowledgeSource.id == job.source_id)
                .with_for_update()
            ).first()
            if src is not None and src.status == "active":
                return False
            outbox_repo = KnowledgeSemanticOutboxRepository(uow.session)
            outbox_repo.enqueue(
                operation="delete",
                source_id=job.source_id,
                scope=job.scope,
                owner_id=job.owner_id,
                embedding_model=job.embedding_model,
                embedding_dimensions=job.embedding_dimensions,
                collection_name=job.collection_name,
                point_ids=upserted_ids,
                max_attempts=job.max_attempts,
            )
            uow.commit()
            return True

    def _complete_upsert_with_liveness_check_sync(
        self,
        job: _ClaimedJobSnapshot,
        upserted_ids: list[uuid.UUID],
    ) -> bool:
        """Complete upsert if lease still held; enqueue delete if source became inactive."""
        with self._uow_factory() as uow:
            src = uow.session.scalars(
                select(KnowledgeSource)
                .where(KnowledgeSource.id == job.source_id)
                .with_for_update()
            ).first()
            outbox_repo = KnowledgeSemanticOutboxRepository(uow.session)
            ok, _job = outbox_repo.complete_leased(job.id, lease_owner=self._worker_id)
            source_inactive = src is None or src.status != "active"
            if source_inactive and upserted_ids:
                # Always enqueue cleanup even if our lease expired while Qdrant
                # was writing, so stale vectors cannot linger after archival/deletion.
                outbox_repo.enqueue(
                    operation="delete",
                    source_id=job.source_id,
                    scope=job.scope,
                    owner_id=job.owner_id,
                    embedding_model=job.embedding_model,
                    embedding_dimensions=job.embedding_dimensions,
                    collection_name=job.collection_name,
                    point_ids=upserted_ids,
                    max_attempts=job.max_attempts,
                )
                uow.commit()
                return ok
            if not ok:
                uow.rollback()
                return False
            uow.commit()
            return True

    def _fail_leased_sync(
        self,
        job: _ClaimedJobSnapshot,
        *,
        error_code: str,
        error_detail: str,
        force_dead_letter: bool,
    ) -> bool:
        delay = _compute_retry_delay_seconds(job.attempt_count + 1, job_id=job.id)
        next_at = utc_now() + timedelta(seconds=delay)
        with self._uow_factory() as uow:
            repo = KnowledgeSemanticOutboxRepository(uow.session)
            ok, _job = repo.fail_leased(
                job.id,
                lease_owner=self._worker_id,
                next_attempt_at=next_at,
                error_code=error_code,
                error_detail=error_detail,
                force_dead_letter=force_dead_letter,
            )
            uow.commit()
            return ok

    async def _process_upsert(self, job: _ClaimedJobSnapshot) -> None:
        if job.embedding_model != self._embedding_provider.model_id:
            await asyncio.to_thread(
                self._fail_leased_sync,
                job,
                error_code="embedding_model_mismatch",
                error_detail=(
                    f"Job targets model '{job.embedding_model}' but worker is "
                    f"configured for '{self._embedding_provider.model_id}'."
                ),
                force_dead_letter=True,
            )
            return

        is_active, segments = await asyncio.to_thread(
            self._load_active_segments_sync,
            job.source_id,
        )
        if not is_active or not segments:
            await asyncio.to_thread(self._complete_leased_sync, job.id)
            return

        points: list[VectorPoint] = []
        for start in range(0, len(segments), MAX_EMBEDDING_TEXTS):
            chunk = segments[start : start + MAX_EMBEDDING_TEXTS]
            emb_resp = await self._embedding_provider.embed(
                EmbeddingRequest(
                    texts=tuple(seg.content for seg in chunk),
                    dimensions=job.embedding_dimensions,
                    task_type="retrieval_document",
                )
            )
            for seg, vec in zip(chunk, emb_resp.vectors, strict=True):
                payload: dict[str, object] = {
                    "segment_id": str(seg.segment_id),
                    "source_id": str(job.source_id),
                    "scope": job.scope,
                    "content_hash": seg.content_hash,
                    "locator": seg.locator,
                    "embedding_model": job.embedding_model,
                    "embedding_dimensions": job.embedding_dimensions,
                }
                if job.owner_id is not None:
                    payload["owner_id"] = str(job.owner_id)
                points.append(
                    VectorPoint(
                        point_id=seg.segment_id,
                        vector=vec,
                        payload=payload,
                    )
                )

        # Re-check source liveness before writing to Qdrant.
        still_active = await asyncio.to_thread(self._is_source_active_sync, job.source_id)
        if not still_active:
            await asyncio.to_thread(self._complete_leased_sync, job.id)
            return

        await self._qdrant_index.ensure_collection(
            job.collection_name,
            vector_size=job.embedding_dimensions,
            distance="Cosine",
        )
        upserted_ids: list[uuid.UUID] = []
        try:
            for start in range(0, len(points), MAX_UPSERT_POINTS):
                batch = points[start : start + MAX_UPSERT_POINTS]
                await self._qdrant_index.upsert_points(
                    job.collection_name,
                    batch,
                    expected_dimensions=job.embedding_dimensions,
                )
                upserted_ids.extend(pt.point_id for pt in batch)
        except Exception:
            if upserted_ids:
                await asyncio.to_thread(
                    self._enqueue_cleanup_if_source_inactive_sync,
                    job,
                    upserted_ids,
                )
            raise

        await asyncio.to_thread(
            self._complete_upsert_with_liveness_check_sync,
            job,
            upserted_ids,
        )

    async def _process_delete(self, job: _ClaimedJobSnapshot) -> None:
        point_uuids: list[uuid.UUID] = []
        for raw_pid in job.point_ids:
            try:
                point_uuids.append(uuid.UUID(raw_pid))
            except ValueError:
                continue

        if point_uuids:
            for start in range(0, len(point_uuids), MAX_DELETE_POINTS):
                batch = point_uuids[start : start + MAX_DELETE_POINTS]
                try:
                    await self._qdrant_index.delete_points(job.collection_name, batch)
                except SemanticIndexResponseError as exc:
                    if _is_missing_collection_error(exc):
                        break
                    raise

        await asyncio.to_thread(self._complete_leased_sync, job.id)

    async def run_once(self) -> int:
        """Claim and process up to ``batch_size`` outbox jobs. Returns claimed count."""
        jobs = await asyncio.to_thread(self._claim_jobs_sync)
        for idx, job in enumerate(jobs):
            if self._stop_event.is_set():
                remaining_ids = [j.id for j in jobs[idx:]]
                if remaining_ids:
                    await asyncio.to_thread(self._release_leased_sync, remaining_ids)
                break
            try:
                if job.operation == "upsert":
                    await self._process_upsert(job)
                elif job.operation == "delete":
                    await self._process_delete(job)
                else:
                    await asyncio.to_thread(
                        self._fail_leased_sync,
                        job,
                        error_code="unsupported_operation",
                        error_detail=f"Unsupported outbox operation '{job.operation}'.",
                        force_dead_letter=True,
                    )
            except asyncio.CancelledError:
                raise
            except (EmbeddingError, SemanticIndexError) as exc:
                logger.warning(
                    "Semantic indexing job failed",
                    extra={
                        "job_id": str(job.id),
                        "operation": job.operation,
                        "error_code": exc.error_code,
                        "retryable": exc.retryable,
                    },
                )
                await asyncio.to_thread(
                    self._fail_leased_sync,
                    job,
                    error_code=exc.error_code,
                    error_detail=type(exc).__name__,
                    force_dead_letter=not exc.retryable,
                )
            except (ValidationError, ConfigurationError) as exc:
                logger.warning(
                    "Semantic indexing job failed validation or configuration",
                    extra={
                        "job_id": str(job.id),
                        "operation": job.operation,
                        "error_code": exc.error_code,
                    },
                )
                await asyncio.to_thread(
                    self._fail_leased_sync,
                    job,
                    error_code=exc.error_code,
                    error_detail=type(exc).__name__,
                    force_dead_letter=True,
                )
            except Exception as exc:
                logger.warning(
                    "Semantic indexing job encountered unexpected error",
                    extra={
                        "job_id": str(job.id),
                        "operation": job.operation,
                        "error_type": type(exc).__name__,
                    },
                )
                await asyncio.to_thread(
                    self._fail_leased_sync,
                    job,
                    error_code="semantic_worker_error",
                    error_detail=type(exc).__name__,
                    force_dead_letter=False,
                )
        return len(jobs)

    async def run_loop(self) -> None:
        """Continuously drain due outbox jobs until ``stop()`` or cancellation."""
        self._running = True
        try:
            while not self._stop_event.is_set():
                try:
                    processed = await self.run_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "Semantic worker poll iteration failed",
                        extra={"error_type": type(exc).__name__},
                    )
                    processed = 0

                if processed >= self._batch_size and not self._stop_event.is_set():
                    continue
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=self._poll_interval_seconds,
                    )
                except TimeoutError:
                    continue
        finally:
            self._running = False


class SemanticSearchService:
    """Authoritative PostgreSQL-revalidated semantic segment search."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        embedding_provider: EmbeddingProvider | None,
        qdrant_index: SemanticIndex | None,
        collection_prefix: str = "nexa_segments",
        timeout_seconds: float = 15.0,
    ) -> None:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or float(timeout_seconds) <= 0.0
        ):
            raise ValidationError(
                "timeout_seconds must be positive.",
                details={"field": "timeout_seconds"},
            )
        self._uow_factory = uow_factory
        self._embedding_provider = embedding_provider
        self._qdrant_index = qdrant_index
        self._collection_prefix = collection_prefix
        self._timeout_seconds = float(timeout_seconds)

    def _revalidate_hits_sync(
        self,
        segment_ids: list[uuid.UUID],
        *,
        actor_user_id: uuid.UUID | None,
        include_system: bool = True,
        source_id: uuid.UUID | None = None,
    ) -> dict[uuid.UUID, tuple[KnowledgeDocumentSegmentSpec, KnowledgeSourceSpec]]:
        with self._uow_factory() as uow:
            seg_repo = KnowledgeDocumentSegmentRepository(uow.session)
            rows = seg_repo.get_active_visible_by_ids(
                segment_ids,
                actor_user_id=actor_user_id,
                include_system=include_system,
                source_id=source_id,
            )
            return {
                seg_id: (
                    KnowledgeDocumentSegmentSpec.from_orm_model(seg),
                    KnowledgeSourceSpec.from_orm_model(src),
                )
                for seg_id, (seg, src) in rows.items()
            }

    async def search(
        self,
        query: str,
        *,
        actor_user_id: uuid.UUID | None = None,
        include_system: bool = True,
        source_id: uuid.UUID | None = None,
        limit: int = 10,
        score_threshold: float | None = None,
    ) -> SemanticSearchResult:
        """Search Qdrant candidates and authoritatively revalidate every hit in PostgreSQL."""
        if not isinstance(query, str):
            raise ValidationError("query must be a string.", details={"field": "query"})
        _require_valid_utf8(query, field="query")
        if "\x00" in query:
            raise ValidationError(
                "query cannot contain NUL characters.",
                details={"field": "query"},
            )
        clean_query = query.strip()
        if not clean_query or len(clean_query) > MAX_SEMANTIC_QUERY_CHARS:
            raise ValidationError(
                f"query must be between 1 and {MAX_SEMANTIC_QUERY_CHARS} characters.",
                details={"field": "query"},
            )
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not (1 <= limit <= MAX_SEMANTIC_SEARCH_RESULTS)
        ):
            raise ValidationError(
                f"limit must be an integer between 1 and {MAX_SEMANTIC_SEARCH_RESULTS}.",
                details={"field": "limit"},
            )
        if score_threshold is not None and (
            isinstance(score_threshold, bool)
            or not isinstance(score_threshold, (int, float))
            or not math.isfinite(float(score_threshold))
        ):
            raise ValidationError(
                "score_threshold must be a finite number.",
                details={"field": "score_threshold"},
            )
        if actor_user_id is None and not include_system:
            return SemanticSearchResult(hits=(), semantic_available=True)

        search_filter = SemanticSearchFilter(
            actor_user_id=actor_user_id,
            include_system=include_system,
            source_id=source_id,
        )

        if self._embedding_provider is None or self._qdrant_index is None:
            return SemanticSearchResult(
                hits=(),
                semantic_available=False,
                degraded_reason="not_configured",
            )

        collection_name = build_qdrant_collection_name(
            prefix=self._collection_prefix,
            model_id=self._embedding_provider.model_id,
            dimensions=self._embedding_provider.dimensions,
        )
        candidate_limit = min(MAX_SEARCH_LIMIT, limit * 2)
        embedding_provider = self._embedding_provider
        qdrant_index = self._qdrant_index

        async def _query_vector_store() -> tuple[Any, ...]:
            emb_resp = await embedding_provider.embed(
                EmbeddingRequest(
                    texts=(clean_query,),
                    dimensions=embedding_provider.dimensions,
                    task_type="retrieval_query",
                )
            )
            return await qdrant_index.search(
                collection_name,
                query_vector=emb_resp.vectors[0],
                search_filter=search_filter,
                limit=candidate_limit,
                score_threshold=score_threshold,
            )

        try:
            raw_hits = await asyncio.wait_for(
                _query_vector_store(),
                timeout=self._timeout_seconds,
            )
        except SemanticIndexResponseError as exc:
            if _is_missing_collection_error(exc):
                return SemanticSearchResult(hits=(), semantic_available=True)
            logger.warning(
                "Semantic search degraded due to upstream failure",
                extra={"error_code": exc.error_code},
            )
            return SemanticSearchResult(
                hits=(),
                semantic_available=False,
                degraded_reason="unavailable",
            )
        except (TimeoutError, EmbeddingError, SemanticIndexError, ConfigurationError) as exc:
            error_code = (
                exc.error_code
                if isinstance(exc, (EmbeddingError, SemanticIndexError, ConfigurationError))
                else "semantic_search_timeout"
            )
            logger.warning(
                "Semantic search degraded due to upstream failure",
                extra={"error_code": error_code},
            )
            return SemanticSearchResult(
                hits=(),
                semantic_available=False,
                degraded_reason="unavailable",
            )

        if not raw_hits:
            return SemanticSearchResult(hits=(), semantic_available=True)

        parsed_hits: list[tuple[uuid.UUID, Any]] = []
        candidate_ids: list[uuid.UUID] = []
        for hit in raw_hits:
            try:
                seg_uuid = (
                    hit.point_id
                    if isinstance(hit.point_id, uuid.UUID)
                    else uuid.UUID(str(hit.point_id))
                )
            except (ValueError, TypeError):
                continue
            parsed_hits.append((seg_uuid, hit))
            candidate_ids.append(seg_uuid)
        if not candidate_ids:
            return SemanticSearchResult(hits=(), semantic_available=True)

        authorized = await asyncio.to_thread(
            self._revalidate_hits_sync,
            candidate_ids,
            actor_user_id=actor_user_id,
            include_system=include_system,
            source_id=source_id,
        )

        final_hits: list[SemanticHit] = []
        for seg_uuid, hit in parsed_hits:
            matched = authorized.get(seg_uuid)
            if matched is None:
                continue
            seg_spec, src_spec = matched
            final_hits.append(
                SemanticHit(
                    segment=seg_spec,
                    source=src_spec,
                    score=hit.score,
                )
            )
            if len(final_hits) >= limit:
                break

        return SemanticSearchResult(hits=tuple(final_hits), semantic_available=True)

    def _search_lexical_sync(
        self,
        terms: Sequence[str],
        *,
        actor_user_id: uuid.UUID | None,
        include_system: bool,
        source_id: uuid.UUID | None,
        limit: int,
    ) -> list[tuple[KnowledgeDocumentSegmentSpec, KnowledgeSourceSpec, float]]:
        if not terms:
            return []
        with self._uow_factory() as uow:
            seg_repo = KnowledgeDocumentSegmentRepository(uow.session)
            rows = seg_repo.search_visible_segments(
                terms=terms,
                actor_user_id=actor_user_id,
                include_system=include_system,
                source_id=source_id,
                limit=limit,
            )
            results: list[tuple[KnowledgeDocumentSegmentSpec, KnowledgeSourceSpec, float]] = []
            for seg, src, score in rows:
                if source_id is not None and src.id != source_id:
                    continue
                results.append(
                    (
                        KnowledgeDocumentSegmentSpec.from_orm_model(seg),
                        KnowledgeSourceSpec.from_orm_model(src),
                        float(score),
                    )
                )
            return results

    async def search_hybrid(
        self,
        query: str,
        *,
        terms: Sequence[str] = (),
        actor_user_id: uuid.UUID | None = None,
        include_system: bool = True,
        source_id: uuid.UUID | None = None,
        limit: int = 10,
        score_threshold: float | None = None,
        rrf_k: int = 60,
        enable_rerank: bool = True,
        reranker: SegmentReranker | None = None,
    ) -> HybridSearchResult:
        """Fuse Qdrant vector search with PostgreSQL lexical segment search via RRF."""
        if not isinstance(query, str):
            raise ValidationError("query must be a string.", details={"field": "query"})
        _require_valid_utf8(query, field="query")
        if "\x00" in query:
            raise ValidationError(
                "query cannot contain NUL characters.",
                details={"field": "query"},
            )
        clean_query = query.strip()
        if not clean_query or len(clean_query) > MAX_SEMANTIC_QUERY_CHARS:
            raise ValidationError(
                f"query must be between 1 and {MAX_SEMANTIC_QUERY_CHARS} characters.",
                details={"field": "query"},
            )
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not (1 <= limit <= MAX_SEMANTIC_SEARCH_RESULTS)
        ):
            raise ValidationError(
                f"limit must be an integer between 1 and {MAX_SEMANTIC_SEARCH_RESULTS}.",
                details={"field": "limit"},
            )
        if isinstance(rrf_k, bool) or not isinstance(rrf_k, int) or rrf_k < 1:
            raise ValidationError("rrf_k must be a positive integer.", details={"field": "rrf_k"})

        if actor_user_id is None and not include_system:
            return HybridSearchResult(hits=(), semantic_available=True, rerank_applied=False)

        extracted_tokens, identifiers = _extract_hybrid_terms(clean_query)
        merged_terms: list[str] = []
        seen_t: set[str] = set()
        for raw_term in (*identifiers, *terms, *extracted_tokens):
            clean_t = raw_term.strip()
            if clean_t and clean_t.lower() not in seen_t:
                seen_t.add(clean_t.lower())
                merged_terms.append(clean_t)
                if len(merged_terms) >= 12:
                    break

        candidate_limit = min(MAX_SEARCH_LIMIT, limit * 2)
        lexical_task = asyncio.to_thread(
            self._search_lexical_sync,
            merged_terms,
            actor_user_id=actor_user_id,
            include_system=include_system,
            source_id=source_id,
            limit=candidate_limit,
        )
        vector_task = self.search(
            clean_query,
            actor_user_id=actor_user_id,
            include_system=include_system,
            source_id=source_id,
            limit=candidate_limit,
            score_threshold=score_threshold,
        )
        lexical_rows, vector_res = await asyncio.gather(lexical_task, vector_task)

        by_id: dict[uuid.UUID, dict[str, Any]] = {}
        for rank_idx, hit in enumerate(vector_res.hits, start=1):
            entry = by_id.setdefault(
                hit.segment.id,
                {
                    "segment": hit.segment,
                    "source": hit.source,
                    "vector_score": hit.score,
                    "lexical_score": None,
                    "rrf": 0.0,
                    "sources": [],
                },
            )
            entry["vector_score"] = hit.score
            entry["rrf"] += 1.0 / float(rrf_k + rank_idx)
            if "vector" not in entry["sources"]:
                entry["sources"].append("vector")

        for rank_idx, (seg_spec, src_spec, lex_score) in enumerate(lexical_rows, start=1):
            entry = by_id.setdefault(
                seg_spec.id,
                {
                    "segment": seg_spec,
                    "source": src_spec,
                    "vector_score": None,
                    "lexical_score": lex_score,
                    "rrf": 0.0,
                    "sources": [],
                },
            )
            entry["lexical_score"] = lex_score
            entry["rrf"] += 1.0 / float(rrf_k + rank_idx)
            if "lexical" not in entry["sources"]:
                entry["sources"].append("lexical")

        if not by_id:
            return HybridSearchResult(
                hits=(),
                semantic_available=vector_res.semantic_available,
                degraded_reason=vector_res.degraded_reason,
                rerank_applied=False,
            )

        max_rrf = max(float(item["rrf"]) for item in by_id.values()) or 1.0
        scored_hits: list[HybridSegmentHit] = []
        for item in by_id.values():
            seg_spec = item["segment"]
            src_spec = item["source"]
            raw_rrf = float(item["rrf"])
            rrf_norm = raw_rrf / max_rrf
            rerank_val: float | None = None
            exact_match = False
            probe = HybridSegmentHit(
                segment=seg_spec,
                source=src_spec,
                hybrid_score=round(raw_rrf, 6),
                vector_score=item["vector_score"],
                lexical_score=item["lexical_score"],
                match_sources=tuple(item["sources"]),
            )
            if enable_rerank:
                if reranker is not None:
                    rerank_val = max(0.0, min(1.0, float(reranker.score(clean_query, probe))))
                    _, exact_match = _score_lightweight_rerank(clean_query, seg_spec, src_spec)
                else:
                    rerank_val, exact_match = _score_lightweight_rerank(
                        clean_query,
                        seg_spec,
                        src_spec,
                    )
                combined_score = (0.65 * rrf_norm) + (0.35 * rerank_val)
            else:
                _, exact_match = _score_lightweight_rerank(clean_query, seg_spec, src_spec)
                combined_score = rrf_norm + (0.15 if exact_match else 0.0)

            scored_hits.append(
                HybridSegmentHit(
                    segment=seg_spec,
                    source=src_spec,
                    hybrid_score=round(combined_score, 6),
                    vector_score=item["vector_score"],
                    lexical_score=item["lexical_score"],
                    exact_identifier_match=exact_match,
                    rerank_score=rerank_val,
                    match_sources=tuple(item["sources"]),
                )
            )

        scored_hits.sort(
            key=lambda h: (
                -h.hybrid_score,
                -(h.rerank_score or 0.0),
                -(h.vector_score or 0.0),
                str(h.segment.id),
            )
        )
        if enable_rerank and any(
            h.exact_identifier_match or (h.rerank_score or 0.0) >= 0.4 for h in scored_hits
        ):
            filtered = [
                h
                for h in scored_hits
                if h.vector_score is not None
                or h.exact_identifier_match
                or (h.rerank_score or 0.0) >= 0.22
            ]
            if filtered:
                scored_hits = filtered
        return HybridSearchResult(
            hits=tuple(scored_hits[:limit]),
            semantic_available=vector_res.semantic_available,
            degraded_reason=vector_res.degraded_reason,
            rerank_applied=enable_rerank,
        )


def enqueue_reindex_from_postgres(
    uow_factory: Callable[[], UnitOfWork],
    *,
    policy: SemanticIndexingPolicy,
    scope: KnowledgeScope | None = None,
    owner_id: uuid.UUID | None = None,
    batch_size: int = 100,
    after_id: uuid.UUID | None = None,
    max_sources: int | None = None,
) -> ReindexSummary:
    """Paginate active document sources in PostgreSQL and enqueue upsert outbox jobs."""
    if not policy.enabled or policy.collection_name is None or policy.embedding_model is None:
        raise ValidationError(
            "SemanticIndexingPolicy must be enabled to enqueue reindexing.",
            details={"field": "policy"},
        )
    if isinstance(batch_size, bool) or batch_size < 1 or batch_size > 500:
        raise ValidationError(
            "batch_size must be between 1 and 500.",
            details={"field": "batch_size"},
        )
    if max_sources is not None and (isinstance(max_sources, bool) or max_sources < 1):
        raise ValidationError(
            "max_sources must be >= 1.",
            details={"field": "max_sources"},
        )

    sources_scanned = 0
    jobs_enqueued = 0
    jobs_deduplicated = 0
    cursor = after_id
    has_more = False

    while True:
        remaining = (max_sources - sources_scanned) if max_sources is not None else batch_size
        if remaining <= 0:
            break
        page_limit = min(batch_size, remaining)

        with uow_factory() as uow:
            src_repo = KnowledgeSourceRepository(uow.session)
            seg_repo = KnowledgeDocumentSegmentRepository(uow.session)
            outbox_repo = KnowledgeSemanticOutboxRepository(uow.session)

            sources = src_repo.list_active_document_sources_after(
                after_id=cursor,
                scope=scope,
                owner_id=owner_id,
                limit=page_limit,
            )
            if not sources:
                break

            for src in sources:
                sources_scanned += 1
                cursor = src.id
                seg_ids = seg_repo.list_ids_for_source(src.id)
                if not seg_ids:
                    continue
                src_scope: KnowledgeScope = src.scope  # type: ignore[assignment]
                _job, created = outbox_repo.enqueue(
                    operation="upsert",
                    source_id=src.id,
                    scope=src_scope,
                    owner_id=src.owner_id,
                    embedding_model=policy.embedding_model,
                    embedding_dimensions=policy.embedding_dimensions,
                    collection_name=policy.collection_name,
                    point_ids=seg_ids,
                    max_attempts=policy.max_attempts,
                )
                if created:
                    jobs_enqueued += 1
                else:
                    jobs_deduplicated += 1

            hit_cap = max_sources is not None and sources_scanned >= max_sources
            if hit_cap:
                has_more = bool(
                    src_repo.list_active_document_sources_after(
                        after_id=cursor,
                        scope=scope,
                        owner_id=owner_id,
                        limit=1,
                    )
                )
            uow.commit()

            if hit_cap or len(sources) < page_limit:
                break

    return ReindexSummary(
        collection_name=policy.collection_name,
        sources_scanned=sources_scanned,
        jobs_enqueued=jobs_enqueued,
        jobs_deduplicated=jobs_deduplicated,
        last_source_id=cursor,
        has_more=has_more,
    )


def enqueue_historical_collection_cleanup(
    uow_factory: Callable[[], UnitOfWork],
    *,
    historical_collection_name: str,
    replacement_collection_name: str,
    batch_size: int = 100,
    after_source_id: uuid.UUID | None = None,
    max_sources: int | None = None,
) -> HistoricalCleanupSummary:
    """Enqueue delete jobs for ``historical_collection_name`` once replacement is ready."""
    clean_hist = (
        historical_collection_name.strip()
        if isinstance(historical_collection_name, str)
        else ""
    )
    clean_repl = (
        replacement_collection_name.strip()
        if isinstance(replacement_collection_name, str)
        else ""
    )
    if not clean_hist:
        raise ValidationError(
            "historical_collection_name cannot be empty.",
            details={"field": "historical_collection_name"},
        )
    if not clean_repl:
        raise ValidationError(
            "replacement_collection_name cannot be empty.",
            details={"field": "replacement_collection_name"},
        )
    if clean_hist == clean_repl:
        raise ValidationError(
            "historical_collection_name must differ from replacement_collection_name.",
            details={"field": "historical_collection_name"},
        )
    if isinstance(batch_size, bool) or batch_size < 1 or batch_size > 500:
        raise ValidationError(
            "batch_size must be between 1 and 500.",
            details={"field": "batch_size"},
        )
    if max_sources is not None and (isinstance(max_sources, bool) or max_sources < 1):
        raise ValidationError(
            "max_sources must be >= 1.",
            details={"field": "max_sources"},
        )

    with uow_factory() as uow:
        outbox_repo = KnowledgeSemanticOutboxRepository(uow.session)
        unfinished = outbox_repo.count_unfinished_for_collection(
            clean_repl,
            operation="upsert",
        )
        missing_completed = outbox_repo.has_active_document_source_missing_completed_upsert(
            clean_repl
        )
        if unfinished > 0 or missing_completed:
            raise ConflictError(
                "Replacement collection is not ready for historical cleanup.",
                error_code="reindex_replacement_not_ready",
            )

    sources_scanned = 0
    delete_jobs_enqueued = 0
    delete_jobs_deduplicated = 0
    cursor = after_source_id
    has_more = False

    while True:
        remaining = (max_sources - sources_scanned) if max_sources is not None else batch_size
        if remaining <= 0:
            break
        page_limit = min(batch_size, remaining)

        with uow_factory() as uow:
            seg_repo = KnowledgeDocumentSegmentRepository(uow.session)
            outbox_repo = KnowledgeSemanticOutboxRepository(uow.session)
            targets = outbox_repo.list_upsert_targets_for_collection_after(
                clean_hist,
                after_source_id=cursor,
                limit=page_limit,
            )
            if not targets:
                break

            for src_id, src_scope, src_owner_id, model_id, dims, hist_point_ids in targets:
                sources_scanned += 1
                cursor = src_id
                current_seg_ids = [str(pid) for pid in seg_repo.list_ids_for_source(src_id)]
                merged_point_ids = list(dict.fromkeys([*hist_point_ids, *current_seg_ids]))
                if not merged_point_ids:
                    continue
                _job, created = outbox_repo.enqueue(
                    operation="delete",
                    source_id=src_id,
                    scope=src_scope,
                    owner_id=src_owner_id,
                    embedding_model=model_id,
                    embedding_dimensions=dims,
                    collection_name=clean_hist,
                    point_ids=merged_point_ids,
                )
                if created:
                    delete_jobs_enqueued += 1
                else:
                    delete_jobs_deduplicated += 1

            hit_cap = max_sources is not None and sources_scanned >= max_sources
            if hit_cap:
                has_more = bool(
                    outbox_repo.list_upsert_targets_for_collection_after(
                        clean_hist,
                        after_source_id=cursor,
                        limit=1,
                    )
                )
            uow.commit()

            if hit_cap or len(targets) < page_limit:
                break

    return HistoricalCleanupSummary(
        historical_collection_name=clean_hist,
        replacement_collection_name=clean_repl,
        sources_scanned=sources_scanned,
        delete_jobs_enqueued=delete_jobs_enqueued,
        delete_jobs_deduplicated=delete_jobs_deduplicated,
        last_source_id=cursor,
        has_more=has_more,
    )


__all__ = [
    "MAX_RETRY_BACKOFF_SECONDS",
    "MAX_SEMANTIC_QUERY_CHARS",
    "MAX_SEMANTIC_SEARCH_RESULTS",
    "DegradedReason",
    "HistoricalCleanupSummary",
    "HybridSearchResult",
    "HybridSegmentHit",
    "ReindexSummary",
    "SegmentReranker",
    "SemanticHit",
    "SemanticIndexWorker",
    "SemanticSearchResult",
    "SemanticSearchService",
    "enqueue_historical_collection_cleanup",
    "enqueue_reindex_from_postgres",
]
