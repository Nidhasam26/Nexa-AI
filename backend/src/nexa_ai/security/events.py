"""Typed domain and security audit events for the Nexa-AI identity domain.

Privacy boundary:
    ``actor_user_id``, ``target_user_id``, ``session_id``, and ``family_id`` are
    pseudonymous internal identifiers that may be linkable to individuals via
    the identity store. They are emitted strictly for operational security
    triage, administrative accountability, and refresh-family correlation under
    restricted operator log access. Events NEVER contain raw email addresses,
    deterministic email hashes (``acct_hash``), IP addresses, passwords, JWTs,
    refresh tokens, CSRF tokens, token hashes, prompts, or request bodies.
"""

import uuid
from dataclasses import dataclass
from typing import ClassVar, Literal, get_args

from nexa_ai.core.events import BaseEvent
from nexa_ai.security.models import UserStatus

AuditAction = Literal[
    "auth.register",
    "auth.login",
    "auth.password_rehash",
    "auth.refresh",
    "auth.refresh_reuse_detected",
    "auth.logout",
    "auth.logout_all",
    "auth.session_evicted",
    "auth.sessions_pruned",
    "admin.user_suspended",
    "admin.user_reactivated",
    "admin.user_deleted",
    "admin.user_role_changed",
    "agent.created",
    "agent.updated",
    "agent.deleted",
    "admin.agent_created",
    "admin.agent_updated",
    "admin.agent_status_changed",
    "admin.agent_deleted",
    "admin.agent_default_changed",
    "conversation.agent_changed",
    "memory.created",
    "memory.updated",
    "memory.deleted",
    "memory.cleared",
    "tools.executed",
    "knowledge.entity_created",
    "knowledge.entity_updated",
    "knowledge.entity_deleted",
    "knowledge.relation_created",
    "knowledge.relation_updated",
    "knowledge.relation_deleted",
    "knowledge.source_created",
    "knowledge.source_archived",
    "knowledge.source_deleted",
    "knowledge.fact_created",
    "knowledge.fact_updated",
    "knowledge.fact_deleted",
    "knowledge.fact_evidence_added",
    "knowledge.ingested",
    "knowledge.rule_created",
    "knowledge.rule_updated",
    "knowledge.rule_archived",
    "knowledge.rule_deleted",
    "knowledge.reasoning_persisted",
    "knowledge.autonomous_ingested",
    "knowledge.autonomous_confirmed",
    "knowledge.autonomous_rejected",
    "knowledge.autonomous_conflict_resolved",
    "admin.knowledge_entity_created",
    "admin.knowledge_entity_updated",
    "admin.knowledge_entity_deleted",
    "admin.knowledge_relation_created",
    "admin.knowledge_relation_updated",
    "admin.knowledge_relation_deleted",
    "admin.knowledge_source_created",
    "admin.knowledge_source_archived",
    "admin.knowledge_source_deleted",
    "admin.knowledge_fact_created",
    "admin.knowledge_fact_updated",
    "admin.knowledge_fact_deleted",
    "admin.knowledge_fact_evidence_added",
    "admin.knowledge_ingested",
    "admin.knowledge_reindex_enqueued",
    "admin.knowledge_cleanup_enqueued",
    "admin.knowledge_rule_created",
    "admin.knowledge_rule_updated",
    "admin.knowledge_rule_archived",
    "admin.knowledge_rule_deleted",
    "admin.knowledge_reasoning_persisted",
    "security.authentication",
    "security.rbac",
    "security.csrf",
    "security.rate_limit",
    "security.concurrency_limit",
]

AuditOutcome = Literal["success", "failure", "denied", "throttled"]

