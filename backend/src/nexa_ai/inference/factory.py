"""Centralized inference provider factory with fail-closed environment guards."""

from nexa_ai.core.config import Settings
from nexa_ai.inference.contracts import InferenceProvider
from nexa_ai.inference.errors import InferenceConfigurationError
from nexa_ai.inference.providers.gemini import GeminiInferenceProvider
from nexa_ai.inference.providers.mock import MockInferenceProvider


def create_inference_provider(settings: Settings) -> InferenceProvider | None:
    """Instantiate the configured ``InferenceProvider`` or return None when ``'none'``.

    Enforces defense-in-depth checks matching ``validate_runtime_security`` so
    the mock provider can never be instantiated in ``production`` or ``staging``
    and Gemini never initializes without a configured API key.
    """
    provider = settings.inference_provider
    if provider == "none":
        return None

    if provider == "mock":
        if settings.env in {"production", "staging"}:
            raise InferenceConfigurationError(
                f"Mock inference provider is forbidden in '{settings.env}'."
            )
        return MockInferenceProvider(default_model=settings.resolved_inference_model)

    if provider == "gemini":
        raw_key = (
            settings.gemini_api_key.get_secret_value().strip()
            if settings.gemini_api_key is not None
            else ""
        )
        if not raw_key:
            raise InferenceConfigurationError(
                "NEXA_GEMINI_API_KEY is required when NEXA_INFERENCE_PROVIDER='gemini'."
            )
        return GeminiInferenceProvider(
            api_key=raw_key,
            default_model=settings.resolved_inference_model,
            base_url=settings.gemini_base_url,
            timeout_seconds=settings.inference_timeout_seconds,
        )

    raise InferenceConfigurationError(f"Unsupported inference provider '{provider}'.")


__all__ = ["create_inference_provider"]
