"""Unit tests for inference contracts, mock provider, Gemini HTTPX adapter, and factory."""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import AsyncIterator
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
    InferenceStreamDelta,
    InferenceTimeoutError,
    InferenceUnavailableError,
    MockInferenceProvider,
    StreamingInferenceProvider,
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
            400,
            {
                "json": {
                    "error": {
                        "code": 400,
                        "message": "API key not valid. Please pass a valid API key.",
                        "details": [{"reason": "API_KEY_INVALID"}],
                    }
                }
            },
            InferenceAuthenticationError,
            502,
            "inference_provider_auth_error",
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
    assert gemini_provider.default_model == "gemini-3.5-flash-lite"


async def test_mock_inference_provider_streaming_deltas_mid_stream_failure_and_cancellation() -> (
    None
):
    provider = MockInferenceProvider(
        default_model="nexa-mock-stream",
        fixed_response="alpha beta gamma",
    )
    assert isinstance(provider, StreamingInferenceProvider)
    req = InferenceRequest(messages=(InferenceMessage(role="user", content="Stream test"),))

    deltas = [delta async for delta in provider.stream(req)]
    assert "".join(d.text for d in deltas) == "alpha beta gamma"
    assert deltas[-1].finish_reason == "stop"
    assert deltas[-1].usage is not None and deltas[-1].usage.completion_tokens == 3

    # Mid-stream failure emits first chunk then raises InferenceUnavailableError.
    provider.set_failure_mode("unavailable", fail_after_chunks=1)
    received: list[str] = []
    with pytest.raises(InferenceUnavailableError):
        async for delta in provider.stream(req):
            received.append(delta.text)
    assert received == ["alpha"]

    # Cancelling a slow mock stream increments cancelled_streams cleanly.
    provider.set_failure_mode(None)
    provider.set_delay(0.0, chunk_delay_seconds=0.5)

    async def _consume() -> None:
        async for _ in provider.stream(req):
            pass

    task = asyncio.create_task(_consume())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert provider.cancelled_streams == 1


async def test_gemini_adapter_streaming_sse_parsing_headers_errors_and_cancellation() -> None:
    secret_key = "AIzaSyGeminiStreamSecret_555"
    captured: dict[str, Any] = {}
    stream_closed = False

    class _TrackedAsyncByteStream(httpx.AsyncByteStream):
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks

        async def __aiter__(self) -> AsyncIterator[bytes]:
            for chunk in self._chunks:
                yield chunk

        async def aclose(self) -> None:
            nonlocal stream_closed
            stream_closed = True

    sse_chunks = [
        b": keepalive\n\n",
        (
            b'data: {"responseId":"gs-1","candidates":[{"content":{"role":"model",'
            b'"parts":[{"text":"Hello "}]}}]}\n\n'
        ),
        (
            b'data: {"responseId":"gs-1","candidates":[{"finishReason":"STOP",'
            b'"content":{"role":"model","parts":[{"text":"world!"}]}}],'
            b'"usageMetadata":{"promptTokenCount":9,"candidatesTokenCount":2,'
            b'"totalTokenCount":11}}\n\n'
        ),
    ]

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        return httpx.Response(
            status_code=200,
            headers={"content-type": "text/event-stream"},
            stream=_TrackedAsyncByteStream(sse_chunks),
        )

    req = InferenceRequest(
        messages=(InferenceMessage(role="user", content="PRIVATE_STREAM_PROMPT"),),
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ok_handler)) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        assert isinstance(provider, StreamingInferenceProvider)
        deltas = [d async for d in provider.stream(req)]

    assert stream_closed is True
    assert "alt=sse" in captured["url"]
    assert "key=" not in captured["url"]
    assert secret_key not in captured["url"]
    assert captured["headers"]["x-goog-api-key"] == secret_key
    assert [d.text for d in deltas] == ["Hello ", "world!"]
    assert deltas[-1].finish_reason == "stop"
    assert deltas[-1].usage == TokenUsage(prompt_tokens=9, completion_tokens=2, total_tokens=11)

    # Mid-stream cancellation closes the underlying HTTPX stream cleanly.
    stream_closed = False

    class _InfiniteByteStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield (
                b'data: {"candidates":[{"content":{"role":"model",'
                b'"parts":[{"text":"first "}]}}]}\n\n'
            )
            await asyncio.sleep(10.0)

        async def aclose(self) -> None:
            nonlocal stream_closed
            stream_closed = True

    def _slow_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=200,
            headers={"content-type": "text/event-stream"},
            stream=_InfiniteByteStream(),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_slow_handler)) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        ait = provider.stream(req)
        first: InferenceStreamDelta = await anext(ait)
        assert first.text == "first "
        await ait.aclose()
    assert stream_closed is True

    # Upstream 429 and malformed SSE chunk map safely without leaking secrets or raw bodies.
    def _rate_limit_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=429,
            headers={"Retry-After": "9"},
            json={"error": {"message": "RAW_STREAM_THROTTLE_SECRET"}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_rate_limit_handler)) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        with pytest.raises(InferenceRateLimitError) as rl_err:
            async for _ in provider.stream(req):
                pass
    assert rl_err.value.status_code == 503
    assert rl_err.value.error_code == "inference_provider_rate_limited"
    assert rl_err.value.details["upstream_throttled"] is True
    assert "RAW_STREAM_THROTTLE_SECRET" not in f"{rl_err.value} {rl_err.value.details}"
    assert secret_key not in f"{rl_err.value} {rl_err.value.details}"

    def _bad_chunk_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=200,
            headers={"content-type": "text/event-stream"},
            content=b"data: {not-json-RAW_BAD_BODY}\n\n",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_bad_chunk_handler)) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        with pytest.raises(InferenceResponseError) as bad_err:
            async for _ in provider.stream(req):
                pass
    assert bad_err.value.reason == "malformed_stream_chunk"
    assert "RAW_BAD_BODY" not in f"{bad_err.value} {bad_err.value.details}"

    # Stream 400 API_KEY_INVALID -> InferenceAuthenticationError; 302 does not redirect.
    def _invalid_key_stream_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=400,
            json={
                "error": {
                    "code": 400,
                    "message": "API key not valid. Please pass a valid API key.",
                    "details": [{"reason": "API_KEY_INVALID"}],
                }
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_invalid_key_stream_handler)
    ) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        with pytest.raises(InferenceAuthenticationError) as stream_auth_err:
            async for _ in provider.stream(req):
                pass
        assert secret_key not in f"{stream_auth_err.value}"

    redirect_hits = 0

    def _redirect_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal redirect_hits
        redirect_hits += 1
        return httpx.Response(302, headers={"location": "https://evil.example/steal"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_redirect_handler),
        follow_redirects=True,
    ) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        with pytest.raises(InferenceResponseError):
            await provider.generate(req)
        with pytest.raises(InferenceResponseError):
            async for _ in provider.stream(req):
                pass
    assert redirect_hits == 2


