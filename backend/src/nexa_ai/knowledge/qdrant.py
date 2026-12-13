"""Provider-independent semantic index protocol and Qdrant v1.13.4 REST adapter.

Built directly on ``httpx.AsyncClient`` (no ``qdrant-client`` dependency).
Qdrant is strictly an optional secondary index; PostgreSQL remains the sole
authoritative source for knowledge ownership, visibility, and provenance.
"""

from __future__ import annotations

import logging
import math
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Final, Literal, Protocol, runtime_checkable

import httpx

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ConfigurationError, NexaError, ValidationError
from nexa_ai.knowledge.contracts import freeze_json_value
from nexa_ai.knowledge.embeddings import (
    validate_embedding_dimensions,
    validate_embedding_model_name,
    validate_embedding_vector,
)

logger = logging.getLogger("nexa_ai.knowledge.qdrant")

VectorDistance = Literal["Cosine", "Dot", "Euclid", "Manhattan"]
VECTOR_DISTANCE_VALUES: Final[tuple[VectorDistance, ...]] = (
    "Cosine",
    "Dot",
    "Euclid",
    "Manhattan",
)

MAX_UPSERT_POINTS: Final[int] = 256
MAX_DELETE_POINTS: Final[int] = 512
MAX_SEARCH_LIMIT: Final[int] = 100
MAX_COLLECTION_NAME_LENGTH: Final[int] = 128
_COLLECTION_PREFIX_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def build_qdrant_collection_name(
    *,
    prefix: str,
    model_id: str,
    dimensions: int,
) -> str:
    """Build a model- and dimension-scoped Qdrant collection name.

    Encoding both model identifier and dimensionality in the collection name
    prevents incompatible embedding spaces from sharing a collection.
    """
    clean_prefix = prefix.strip().lower() if isinstance(prefix, str) else ""
    if not _COLLECTION_PREFIX_RE.fullmatch(clean_prefix):
        raise SemanticIndexConfigError("Qdrant collection prefix is invalid.")
    clean_model = validate_embedding_model_name(model_id)
    validate_embedding_dimensions(dimensions, field="dimensions")
    sanitized_model = re.sub(r"[^a-z0-9_]+", "_", clean_model.lower()).strip("_") or "model"
    name = f"{clean_prefix}_{sanitized_model}_{dimensions}d"
    if len(name) > MAX_COLLECTION_NAME_LENGTH:
        # Keep suffix (_{dimensions}d) intact when truncating long model names.
        suffix = f"_{dimensions}d"
        head_budget = MAX_COLLECTION_NAME_LENGTH - len(suffix)
        name = f"{name[:head_budget].rstrip('_')}{suffix}"
    return name


class SemanticIndexConfigError(ConfigurationError):
    """Raised when Qdrant or semantic-index configuration is invalid."""

    status_code = 500
    error_code = "semantic_index_config_error"


class SemanticIndexError(NexaError):
    """Base error for semantic-index runtime failures."""

    status_code = 503
    error_code = "semantic_index_error"

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        error_code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        merged_details: dict[str, Any] = {"retryable": retryable}
        if details:
            merged_details.update(details)
        super().__init__(
            message,
            error_code=error_code,
            status_code=status_code,
            details=merged_details,
        )
        self.retryable = retryable


class SemanticIndexAuthError(SemanticIndexError):
    """Raised when Qdrant rejects the configured API key."""

    status_code = 502
    error_code = "semantic_index_auth_error"


class SemanticIndexTimeoutError(SemanticIndexError):
    """Raised when a Qdrant HTTP request times out."""

    status_code = 504
    error_code = "semantic_index_timeout"

    def __init__(self, message: str = "Qdrant request timed out.") -> None:
        super().__init__(message, retryable=True)


class SemanticIndexUnavailableError(SemanticIndexError):
    """Raised when Qdrant is unreachable or returns 5xx."""

    status_code = 503
    error_code = "semantic_index_unavailable"

    def __init__(self, message: str = "Qdrant service is unavailable.") -> None:
        super().__init__(message, retryable=True)


class SemanticIndexDimensionError(SemanticIndexError):
    """Raised when an existing Qdrant collection has mismatched dimensions/distance."""

    status_code = 500
    error_code = "semantic_index_dimension_mismatch"


class SemanticIndexResponseError(SemanticIndexError):
    """Raised when Qdrant returns an unexpected status or malformed payload."""

    status_code = 502
    error_code = "semantic_index_response_error"


