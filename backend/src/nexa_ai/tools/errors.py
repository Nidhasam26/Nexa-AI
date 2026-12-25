"""Typed exception hierarchy for the controlled tool registry and contracts."""

from __future__ import annotations

from typing import Any

from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)


class ToolValidationError(ValidationError):
    """Raised when a tool contract, schema, input, or output fails strict validation."""

    error_code = "tool_validation_error"


class ToolNotFoundError(NotFoundError):
    """Raised when a requested tool identifier is not registered."""

    error_code = "tool_not_found"

    def __init__(self, tool_name: str) -> None:
        super().__init__(
            f"Tool '{tool_name}' is not registered.",
            error_code=self.error_code,
            details={"tool_name": tool_name},
        )


class DuplicateToolError(ConflictError):
    """Raised when registering a tool with an already-registered identifier."""

    error_code = "duplicate_tool"

    def __init__(self, tool_name: str) -> None:
        super().__init__(
            f"Tool '{tool_name}' is already registered.",
            error_code=self.error_code,
            details={"tool_name": tool_name},
        )


class ToolDisabledError(ConflictError):
    """Raised when attempting to access or authorize a disabled or unavailable tool."""

    error_code = "tool_disabled"

    def __init__(self, tool_name: str, *, availability: str = "disabled") -> None:
        super().__init__(
            f"Tool '{tool_name}' is currently {availability} and cannot be used.",
            error_code=self.error_code,
            details={"tool_name": tool_name, "availability": availability},
        )


class ToolPermissionDeniedError(PermissionDeniedError):
    """Raised when a caller or agent lacks server-side permission to execute a tool."""

    error_code = "tool_permission_denied"

    def __init__(
        self,
        message: str,
        *,
        tool_name: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        merged = {"tool_name": tool_name, **(details or {})}
        super().__init__(message, error_code=self.error_code, details=merged)


class ToolApprovalRequiredError(ToolPermissionDeniedError):
    """Raised when a tool requires explicit human/server approval prior to execution."""

    error_code = "tool_approval_required"

    def __init__(self, tool_name: str) -> None:
        super().__init__(
            f"Tool '{tool_name}' requires explicit approval before execution.",
            tool_name=tool_name,
            details={"requires_approval": True},
        )
