"""Provider-independent embedding contracts, deterministic mock, and Gemini REST adapter.

This module is strictly decoupled from chat-generation contracts and from
Qdrant. Neither document text nor upstream API keys are ever logged.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import struct
from dataclasses import dataclass
from typing import Any, Final, Literal, Protocol, runtime_checkable

import httpx

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ConfigurationError, NexaError, ValidationError
from nexa_ai.knowledge.contracts import _require_valid_utf8

logger = logging.getLogger("nexa_ai.knowledge.embeddings")

EmbeddingTaskType = Literal["retrieval_document", "retrieval_query"]
EMBEDDING_TASK_TYPES: Final[tuple[EmbeddingTaskType, ...]] = (
    "retrieval_document",
    "retrieval_query",
)

DEFAULT_GEMINI_EMBEDDING_MODEL: Final[str] = "gemini-embedding-001"
DEFAULT_MOCK_EMBEDDING_MODEL: Final[str] = "nexa-mock-embed-v1"
DEFAULT_EMBEDDING_DIMENSIONS: Final[int] = 768
MAX_EMBEDDING_TEXTS: Final[int] = 100
MAX_EMBEDDING_TEXT_CHARS: Final[int] = 8192
MIN_EMBEDDING_DIMENSIONS: Final[int] = 16
MAX_EMBEDDING_DIMENSIONS: Final[int] = 4096

_MODEL_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_embedding_model_name(model: str) -> str:
    """Validate and normalize an embedding model identifier."""
    if not isinstance(model, str):
        raise EmbeddingConfigurationError("Embedding model identifier must be a string.")
    cleaned = model.strip()
    if not _MODEL_NAME_RE.fullmatch(cleaned):
        raise EmbeddingConfigurationError("Configured embedding model identifier is invalid.")
    return cleaned


def validate_embedding_dimensions(dimensions: int, *, field: str = "dimensions") -> int:
    """Validate embedding vector dimensionality bounds."""
    if (
        isinstance(dimensions, bool)
        or not isinstance(dimensions, int)
        or not (MIN_EMBEDDING_DIMENSIONS <= dimensions <= MAX_EMBEDDING_DIMENSIONS)
    ):
        raise ValidationError(
            f"{field} must be an integer between {MIN_EMBEDDING_DIMENSIONS} "
            f"and {MAX_EMBEDDING_DIMENSIONS}.",
            details={"field": field},
        )
    return dimensions


def validate_embedding_vector(
    values: Any,
    *,
    expected_dimensions: int,
    field: str = "vector",
) -> tuple[float, ...]:
    """Validate that a vector has exact length and contains only finite floats."""
    if not isinstance(values, (list, tuple)):
        raise ValidationError(f"{field} must be a sequence of numbers.", details={"field": field})
    if len(values) != expected_dimensions:
        raise ValidationError(
            f"{field} length {len(values)} does not match expected {expected_dimensions}.",
            details={"field": field, "expected_dimensions": expected_dimensions},
        )
    cleaned: list[float] = []
    for item in values:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValidationError(
                f"{field} must contain only finite numeric values.",
                details={"field": field},
            )
        num = float(item)
        if not math.isfinite(num):
            raise ValidationError(
                f"{field} contains non-finite numeric value.",
                details={"field": field},
            )
        cleaned.append(num)
    return tuple(cleaned)


class EmbeddingConfigurationError(ConfigurationError):
    """Raised when embedding provider configuration is invalid or incomplete."""

    status_code = 500
    error_code = "embedding_configuration_error"


class EmbeddingError(NexaError):
    """Base error for runtime failures during embedding generation."""

    status_code = 502
    error_code = "embedding_error"

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        retryable: bool = False,
        error_code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        merged_details: dict[str, Any] = {
            "provider": provider,
            "retryable": retryable,
        }
        if details:
            merged_details.update(details)
        super().__init__(
            message,
            error_code=error_code,
            status_code=status_code,
            details=merged_details,
        )
        self.provider = provider
        self.retryable = retryable


class EmbeddingAuthenticationError(EmbeddingError):
    """Raised when the upstream embedding provider rejects configured credentials."""

    status_code = 502
    error_code = "embedding_provider_auth_error"

    def __init__(self, *, provider: str) -> None:
        super().__init__(
            "Embedding provider authentication failed.",
            provider=provider,
            retryable=False,
        )


class EmbeddingRateLimitError(EmbeddingError):
    """Raised when the upstream embedding provider rate-limits requests."""

    status_code = 429
    error_code = "embedding_rate_limited"

    def __init__(self, *, provider: str) -> None:
        super().__init__(
            "Embedding provider rate limit exceeded.",
            provider=provider,
            retryable=True,
        )


class EmbeddingTimeoutError(EmbeddingError):
    """Raised when an embedding request exceeds its timeout budget."""

    status_code = 504
    error_code = "embedding_timeout"

    def __init__(self, *, provider: str) -> None:
        super().__init__(
            "Embedding request timed out.",
            provider=provider,
            retryable=True,
        )


class EmbeddingUnavailableError(EmbeddingError):
    """Raised when the embedding provider is unreachable or returns 5xx."""

    status_code = 503
    error_code = "embedding_unavailable"

    def __init__(self, *, provider: str) -> None:
        super().__init__(
            "Embedding provider is temporarily unavailable.",
            provider=provider,
            retryable=True,
        )


class EmbeddingResponseError(EmbeddingError):
    """Raised when an embedding response is malformed or violates vector invariants."""

    status_code = 502
    error_code = "embedding_response_error"

    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(
            message,
            provider=provider,
            retryable=False,
        )


@dataclass(frozen=True, slots=True)
class EmbeddingRequest:
    """Validated provider-independent batch embedding request."""

    texts: tuple[str, ...]
    dimensions: int | None = None
    task_type: EmbeddingTaskType = "retrieval_document"

    def __post_init__(self) -> None:
        if not isinstance(self.texts, tuple) or not self.texts:
            raise ValidationError(
                "texts must be a non-empty tuple of strings.",
                details={"field": "texts"},
            )
        if len(self.texts) > MAX_EMBEDDING_TEXTS:
            raise ValidationError(
                f"Batch cannot exceed {MAX_EMBEDDING_TEXTS} texts.",
                details={"field": "texts"},
            )
        cleaned: list[str] = []
        for idx, raw in enumerate(self.texts):
            if not isinstance(raw, str):
                raise ValidationError(
                    f"Text entry at index {idx} must be a string.",
                    details={"field": "texts", "index": idx},
                )
            _require_valid_utf8(raw, field="texts")
            if "\x00" in raw:
                raise ValidationError(
                    "texts cannot contain NUL characters.",
                    details={"field": "texts", "index": idx},
                )
            stripped = raw.strip()
            if not stripped:
                raise ValidationError(
                    f"Text entry at index {idx} cannot be blank.",
                    details={"field": "texts", "index": idx},
                )
            if len(stripped) > MAX_EMBEDDING_TEXT_CHARS:
                raise ValidationError(
                    f"Text entry at index {idx} exceeds {MAX_EMBEDDING_TEXT_CHARS} characters.",
                    details={"field": "texts", "index": idx},
                )
            cleaned.append(stripped)
        object.__setattr__(self, "texts", tuple(cleaned))
        if self.dimensions is not None:
            validate_embedding_dimensions(self.dimensions, field="dimensions")
        if self.task_type not in EMBEDDING_TASK_TYPES:
            raise ValidationError(
                "Unsupported embedding task_type.",
                details={"field": "task_type"},
            )


@dataclass(frozen=True, slots=True)
class EmbeddingResponse:
    """Validated provider-independent batch embedding response."""

    vectors: tuple[tuple[float, ...], ...]
    provider: str
    model: str
    dimensions: int

    def __post_init__(self) -> None:
        validate_embedding_dimensions(self.dimensions, field="dimensions")
        if not self.vectors:
            raise ValidationError(
                "EmbeddingResponse must contain at least one vector.",
                details={"field": "vectors"},
            )
        validated: list[tuple[float, ...]] = []
        for vec in self.vectors:
            validated.append(
                validate_embedding_vector(
                    vec,
                    expected_dimensions=self.dimensions,
                    field="vectors",
                )
            )
        object.__setattr__(self, "vectors", tuple(validated))


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Provider-independent async embedding generation interface."""

    @property
    def provider_name(self) -> str:
        """Return canonical provider identifier."""
        ...

    @property
    def model_id(self) -> str:
        """Return configured embedding model identifier."""
        ...

    @property
    def dimensions(self) -> int:
        """Return default output vector dimensionality."""
        ...

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        """Generate dense vectors for ``request.texts``."""
        ...

    async def aclose(self) -> None:
        """Release underlying HTTP/network resources."""
        ...


