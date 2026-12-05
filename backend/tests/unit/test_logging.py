"""Unit tests for structured JSON logging and request ID propagation."""

import json
import logging

import pytest

from nexa_ai.core.logging import JsonLogFormatter, request_id_var

pytestmark = pytest.mark.unit


def test_json_log_formatter_includes_request_id_and_context() -> None:
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="nexa_ai.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=20,
        msg="Structured event",
        args=(),
        exc_info=None,
    )
    record.component = "unit-test"

    token = request_id_var.set("req-12345")
    try:
        rendered = formatter.format(record)
    finally:
        request_id_var.reset(token)

    payload = json.loads(rendered)
    assert payload["level"] == "INFO"
    assert payload["logger"] == "nexa_ai.test"
    assert payload["message"] == "Structured event"
    assert payload["request_id"] == "req-12345"
    assert payload["context"] == {"component": "unit-test"}
    assert "timestamp" in payload
