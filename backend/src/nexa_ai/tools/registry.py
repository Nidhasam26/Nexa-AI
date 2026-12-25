"""Centralized, deterministic, fail-closed ToolRegistry for NEXA-AI.

Strictly separates tool registration and discovery from execution runtime
(Phase 4.3b). Never exposes mutable internal registry state or raw callables.
"""

from __future__ import annotations

from collections.abc import Sequence

from nexa_ai.tools.contracts import (
    ToolAvailability,
    ToolCategory,
    ToolExecutionClassification,
    ToolPermission,
    ToolPublicDescriptor,
    ToolSpec,
    validate_tool_sequence,
)
from nexa_ai.tools.errors import (
    DuplicateToolError,
    ToolDisabledError,
    ToolNotFoundError,
    ToolValidationError,
)
from nexa_ai.tools.policy import (
    ToolAuthorizationContext,
    ToolAuthorizationDecision,
    ToolPolicyEvaluator,
)


class ToolRegistry:
    """Controlled in-memory registry of immutable ``ToolSpec`` contracts."""

    def __init__(
        self,
        initial_tools: Sequence[ToolSpec] = (),
        *,
        policy_evaluator: ToolPolicyEvaluator | None = None,
    ) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self._policy = policy_evaluator or ToolPolicyEvaluator()
        for spec in validate_tool_sequence(initial_tools):
            self.register(spec)

    @property
    def count(self) -> int:
        """Total number of registered tools (including disabled/unavailable)."""
        return len(self._tools)

    def is_registered(self, name: str) -> bool:
        """Return True iff ``name`` is registered."""
        return isinstance(name, str) and name in self._tools

    def register(self, spec: ToolSpec) -> None:
        """Register an immutable ``ToolSpec`` under its unique stable name."""
        if not isinstance(spec, ToolSpec):
            raise ToolValidationError("Registered entry must be a ToolSpec instance.")
        if spec.name in self._tools:
            raise DuplicateToolError(spec.name)
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        """Return the immutable ``ToolSpec`` for ``name`` or raise ``ToolNotFoundError``."""
        if not isinstance(name, str) or not name.strip():
            raise ToolNotFoundError(str(name))
        spec = self._tools.get(name)
        if spec is None:
            raise ToolNotFoundError(name)
        return spec

    def get_descriptor(
        self,
        name: str,
        *,
        include_disabled: bool = False,
    ) -> ToolPublicDescriptor:
        """Return a safe public descriptor for ``name``, rejecting disabled tools by default."""
        spec = self.get(name)
        if not include_disabled and spec.availability != ToolAvailability.AVAILABLE:
            raise ToolDisabledError(spec.name, availability=spec.availability.value)
        return spec.to_public_descriptor()

    def list_tools(
        self,
        *,
        category: ToolCategory | None = None,
        classification: ToolExecutionClassification | None = None,
        required_permission: ToolPermission | None = None,
        include_disabled: bool = False,
    ) -> tuple[ToolPublicDescriptor, ...]:
        """Deterministically list public tool descriptors matching optional filters.

        Disabled and unavailable tools are excluded by default.
        """
        if category is not None and not isinstance(category, ToolCategory):
            raise ToolValidationError("category filter must be a ToolCategory enum member.")
        if classification is not None and not isinstance(
            classification, ToolExecutionClassification
        ):
            raise ToolValidationError(
                "classification filter must be a ToolExecutionClassification enum member."
            )
        if required_permission is not None and not isinstance(
            required_permission, ToolPermission
        ):
            raise ToolValidationError(
                "required_permission filter must be a ToolPermission enum member."
            )

        matched: list[ToolSpec] = []
        for spec in self._tools.values():
            if not include_disabled and spec.availability != ToolAvailability.AVAILABLE:
                continue
            if category is not None and spec.category != category:
                continue
            if classification is not None and spec.classification != classification:
                continue
            if (
                required_permission is not None
                and required_permission not in spec.required_permissions
            ):
                continue
            matched.append(spec)

        matched.sort(key=lambda s: (s.category.value, s.name, s.version))
        return tuple(spec.to_public_descriptor() for spec in matched)

    def discover_for_agent(
        self,
        context: ToolAuthorizationContext,
        *,
        category: ToolCategory | None = None,
        classification: ToolExecutionClassification | None = None,
    ) -> tuple[ToolPublicDescriptor, ...]:
        """Clean agent discovery boundary returning only authorized, available descriptors.

        Never exposes disabled/unavailable tools, unauthorized tools, or internal callables.
        """
        if not isinstance(context, ToolAuthorizationContext):
            raise ToolValidationError("context must be a ToolAuthorizationContext instance.")
        if category is not None and not isinstance(category, ToolCategory):
            raise ToolValidationError("category filter must be a ToolCategory enum member.")
        if classification is not None and not isinstance(
            classification, ToolExecutionClassification
        ):
            raise ToolValidationError(
                "classification filter must be a ToolExecutionClassification enum member."
            )

        matched: list[ToolSpec] = []
        for spec in self._tools.values():
            if category is not None and spec.category != category:
                continue
            if classification is not None and spec.classification != classification:
                continue
            if self._policy.can_discover(spec, context):
                matched.append(spec)

        matched.sort(key=lambda s: (s.category.value, s.name, s.version))
        return tuple(spec.to_public_descriptor() for spec in matched)

    def evaluate_authorization(
        self,
        name: str,
        context: ToolAuthorizationContext,
    ) -> ToolAuthorizationDecision:
        """Evaluate visibility and execution authorization for a registered tool."""
        if not isinstance(context, ToolAuthorizationContext):
            raise ToolValidationError("context must be a ToolAuthorizationContext instance.")
        spec = self.get(name)
        return self._policy.evaluate(spec, context)

    def authorize_execution(
        self,
        name: str,
        context: ToolAuthorizationContext,
    ) -> ToolSpec:
        """Verify existence, availability, permissions, classification, and explicit approval.

        Returns the immutable ``ToolSpec`` if authorized; does NOT execute the tool.
        """
        if not isinstance(context, ToolAuthorizationContext):
            raise ToolValidationError("context must be a ToolAuthorizationContext instance.")
        spec = self.get(name)
        self._policy.assert_can_execute(spec, context)
        return spec