class DeterministicMockEmbeddingProvider:
    """Deterministic offline hash-based embedding provider for tests and local dev.

    WARNING: This provider does NOT produce genuine semantic embeddings; it maps
    identical ``(model_id, dimensions, task_type, text)`` inputs to repeatable
    unit-normalized vectors via SHA-256 expansion.
    """

    provider_name = "mock"

    def __init__(
        self,
        *,
        model_id: str = DEFAULT_MOCK_EMBEDDING_MODEL,
        dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS,
    ) -> None:
        self._model_id = validate_embedding_model_name(model_id)
        self._dimensions = validate_embedding_dimensions(dimensions, field="dimensions")

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        target_dims = request.dimensions if request.dimensions is not None else self._dimensions
        vectors: list[tuple[float, ...]] = []
        for text in request.texts:
            raw_vals: list[float] = []
            counter = 0
            while len(raw_vals) < target_dims:
                seed = f"{self._model_id}:{target_dims}:{request.task_type}:{counter}:{text}"
                digest = hashlib.sha256(seed.encode("utf-8")).digest()
                for offset in range(0, len(digest), 4):
                    if len(raw_vals) >= target_dims:
                        break
                    (uint_val,) = struct.unpack(">I", digest[offset : offset + 4])
                    # Map uint32 uniformly into [-1.0, 1.0].
                    raw_vals.append((uint_val / 2_147_483_647.5) - 1.0)
                counter += 1
            norm = math.sqrt(sum(v * v for v in raw_vals)) or 1.0
            vectors.append(tuple(v / norm for v in raw_vals))
        return EmbeddingResponse(
            vectors=tuple(vectors),
            provider=self.provider_name,
            model=self._model_id,
            dimensions=target_dims,
        )

    async def aclose(self) -> None:
        return None


