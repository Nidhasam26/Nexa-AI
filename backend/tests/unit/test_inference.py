"""Unit tests for inference contracts, mock provider, Gemini HTTPX adapter, and factory."""

from __future__ import annotations

import json
import secrets
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ValidationError
from nexa_ai.inference import (
    GeminiInferenceProvider,
    GenerationConfig,
    InferenceAuthenticationError,
    InferenceConfigurationError,
    InferenceMessage,
    InferenceProvider,
    InferenceRateLimitError,
    InferenceRequest,
    InferenceResponseError,
    InferenceTimeoutError,
    InferenceUnavailableError,
    MockInferenceProvider,
    TokenUsage,
    create_inference_provider,
)

pytestmark = pytest.mark.unit


def test_inference_contracts_validation_and_usage_metadata() -> None:
    msg = InferenceMessage(role="user", content="Hello")
    assert msg.role == "user"

    with pytest.raises(ValidationError):
        InferenceMessage(role="user", content="   ")

    with pytest.raises(ValidationError):
        GenerationConfig(temperature=2.5)
    with pytest.raises(ValidationError):
        GenerationConfig(top_p=0.0)
    with pytest.raises(ValidationError):
        GenerationConfig(max_output_tokens=0)

    with pytest.raises(ValidationError):
        InferenceRequest(messages=())
    with pytest.raises(ValidationError):
        InferenceRequest(messages=(InferenceMessage(role="system", content="Only system"),))
    with pytest.raises(ValidationError):
        InferenceRequest(messages=(msg,), timeout_seconds=0.0)

    usage = TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    assert usage.to_metadata() == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
    }


async def test_mock_inference_provider_determinism_and_fault_injection() -> None:
    provider = MockInferenceProvider(default_model="nexa-mock-test")
    assert isinstance(provider, InferenceProvider)

    req = InferenceRequest(
        messages=(
            InferenceMessage(role="user", content="First question"),
            InferenceMessage(role="assistant", content="First answer"),
            InferenceMessage(role="user", content="Second question"),
        ),
        config=GenerationConfig(system_instruction="Be concise"),
    )
    resp = await provider.generate(req)
    assert resp.provider == "mock"
    assert resp.model == "nexa-mock-test"
    assert resp.content == "[mock:nexa-mock-test:turn=2] Second question"
    assert resp.finish_reason == "stop"
    assert resp.usage is not None and resp.usage.total_tokens is not None
    assert len(provider.calls) == 1

    # Simulated failure modes map to provider-independent typed exceptions.
    provider.set_failure_mode("timeout")
    with pytest.raises(InferenceTimeoutError) as timeout_err:
        await provider.generate(req)
    assert timeout_err.value.status_code == 504
    assert timeout_err.value.retryable is True

    provider.set_failure_mode("auth")
    with pytest.raises(InferenceAuthenticationError) as auth_err:
        await provider.generate(req)
    assert auth_err.value.status_code == 502
    assert auth_err.value.retryable is False

    provider.set_failure_mode("rate_limit")
    with pytest.raises(InferenceRateLimitError) as rl_err:
        await provider.generate(req)
    assert rl_err.value.status_code == 503
    assert rl_err.value.error_code == "inference_provider_rate_limited"
    assert rl_err.value.details["upstream_throttled"] is True
    assert rl_err.value.retry_after_seconds == 30.0

    provider.set_failure_mode("unavailable")
    with pytest.raises(InferenceUnavailableError) as unavail_err:
        await provider.generate(req)
    assert unavail_err.value.status_code == 503

    for mode in ("malformed", "empty"):
        provider.set_failure_mode(mode)  # type: ignore[arg-type]
        with pytest.raises(InferenceResponseError) as resp_err:
            await provider.generate(req)
        assert resp_err.value.status_code == 502

    await provider.aclose()
    assert provider.is_closed is True


async def test_gemini_adapter_request_mapping_headers_and_success_parsing() -> None:
    secret_key = "AIzaSySecretUnitTestKey_DoNotLeak999"
    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            status_code=200,
            json={
                "responseId": "gem-resp-001",
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "role": "model",
                            "parts": [{"text": "Hello "}, {"text": "from Gemini!"}],
                        },
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 14,
                    "candidatesTokenCount": 6,
                    "totalTokenCount": 20,
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        provider = GeminiInferenceProvider(
            api_key=secret_key,
            default_model="gemini-2.5-flash",
            base_url="https://generativelanguage.googleapis.com/v1beta",
            http_client=client,
        )
        assert secret_key not in repr(provider)

        req = InferenceRequest(
            messages=(
                InferenceMessage(role="system", content="Historical system note."),
                InferenceMessage(role="user", content="Hi Gemini"),
                InferenceMessage(role="assistant", content="Hi user"),
                InferenceMessage(role="user", content="Summarize status"),
            ),
            config=GenerationConfig(
                temperature=0.3,
                top_p=0.9,
                max_output_tokens=256,
                system_instruction="Server system prompt.",
            ),
        )
        resp = await provider.generate(req)

    # API key sent strictly via header, NEVER in URL query string.
    assert "key=" not in captured["url"]
    assert secret_key not in captured["url"]
    assert captured["url"].endswith("/models/gemini-2.5-flash:generateContent")
    assert captured["headers"]["x-goog-api-key"] == secret_key

    # Payload structure matches Gemini generateContent schema.
    body = captured["body"]
    assert body["systemInstruction"] == {
        "parts": [{"text": "Server system prompt.\n\nHistorical system note."}]
    }
    assert body["contents"] == [
        {"role": "user", "parts": [{"text": "Hi Gemini"}]},
        {"role": "model", "parts": [{"text": "Hi user"}]},
        {"role": "user", "parts": [{"text": "Summarize status"}]},
    ]
    assert body["generationConfig"] == {
        "temperature": 0.3,
        "topP": 0.9,
        "maxOutputTokens": 256,
    }

    assert resp.content == "Hello from Gemini!"
    assert resp.provider == "gemini"
    assert resp.model == "gemini-2.5-flash"
    assert resp.finish_reason == "stop"
    assert resp.provider_request_id == "gem-resp-001"
    assert resp.usage == TokenUsage(prompt_tokens=14, completion_tokens=6, total_tokens=20)
    assert resp.latency_ms is not None and resp.latency_ms >= 0.0


