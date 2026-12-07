"""Unit tests for structured JSON logging and request ID propagation."""

import io
import json
import logging

import pytest

from nexa_ai.core.config import Settings
from nexa_ai.core.logging import (
    UVICORN_LOGGER_NAMES,
    JsonLogFormatter,
    configure_logging,
    request_id_var,
)
from nexa_ai.main import create_app
from nexa_ai.security.redaction import REDACTED, SecretRedactionFilter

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


def test_uvicorn_non_propagating_handlers_redact_secrets_directly() -> None:
    bare_jwt = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJzdWIiOiJ1c2VyLTQyIn0."
        "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    )
    db_url = "postgresql+psycopg://nexa:UVICORN_DB_PASS_123@127.0.0.1:5432/nexa_ai"

    saved_states: dict[str, tuple[list[logging.Handler], bool, int]] = {}
    streams: dict[str, io.StringIO] = {}

    for name in UVICORN_LOGGER_NAMES:
        uv_logger = logging.getLogger(name)
        saved_states[name] = (list(uv_logger.handlers), uv_logger.propagate, uv_logger.level)
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(name)s %(message)s"))
        uv_logger.handlers.clear()
        uv_logger.addHandler(handler)
        uv_logger.propagate = False
        uv_logger.setLevel(logging.INFO)
        streams[name] = stream

    try:
        configure_logging(
            level="INFO",
            log_format="json",
            filters=(SecretRedactionFilter(),),
        )

        for name in UVICORN_LOGGER_NAMES:
            uv_logger = logging.getLogger(name)
            uv_logger.info(
                "jwt=%s csrf=x-csrf-token: UVICORN_CSRF_456 "
                "Cookie: nexa_refresh_token=UVICORN_COOKIE_789 db=%s",
                bare_jwt,
                db_url,
            )

        for name, stream in streams.items():
            output = stream.getvalue()
            assert output, f"Expected captured output for {name}"
            assert REDACTED in output
            for leaked in (
                "eyJzdWIiOiJ1c2VyLTQyIn0",
                "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk",
                "UVICORN_CSRF_456",
                "UVICORN_COOKIE_789",
                "UVICORN_DB_PASS_123",
            ):
                assert leaked not in output, f"{name} leaked secret {leaked}"
    finally:
        for name, (orig_handlers, orig_propagate, orig_level) in saved_states.items():
            uv_logger = logging.getLogger(name)
            uv_logger.handlers.clear()
            for handler in orig_handlers:
                uv_logger.addHandler(handler)
            uv_logger.propagate = orig_propagate
            uv_logger.setLevel(orig_level)


async def test_programmatic_uvicorn_startup_reattaches_redaction_filters_in_lifespan() -> None:
    bare_jwt = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJzdWIiOiJ1c2VyLTk5In0."
        "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjX-"
    )
    app = create_app(
        settings=Settings(
            _env_file=None,
            env="testing",
            log_format="json",
            database_url=None,
            qdrant_url=None,
        )
    )

    saved_states: dict[str, tuple[list[logging.Handler], bool, int]] = {}
    streams: dict[str, io.StringIO] = {}

    # Simulate programmatic `uvicorn.run(app)` replacing Uvicorn handlers AFTER create_app().
    for name in UVICORN_LOGGER_NAMES:
        uv_logger = logging.getLogger(name)
        saved_states[name] = (list(uv_logger.handlers), uv_logger.propagate, uv_logger.level)
        stream = io.StringIO()
        fresh_handler = logging.StreamHandler(stream)
        fresh_handler.setFormatter(logging.Formatter("%(name)s %(message)s"))
        uv_logger.handlers.clear()
        uv_logger.addHandler(fresh_handler)
        uv_logger.propagate = False
        uv_logger.setLevel(logging.INFO)
        streams[name] = stream

    try:
        async with app.router.lifespan_context(app):
            for name in UVICORN_LOGGER_NAMES:
                logging.getLogger(name).info(
                    "jwt=%s Cookie: nexa_refresh_token=PROG_UVICORN_SECRET",
                    bare_jwt,
                )

        for name, stream in streams.items():
            output = stream.getvalue()
            assert output, f"Expected captured output for {name}"
            assert REDACTED in output
            assert "eyJzdWIiOiJ1c2VyLTk5In0" not in output
            assert "PROG_UVICORN_SECRET" not in output
    finally:
        for name, (orig_handlers, orig_propagate, orig_level) in saved_states.items():
            uv_logger = logging.getLogger(name)
            uv_logger.handlers.clear()
            for handler in orig_handlers:
                uv_logger.addHandler(handler)
            uv_logger.propagate = orig_propagate
            uv_logger.setLevel(orig_level)