class GeminiEmbeddingProvider:
    """Async Google Gemini REST embedding adapter built on HTTPX."""

    provider_name = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        model_id: str = DEFAULT_GEMINI_EMBEDDING_MODEL,
        dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        timeout_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        clean_key = api_key.strip() if isinstance(api_key, str) else ""
        if not clean_key:
            raise EmbeddingConfigurationError("Gemini API key is required for embeddings.")
        self._api_key = clean_key
        self._model_id = validate_embedding_model_name(model_id)
        self._dimensions = validate_embedding_dimensions(dimensions, field="dimensions")
        clean_base = base_url.strip().rstrip("/")
        if not clean_base.startswith(("https://", "http://")):
            raise EmbeddingConfigurationError(
                "Gemini embedding base_url must start with https:// or http://."
            )
        self._base_url = clean_base
        if timeout_seconds <= 0.0:
            raise EmbeddingConfigurationError("Embedding timeout_seconds must be positive.")
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds, connect=min(10.0, timeout_seconds)),
            transport=transport,
        )

    def __repr__(self) -> str:
        return (
            f"GeminiEmbeddingProvider(model_id={self._model_id!r}, "
            f"dimensions={self._dimensions}, base_url={self._base_url!r})"
        )

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        target_dims = request.dimensions if request.dimensions is not None else self._dimensions
        task_enum = (
            "RETRIEVAL_DOCUMENT"
            if request.task_type == "retrieval_document"
            else "RETRIEVAL_QUERY"
        )
        model_path = f"models/{self._model_id}"
        url = f"{self._base_url}/{model_path}:batchEmbedContents"
        payload = {
            "requests": [
                {
                    "model": model_path,
                    "content": {"parts": [{"text": text}]},
                    "taskType": task_enum,
                    "outputDimensionality": target_dims,
                }
                for text in request.texts
            ]
        }
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self._api_key,
        }

        try:
            resp = await self._client.post(
                url,
                json=payload,
                headers=headers,
                follow_redirects=False,
            )
        except httpx.TimeoutException as exc:
            logger.warning(
                "Gemini embedding request timed out",
                extra={"provider": self.provider_name, "error_type": type(exc).__name__},
            )
            raise EmbeddingTimeoutError(provider=self.provider_name) from None
        except httpx.HTTPError as exc:
            logger.warning(
                "Gemini embedding transport error",
                extra={"provider": self.provider_name, "error_type": type(exc).__name__},
            )
            raise EmbeddingUnavailableError(provider=self.provider_name) from None

        if resp.status_code in (401, 403):
            raise EmbeddingAuthenticationError(provider=self.provider_name)
        if resp.status_code == 400:
            try:
                err_json = json.loads(resp.content[:8192].decode("utf-8", errors="ignore"))
            except ValueError:
                err_json = None
            err_obj = err_json.get("error") if isinstance(err_json, dict) else None
            details = err_obj.get("details") if isinstance(err_obj, dict) else None
            msg = err_obj.get("message") if isinstance(err_obj, dict) else None
            is_invalid_key = (
                isinstance(details, list)
                and any(
                    isinstance(d, dict) and d.get("reason") == "API_KEY_INVALID"
                    for d in details
                )
            ) or (isinstance(msg, str) and "api key not valid" in msg.lower())
            if is_invalid_key:
                raise EmbeddingAuthenticationError(provider=self.provider_name)
        if resp.status_code == 429:
            raise EmbeddingRateLimitError(provider=self.provider_name)
        if resp.status_code >= 500:
            raise EmbeddingUnavailableError(provider=self.provider_name)
        if resp.status_code != 200:
            raise EmbeddingResponseError(
                f"Embedding provider returned unexpected status {resp.status_code}.",
                provider=self.provider_name,
            )

        try:
            data = resp.json()
        except ValueError as exc:
            raise EmbeddingResponseError(
                "Embedding provider returned invalid JSON.",
                provider=self.provider_name,
            ) from exc

        embeddings = data.get("embeddings") if isinstance(data, dict) else None
        if not isinstance(embeddings, list) or len(embeddings) != len(request.texts):
            raise EmbeddingResponseError(
                "Embedding provider returned mismatched embedding count.",
                provider=self.provider_name,
            )

        vectors: list[tuple[float, ...]] = []
        for entry in embeddings:
            raw_vals = entry.get("values") if isinstance(entry, dict) else None
            try:
                vectors.append(
                    validate_embedding_vector(
                        raw_vals,
                        expected_dimensions=target_dims,
                        field="values",
                    )
                )
            except ValidationError as exc:
                raise EmbeddingResponseError(
                    "Embedding provider returned invalid vector values or dimensions.",
                    provider=self.provider_name,
                ) from exc

        return EmbeddingResponse(
            vectors=tuple(vectors),
            provider=self.provider_name,
            model=self._model_id,
            dimensions=target_dims,
        )

    async def aclose(self) -> None:
        await self._client.aclose()


