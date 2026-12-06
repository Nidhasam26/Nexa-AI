"""Unit tests for the Nexa-AI exception hierarchy."""

import pytest

from nexa_ai.core.exceptions import (
    AuthenticationError,
    ConfigurationError,
    ConflictError,
    NexaError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)

pytestmark = pytest.mark.unit


def test_custom_exception_defaults() -> None:
    assert AuthenticationError("unauth").status_code == 401
    assert AuthenticationError("unauth").error_code == "authentication_failed"
    assert ConfigurationError("bad config").status_code == 500
    assert ValidationError("invalid").status_code == 422
    assert NotFoundError("missing").status_code == 404
    assert ConflictError("duplicate").status_code == 409
    assert ConflictError("duplicate").error_code == "conflict"
    assert PermissionDeniedError("denied").status_code == 403


def test_nexa_error_overrides_and_details() -> None:
    err = NexaError(
        "Rate limit exceeded",
        error_code="rate_limited",
        status_code=429,
        details={"retry_after_seconds": 30},
    )
    assert err.message == "Rate limit exceeded"
    assert err.error_code == "rate_limited"
    assert err.status_code == 429
    assert err.details == {"retry_after_seconds": 30}