@dataclass(frozen=True, slots=True)
class VectorPoint:
    """Validated vector point payload for semantic-index upsert."""

    point_id: uuid.UUID
    vector: tuple[float, ...]
    payload: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.point_id, uuid.UUID):
            raise ValidationError(
                "point_id must be a UUID.",
                details={"field": "point_id"},
            )
        if not isinstance(self.vector, tuple) or not self.vector:
            raise ValidationError(
                "vector must be a non-empty tuple of floats.",
                details={"field": "vector"},
            )
        validate_embedding_vector(
            self.vector,
            expected_dimensions=len(self.vector),
            field="vector",
        )
        if not isinstance(self.payload, Mapping):
            raise ValidationError(
                "payload must be a mapping.",
                details={"field": "payload"},
            )
        object.__setattr__(self, "payload", freeze_json_value(dict(self.payload)))


@dataclass(frozen=True, slots=True)
class SemanticSearchFilter:
    """Scope and owner filter passed to Qdrant as a pre-filter."""

    actor_user_id: uuid.UUID | None = None
    include_system: bool = True
    source_id: uuid.UUID | None = None

    def __post_init__(self) -> None:
        if self.actor_user_id is None and not self.include_system:
            raise ValidationError(
                "Anonymous semantic search requires include_system=True.",
                details={"field": "include_system"},
            )

    def to_qdrant_filter(self) -> dict[str, Any]:
        """Build a Qdrant REST filter restricting candidates by scope/owner."""
        scope_clauses: list[dict[str, Any]] = []
        if self.include_system:
            scope_clauses.append({"key": "scope", "match": {"value": "system"}})
        if self.actor_user_id is not None:
            scope_clauses.append(
                {
                    "must": [
                        {"key": "scope", "match": {"value": "user"}},
                        {"key": "owner_id", "match": {"value": str(self.actor_user_id)}},
                    ]
                }
            )
        root: dict[str, Any] = {"should": scope_clauses}
        if self.source_id is not None:
            return {
                "must": [
                    root,
                    {"key": "source_id", "match": {"value": str(self.source_id)}},
                ]
            }
        return root


@dataclass(frozen=True, slots=True)
class VectorSearchHit:
    """Single candidate hit returned by the semantic index."""

    point_id: uuid.UUID
    score: float
    payload: Mapping[str, Any]


@runtime_checkable
class SemanticIndex(Protocol):
    """Provider-independent async vector index contract."""

    async def ready(self) -> bool:
        """Return True if the vector store passes its readiness probe."""
        ...

    async def ensure_collection(
        self,
        collection_name: str,
        *,
        vector_size: int,
        distance: VectorDistance = "Cosine",
    ) -> None:
        """Ensure collection exists and strictly matches ``vector_size`` and ``distance``."""
        ...

    async def upsert_points(
        self,
        collection_name: str,
        points: Sequence[VectorPoint],
        *,
        expected_dimensions: int,
    ) -> None:
        """Upsert validated vector points into ``collection_name``."""
        ...

    async def delete_points(
        self,
        collection_name: str,
        point_ids: Sequence[uuid.UUID],
    ) -> None:
        """Delete points by UUID from ``collection_name``."""
        ...

    async def search(
        self,
        collection_name: str,
        *,
        query_vector: Sequence[float],
        search_filter: SemanticSearchFilter,
        limit: int = 10,
        score_threshold: float | None = None,
    ) -> tuple[VectorSearchHit, ...]:
        """Search ``collection_name`` with bounded limit and scope/owner pre-filter."""
        ...

    async def aclose(self) -> None:
        """Release underlying HTTP/network resources."""
        ...


