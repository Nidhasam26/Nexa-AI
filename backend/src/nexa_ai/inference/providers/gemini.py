"""Isolated async Google Gemini REST adapter built on HTTPX."""

import asyncio
import json
import logging
import random
import re
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from nexa_ai.inference.contracts import (
    InferenceRequest,
    InferenceResponse,
    InferenceStreamDelta,
    TokenUsage,
)
from nexa_ai.inference.errors import (
    InferenceAuthenticationError,
    InferenceConfigurationError,
    InferenceRateLimitError,
    InferenceResponseError,
    InferenceTimeoutError,
    InferenceUnavailableError,
)

logger = logging.getLogger("nexa_ai.inference.gemini")

DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_TRANSIENT_RETRYABLE_STATUSES = frozenset({502, 503, 504})
_MAX_TRANSIENT_RETRIES_CEILING = 2
_MIN_RETRY_REMAINING_SECONDS = 1.5


def _validate_model_name(model: str) -> str:
    cleaned = model.strip()
    if not _MODEL_NAME_RE.fullmatch(cleaned):
        raise InferenceConfigurationError("Configured Gemini model identifier is invalid.")
    return cleaned


def _parse_retry_after(raw_header: str | None) -> float | None:
    if not raw_header:
        return None
    try:
        parsed = float(raw_header.strip())
    except ValueError:
        return None
    return parsed if parsed >= 0.0 else None


def _parse_optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _is_gemini_invalid_key_payload(raw_bytes: bytes) -> bool:
    """Return True only when a Gemini 400 payload specifically indicates an invalid API key."""
    if not raw_bytes:
        return False
    try:
        parsed = json.loads(raw_bytes[:8192].decode("utf-8", errors="ignore"))
    except ValueError:
        return False
    err = parsed.get("error") if isinstance(parsed, dict) else None
    if not isinstance(err, dict):
        return False
    details = err.get("details")
    if isinstance(details, list):
        for item in details:
            if isinstance(item, dict) and item.get("reason") == "API_KEY_INVALID":
                return True
    msg = err.get("message")
    return isinstance(msg, str) and "api key not valid" in msg.lower()