async def test_gemini_adapter_bounded_transient_503_retry_and_secret_safety() -> None:
    """503 recovers within 1 retry, stops at ceiling on persistent 503, never retries 401."""
    secret_key = "AIzaSyBoundedRetrySecret_99"
    req = InferenceRequest(messages=(InferenceMessage(role="user", content="Ping"),))

    # 1. Transient 503 -> 200 succeeds cleanly on generate() with exactly 2 calls.
    gen_calls = 0

    def _transient_then_ok(_request: httpx.Request) -> httpx.Response:
        nonlocal gen_calls
        gen_calls += 1
        if gen_calls == 1:
            return httpx.Response(503, json={"error": {"message": "upstream overloaded"}})
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": "Recovered"}]}, "finishReason": "STOP"}
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_transient_then_ok)) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        res = await provider.generate(req)
    assert res.content == "Recovered"
    assert gen_calls == 2

    # 2. Persistent 503 stops after max_transient_retries=1 (2 total attempts) -> Unavailable.
    persistent_calls = 0

    def _always_503(_request: httpx.Request) -> httpx.Response:
        nonlocal persistent_calls
        persistent_calls += 1
        return httpx.Response(503, json={"error": {"message": "RAW_503_BODY"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_always_503)) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        with pytest.raises(InferenceUnavailableError) as err_503:
            await provider.generate(req)
    assert persistent_calls == 2
    assert secret_key not in f"{err_503.value}"
    assert "RAW_503_BODY" not in f"{err_503.value}"

    # 3. Pre-first-chunk stream 503 -> 200 recovers cleanly; 401 never retries (1 attempt only).
    stream_calls = 0

    def _stream_503_then_ok(_request: httpx.Request) -> httpx.Response:
        nonlocal stream_calls
        stream_calls += 1
        if stream_calls == 1:
            return httpx.Response(503, json={"error": {"message": "temporary unavailable"}})
        sse_chunk = (
            b'data: {"candidates":[{"content":{"parts":[{"text":"Stream OK"}]},'
            b'"finishReason":"STOP"}]}\n\n'
        )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse_chunk,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_stream_503_then_ok)) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        chunks = [delta.text async for delta in provider.stream(req) if delta.text]
    assert chunks == ["Stream OK"]
    assert stream_calls == 2

    auth_calls = 0

    def _always_401(_request: httpx.Request) -> httpx.Response:
        nonlocal auth_calls
        auth_calls += 1
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_always_401)) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        with pytest.raises(InferenceAuthenticationError):
            await provider.generate(req)
    assert auth_calls == 1


