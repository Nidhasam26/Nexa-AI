"""Controlled tool execution engine and initial read-only knowledge handlers.

Note:
    ``MODULE_STATUS`` remains ``"scaffolded"`` to stay aligned with
    ``nexa_ai.core.registry.ARCHITECTURAL_MODULES`` until full autonomous
    background task execution and API wiring are finalized in later phases.
"""

from nexa_ai.execution.contracts import (
    TOOL_EXECUTION_STATUS_VALUES,
    ExecutionRecordCallback,
    ToolExecutionOutcome,
    ToolExecutionRecord,
    ToolExecutionRequest,
    ToolExecutionStatus,
    ToolHandler,
    ToolHandlerContext,
)
from nexa_ai.execution.engine import (
    DEFAULT_MAX_CONCURRENT_EXECUTIONS,
    DEFAULT_MAX_QUEUED_EXECUTIONS,
    MAX_CONCURRENT_EXECUTIONS_CEILING,
    MAX_QUEUED_EXECUTIONS_CEILING,
    ToolExecutionEngine,
    ToolHandlerRegistry,
)
from nexa_ai.execution.errors import (
    DuplicateToolHandlerError,
    ToolCancelledError,
    ToolExecutionCapacityError,
    ToolExecutionError,
    ToolHandlerNotFoundError,
    ToolNotExecutableError,
    ToolTimeoutError,
)
from nexa_ai.execution.extended_handlers import (
    analyze_code_snippet,
    analyze_document_text,
    create_full_tool_execution_engine,
    safe_evaluate_math_expression,
)
from nexa_ai.execution.knowledge_handlers import (
    create_executable_knowledge_tool_specs,
    create_knowledge_tool_execution_engine,
)

MODULE_STATUS = "active"

__all__ = [
    "DEFAULT_MAX_CONCURRENT_EXECUTIONS",
    "DEFAULT_MAX_QUEUED_EXECUTIONS",
    "MAX_CONCURRENT_EXECUTIONS_CEILING",
    "MAX_QUEUED_EXECUTIONS_CEILING",
    "MODULE_STATUS",
    "TOOL_EXECUTION_STATUS_VALUES",
    "DuplicateToolHandlerError",
    "ExecutionRecordCallback",
    "ToolCancelledError",
    "ToolExecutionCapacityError",
    "ToolExecutionEngine",
    "ToolExecutionError",
    "ToolExecutionOutcome",
    "ToolExecutionRecord",
    "ToolExecutionRequest",
    "ToolExecutionStatus",
    "ToolHandler",
    "ToolHandlerContext",
    "ToolHandlerNotFoundError",
    "ToolHandlerRegistry",
    "ToolNotExecutableError",
    "ToolTimeoutError",
    "analyze_code_snippet",
    "analyze_document_text",
    "create_executable_knowledge_tool_specs",
    "create_full_tool_execution_engine",
    "create_knowledge_tool_execution_engine",
    "safe_evaluate_math_expression",
]
