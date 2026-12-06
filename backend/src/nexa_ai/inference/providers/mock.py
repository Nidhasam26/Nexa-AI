"""Deterministic mock inference provider for local development and automated tests."""

import asyncio
import time
from collections.abc import Callable
from typing import Literal

from nexa_ai.inference.contracts import InferenceRequest, InferenceResponse, TokenUsage
from nexa_ai.inference.errors import (
    InferenceAuthenticationError,
    InferenceRateLimitError,
    InferenceResponseError,
    InferenceTimeoutError,
    InferenceUnavailableError,
)

MockFailureMode = Literal[
    "timeout",
    "auth",
    "rate_limit",
    "unavailable",
    "malformed",
    "empty",
]


class MockInferenceProvider:
    """Deterministic, zero-network inference provider with configurable fault injection.

    Never permitted in ``production`` or ``staging`` environments (enforced by
    ``validate_runtime_security`` and ``create_inference_provider``).
    """

    def __init__(
        self,
        *,
        default_model: str = "nexa-mock-v1",
        fixed_response: str | None = None,
        response_factory: Callable[[InferenceRequest], str] | None = None,
        delay_seconds: float = 0.0,
        failure_mode: MockFailureMode | None = None,
    ) -> None:
        self._default_model = default_model
        self._fixed_response = fixed_response
        self._response_factory = response_factory
        self._delay_seconds = max(0.0, delay_seconds)
        self._failure_mode = failure_mode
        self._calls: list[InferenceRequest] = []
        self._closed = False

    @property
    def provider_name(self) -> str:
        """Return stable mock provider identifier."""
        return "mock"

    @property
    def default_model(self) -> str:
        """Return default mock model identifier."""
        return self._default_model

    @property
    def calls(self) -> tuple[InferenceRequest, ...]:
        """Return recorded requests for test assertions."""
        return tuple(self._calls)

    @property
    def is_closed(self) -> bool:
        """Return True after ``aclose()`` has been called."""
        return self._closed

    def set_failure_mode(self, failure_mode: MockFailureMode | None) -> None:
        """Configure or clear simulated provider failures for tests."""
        self._failure_mode = failure_mode

    def set_delay(self, delay_seconds: float) -> None:
        """Configure artificial async delay for concurrency and pool tests."""
        self._delay_seconds = max(0.0, delay_seconds)

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        """Return a deterministic response or raise a configured simulated error."""
        start = time.perf_counter()
        self._calls.append(request)

        if self._delay_seconds > 0.0:
            await asyncio.sleep(self._delay_seconds)

        if self._failure_mode == "timeout":
            raise InferenceTimeoutError(provider=self.provider_name)
        if self._failure_mode == "auth":
            raise InferenceAuthenticationError(provider=self.provider_name)
        if self._failure_mode == "rate_limit":
            raise InferenceRateLimitError(
                provider=self.provider_name,
                retry_after_seconds=30.0,
            )
        if self._failure_mode == "unavailable":
            raise InferenceUnavailableError(provider=self.provider_name)
        if self._failure_mode == "malformed":
            raise InferenceResponseError(
                provider=self.provider_name,
                reason="malformed_json",
            )
        if self._failure_mode == "empty":
            raise InferenceResponseError(
                provider=self.provider_name,
                reason="empty_or_blocked_content",
            )

        model = request.config.model or self._default_model
        if self._response_factory is not None:
            content = self._response_factory(request)
        elif self._fixed_response is not None:
            content = self._fixed_response
        else:
            last_user = next(
                (msg.content for msg in reversed(request.messages) if msg.role == "user"),
                request.messages[-1].content,
            )
            turn_count = sum(1 for msg in request.messages if msg.role == "user")
            content = f"[mock:{model}:turn={turn_count}] {last_user.strip()}"

        if not content or not content.strip():
            raise InferenceResponseError(
                provider=self.provider_name,
                reason="empty_or_blocked_content",
            )

        prompt_tokens = sum(max(1, len(msg.content.split())) for msg in request.messages)
        if request.config.system_instruction:
            prompt_tokens += max(1, len(request.config.system_instruction.split()))
        completion_tokens = max(1, len(content.split()))
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)

        return InferenceResponse(
            content=content,
            provider=self.provider_name,
            model=model,
            finish_reason="stop",
            usage=TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
            latency_ms=latency_ms,
            provider_request_id=f"mock-req-{len(self._calls)}",
        )

    async def aclose(self) -> None:
        """Mark the mock provider closed."""
        self._closed = True


__all__ = ["MockFailureMode", "MockInferenceProvider"]
