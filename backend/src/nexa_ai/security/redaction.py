"""Defense-in-depth secret redaction utilities for logs and diagnostic data."""

import logging
import re
import traceback
from collections.abc import Mapping
from typing import Any

from pydantic import SecretStr

REDACTED = "[REDACTED]"
_MAX_REDACTION_DEPTH = 10

_SENSITIVE_KEY_MARKERS: tuple[str, ...] = (
    "secret",
    "password",
    "passwd",
    "token",
    "csrf",
    "api_key",
    "api-key",
    "apikey",
    "authorization",
    "cookie",
    "set-cookie",
    "credential",
    "private_key",
    "database_url",
)

# Redacts credentials embedded in URLs: scheme://user:pass@host -> scheme://[REDACTED]@host
_URL_CREDENTIALS_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/\s@:]+:[^/\s@]+)@")
# Redacts Bearer / Basic tokens in free-form strings
_AUTH_HEADER_RE = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+")
# Redacts bare JWT tokens (header.payload.signature) even without a Bearer prefix
_BARE_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])"
    r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r"(?![A-Za-z0-9_-])"
)
# Redacts full Cookie / Set-Cookie header lines
_COOKIE_HEADER_RE = re.compile(r"(?i)\b((?:Set-)?Cookie)(\s*:\s*)([^\r\n]+)")
# Redacts inline key=value or key: value secret assignments in messages/query strings/tracebacks
_INLINE_SECRET_RE = re.compile(
    r"(?i)\b(authorization|password|passwd|secret|secret_key|api_key|api-key|x-goog-api-key|"
    r"x-subscription-token|apikey|token|access_token|refresh_token|csrf_token|"
    r"x-csrf-token|nexa_refresh_token|nexa_csrf_token)"
    r"(\s*[=:]\s*)([^\s&'\",;)}\]]+)"
)


def is_sensitive_key(key: str) -> bool:
    """Return True if a dictionary/log context key likely holds sensitive data."""
    lowered = key.lower()
    return any(marker in lowered for marker in _SENSITIVE_KEY_MARKERS)


def redact_string(text: str) -> str:
    """Scrub embedded URL credentials, JWTs, cookies, auth headers, and inline secrets."""
    scrubbed = _URL_CREDENTIALS_RE.sub(rf"\1{REDACTED}@", text)
    scrubbed = _AUTH_HEADER_RE.sub(rf"\1 {REDACTED}", scrubbed)
    scrubbed = _BARE_JWT_RE.sub(REDACTED, scrubbed)
    scrubbed = _COOKIE_HEADER_RE.sub(rf"\1\2{REDACTED}", scrubbed)
    return _INLINE_SECRET_RE.sub(rf"\1\2{REDACTED}", scrubbed)


def redact_value(
    value: Any,
    *,
    key: str | None = None,
    _depth: int = 0,
    _seen: set[int] | None = None,
) -> Any:
    """Recursively redact sensitive keys, SecretStr instances, and secret patterns."""
    if key is not None and is_sensitive_key(key):
        return REDACTED

    if isinstance(value, SecretStr):
        return REDACTED

    if isinstance(value, str):
        return redact_string(value)

    if _depth >= _MAX_REDACTION_DEPTH:
        return "[TRUNCATED]"

    if isinstance(value, Mapping):
        seen = _seen if _seen is not None else set()
        obj_id = id(value)
        if obj_id in seen:
            return "[CIRCULAR]"
        seen.add(obj_id)
        try:
            return {
                str(k): redact_value(v, key=str(k), _depth=_depth + 1, _seen=seen)
                for k, v in value.items()
            }
        finally:
            seen.discard(obj_id)

    if isinstance(value, list):
        seen = _seen if _seen is not None else set()
        obj_id = id(value)
        if obj_id in seen:
            return "[CIRCULAR]"
        seen.add(obj_id)
        try:
            return [
                redact_value(item, _depth=_depth + 1, _seen=seen)
                for item in value
            ]
        finally:
            seen.discard(obj_id)

    if isinstance(value, tuple):
        seen = _seen if _seen is not None else set()
        obj_id = id(value)
        if obj_id in seen:
            return "[CIRCULAR]"
        seen.add(obj_id)
        try:
            return tuple(
                redact_value(item, _depth=_depth + 1, _seen=seen)
                for item in value
            )
        finally:
            seen.discard(obj_id)

    return value


_STANDARD_LOG_ATTRS = frozenset(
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


class SecretRedactionFilter(logging.Filter):
    """Logging filter that scrubs messages, args, extras, and exception tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            # 1. Scrub args before message interpolation so SecretStr / sensitive dicts redact.
            if isinstance(record.args, Mapping):
                record.args = {
                    str(k): redact_value(v, key=str(k)) for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(redact_value(arg) for arg in record.args)
            elif record.args is not None:
                record.args = redact_value(record.args)

            # 2. Interpolate safely first (so %s placeholders inside URLs are preserved),
            # then redact the final formatted message; fall back to redacting raw msg on error.
            if isinstance(record.msg, str):
                if record.args:
                    try:
                        formatted = record.getMessage()
                    except Exception:
                        record.msg = redact_string(record.msg)
                    else:
                        record.msg = redact_string(formatted)
                        record.args = None
                else:
                    record.msg = redact_string(record.msg)
            else:
                record.msg = redact_value(record.msg)

            # 3. Scrub structured extra attributes.
            for key in list(record.__dict__.keys()):
                if key in _STANDARD_LOG_ATTRS or key.startswith("_"):
                    continue
                record.__dict__[key] = redact_value(record.__dict__[key], key=key)

            # 4. Pre-format and scrub exception messages/tracebacks.
            if record.exc_info and record.exc_info != (None, None, None):
                formatted_exc = "".join(traceback.format_exception(*record.exc_info)).rstrip()
                record.exc_text = redact_string(formatted_exc)
            elif record.exc_text:
                record.exc_text = redact_string(record.exc_text)
        except Exception:
            # Never allow redaction to break application logging.
            pass

        return True