@pytest.mark.parametrize(
    ("status_code", "response_kwargs", "expected_exc", "expected_status", "expected_code"),
    [
        (
            401,
            {"json": {"error": {"message": "API_KEY_INVALID RAW_UPSTREAM_LEAK"}}},
            InferenceAuthenticationError,
            502,
            "inference_provider_auth_error",
        ),
        (
            403,
            {"json": {"error": {"message": "PERMISSION_DENIED RAW_UPSTREAM_LEAK"}}},
            InferenceAuthenticationError,
            502,
            "inference_provider_auth_error",
        ),
        (
            429,
            {
                "headers": {"Retry-After": "12"},
                "json": {"error": {"message": "RESOURCE_EXHAUSTED RAW_UPSTREAM_LEAK"}},
            },
            InferenceRateLimitError,
            503,
            "inference_provider_rate_limited",
        ),
        (
            503,
            {"json": {"error": {"message": "UNAVAILABLE RAW_UPSTREAM_LEAK"}}},
            InferenceUnavailableError,
            503,
            "inference_unavailable",
        ),
        (
            400,
            {"json": {"error": {"message": "BAD_REQUEST RAW_UPSTREAM_LEAK"}}},
            InferenceResponseError,
            502,
            "inference_invalid_response",
        ),
        (
            200,
            {"content": b"not-valid-json RAW_UPSTREAM_LEAK"},
            InferenceResponseError,
            502,
            "inference_invalid_response",
        ),
        (
            200,
            {"json": {"candidates": [], "promptFeedback": {"blockReason": "SAFETY"}}},
            InferenceResponseError,
            502,
            "inference_invalid_response",
        ),
        (
            200,
            {"json": {"candidates": [{"content": {"parts": [{"text": "   "}]}}]}},
            InferenceResponseError,
            502,
            "inference_invalid_response",
        ),
    ],
)
async def test_gemini_adapter_error_mapping_never_leaks_secrets_or_raw_bodies(
    status_code: int,
    response_kwargs: dict[str, Any],
    expected_exc: type[Exception],
    expected_status: int,
    expected_code: str,
) -> None:
    secret_key = "AIzaSyTopSecretGeminiKey_42"
    secret_prompt = "PRIVATE_USER_PROMPT_PAYLOAD"

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=status_code, **response_kwargs)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        req = InferenceRequest(messages=(InferenceMessage(role="user", content=secret_prompt),))

        with pytest.raises(expected_exc) as exc_info:
            await provider.generate(req)

    err = exc_info.value
    assert getattr(err, "status_code", None) == expected_status
    assert getattr(err, "error_code", None) == expected_code
    serialized_err = f"{err} {getattr(err, 'details', {})}"
    assert secret_key not in serialized_err
    assert secret_prompt not in serialized_err
    assert "RAW_UPSTREAM_LEAK" not in serialized_err


async def test_gemini_adapter_transport_timeout_and_network_errors() -> None:
    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    def _network_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    req = InferenceRequest(messages=(InferenceMessage(role="user", content="Ping"),))

    async with httpx.AsyncClient(transport=httpx.MockTransport(_timeout_handler)) as client:
        provider = GeminiInferenceProvider(api_key="AIzaSyKeyTest", http_client=client)
        with pytest.raises(InferenceTimeoutError) as err:
            await provider.generate(req)
        assert err.value.status_code == 504
        assert err.value.retryable is True

    async with httpx.AsyncClient(transport=httpx.MockTransport(_network_handler)) as client:
        provider = GeminiInferenceProvider(api_key="AIzaSyKeyTest", http_client=client)
        with pytest.raises(InferenceUnavailableError) as err:
            await provider.generate(req)
        assert err.value.status_code == 503
        assert err.value.retryable is True


def test_create_inference_provider_factory_and_production_guards() -> None:
    none_settings = Settings(_env_file=None, env="testing")
    assert none_settings.inference_provider == "none"
    assert create_inference_provider(none_settings) is None

    mock_settings = Settings(_env_file=None, env="testing", inference_provider="mock")
    mock_provider = create_inference_provider(mock_settings)
    assert isinstance(mock_provider, MockInferenceProvider)
    assert mock_provider.default_model == "nexa-mock-v1"

    strong_secret = SecretStr(secrets.token_urlsafe(48))
    with pytest.raises(InferenceConfigurationError):
        create_inference_provider(
            Settings(
                _env_file=None,
                env="production",
                secret_key=strong_secret,
                cors_origins="https://app.nexa.example",
                allowed_hosts="api.nexa.example",
                inference_provider="mock",
            )
        )

    with pytest.raises(InferenceConfigurationError):
        create_inference_provider(
            Settings(
                _env_file=None,
                env="development",
                inference_provider="gemini",
                gemini_api_key=None,
            )
        )

    gemini_provider = create_inference_provider(
        Settings(
            _env_file=None,
            env="development",
            inference_provider="gemini",
            gemini_api_key=SecretStr("AIzaSyFactoryTestKey_123456"),
        )
    )
    assert isinstance(gemini_provider, GeminiInferenceProvider)
    assert gemini_provider.default_model == "gemini-2.5-flash"
