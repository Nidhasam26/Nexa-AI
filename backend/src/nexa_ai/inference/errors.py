"""Provider-independent AI inference exception hierarchy.

All inference exceptions inherit from ``NexaError`` so API error handlers return
standardized JSON envelopes without exposing API keys, prompts, completions,
or raw upstream provider responses.
"""

from typing import Any

from nexa_ai.core.exceptions import ConfigurationError, NexaError


class InferenceConfigurationError(ConfigurationError):
    """Raised when inference provider configuration is invalid or incomplete."""

    status_code = 500
    error_code = "inference_configuration_error"


class InferenceError(NexaError):
    """Base error for runtime failures during external or mock AI inference."""

    status_code = 502
    error_code = "inference_error"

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


class InferenceAuthenticationError(InferenceError):
    """Raised when the upstream AI provider rejects configured credentials.

    Intentionally maps to HTTP 502 (never HTTP 401) so Nexa-AI clients do not
    confuse an upstream provider key issue with an expired user Bearer JWT.
    """

    status_code = 502
    error_code = "inference_provider_auth_error"

    def __init__(
        self,
        *,
        provider: str,
        message: str = "AI provider authentication failed.",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            provider=provider,
            retryable=False,
            details=details,
        )


class InferenceRateLimitError(InferenceError):
    """Raised when the upstream AI provider throttles requests (HTTP 429 upstream).

    Intentionally maps to HTTP 503 with ``error_code='inference_provider_rate_limited'``
    and ``upstream_throttled=True`` to distinguish upstream provider quota throttling
    from Nexa-AI client-side HTTP 429 rate limiting.
    """

    status_code = 503
    error_code = "inference_provider_rate_limited"

    def __init__(
        self,
        *,
        provider: str,
        retry_after_seconds: float | None = None,
        message: str = "AI provider is currently rate limited. Please retry later.",
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = {"upstream_throttled": True}
        if retry_after_seconds is not None:
            extra["retry_after_seconds"] = retry_after_seconds
        if details:
            extra.update(details)
        super().__init__(
            message,
            provider=provider,
            retryable=True,
            details=extra,
        )
        self.retry_after_seconds = retry_after_seconds


class InferenceTimeoutError(InferenceError):
    """Raised when an AI provider call exceeds the configured timeout."""

    status_code = 504
    error_code = "inference_timeout"

    def __init__(
        self,
        *,
        provider: str,
        message: str = "AI provider request timed out.",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            provider=provider,
            retryable=True,
            details=details,
        )


class InferenceUnavailableError(InferenceError):
    """Raised when an AI provider is unreachable or returns a transient 5xx error."""

    status_code = 503
    error_code = "inference_unavailable"

    def __init__(
        self,
        *,
        provider: str,
        message: str = "AI provider is temporarily unavailable.",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            provider=provider,
            retryable=True,
            details=details,
        )


class InferenceResponseError(InferenceError):
    """Raised when an AI provider returns malformed, empty, blocked, or invalid output."""

    status_code = 502
    error_code = "inference_invalid_response"

    def __init__(
        self,
        *,
        provider: str,
        reason: str = "invalid_response",
        message: str = "AI provider returned an invalid or empty response.",
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = {"reason": reason}
        if details:
            extra.update(details)
        super().__init__(
            message,
            provider=provider,
            retryable=False,
            details=extra,
        )
        self.reason = reason


__all__ = [
    "InferenceAuthenticationError",
    "InferenceConfigurationError",
    "InferenceError",
    "InferenceRateLimitError",
    "InferenceResponseError",
    "InferenceTimeoutError",
    "InferenceUnavailableError",
]
