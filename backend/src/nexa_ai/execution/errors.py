"""Typed exception hierarchy for the controlled tool execution engine."""

from __future__ import annotations

from nexa_ai.core.exceptions import ConflictError, NexaError, RateLimitError


class ToolExecutionError(NexaError):
    """Base exception for controlled tool execution runtime failures."""

    status_code = 500
    error_code = "tool_execution_error"


class ToolNotExecutableError(ConflictError):
    """Raised when attempting to register or execute a non-executable tool contract."""

    error_code = "tool_not_executable"

    def __init__(self, tool_name: str) -> None:
        super().__init__(
            f"Tool '{tool_name}' does not support execution.",
            error_code=self.error_code,
            details={"tool_name": tool_name},
        )


class ToolHandlerNotFoundError(ConflictError):
    """Raised when an executable tool has no server-registered handler."""

    error_code = "tool_handler_not_found"

    def __init__(self, tool_name: str) -> None:
        super().__init__(
            f"No execution handler is registered for tool '{tool_name}'.",
            error_code=self.error_code,
            details={"tool_name": tool_name},
        )


class DuplicateToolHandlerError(ConflictError):
    """Raised when registering a second handler for an already-bound tool name."""

    error_code = "duplicate_tool_handler"

    def __init__(self, tool_name: str) -> None:
        super().__init__(
            f"An execution handler is already registered for tool '{tool_name}'.",
            error_code=self.error_code,
            details={"tool_name": tool_name},
        )


class ToolExecutionCapacityError(RateLimitError):
    """Raised when active and queued tool executions reach the configured ceiling."""

    error_code = "tool_capacity_exceeded"

    def __init__(self, tool_name: str) -> None:
        super().__init__(
            "Tool execution capacity exceeded. Please retry later.",
            error_code=self.error_code,
            details={"tool_name": tool_name},
        )


class ToolTimeoutError(ToolExecutionError):
    """Raised when a tool execution exceeds its effective timeout budget."""

    status_code = 504
    error_code = "tool_timeout"

    def __init__(self, tool_name: str, *, timeout_seconds: float) -> None:
        super().__init__(
            f"Tool '{tool_name}' exceeded its execution timeout of {timeout_seconds:.2f}s.",
            error_code=self.error_code,
            details={"tool_name": tool_name, "timeout_seconds": timeout_seconds},
        )


class ToolCancelledError(ToolExecutionError):
    """Raised when a tool execution is cancelled cooperatively or by caller signal."""

    status_code = 499
    error_code = "tool_cancelled"

    def __init__(self, tool_name: str) -> None:
        super().__init__(
            f"Execution of tool '{tool_name}' was cancelled.",
            error_code=self.error_code,
            details={"tool_name": tool_name},
        )
