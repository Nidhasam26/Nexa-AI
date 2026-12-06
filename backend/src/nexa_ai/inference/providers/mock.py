"""Deterministic mock inference provider for local development and automated tests."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from typing import Literal

from nexa_ai.inference.contracts import (
    InferenceRequest,
    InferenceResponse,
    InferenceStreamDelta,
    TokenUsage,
)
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
        chunk_delay_seconds: float = 0.0,
        failure_mode: MockFailureMode | None = None,
        fail_after_chunks: int | None = None,
    ) -> None:
        self._default_model = default_model
        self._fixed_response = fixed_response
        self._response_factory = response_factory
        self._delay_seconds = max(0.0, delay_seconds)
        self._chunk_delay_seconds = max(0.0, chunk_delay_seconds)
        self._failure_mode = failure_mode
        self._fail_after_chunks = fail_after_chunks
        self._calls: list[InferenceRequest] = []
        self._cancelled_streams = 0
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

    @property
    def cancelled_streams(self) -> int:
        """Return the number of mock streams aborted via cancellation."""
        return self._cancelled_streams

    def set_failure_mode(
        self,
        failure_mode: MockFailureMode | None,
        *,
        fail_after_chunks: int | None = None,
    ) -> None:
        """Configure or clear simulated provider failures for tests."""
        self._failure_mode = failure_mode
        self._fail_after_chunks = fail_after_chunks

    def set_delay(
        self,
        delay_seconds: float,
        *,
        chunk_delay_seconds: float | None = None,
    ) -> None:
        """Configure artificial async delay for concurrency and pool tests."""
        self._delay_seconds = max(0.0, delay_seconds)
        if chunk_delay_seconds is not None:
            self._chunk_delay_seconds = max(0.0, chunk_delay_seconds)

    def _raise_configured_failure(self) -> None:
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

    def _build_deterministic_content(self, request: InferenceRequest, *, model: str) -> str:
        if self._response_factory is not None:
            return self._response_factory(request)
        if self._fixed_response is not None:
            return self._fixed_response
        last_user = next(
            (msg.content for msg in reversed(request.messages) if msg.role == "user"),
            request.messages[-1].content,
        )
        turn_count = sum(1 for msg in request.messages if msg.role == "user")
        return f"[mock:{model}:turn={turn_count}] {last_user.strip()}"

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        """Return a deterministic response or raise a configured simulated error."""
        start = time.perf_counter()
        self._calls.append(request)

        if self._delay_seconds > 0.0:
            await asyncio.sleep(self._delay_seconds)

        if self._failure_mode is not None:
            self._raise_configured_failure()

        model = request.config.model or self._default_model
        content = self._build_deterministic_content(request, model=model)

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

    async def stream(
        self,
        request: InferenceRequest,
    ) -> AsyncIterator[InferenceStreamDelta]:
        """Yield deterministic incremental chunks with optional delay & mid-stream faults."""
        self._calls.append(request)
        call_number = len(self._calls)
        model = request.config.model or self._default_model

        try:
            if self._delay_seconds > 0.0:
                await asyncio.sleep(self._delay_seconds)

            if self._failure_mode is not None and (
                self._fail_after_chunks is None or self._fail_after_chunks <= 0
            ):
                self._raise_configured_failure()

            content = self._build_deterministic_content(request, model=model)
            if not content or not content.strip():
                # Emit nothing so empty-response handling is exercised cleanly.
                yield InferenceStreamDelta(
                    text="",
                    finish_reason="stop",
                    provider_request_id=f"mock-stream-{call_number}",
                )
                return

            words = content.split(" ")
            pieces = [word if idx == 0 else f" {word}" for idx, word in enumerate(words)]
            prompt_tokens = sum(max(1, len(msg.content.split())) for msg in request.messages)
            if request.config.system_instruction:
                prompt_tokens += max(1, len(request.config.system_instruction.split()))
            completion_tokens = max(1, len(content.split()))

            for idx, piece in enumerate(pieces):
                if self._chunk_delay_seconds > 0.0:
                    await asyncio.sleep(self._chunk_delay_seconds)

                is_last = idx == len(pieces) - 1
                yield InferenceStreamDelta(
                    text=piece,
                    finish_reason="stop" if is_last else None,
                    usage=(
                        TokenUsage(
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            total_tokens=prompt_tokens + completion_tokens,
                        )
                        if is_last
                        else None
                    ),
                    provider_request_id=f"mock-stream-{call_number}",
                )

                if (
                    self._failure_mode is not None
                    and self._fail_after_chunks is not None
                    and (idx + 1) >= self._fail_after_chunks
                ):
                    self._raise_configured_failure()
        except asyncio.CancelledError:
            self._cancelled_streams += 1
            raise

    async def aclose(self) -> None:
        """Mark the mock provider closed."""
        self._closed = True


__all__ = ["MockFailureMode", "MockInferenceProvider"]
