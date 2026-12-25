"""Fail-closed authorization policy for tool discovery and execution gating."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

from nexa_ai.tools.contracts import (
    ADMIN_ONLY_PERMISSIONS,
    ToolAvailability,
    ToolExecutionClassification,
    ToolPermission,
    ToolSpec,
)
from nexa_ai.tools.errors import (
    ToolApprovalRequiredError,
    ToolDisabledError,
    ToolPermissionDeniedError,
    ToolValidationError,
)


@dataclass(frozen=True, slots=True)
class ToolAuthorizationContext:
    """Server-constructed authorization context for tool discovery and execution checks.

    Agent configuration may narrow visibility via ``agent_requested_tools``,
    but can NEVER grant permissions, expand ``allowed_classifications``, or
    bypass explicit approvals.
    """

    actor_user_id: uuid.UUID | None
    granted_permissions: frozenset[ToolPermission] = field(default_factory=frozenset)
    allowed_classifications: frozenset[ToolExecutionClassification] = field(
        default_factory=lambda: frozenset({ToolExecutionClassification.READ_ONLY})
    )
    approved_tool_names: frozenset[str] = field(default_factory=frozenset)
    agent_requested_tools: frozenset[str] | None = None
    is_admin: bool = False

    def __post_init__(self) -> None:
        if self.actor_user_id is not None and not isinstance(self.actor_user_id, uuid.UUID):
            raise ToolValidationError("actor_user_id must be a UUID or None.")
        if not isinstance(self.is_admin, bool):
            raise ToolValidationError("is_admin must be a boolean.")

        if not isinstance(self.granted_permissions, (frozenset, set, tuple, list)):
            raise ToolValidationError(
                "granted_permissions must be a collection of ToolPermission members."
            )
        perms = frozenset(self.granted_permissions)
        for perm in perms:
            if not isinstance(perm, ToolPermission):
                raise ToolValidationError(
                    f"Unknown or invalid granted permission '{perm}' (fail-closed)."
                )
        object.__setattr__(self, "granted_permissions", perms)

        if not isinstance(self.allowed_classifications, (frozenset, set, tuple, list)):
            raise ToolValidationError(
                "allowed_classifications must be a collection of ToolExecutionClassification."
            )
        classifications = frozenset(self.allowed_classifications)
        for cls_item in classifications:
            if not isinstance(cls_item, ToolExecutionClassification):
                raise ToolValidationError(
                    f"Unknown or invalid execution classification '{cls_item}' (fail-closed)."
                )
        object.__setattr__(self, "allowed_classifications", classifications)

        if not isinstance(self.approved_tool_names, (frozenset, set, tuple, list)):
            raise ToolValidationError(
                "approved_tool_names must be a collection of tool names (not a bare string)."
            )
        approved = frozenset(self.approved_tool_names)
        if any(not isinstance(name, str) or not name.strip() for name in approved):
            raise ToolValidationError("approved_tool_names must contain non-empty tool names.")
        object.__setattr__(self, "approved_tool_names", approved)

        if self.agent_requested_tools is not None:
            if not isinstance(self.agent_requested_tools, (frozenset, set, tuple, list)):
                raise ToolValidationError(
                    "agent_requested_tools must be a collection of tool names (not a bare string)."
                )
            requested = frozenset(self.agent_requested_tools)
            if any(not isinstance(name, str) or not name.strip() for name in requested):
                raise ToolValidationError(
                    "agent_requested_tools must contain non-empty tool names."
                )
            object.__setattr__(self, "agent_requested_tools", requested)

    @classmethod
    def standard_user(
        cls,
        actor_user_id: uuid.UUID,
        *,
        extra_permissions: Iterable[ToolPermission] = (),
        agent_requested_tools: Iterable[str] | None = None,
    ) -> ToolAuthorizationContext:
        """Build a safe default read-only knowledge context for an authenticated user."""
        if not isinstance(actor_user_id, uuid.UUID):
            raise ToolValidationError("standard_user requires a valid actor_user_id UUID.")
        if isinstance(extra_permissions, (str, bytes)):
            raise ToolValidationError("extra_permissions must be an iterable of ToolPermission.")
        if agent_requested_tools is not None and isinstance(agent_requested_tools, (str, bytes)):
            raise ToolValidationError(
                "agent_requested_tools must be a collection of tool names (not a bare string)."
            )
        base_perms = frozenset(
            {
                ToolPermission.KNOWLEDGE_READ,
                ToolPermission.KNOWLEDGE_GRAPH_READ,
                ToolPermission.KNOWLEDGE_REASON_READ,
                ToolPermission.KNOWLEDGE_DOCUMENT_READ,
                ToolPermission.SYSTEM_KNOWLEDGE_READ,
                *extra_permissions,
            }
        )
        return cls(
            actor_user_id=actor_user_id,
            granted_permissions=base_perms,
            allowed_classifications=frozenset({ToolExecutionClassification.READ_ONLY}),
            approved_tool_names=frozenset(),
            agent_requested_tools=(
                frozenset(agent_requested_tools)
                if agent_requested_tools is not None
                else None
            ),
            is_admin=False,
        )


@dataclass(frozen=True, slots=True)
class ToolAuthorizationDecision:
    """Explicit separation between discovery visibility and execution authorization."""

    tool_name: str
    visible: bool
    authorized_to_execute: bool
    requires_approval: bool
    denial_reason: str | None = None
    missing_permissions: tuple[ToolPermission, ...] = ()


class ToolPolicyEvaluator:
    """Fail-closed policy evaluator separating tool visibility from execution authorization."""

    def evaluate(
        self,
        spec: ToolSpec,
        context: ToolAuthorizationContext,
    ) -> ToolAuthorizationDecision:
        """Evaluate both discovery visibility and execution authorization for ``spec``."""
        # 1. Availability gate: disabled/unavailable tools are neither visible nor executable.
        if spec.availability != ToolAvailability.AVAILABLE:
            return ToolAuthorizationDecision(
                tool_name=spec.name,
                visible=False,
                authorized_to_execute=False,
                requires_approval=False,
                denial_reason=f"tool_{spec.availability.value}",
            )

        # 2. Agent narrowing filter: agent configuration can ONLY narrow, never expand.
        if (
            context.agent_requested_tools is not None
            and spec.name not in context.agent_requested_tools
        ):
            return ToolAuthorizationDecision(
                tool_name=spec.name,
                visible=False,
                authorized_to_execute=False,
                requires_approval=False,
                denial_reason="not_selected_by_agent",
            )

        # 3. Admin-only permission guard.
        if (spec.required_permissions & ADMIN_ONLY_PERMISSIONS) and not context.is_admin:
            missing = tuple(
                sorted(
                    spec.required_permissions - context.granted_permissions,
                    key=lambda p: p.value,
                )
            )
            return ToolAuthorizationDecision(
                tool_name=spec.name,
                visible=False,
                authorized_to_execute=False,
                requires_approval=False,
                denial_reason="admin_required",
                missing_permissions=missing,
            )

        # 4. Server-granted permission check.
        missing_perms = tuple(
            sorted(
                spec.required_permissions - context.granted_permissions,
                key=lambda p: p.value,
            )
        )
        if missing_perms:
            return ToolAuthorizationDecision(
                tool_name=spec.name,
                visible=False,
                authorized_to_execute=False,
                requires_approval=False,
                denial_reason="missing_permissions",
                missing_permissions=missing_perms,
            )

        # 5. Classification gate.
        # Note: REQUIRES_APPROVAL tools may be *visible* for discovery if the caller
        # has the required permissions and REQUIRES_APPROVAL is in allowed_classifications,
        # but execution STILL requires explicit approval in approved_tool_names.
        if spec.classification not in context.allowed_classifications:
            return ToolAuthorizationDecision(
                tool_name=spec.name,
                visible=False,
                authorized_to_execute=False,
                requires_approval=(
                    spec.classification == ToolExecutionClassification.REQUIRES_APPROVAL
                ),
                denial_reason="classification_not_allowed",
            )

        if spec.classification == ToolExecutionClassification.REQUIRES_APPROVAL:
            is_approved = spec.name in context.approved_tool_names
            return ToolAuthorizationDecision(
                tool_name=spec.name,
                visible=True,
                authorized_to_execute=is_approved,
                requires_approval=True,
                denial_reason=None if is_approved else "approval_required",
            )

        return ToolAuthorizationDecision(
            tool_name=spec.name,
            visible=True,
            authorized_to_execute=True,
            requires_approval=False,
            denial_reason=None,
        )

    def can_discover(
        self,
        spec: ToolSpec,
        context: ToolAuthorizationContext,
    ) -> bool:
        """Return True iff the tool may be surfaced during agent discovery."""
        return self.evaluate(spec, context).visible

    def assert_can_execute(
        self,
        spec: ToolSpec,
        context: ToolAuthorizationContext,
    ) -> ToolAuthorizationDecision:
        """Enforce fail-closed execution authorization or raise a typed tool error."""
        if spec.availability != ToolAvailability.AVAILABLE:
            raise ToolDisabledError(spec.name, availability=spec.availability.value)

        decision = self.evaluate(spec, context)
        if decision.authorized_to_execute:
            return decision

        if decision.denial_reason == "approval_required":
            raise ToolApprovalRequiredError(spec.name)

        raise ToolPermissionDeniedError(
            f"Execution of tool '{spec.name}' denied ({decision.denial_reason}).",
            tool_name=spec.name,
            details={
                "reason": decision.denial_reason,
                "missing_permissions": [p.value for p in decision.missing_permissions],
            },
        )