class QdrantSemanticIndex:
    """Async Qdrant v1.13.4 REST adapter built on ``httpx.AsyncClient``."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        timeout_seconds: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        clean_url = base_url.strip().rstrip("/") if isinstance(base_url, str) else ""
        if not clean_url.startswith(("http://", "https://")):
            raise SemanticIndexConfigError("Qdrant URL must start with http:// or https://.")
        if timeout_seconds <= 0.0:
            raise SemanticIndexConfigError("Qdrant timeout_seconds must be positive.")

        headers: dict[str, str] = {"Content-Type": "application/json"}
        clean_key = api_key.strip() if isinstance(api_key, str) else ""
        if clean_key:
            headers["api-key"] = clean_key

        self._base_url = clean_url
        self._client = httpx.AsyncClient(
            base_url=clean_url,
            headers=headers,
            timeout=httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds)),
            transport=transport,
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        try:
            resp = await self._client.request(method, path, json=json_body)
        except httpx.TimeoutException as exc:
            raise SemanticIndexTimeoutError() from exc
        except httpx.RequestError as exc:
            raise SemanticIndexUnavailableError() from exc

        if resp.status_code in (401, 403):
            raise SemanticIndexAuthError("Qdrant authentication failed.", retryable=False)
        if resp.status_code >= 500:
            raise SemanticIndexUnavailableError(
                f"Qdrant returned server error {resp.status_code}."
            )
        return resp

    async def ready(self) -> bool:
        try:
            resp = await self._request("GET", "/readyz")
        except SemanticIndexError:
            return False
        return resp.status_code == 200

    async def ensure_collection(
        self,
        collection_name: str,
        *,
        vector_size: int,
        distance: VectorDistance = "Cosine",
    ) -> None:
        validate_embedding_dimensions(vector_size, field="vector_size")
        if distance not in VECTOR_DISTANCE_VALUES:
            raise ValidationError("Unsupported vector distance.", details={"field": "distance"})

        get_resp = await self._request("GET", f"/collections/{collection_name}")
        if get_resp.status_code == 200:
            self._validate_existing_collection(
                get_resp,
                collection_name=collection_name,
                expected_size=vector_size,
                expected_distance=distance,
            )
            return
        if get_resp.status_code != 404:
            raise SemanticIndexResponseError(
                f"Unexpected Qdrant status {get_resp.status_code} inspecting collection."
            )

        put_resp = await self._request(
            "PUT",
            f"/collections/{collection_name}",
            json_body={"vectors": {"size": vector_size, "distance": distance}},
        )
        if put_resp.status_code == 409:
            # Concurrent creator won the race; re-fetch and validate configuration.
            recheck = await self._request("GET", f"/collections/{collection_name}")
            if recheck.status_code != 200:
                raise SemanticIndexResponseError(
                    f"Failed to verify Qdrant collection after 409 ({recheck.status_code})."
                )
            self._validate_existing_collection(
                recheck,
                collection_name=collection_name,
                expected_size=vector_size,
                expected_distance=distance,
            )
            return
        if put_resp.status_code not in (200, 201):
            raise SemanticIndexResponseError(
                f"Failed to create Qdrant collection (status {put_resp.status_code})."
            )

    def _validate_existing_collection(
        self,
        resp: httpx.Response,
        *,
        collection_name: str,
        expected_size: int,
        expected_distance: VectorDistance,
    ) -> None:
        try:
            body = resp.json()
            vectors_cfg = body["result"]["config"]["params"]["vectors"]
            actual_size = vectors_cfg["size"]
            actual_distance = vectors_cfg["distance"]
        except (ValueError, KeyError, TypeError) as exc:
            raise SemanticIndexResponseError(
                "Malformed Qdrant collection metadata response."
            ) from exc

        if actual_size != expected_size or actual_distance != expected_distance:
            raise SemanticIndexDimensionError(
                f"Qdrant collection '{collection_name}' configuration mismatch: "
                f"expected ({expected_size}, {expected_distance}), "
                f"got ({actual_size}, {actual_distance})."
            )

    async def upsert_points(
        self,
        collection_name: str,
        points: Sequence[VectorPoint],
        *,
        expected_dimensions: int,
    ) -> None:
        validate_embedding_dimensions(expected_dimensions, field="expected_dimensions")
        if not points:
            return
        if len(points) > MAX_UPSERT_POINTS:
            raise ValidationError(
                f"Cannot upsert more than {MAX_UPSERT_POINTS} points in a single batch.",
                details={"field": "points"},
            )
        serialized_points: list[dict[str, Any]] = []
        for pt in points:
            if len(pt.vector) != expected_dimensions:
                raise ValidationError(
                    f"Point '{pt.point_id}' vector length {len(pt.vector)} "
                    f"does not match expected {expected_dimensions}.",
                    details={"field": "points"},
                )
            serialized_points.append(
                {
                    "id": str(pt.point_id),
                    "vector": list(pt.vector),
                    "payload": dict(pt.payload),
                }
            )

        resp = await self._request(
            "PUT",
            f"/collections/{collection_name}/points?wait=true",
            json_body={"points": serialized_points},
        )
        if resp.status_code != 200:
            raise SemanticIndexResponseError(
                f"Qdrant point upsert failed with status {resp.status_code}."
            )

    async def delete_points(
        self,
        collection_name: str,
        point_ids: Sequence[uuid.UUID],
    ) -> None:
        if not point_ids:
            return
        if len(point_ids) > MAX_DELETE_POINTS:
            raise ValidationError(
                f"Cannot delete more than {MAX_DELETE_POINTS} points in a single batch.",
                details={"field": "point_ids"},
            )
        unique_ids = [str(pid) for pid in dict.fromkeys(point_ids)]
        resp = await self._request(
            "POST",
            f"/collections/{collection_name}/points/delete?wait=true",
            json_body={"points": unique_ids},
        )
        if resp.status_code != 200:
            raise SemanticIndexResponseError(
                f"Qdrant point delete failed with status {resp.status_code}."
            )

    async def search(
        self,
        collection_name: str,
        *,
        query_vector: Sequence[float],
        search_filter: SemanticSearchFilter,
        limit: int = 10,
        score_threshold: float | None = None,
    ) -> tuple[VectorSearchHit, ...]:
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not (1 <= limit <= MAX_SEARCH_LIMIT)
        ):
            raise ValidationError(
                f"limit must be an integer between 1 and {MAX_SEARCH_LIMIT}.",
                details={"field": "limit"},
            )
        if not isinstance(query_vector, (list, tuple)) or not query_vector:
            raise ValidationError(
                "query_vector must be a non-empty sequence of numbers.",
                details={"field": "query_vector"},
            )
        clean_vec = validate_embedding_vector(
            list(query_vector),
            expected_dimensions=len(query_vector),
            field="query_vector",
        )
        body: dict[str, Any] = {
            "vector": list(clean_vec),
            "filter": search_filter.to_qdrant_filter(),
            "limit": limit,
            "with_payload": True,
            "with_vector": False,
        }
        if score_threshold is not None:
            if (
                isinstance(score_threshold, bool)
                or not isinstance(score_threshold, (int, float))
                or not math.isfinite(float(score_threshold))
            ):
                raise ValidationError(
                    "score_threshold must be a finite number.",
                    details={"field": "score_threshold"},
                )
            body["score_threshold"] = float(score_threshold)

        resp = await self._request(
            "POST",
            f"/collections/{collection_name}/points/search",
            json_body=body,
        )
        if resp.status_code != 200:
            raise SemanticIndexResponseError(
                f"Qdrant search failed with status {resp.status_code}."
            )
        try:
            data = resp.json()
            raw_hits = data["result"]
            if not isinstance(raw_hits, list):
                raise TypeError("result must be a list")
        except (ValueError, KeyError, TypeError) as exc:
            raise SemanticIndexResponseError("Malformed Qdrant search response.") from exc

        hits: list[VectorSearchHit] = []
        for item in raw_hits:
            if not isinstance(item, Mapping):
                raise SemanticIndexResponseError("Malformed Qdrant search hit.")
            try:
                pid = uuid.UUID(str(item["id"]))
                score = float(item["score"])
            except (KeyError, ValueError, TypeError) as exc:
                raise SemanticIndexResponseError("Malformed Qdrant search hit fields.") from exc
            if not math.isfinite(score):
                raise SemanticIndexResponseError("Qdrant returned non-finite similarity score.")
            raw_payload = item.get("payload") or {}
            if not isinstance(raw_payload, Mapping):
                raise SemanticIndexResponseError("Malformed Qdrant hit payload.")
            hits.append(
                VectorSearchHit(
                    point_id=pid,
                    score=score,
                    payload=freeze_json_value(dict(raw_payload)),
                )
            )
        return tuple(hits)

    async def aclose(self) -> None:
        await self._client.aclose()


def create_qdrant_semantic_index(settings: Settings) -> QdrantSemanticIndex | None:
    """Instantiate ``QdrantSemanticIndex`` when ``qdrant_url`` is configured, else None."""
    if not settings.is_qdrant_configured or settings.qdrant_url is None:
        return None
    api_key = (
        settings.qdrant_api_key.get_secret_value()
        if settings.qdrant_api_key is not None
        else None
    )
    return QdrantSemanticIndex(
        base_url=settings.qdrant_url,
        api_key=api_key,
        timeout_seconds=settings.qdrant_timeout_seconds,
    )


__all__ = [
    "MAX_COLLECTION_NAME_LENGTH",
    "MAX_DELETE_POINTS",
    "MAX_SEARCH_LIMIT",
    "MAX_UPSERT_POINTS",
    "VECTOR_DISTANCE_VALUES",
    "QdrantSemanticIndex",
    "SemanticIndex",
    "SemanticIndexAuthError",
    "SemanticIndexConfigError",
    "SemanticIndexDimensionError",
    "SemanticIndexError",
    "SemanticIndexResponseError",
    "SemanticIndexTimeoutError",
    "SemanticIndexUnavailableError",
    "SemanticSearchFilter",
    "VectorDistance",
    "VectorPoint",
    "VectorSearchHit",
    "build_qdrant_collection_name",
    "create_qdrant_semantic_index",
]