AuditReason = Literal[
    "duplicate_email",
    "invalid_credentials",
    "account_suspended",
    "account_deleted",
    "missing_credentials",
    "invalid_token",
    "expired_token",
    "missing_refresh_cookie",
    "token_reuse_detected",
    "session_cap_exceeded",
    "retention_expired",
    "admin_required",
    "cross_site_fetch",
    "untrusted_origin",
    "csrf_mismatch",
    "login_rate_limited",
    "register_rate_limited",
    "refresh_ip_rate_limited",
    "refresh_family_rate_limited",
    "turn_rate_limited",
    "agent_rate_limited",
    "agent_quota_exceeded",
    "knowledge_mutation_rate_limited",
    "knowledge_ingestion_rate_limited",
    "knowledge_query_rate_limited",
    "tool_rate_limited",
    "memory_rate_limited",
    "rate_limiter_saturated",
    "concurrent_turn_limit_per_user",
    "concurrent_turn_limit_global",
    "self_suspend_forbidden",
]

AuditMetadataValue = str | int | bool

ALLOWED_AUDIT_ACTIONS: frozenset[str] = frozenset(get_args(AuditAction))
ALLOWED_AUDIT_OUTCOMES: frozenset[str] = frozenset(get_args(AuditOutcome))
ALLOWED_AUDIT_REASONS: frozenset[str] = frozenset(get_args(AuditReason))

ALLOWED_AUDIT_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "family_id",
        "session_id",
        "revoked_count",
        "evicted_count",
        "pruned_count",
        "previous_status",
        "new_status",
        "previous_role",
        "new_role",
        "retry_after_seconds",
        "agent_id",
        "agent_scope",
        "agent_version",
        "previous_default_agent_id",
        "conversation_id",
        "knowledge_resource_id",
        "knowledge_scope",
        "knowledge_version",
        "acquisition_format",
        "deduplicated",
        "facts_created",
        "segments_created",
        "collection_name",
        "jobs_enqueued",
        "facts_derived",
        "conflicts_detected",
        "termination_reason",
        "conflict_policy",
        "proposal_id",
        "rules_created",
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class UserCreatedEvent(BaseEvent):
    """Emitted after a new ``User`` record has been committed."""

    event_type: ClassVar[str] = "security.user.created"

    user_id: uuid.UUID
    status: UserStatus = "active"


@dataclass(frozen=True, slots=True, kw_only=True)
class UserStatusChangedEvent(BaseEvent):
    """Emitted after a ``User`` lifecycle status transition has been committed."""

    event_type: ClassVar[str] = "security.user.status_changed"

    user_id: uuid.UUID
    previous_status: UserStatus
    new_status: UserStatus


@dataclass(frozen=True, slots=True, kw_only=True)
class SecurityAuditEvent(BaseEvent):
    """Typed in-process security audit event for log-backed operational auditing.

    Durability boundary:
        Dispatched through ``EventDispatcher`` to a structured logging subscriber.
        This is an in-process, log-backed audit mechanism rather than a durable
        database audit ledger or tamper-proof SIEM.
    """

    event_type: ClassVar[str] = "security.audit"

    action: AuditAction
    outcome: AuditOutcome
    actor_user_id: uuid.UUID | None = None
    target_user_id: uuid.UUID | None = None
    reason: AuditReason | None = None
    metadata: tuple[tuple[str, AuditMetadataValue], ...] = ()

    def __post_init__(self) -> None:
        if self.action not in ALLOWED_AUDIT_ACTIONS:
            raise ValueError(f"Invalid SecurityAuditEvent action: {self.action!r}")
        if self.outcome not in ALLOWED_AUDIT_OUTCOMES:
            raise ValueError(f"Invalid SecurityAuditEvent outcome: {self.outcome!r}")
        if self.reason is not None and self.reason not in ALLOWED_AUDIT_REASONS:
            raise ValueError(f"Invalid SecurityAuditEvent reason: {self.reason!r}")
        for key, _ in self.metadata:
            if key not in ALLOWED_AUDIT_METADATA_KEYS:
                raise ValueError(f"Disallowed SecurityAuditEvent metadata key: {key!r}")


__all__ = [
    "ALLOWED_AUDIT_ACTIONS",
    "ALLOWED_AUDIT_METADATA_KEYS",
    "ALLOWED_AUDIT_OUTCOMES",
    "ALLOWED_AUDIT_REASONS",
    "AuditAction",
    "AuditMetadataValue",
    "AuditOutcome",
    "AuditReason",
    "SecurityAuditEvent",
    "UserCreatedEvent",
    "UserStatusChangedEvent",
]