class GeminiInferenceProvider:
    """Async Google Gemini adapter using the Generative Language REST API over HTTPX.

    Security guarantees:
      - Sends ``NEXA_GEMINI_API_KEY`` strictly via the ``x-goog-api-key`` header
        (never in query parameters or URLs).
      - Never includes API keys, prompts, completions, or raw provider response
        bodies in logs, ``__repr__``, or raised exceptions.
    """

    def __init__(
        self,
        *,
        api_key: str,
        default_model: str = DEFAULT_GEMINI_MODEL,
        base_url: str = DEFAULT_GEMINI_BASE_URL,
        timeout_seconds: float = 30.0,
        max_transient_retries: int = 1,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise InferenceConfigurationError("GeminiInferenceProvider requires a non-empty key.")
        cleaned_base = base_url.strip().rstrip("/")
        if not cleaned_base.startswith(("https://", "http://")):
            raise InferenceConfigurationError("Gemini base URL must start with http:// or https://.")
        if timeout_seconds <= 0.0:
            raise InferenceConfigurationError("Gemini timeout_seconds must be positive.")
        if (
            isinstance(max_transient_retries, bool)
            or not isinstance(max_transient_retries, int)
            or not (0 <= max_transient_retries <= _MAX_TRANSIENT_RETRIES_CEILING)
        ):
            raise InferenceConfigurationError(
                "Gemini max_transient_retries must be between 0 and "
                f"{_MAX_TRANSIENT_RETRIES_CEILING}."
            )

        self._api_key = cleaned_key
        self._default_model = _validate_model_name(default_model)
        self._base_url = cleaned_base
        self._timeout_seconds = timeout_seconds
        self._max_transient_retries = max_transient_retries
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
        )

    def __repr__(self) -> str:
        return (
            f"GeminiInferenceProvider(default_model={self._default_model!r}, "
            f"base_url={self._base_url!r})"
        )

    @property
    def provider_name(self) -> str:
        """Return stable provider identifier."""
        return "gemini"

    @property
    def default_model(self) -> str:
        """Return server-configured default Gemini model."""
        return self._default_model

    @staticmethod
    def _build_payload(request: InferenceRequest) -> dict[str, Any]:
        """Translate provider-agnostic ``InferenceRequest`` to Gemini REST payload.

        Combines ``config.system_instruction`` and any ``role='system'`` history
        messages in chronological order into Gemini's top-level ``systemInstruction``.
        Maps ``user`` -> ``user`` and ``assistant`` -> ``model``.
        """
        system_parts: list[str] = []
        if request.config.system_instruction and request.config.system_instruction.strip():
            system_parts.append(request.config.system_instruction.strip())

        contents: list[dict[str, Any]] = []
        for msg in request.messages:
            if msg.role == "system":
                system_parts.append(msg.content)
                continue
            gemini_role = "model" if msg.role == "assistant" else "user"
            contents.append(
                {
                    "role": gemini_role,
                    "parts": [{"text": msg.content}],
                }
            )

        payload: dict[str, Any] = {"contents": contents}
        if system_parts:
            payload["systemInstruction"] = {
                "parts": [{"text": "\n\n".join(system_parts)}],
            }

        gen_config: dict[str, Any] = {}
        if request.config.temperature is not None:
            gen_config["temperature"] = request.config.temperature
        if request.config.top_p is not None:
            gen_config["topP"] = request.config.top_p
        if request.config.max_output_tokens is not None:
            gen_config["maxOutputTokens"] = request.config.max_output_tokens
        if gen_config:
            payload["generationConfig"] = gen_config

        return payload

    def _parse_success_payload(
        self,
        data: Any,
        *,
        model: str,
        latency_ms: float,
    ) -> InferenceResponse:
        if not isinstance(data, dict):
            raise InferenceResponseError(
                provider=self.provider_name,
                reason="malformed_payload",
            )

        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            prompt_feedback = data.get("promptFeedback")
            block_reason = (
                prompt_feedback.get("blockReason")
                if isinstance(prompt_feedback, dict)
                and isinstance(prompt_feedback.get("blockReason"), str)
                else None
            )
            reason = "prompt_blocked" if block_reason else "empty_candidates"
            raise InferenceResponseError(
                provider=self.provider_name,
                reason=reason,
            )

        first_candidate = candidates[0]
        if not isinstance(first_candidate, dict):
            raise InferenceResponseError(
                provider=self.provider_name,
                reason="malformed_candidate",
            )

        finish_reason_raw = first_candidate.get("finishReason")
        finish_reason = (
            finish_reason_raw.lower() if isinstance(finish_reason_raw, str) else None
        )

        content_obj = first_candidate.get("content")
        parts = content_obj.get("parts") if isinstance(content_obj, dict) else None
        if not isinstance(parts, list):
            raise InferenceResponseError(
                provider=self.provider_name,
                reason="empty_or_blocked_content",
            )

        text_chunks = [
            part["text"]
            for part in parts
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        combined_text = "".join(text_chunks)
        if not combined_text or not combined_text.strip():
            raise InferenceResponseError(
                provider=self.provider_name,
                reason="empty_or_blocked_content",
            )

        usage: TokenUsage | None = None
        usage_raw = data.get("usageMetadata")
        if isinstance(usage_raw, dict):
            prompt_tokens = _parse_optional_int(usage_raw.get("promptTokenCount"))
            completion_tokens = _parse_optional_int(usage_raw.get("candidatesTokenCount"))
            total_tokens = _parse_optional_int(usage_raw.get("totalTokenCount"))
            if any(v is not None for v in (prompt_tokens, completion_tokens, total_tokens)):
                usage = TokenUsage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                )

        provider_request_id = (
            data["responseId"] if isinstance(data.get("responseId"), str) else None
        )

        return InferenceResponse(
            content=combined_text,
            provider=self.provider_name,
            model=model,
            finish_reason=finish_reason,
            usage=usage,
            latency_ms=latency_ms,
            provider_request_id=provider_request_id,
        )

    def _parse_stream_chunk(self, data: Any) -> InferenceStreamDelta:
        """Parse one Gemini SSE JSON chunk into a provider-independent delta."""
        if not isinstance(data, dict):
            raise InferenceResponseError(
                provider=self.provider_name,
                reason="malformed_stream_chunk",
            )

        candidates = data.get("candidates")
        text = ""
        finish_reason: str | None = None

        if isinstance(candidates, list) and candidates:
            first_candidate = candidates[0]
            if not isinstance(first_candidate, dict):
                raise InferenceResponseError(
                    provider=self.provider_name,
                    reason="malformed_stream_chunk",
                )
            finish_reason_raw = first_candidate.get("finishReason")
            if isinstance(finish_reason_raw, str):
                finish_reason = finish_reason_raw.lower()
            content_obj = first_candidate.get("content")
            parts = content_obj.get("parts") if isinstance(content_obj, dict) else None
            if isinstance(parts, list):
                text = "".join(
                    part["text"]
                    for part in parts
                    if isinstance(part, dict) and isinstance(part.get("text"), str)
                )
        else:
            prompt_feedback = data.get("promptFeedback")
            if (
                isinstance(prompt_feedback, dict)
                and isinstance(prompt_feedback.get("blockReason"), str)
            ):
                raise InferenceResponseError(
                    provider=self.provider_name,
                    reason="prompt_blocked",
                )

        usage: TokenUsage | None = None
        usage_raw = data.get("usageMetadata")
        if isinstance(usage_raw, dict):
            prompt_tokens = _parse_optional_int(usage_raw.get("promptTokenCount"))
            completion_tokens = _parse_optional_int(usage_raw.get("candidatesTokenCount"))
            total_tokens = _parse_optional_int(usage_raw.get("totalTokenCount"))
            if any(v is not None for v in (prompt_tokens, completion_tokens, total_tokens)):
                usage = TokenUsage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                )

        provider_request_id = (
            data["responseId"] if isinstance(data.get("responseId"), str) else None
        )

        return InferenceStreamDelta(
            text=text,
            finish_reason=finish_reason,
            usage=usage,
            provider_request_id=provider_request_id,
        )

    def _raise_for_upstream_status(
        self,
        *,
        status_code: int,
        retry_after_header: str | None,
        model: str,
        latency_ms: float,
        is_invalid_api_key: bool = False,
    ) -> None:
        if status_code in {401, 403} or (status_code == 400 and is_invalid_api_key):
            logger.error(
                "Gemini provider rejected authentication credentials",
                extra={
                    "provider": self.provider_name,
                    "model": model,
                    "upstream_status": status_code,
                    "latency_ms": latency_ms,
                },
            )
            raise InferenceAuthenticationError(provider=self.provider_name)

        if status_code == 429:
            retry_after = _parse_retry_after(retry_after_header)
            logger.warning(
                "Gemini provider rate limit reached",
                extra={
                    "provider": self.provider_name,
                    "model": model,
                    "upstream_status": status_code,
                    "retry_after_seconds": retry_after,
                    "latency_ms": latency_ms,
                },
            )
            raise InferenceRateLimitError(
                provider=self.provider_name,
                retry_after_seconds=retry_after,
            )

        if 500 <= status_code <= 599:
            logger.warning(
                "Gemini provider returned server error",
                extra={
                    "provider": self.provider_name,
                    "model": model,
                    "upstream_status": status_code,
                    "latency_ms": latency_ms,
                },
            )
            raise InferenceUnavailableError(provider=self.provider_name)

        if status_code != 200:
            logger.warning(
                "Gemini provider rejected request with non-200 status",
                extra={
                    "provider": self.provider_name,
                    "model": model,
                    "upstream_status": status_code,
                    "latency_ms": latency_ms,
                },
            )
            raise InferenceResponseError(
                provider=self.provider_name,
                reason="upstream_rejected_request",
            )

    def _compute_transient_retry_delay(
        self,
        *,
        attempt: int,
        deadline: float,
        status_code: int,
        model: str,
    ) -> float | None:
        """Compute bounded jittered retry delay or return None if budget/ceiling prohibits retry."""
        if (
            attempt >= self._max_transient_retries
            or status_code not in _TRANSIENT_RETRYABLE_STATUSES
        ):
            return None
        remaining = deadline - time.monotonic()
        if remaining < _MIN_RETRY_REMAINING_SECONDS:
            return None
        delay = min(0.35, max(0.05, 0.1 * (attempt + 1) + random.uniform(0.0, 0.08)))
        if remaining - delay < 1.0:
            return None
        logger.warning(
            "Transient Gemini upstream availability error; retrying within timeout budget",
            extra={
                "provider": self.provider_name,
                "model": model,
                "upstream_status": status_code,
                "attempt": attempt + 1,
                "max_attempts": self._max_transient_retries + 1,
            },
        )
        return delay

    async def _sleep_transient_backoff(
        self,
        *,
        attempt: int,
        deadline: float,
        status_code: int,
        model: str,
    ) -> bool:
        """Sleep briefly before one bounded retry if budget and retry limit permit."""
        delay = self._compute_transient_retry_delay(
            attempt=attempt,
            deadline=deadline,
            status_code=status_code,
            model=model,
        )
        if delay is None:
            return False
        await asyncio.sleep(delay)
        return True

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        """Execute a non-streaming ``generateContent`` call against Google Gemini."""
        model = _validate_model_name(request.config.model or self._default_model)
        url = f"{self._base_url}/models/{model}:generateContent"
        payload = self._build_payload(request)
        headers = {
            "x-goog-api-key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        total_timeout = (
            float(request.timeout_seconds)
            if request.timeout_seconds is not None
            else float(self._timeout_seconds)
        )
        deadline = time.monotonic() + total_timeout

        response: httpx.Response | None = None
        start = time.perf_counter()
        for attempt in range(self._max_transient_retries + 1):
            remaining = max(0.1, deadline - time.monotonic())
            timeout = httpx.Timeout(min(total_timeout, remaining))
            attempt_start = time.perf_counter()
            try:
                response = await self._client.post(
                    url,
                    json=payload,
                    headers=headers,
                    follow_redirects=False,
                    timeout=timeout,
                )
            except httpx.TimeoutException as exc:
                latency_ms = round((time.perf_counter() - attempt_start) * 1000.0, 2)
                logger.warning(
                    "Gemini inference request timed out",
                    extra={
                        "provider": self.provider_name,
                        "model": model,
                        "latency_ms": latency_ms,
                        "error_type": type(exc).__name__,
                    },
                )
                raise InferenceTimeoutError(provider=self.provider_name) from None
            except httpx.HTTPError as exc:
                latency_ms = round((time.perf_counter() - attempt_start) * 1000.0, 2)
                logger.warning(
                    "Gemini inference transport error",
                    extra={
                        "provider": self.provider_name,
                        "model": model,
                        "latency_ms": latency_ms,
                        "error_type": type(exc).__name__,
                    },
                )
                raise InferenceUnavailableError(provider=self.provider_name) from None

            if await self._sleep_transient_backoff(
                attempt=attempt,
                deadline=deadline,
                status_code=response.status_code,
                model=model,
            ):
                continue
            break

        assert response is not None
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        invalid_key = (
            response.status_code == 400 and _is_gemini_invalid_key_payload(response.content)
        )
        self._raise_for_upstream_status(
            status_code=response.status_code,
            retry_after_header=response.headers.get("retry-after"),
            model=model,
            latency_ms=latency_ms,
            is_invalid_api_key=invalid_key,
        )

        try:
            body = response.json()
        except ValueError:
            logger.warning(
                "Gemini provider returned non-JSON payload",
                extra={
                    "provider": self.provider_name,
                    "model": model,
                    "latency_ms": latency_ms,
                },
            )
            raise InferenceResponseError(
                provider=self.provider_name,
                reason="malformed_json",
            ) from None

        result = self._parse_success_payload(body, model=model, latency_ms=latency_ms)
        logger.info(
            "Gemini inference completed",
            extra={
                "provider": self.provider_name,
                "model": result.model,
                "finish_reason": result.finish_reason,
                "latency_ms": result.latency_ms,
                "total_tokens": result.usage.total_tokens if result.usage else None,
            },
        )
        return result

    async def stream(
        self,
        request: InferenceRequest,
    ) -> AsyncIterator[InferenceStreamDelta]:
        """Stream incremental text deltas from Gemini ``:streamGenerateContent?alt=sse``.

        Sends ``NEXA_GEMINI_API_KEY`` strictly via ``x-goog-api-key`` header and closes
        the underlying HTTPX stream immediately upon completion, error, or cancellation.
        """
        model = _validate_model_name(request.config.model or self._default_model)
        url = f"{self._base_url}/models/{model}:streamGenerateContent"
        payload = self._build_payload(request)
        headers = {
            "x-goog-api-key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        idle_timeout = (
            request.timeout_seconds
            if request.timeout_seconds is not None
            else self._timeout_seconds
        )

        start = time.perf_counter()
        deadline = time.monotonic() + float(idle_timeout)
        chunk_count = 0

        def _decode_event_lines(lines: list[str]) -> InferenceStreamDelta | None:
            raw_data = "\n".join(lines).strip()
            if not raw_data or raw_data == "[DONE]":
                return None
            try:
                parsed = json.loads(raw_data)
            except ValueError:
                raise InferenceResponseError(
                    provider=self.provider_name,
                    reason="malformed_stream_chunk",
                ) from None
            return self._parse_stream_chunk(parsed)

        try:
            for attempt in range(self._max_transient_retries + 1):
                retry_delay: float | None = None
                remaining = max(0.1, deadline - time.monotonic())
                attempt_read_timeout = min(idle_timeout, remaining)
                attempt_timeout = httpx.Timeout(
                    connect=min(10.0, attempt_read_timeout),
                    read=attempt_read_timeout,
                    write=min(10.0, attempt_read_timeout),
                    pool=min(10.0, attempt_read_timeout),
                )
                async with self._client.stream(
                    "POST",
                    url,
                    params={"alt": "sse"},
                    json=payload,
                    headers=headers,
                    follow_redirects=False,
                    timeout=attempt_timeout,
                ) as response:
                    retry_delay = self._compute_transient_retry_delay(
                        attempt=attempt,
                        deadline=deadline,
                        status_code=response.status_code,
                        model=model,
                    )
                    if retry_delay is None:
                        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
                        invalid_key = False
                        if response.status_code == 400:
                            err_chunks: list[bytes] = []
                            total_err_bytes = 0
                            async for err_chunk in response.aiter_bytes():
                                if not err_chunk:
                                    continue
                                rem = 8192 - total_err_bytes
                                if rem <= 0:
                                    break
                                err_chunks.append(err_chunk[:rem])
                                total_err_bytes += min(len(err_chunk), rem)
                                if total_err_bytes >= 8192:
                                    break
                            invalid_key = _is_gemini_invalid_key_payload(b"".join(err_chunks))
                        self._raise_for_upstream_status(
                            status_code=response.status_code,
                            retry_after_header=response.headers.get("retry-after"),
                            model=model,
                            latency_ms=latency_ms,
                            is_invalid_api_key=invalid_key,
                        )

                        data_lines: list[str] = []
                        async for raw_line in response.aiter_lines():
                            line = raw_line.rstrip("\r")
                            if not line:
                                if data_lines:
                                    delta = _decode_event_lines(data_lines)
                                    data_lines.clear()
                                    if delta is not None:
                                        chunk_count += 1
                                        yield delta
                                continue
                            if line.startswith(":"):
                                continue
                            if line.startswith("data:"):
                                data_lines.append(line[5:].lstrip(" "))

                        if data_lines:
                            delta = _decode_event_lines(data_lines)
                            data_lines.clear()
                            if delta is not None:
                                chunk_count += 1
                                yield delta
                        break
                if retry_delay is None:
                    break
                # Wait outside the stream context so the failed connection returns to pool first.
                await asyncio.sleep(retry_delay)
        except httpx.TimeoutException as exc:
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            logger.warning(
                "Gemini streaming inference timed out",
                extra={
                    "provider": self.provider_name,
                    "model": model,
                    "latency_ms": latency_ms,
                    "chunk_count": chunk_count,
                    "error_type": type(exc).__name__,
                },
            )
            raise InferenceTimeoutError(provider=self.provider_name) from None
        except httpx.HTTPError as exc:
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            logger.warning(
                "Gemini streaming transport error",
                extra={
                    "provider": self.provider_name,
                    "model": model,
                    "latency_ms": latency_ms,
                    "chunk_count": chunk_count,
                    "error_type": type(exc).__name__,
                },
            )
            raise InferenceUnavailableError(provider=self.provider_name) from None

        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        logger.info(
            "Gemini streaming inference completed",
            extra={
                "provider": self.provider_name,
                "model": model,
                "latency_ms": latency_ms,
                "chunk_count": chunk_count,
            },
        )

    async def aclose(self) -> None:
        """Close the owned HTTPX async client cleanly."""
        if self._owns_client:
            await self._client.aclose()


__all__ = [
    "DEFAULT_GEMINI_BASE_URL",
    "DEFAULT_GEMINI_MODEL",
    "GeminiInferenceProvider",
]
