"""Structured logging utilities with request correlation support."""

import json
import logging
import sys
from collections.abc import Sequence
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("nexa_request_id", default=None)

_STANDARD_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


class JsonLogFormatter(logging.Formatter):
    """Formats log records as single-line structured JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        request_id = request_id_var.get()
        if request_id is not None:
            payload["request_id"] = request_id

        extra = {
            key: value
            for key, value in record.__dict__.items()
            if key not in _STANDARD_RECORD_ATTRS and not key.startswith("_")
        }
        if extra:
            payload["context"] = extra

        if record.exc_text:
            payload["exception"] = record.exc_text
        elif record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, default=str)


class ConsoleLogFormatter(logging.Formatter):
    """Human-readable structured formatter for local terminal development."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, tz=UTC).strftime("%Y-%m-%d %H:%M:%S")
        request_id = request_id_var.get()
        req_part = f" [req={request_id}]" if request_id else ""
        base = (
            f"{timestamp} | {record.levelname:<8} | "
            f"{record.name}{req_part} | {record.getMessage()}"
        )
        if record.exc_text:
            return f"{base}\n{record.exc_text}"
        if record.exc_info:
            return f"{base}\n{self.formatException(record.exc_info)}"
        return base


UVICORN_LOGGER_NAMES: tuple[str, ...] = (
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
)


def _add_filter_once(target: logging.Filterer, log_filter: logging.Filter) -> None:
    """Attach ``log_filter`` to ``target`` unless an equivalent filter is already attached."""
    for existing in target.filters:
        if existing is log_filter or type(existing) is type(log_filter):
            return
    target.addFilter(log_filter)


def attach_filters_to_uvicorn_loggers(
    filters: Sequence[logging.Filter],
    *,
    formatter: logging.Formatter | None = None,
) -> None:
    """Attach filters directly onto all emitting Uvicorn handlers so secrets are redacted.

    Python's ``logging`` does not invoke parent-logger filters on child records,
    and Uvicorn commonly attaches its own ``StreamHandler`` instances with
    ``propagate=False``. Attaching ``filters`` directly to every emitting handler
    on ``uvicorn``, ``uvicorn.error``, and ``uvicorn.access`` guarantees redaction
    on every emitted Uvicorn log line.
    """
    for logger_name in UVICORN_LOGGER_NAMES:
        uv_logger = logging.getLogger(logger_name)
        if uv_logger.handlers:
            for uv_handler in uv_logger.handlers:
                for log_filter in filters:
                    _add_filter_once(uv_handler, log_filter)
                if formatter is not None:
                    uv_handler.setFormatter(formatter)
        else:
            uv_logger.propagate = True
            for log_filter in filters:
                _add_filter_once(uv_logger, log_filter)


def configure_logging(
    *,
    level: str = "INFO",
    log_format: str = "json",
    filters: Sequence[logging.Filter] = (),
) -> None:
    """Configure root and Uvicorn logging handlers, formatters, and optional filters."""
    root_logger = logging.getLogger()
    root_logger.setLevel(level.upper())

    handler = logging.StreamHandler(sys.stdout)
    formatter: logging.Formatter = (
        JsonLogFormatter() if log_format == "json" else ConsoleLogFormatter()
    )
    handler.setFormatter(formatter)
    for log_filter in filters:
        handler.addFilter(log_filter)

    root_logger.handlers.clear()
    root_logger.addHandler(handler)

    if filters:
        attach_filters_to_uvicorn_loggers(filters, formatter=formatter)
