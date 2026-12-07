"""In-process, log-backed security audit event subscriber with strict failure isolation.

Durability boundary:
    This module implements structured JSON security audit logging via
    ``EventDispatcher`` and Python's logging subsystem (``nexa_ai.security.audit``).
    It is an **in-process, log-backed audit mechanism**, NOT a durable database
    audit table or tamper-proof SIEM. Production durability depends on external
    log shipping and retention controls.

Privacy boundary:
    Audit records may include pseudonymous internal identifiers
    (``actor_user_id``, ``target_user_id``, ``session_id``, ``family_id``) for
    security triage and administrative accountability under restricted operator
    log access. They NEVER include raw email addresses, deterministic email
    hashes (``acct_hash``), IP addresses, passwords, tokens, token hashes,
    prompts, or request bodies.
"""

from __future__ import annotations

import contextlib
import logging
from typing import Any

from nexa_ai.core.events import EventPublisher
from nexa_ai.monitoring.metrics import OperationalMetrics
from nexa_ai.security.events import SecurityAuditEvent

audit_logger = logging.getLogger("nexa_ai.security.audit")
internal_logger = logging.getLogger("nexa_ai.monitoring.audit")


def _log_level_for_event(event: SecurityAuditEvent) -> int:
    if event.action == "auth.refresh_reuse_detected":
        return logging.ERROR
    if event.outcome in {"failure", "denied", "throttled"}:
        return logging.WARNING
    return logging.INFO


def _build_audit_extra(event: SecurityAuditEvent) -> dict[str, Any]:
    extra: dict[str, Any] = {
        "audit_event_id": str(event.event_id),
        "audit_action": event.action,
        "audit_outcome": event.outcome,
        "audit_occurred_at": event.occurred_at.isoformat(),
        "audit_source": event.source,
    }
    if event.reason is not None:
        extra["audit_reason"] = event.reason
    if event.actor_user_id is not None:
        extra["actor_user_id"] = str(event.actor_user_id)
    if event.target_user_id is not None:
        extra["target_user_id"] = str(event.target_user_id)
    if event.correlation_id is not None:
        extra["correlation_id"] = event.correlation_id
    if event.metadata:
        extra["audit_metadata"] = dict(event.metadata)
    return extra


class SecurityAuditSubscriber:
    """``EventDispatcher`` subscriber that writes structured audit logs and updates metrics."""

    def __init__(
        self,
        *,
        metrics: OperationalMetrics | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._metrics = metrics
        self._logger = logger or audit_logger

    async def handle(self, event: SecurityAuditEvent) -> None:
        """Emit structured audit log and update metrics with isolated failure handling."""
        try:
            self._logger.log(
                _log_level_for_event(event),
                "Security audit event",
                extra=_build_audit_extra(event),
            )
        except Exception:
            with contextlib.suppress(Exception):
                internal_logger.warning(
                    "Security audit log emission failed",
                    extra={"audit_action": event.action, "audit_outcome": event.outcome},
                )

        if self._metrics is not None:
            try:
                self._metrics.record_audit_event(
                    action=event.action,
                    outcome=event.outcome,
                    reason=event.reason,
                )
            except Exception:
                with contextlib.suppress(Exception):
                    internal_logger.warning(
                        "Security audit metrics update failed",
                        extra={"audit_action": event.action, "audit_outcome": event.outcome},
                    )


async def publish_audit_event(
    publisher: EventPublisher | None,
    event: SecurityAuditEvent,
) -> None:
    """Publish ``SecurityAuditEvent`` best-effort so audit failures never break callers."""
    if publisher is None:
        return
    try:
        result = await publisher.publish(event, fail_fast=False)
        if result.has_failures:
            with contextlib.suppress(Exception):
                internal_logger.warning(
                    "Security audit subscriber reported failure",
                    extra={
                        "audit_action": event.action,
                        "audit_outcome": event.outcome,
                        "event_id": str(event.event_id),
                        "failure_count": len(result.failures),
                    },
                )
    except Exception:
        with contextlib.suppress(Exception):
            internal_logger.warning(
                "Security audit event dispatch failed",
                extra={
                    "audit_action": event.action,
                    "audit_outcome": event.outcome,
                    "event_id": str(event.event_id),
                },
            )


__all__ = [
    "SecurityAuditSubscriber",
    "audit_logger",
    "publish_audit_event",
]
