"""Bounded, thread-safe, in-process operational metrics with strict label allowlists.

Privacy & cardinality guarantees:
  - Instance-scoped (no global mutable state); owned by ``app.state.metrics``.
  - Strictly low-cardinality labels only. Never accepts user IDs, session IDs,
    family IDs, IP addresses, IP-derived identifiers, request IDs, or raw paths.
  - Unmatched HTTP routes always collapse to ``"unmatched"`` and matched route
    templates are hard-capped at ``MAX_ROUTE_GROUPS`` (overflow -> ``"other"``).
"""

from __future__ import annotations

import math
import threading
from collections import deque
from typing import Literal

from pydantic import BaseModel

from nexa_ai.security.events import (
    ALLOWED_AUDIT_ACTIONS,
    ALLOWED_AUDIT_OUTCOMES,
    ALLOWED_AUDIT_REASONS,
    AuditAction,
    AuditOutcome,
    AuditReason,
)

MAX_ROUTE_GROUPS = 64

HttpMethodLabel = Literal["GET", "POST", "PATCH", "DELETE", "OPTIONS", "HEAD", "OTHER"]
StatusClassLabel = Literal["2xx", "3xx", "4xx", "5xx", "other"]
TurnKindLabel = Literal["turn", "stream"]
TurnOutcomeLabel = Literal["completed", "failed", "cancelled"]

_ALLOWED_METHODS: frozenset[str] = frozenset(
    {"GET", "POST", "PATCH", "DELETE", "OPTIONS", "HEAD"}
)
_THROTTLE_REASONS: frozenset[str] = frozenset(
    {
        "login_rate_limited",
        "register_rate_limited",
        "refresh_ip_rate_limited",
        "refresh_family_rate_limited",
        "turn_rate_limited",
        "agent_rate_limited",
        "rate_limiter_saturated",
        "concurrent_turn_limit_per_user",
        "concurrent_turn_limit_global",
    }
)


def _normalize_method(method: str) -> HttpMethodLabel:
    upper = method.strip().upper()
    if upper in _ALLOWED_METHODS:
        return upper  # type: ignore[return-value]
    return "OTHER"


def _status_class(status_code: int) -> StatusClassLabel:
    if 200 <= status_code < 300:
        return "2xx"
    if 300 <= status_code < 400:
        return "3xx"
    if 400 <= status_code < 500:
        return "4xx"
    if 500 <= status_code < 600:
        return "5xx"
    return "other"


class HttpRouteCounterSnapshot(BaseModel):
    """Aggregate HTTP request counter for one low-cardinality route group."""

    method: HttpMethodLabel
    route: str
    status_class: StatusClassLabel
    count: int


class OperationalMetricsSnapshot(BaseModel):
    """Immutable, strictly aggregate snapshot of in-process operational metrics."""

    http_requests_total: int
    http_status_classes: dict[str, int]
    http_routes: list[HttpRouteCounterSnapshot]
    audit_events: dict[str, int]
    throttle_events: dict[str, int]
    turns_completed: int
    turns_failed: int
    turns_cancelled: int
    streams_completed: int
    streams_failed: int
    streams_cancelled: int
    payload_too_large_413: int
    invalid_content_length_400: int
    validation_errors_422: int
    http_latency_p50_ms: float | None = None
    http_latency_p95_ms: float | None = None


def _compute_percentile(sorted_values: list[float], percentile: float) -> float | None:
    """Compute a nearest-rank percentile from pre-sorted latency samples in milliseconds."""
    if not sorted_values:
        return None
    rank_idx = math.ceil((percentile / 100.0) * len(sorted_values)) - 1
    clamped_idx = max(0, min(len(sorted_values) - 1, rank_idx))
    return round(sorted_values[clamped_idx], 2)