def create_embedding_provider(settings: Settings) -> EmbeddingProvider | None:
    """Instantiate the configured ``EmbeddingProvider`` or return None when ``'none'``."""
    provider = settings.embedding_provider
    if provider == "none":
        return None

    if provider == "mock":
        if settings.env in {"production", "staging"}:
            raise EmbeddingConfigurationError(
                f"Mock embedding provider is forbidden in '{settings.env}'."
            )
        return DeterministicMockEmbeddingProvider(
            model_id=settings.resolved_embedding_model,
            dimensions=settings.embedding_dimensions,
        )

    if provider == "gemini":
        raw_key = (
            settings.gemini_api_key.get_secret_value().strip()
            if settings.gemini_api_key is not None
            else ""
        )
        if not raw_key:
            raise EmbeddingConfigurationError(
                "NEXA_GEMINI_API_KEY is required when NEXA_EMBEDDING_PROVIDER='gemini'."
            )
        return GeminiEmbeddingProvider(
            api_key=raw_key,
            model_id=settings.resolved_embedding_model,
            dimensions=settings.embedding_dimensions,
            base_url=settings.gemini_base_url,
            timeout_seconds=settings.inference_timeout_seconds,
        )

    raise EmbeddingConfigurationError(f"Unsupported embedding provider '{provider}'.")


__all__ = [
    "DEFAULT_EMBEDDING_DIMENSIONS",
    "DEFAULT_GEMINI_EMBEDDING_MODEL",
    "DEFAULT_MOCK_EMBEDDING_MODEL",
    "EMBEDDING_TASK_TYPES",
    "MAX_EMBEDDING_DIMENSIONS",
    "MAX_EMBEDDING_TEXTS",
    "MAX_EMBEDDING_TEXT_CHARS",
    "MIN_EMBEDDING_DIMENSIONS",
    "DeterministicMockEmbeddingProvider",
    "EmbeddingAuthenticationError",
    "EmbeddingConfigurationError",
    "EmbeddingError",
    "EmbeddingProvider",
    "EmbeddingRateLimitError",
    "EmbeddingRequest",
    "EmbeddingResponse",
    "EmbeddingResponseError",
    "EmbeddingTaskType",
    "EmbeddingTimeoutError",
    "EmbeddingUnavailableError",
    "GeminiEmbeddingProvider",
    "create_embedding_provider",
    "validate_embedding_dimensions",
    "validate_embedding_model_name",
    "validate_embedding_vector",
]
