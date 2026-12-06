"""Provider-agnostic AI inference contracts, error types, adapters, and factory."""

from nexa_ai.inference.contracts import (
    INFERENCE_ROLE_VALUES,
    GenerationConfig,
    InferenceMessage,
    InferenceProvider,
    InferenceRequest,
    InferenceResponse,
    InferenceRole,
    InferenceStreamDelta,
    StreamingInferenceProvider,
    TokenUsage,
)
from nexa_ai.inference.errors import (
    InferenceAuthenticationError,
    InferenceConfigurationError,
    InferenceError,
    InferenceRateLimitError,
    InferenceResponseError,
    InferenceTimeoutError,
    InferenceUnavailableError,
)
from nexa_ai.inference.factory import create_inference_provider
from nexa_ai.inference.providers import (
    DEFAULT_GEMINI_BASE_URL,
    DEFAULT_GEMINI_MODEL,
    GeminiInferenceProvider,
    MockFailureMode,
    MockInferenceProvider,
)

MODULE_STATUS = "active"

__all__ = [
    "DEFAULT_GEMINI_BASE_URL",
    "DEFAULT_GEMINI_MODEL",
    "INFERENCE_ROLE_VALUES",
    "MODULE_STATUS",
    "GeminiInferenceProvider",
    "GenerationConfig",
    "InferenceAuthenticationError",
    "InferenceConfigurationError",
    "InferenceError",
    "InferenceMessage",
    "InferenceProvider",
    "InferenceRateLimitError",
    "InferenceRequest",
    "InferenceResponse",
    "InferenceResponseError",
    "InferenceRole",
    "InferenceStreamDelta",
    "InferenceTimeoutError",
    "InferenceUnavailableError",
    "MockFailureMode",
    "MockInferenceProvider",
    "StreamingInferenceProvider",
    "TokenUsage",
    "create_inference_provider",
]