class OperationalMetrics:
    """Thread-safe bounded counters for HTTP, security audit, turn, and middleware telemetry."""

    def __init__(self, *, max_route_groups: int = MAX_ROUTE_GROUPS) -> None:
        if max_route_groups < 1:
            raise ValueError("max_route_groups must be >= 1.")
        self._max_route_groups = max_route_groups
        self._lock = threading.Lock()
        self._http_total = 0
        self._http_status_classes: dict[StatusClassLabel, int] = {}
        self._known_routes: set[str] = set()
        self._http_routes: dict[tuple[HttpMethodLabel, str, StatusClassLabel], int] = {}
        self._http_latencies_ms: deque[float] = deque(maxlen=512)
        self._audit_events: dict[str, int] = {}
        self._throttle_events: dict[str, int] = {}
        self._turns_completed = 0
        self._turns_failed = 0
        self._turns_cancelled = 0
        self._streams_completed = 0
        self._streams_failed = 0
        self._streams_cancelled = 0
        self._payload_too_large_413 = 0
        self._invalid_content_length_400 = 0
        self._validation_errors_422 = 0

    def record_http_request(
        self,
        *,
        method: str,
        route_template: str | None,
        status_code: int,
        duration_ms: float | None = None,
    ) -> None:
        """Record one completed HTTP request under strict low-cardinality labels."""
        norm_method = _normalize_method(method)
        norm_status = _status_class(status_code)
        raw_route = route_template.strip() if route_template else ""

        with self._lock:
            self._http_total += 1
            self._http_status_classes[norm_status] = (
                self._http_status_classes.get(norm_status, 0) + 1
            )
            if duration_ms is not None and math.isfinite(duration_ms) and duration_ms >= 0.0:
                self._http_latencies_ms.append(float(duration_ms))

            if not raw_route or raw_route == "unmatched":
                route_label = "unmatched"
            elif raw_route in self._known_routes:
                route_label = raw_route
            elif len(self._known_routes) < self._max_route_groups:
                self._known_routes.add(raw_route)
                route_label = raw_route
            else:
                route_label = "other"

            key = (norm_method, route_label, norm_status)
            self._http_routes[key] = self._http_routes.get(key, 0) + 1

    def record_audit_event(
        self,
        *,
        action: AuditAction,
        outcome: AuditOutcome,
        reason: AuditReason | None = None,
    ) -> None:
        """Record one security audit event using bounded action/outcome/reason labels."""
        if action not in ALLOWED_AUDIT_ACTIONS:
            raise ValueError(f"Invalid audit action: {action!r}")
        if outcome not in ALLOWED_AUDIT_OUTCOMES:
            raise ValueError(f"Invalid audit outcome: {outcome!r}")
        if reason is not None and reason not in ALLOWED_AUDIT_REASONS:
            raise ValueError(f"Invalid audit reason: {reason!r}")
        key = f"{action}:{outcome}"
        with self._lock:
            self._audit_events[key] = self._audit_events.get(key, 0) + 1
            if reason is not None and reason in _THROTTLE_REASONS:
                self._throttle_events[reason] = self._throttle_events.get(reason, 0) + 1

    def record_turn_outcome(
        self,
        *,
        kind: TurnKindLabel,
        outcome: TurnOutcomeLabel,
    ) -> None:
        """Record one non-streaming or streaming AI turn terminal outcome."""
        with self._lock:
            if kind == "turn":
                if outcome == "completed":
                    self._turns_completed += 1
                elif outcome == "failed":
                    self._turns_failed += 1
                elif outcome == "cancelled":
                    self._turns_cancelled += 1
            else:
                if outcome == "completed":
                    self._streams_completed += 1
                elif outcome == "failed":
                    self._streams_failed += 1
                elif outcome == "cancelled":
                    self._streams_cancelled += 1

    def record_payload_too_large(self) -> None:
        """Increment counter for HTTP 413 request body size rejections."""
        with self._lock:
            self._payload_too_large_413 += 1

    def record_invalid_content_length(self) -> None:
        """Increment counter for HTTP 400 malformed Content-Length rejections."""
        with self._lock:
            self._invalid_content_length_400 += 1

    def record_validation_error(self) -> None:
        """Increment counter for HTTP 422 request validation errors."""
        with self._lock:
            self._validation_errors_422 += 1

    def snapshot(self) -> OperationalMetricsSnapshot:
        """Return an immutable, thread-safe snapshot of all bounded counters."""
        with self._lock:
            routes = [
                HttpRouteCounterSnapshot(
                    method=method,
                    route=route,
                    status_class=status_cls,
                    count=count,
                )
                for (method, route, status_cls), count in sorted(self._http_routes.items())
            ]
            sorted_latencies = sorted(self._http_latencies_ms)
            return OperationalMetricsSnapshot(
                http_requests_total=self._http_total,
                http_status_classes=dict(sorted(self._http_status_classes.items())),
                http_routes=routes,
                audit_events=dict(sorted(self._audit_events.items())),
                throttle_events=dict(sorted(self._throttle_events.items())),
                turns_completed=self._turns_completed,
                turns_failed=self._turns_failed,
                turns_cancelled=self._turns_cancelled,
                streams_completed=self._streams_completed,
                streams_failed=self._streams_failed,
                streams_cancelled=self._streams_cancelled,
                payload_too_large_413=self._payload_too_large_413,
                invalid_content_length_400=self._invalid_content_length_400,
                validation_errors_422=self._validation_errors_422,
                http_latency_p50_ms=_compute_percentile(sorted_latencies, 50.0),
                http_latency_p95_ms=_compute_percentile(sorted_latencies, 95.0),
            )

    def reset(self) -> None:
        """Reset all in-process counters (intended for isolated tests)."""
        with self._lock:
            self._http_total = 0
            self._http_status_classes.clear()
            self._known_routes.clear()
            self._http_routes.clear()
            self._http_latencies_ms.clear()
            self._audit_events.clear()
            self._throttle_events.clear()
            self._turns_completed = 0
            self._turns_failed = 0
            self._turns_cancelled = 0
            self._streams_completed = 0
            self._streams_failed = 0
            self._streams_cancelled = 0
            self._payload_too_large_413 = 0
            self._invalid_content_length_400 = 0
            self._validation_errors_422 = 0


__all__ = [
    "MAX_ROUTE_GROUPS",
    "HttpMethodLabel",
    "HttpRouteCounterSnapshot",
    "OperationalMetrics",
    "OperationalMetricsSnapshot",
    "StatusClassLabel",
    "TurnKindLabel",
    "TurnOutcomeLabel",
]
