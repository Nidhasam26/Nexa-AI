"""Provider-agnostic AI inference contracts and protocol definitions."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from nexa_ai.core.exceptions import ValidationError

InferenceRole = Literal["system", "user", "assistant"]
INFERENCE_ROLE_VALUES: tuple[InferenceRole, ...] = ("system", "user", "assistant")


@dataclass(frozen=True, slots=True)
class InferenceMessage:
    """Provider-independent conversation message passed to an inference adapter."""

    role: InferenceRole
    content: str

    def __post_init__(self) -> None:
        if self.role not in INFERENCE_ROLE_VALUES:
            raise ValidationError(
                "Unsupported inference message role.",
                details={"field": "role"},
            )
        if not self.content or not self.content.strip():
            raise ValidationError(
                "Inference message content cannot be empty.",
                details={"field": "content"},
            )


@dataclass(frozen=True, slots=True)
class GenerationConfig:
    """Provider-independent text generation controls."""

    model: str | None = None
    temperature: float | None = None
    max_output_tokens: int | None = None
    top_p: float | None = None
    system_instruction: str | None = None

    def __post_init__(self) -> None:
        if self.model is not None and not self.model.strip():
            raise ValidationError(
                "Model identifier cannot be blank.",
                details={"field": "model"},
            )
        if self.temperature is not None and not (0.0 <= self.temperature <= 2.0):
            raise ValidationError(
                "Temperature must be between 0.0 and 2.0.",
                details={"field": "temperature"},
            )
        if self.max_output_tokens is not None and self.max_output_tokens < 1:
            raise ValidationError(
                "max_output_tokens must be at least 1.",
                details={"field": "max_output_tokens"},
            )
        if self.top_p is not None and not (0.0 < self.top_p <= 1.0):
            raise ValidationError(
                "top_p must be in the interval (0.0, 1.0].",
                details={"field": "top_p"},
            )


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Normalized token accounting reported by an inference provider when available."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None

    def to_metadata(self) -> dict[str, int]:
        """Serialize non-null token counts for JSON-safe message metadata."""
        data: dict[str, int] = {}
        if self.prompt_tokens is not None:
            data["prompt_tokens"] = self.prompt_tokens
        if self.completion_tokens is not None:
            data["completion_tokens"] = self.completion_tokens
        if self.total_tokens is not None:
            data["total_tokens"] = self.total_tokens
        return data


@dataclass(frozen=True, slots=True)
class InferenceRequest:
    """Provider-independent input bundle for a single non-streaming generation call."""

    messages: tuple[InferenceMessage, ...]
    config: GenerationConfig = field(default_factory=GenerationConfig)
    request_id: str | None = None
    timeout_seconds: float | None = None

    def __post_init__(self) -> None:
        if not self.messages:
            raise ValidationError(
                "Inference request must include at least one message.",
                details={"field": "messages"},
            )
        if not any(msg.role != "system" for msg in self.messages):
            raise ValidationError(
                "Inference request must include at least one user or assistant message.",
                details={"field": "messages"},
            )
        if self.timeout_seconds is not None and self.timeout_seconds <= 0.0:
            raise ValidationError(
                "Inference timeout must be greater than zero.",
                details={"field": "timeout_seconds"},
            )


@dataclass(frozen=True, slots=True)
class InferenceResponse:
    """Provider-independent output returned by an inference provider."""

    content: str
    provider: str
    model: str
    finish_reason: str | None = None
    usage: TokenUsage | None = None
    latency_ms: float | None = None
    provider_request_id: str | None = None


@dataclass(frozen=True, slots=True)
class InferenceStreamDelta:
    """Provider-independent incremental output delta emitted during streaming."""

    text: str = ""
    finish_reason: str | None = None
    usage: TokenUsage | None = None
    provider_request_id: str | None = None


@runtime_checkable
class InferenceProvider(Protocol):
    """Protocol implemented by all AI inference providers in Nexa-AI."""

    @property
    def provider_name(self) -> str:
        """Stable identifier of the backing inference provider."""
        ...

    @property
    def default_model(self) -> str:
        """Default server-configured model identifier for this provider."""
        ...

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        """Execute a single non-streaming inference call."""
        ...

    async def aclose(self) -> None:
        """Release any underlying transport or client resources cleanly."""
        ...


@runtime_checkable
class StreamingInferenceProvider(InferenceProvider, Protocol):
    """Extension protocol for inference providers supporting async delta streaming."""

    def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamDelta]:
        """Yield incremental ``InferenceStreamDelta`` chunks from the provider."""
        ...


__all__ = [
    "INFERENCE_ROLE_VALUES",
    "GenerationConfig",
    "InferenceMessage",
    "InferenceProvider",
    "InferenceRequest",
    "InferenceResponse",
    "InferenceRole",
    "InferenceStreamDelta",
    "StreamingInferenceProvider",
    "TokenUsage",
]
