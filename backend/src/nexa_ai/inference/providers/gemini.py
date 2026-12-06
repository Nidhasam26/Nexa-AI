"""Isolated async Google Gemini REST adapter built on HTTPX."""

import logging
import re
import time
from typing import Any

import httpx

from nexa_ai.inference.contracts import (
    InferenceRequest,
    InferenceResponse,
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
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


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

        self._api_key = cleaned_key
        self._default_model = _validate_model_name(default_model)
        self._base_url = cleaned_base
        self._timeout_seconds = timeout_seconds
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
        timeout = (
            httpx.Timeout(request.timeout_seconds)
            if request.timeout_seconds is not None
            else httpx.Timeout(self._timeout_seconds)
        )

        start = time.perf_counter()
        try:
            response = await self._client.post(
                url,
                json=payload,
                headers=headers,
                timeout=timeout,
            )
        except httpx.TimeoutException as exc:
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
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
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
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

        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        status_code = response.status_code

        if status_code in {401, 403}:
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
            retry_after = _parse_retry_after(response.headers.get("retry-after"))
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

    async def aclose(self) -> None:
        """Close the owned HTTPX async client cleanly."""
        if self._owns_client:
            await self._client.aclose()


__all__ = [
    "DEFAULT_GEMINI_BASE_URL",
    "DEFAULT_GEMINI_MODEL",
    "GeminiInferenceProvider",
]