async def test_gemini_adapter_retry_bounds_budget_suppression_and_post_delta_no_retry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify retry constructor bounds, 502/504, deadline cap, non-retryables & post-delta."""
    secret_key = "AIzaSyStrictRetryAuditKey_77"
    secret_prompt = "SENSITIVE_PROMPT_TEXT_MUST_NOT_LOG"
    req = InferenceRequest(messages=(InferenceMessage(role="user", content=secret_prompt),))

    # 1. Constructor bounds on max_transient_retries.
    for invalid_val in (-1, 3, True):
        with pytest.raises(InferenceConfigurationError):
            GeminiInferenceProvider(
                api_key=secret_key,
                max_transient_retries=invalid_val,  # type: ignore[arg-type]
            )

    # 2. 502 and 504 recover cleanly within max_transient_retries=1; retry log is secret-free.
    for transient_status in (502, 504):
        caplog.clear()
        calls = 0

        def _transient_status_handler(
            _request: httpx.Request,
            code: int = transient_status,
        ) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(code, json={"error": {"message": "RAW_BODY"}})
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": "OK"}]}, "finishReason": "STOP"}
                    ]
                },
            )

        with caplog.at_level("WARNING"):
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(_transient_status_handler)
            ) as client:
                provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
                resp = await provider.generate(req)
        assert resp.content == "OK"
        assert calls == 2
        log_blob = "\n".join(rec.getMessage() for rec in caplog.records)
        assert secret_key not in log_blob
        assert secret_prompt not in log_blob

    # 3. Non-retryable statuses + malformed 200 execute strictly once (calls == 1).
    for status_code, kwargs, exc_cls in (
        (400, {"json": {"error": {"message": "bad"}}}, InferenceResponseError),
        (403, {"json": {"error": {"message": "forbidden"}}}, InferenceAuthenticationError),
        (404, {"json": {"error": {"message": "not found"}}}, InferenceResponseError),
        (422, {"json": {"error": {"message": "unprocessable"}}}, InferenceResponseError),
        (429, {"json": {"error": {"message": "rate limit"}}}, InferenceRateLimitError),
        (500, {"json": {"error": {"message": "internal error"}}}, InferenceUnavailableError),
        (200, {"content": b"{invalid json"}, InferenceResponseError),
    ):
        once_calls = 0

        def _single_shot_handler(
            _request: httpx.Request,
            sc: int = status_code,
            kw: dict[str, Any] = kwargs,
        ) -> httpx.Response:
            nonlocal once_calls
            once_calls += 1
            return httpx.Response(sc, **kw)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(_single_shot_handler)
        ) as client:
            provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
            with pytest.raises(exc_cls):
                await provider.generate(req)
        assert once_calls == 1

    # 4. Remaining timeout < _MIN_RETRY_REMAINING_SECONDS (1.5s) suppresses 503 retry (1 call only).
    short_calls = 0

    def _short_budget_503(_request: httpx.Request) -> httpx.Response:
        nonlocal short_calls
        short_calls += 1
        return httpx.Response(503, json={"error": {"message": "overloaded"}})

    short_req = InferenceRequest(
        messages=(InferenceMessage(role="user", content="Ping"),),
        timeout_seconds=1.2,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(_short_budget_503)) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        with pytest.raises(InferenceUnavailableError):
            await provider.generate(short_req)
    assert short_calls == 1

    # 5. Mid-stream failure AFTER emitting >=1 delta never retries (stream_attempts == 1).
    stream_attempts = 0

    class _DropAfterFirstDeltaStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> Any:
            yield (
                b'data: {"candidates":[{"content":{"parts":[{"text":"First"}]}}]}\n\n'
            )
            raise httpx.RemoteProtocolError("connection dropped mid-stream")

    def _midstream_drop_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal stream_attempts
        stream_attempts += 1
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_DropAfterFirstDeltaStream(),
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_midstream_drop_handler)
    ) as client:
        provider = GeminiInferenceProvider(api_key=secret_key, http_client=client)
        yielded: list[str] = []
        with pytest.raises(InferenceUnavailableError):
            async for delta in provider.stream(req):
                if delta.text:
                    yielded.append(delta.text)
    assert yielded == ["First"]
    assert stream_attempts == 1
