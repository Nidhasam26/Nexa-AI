"""MCP-compatible tool discovery and policy-gated execution adapter.

Exposes NEXA-AI's registered tools using standard Model Context Protocol (MCP)
``tools/list`` and ``tools/call`` request/response contracts while delegating
every visibility, permission, approval, validation, and execution boundary
strictly to ``ToolRegistry``, ``ToolPolicyEvaluator``, and ``ToolExecutionEngine``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nexa_ai.tools.contracts import (
    ToolExecutionClassification,
    ToolObjectSchema,
    ToolSpec,
)
from nexa_ai.tools.errors import ToolValidationError
from nexa_ai.tools.policy import ToolAuthorizationContext
from nexa_ai.tools.registry import ToolRegistry


def tool_schema_to_json_schema(object_schema: ToolObjectSchema) -> dict[str, Any]:
    """Convert a ``ToolObjectSchema`` to MCP-standard ``inputSchema`` JSON Schema."""
    schema = object_schema.to_json_schema()
    schema.pop("description", None)
    return schema


@dataclass(frozen=True, slots=True)
class MCPToolDescriptor:
    """MCP-compatible ``tools/list`` descriptor backed by a verified ``ToolSpec``."""

    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    version: str
    category: str
    classification: str
    supports_execution: bool

    def to_mcp_dict(self) -> dict[str, Any]:
        """Serialize into an MCP ``Tool`` JSON payload."""
        read_only = self.classification == ToolExecutionClassification.READ_ONLY.value
        destructive = self.classification == ToolExecutionClassification.SIDE_EFFECT.value
        requires_approval = (
            self.classification == ToolExecutionClassification.REQUIRES_APPROVAL.value
        )
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "readOnlyHint": read_only,
                "destructiveHint": destructive,
                "idempotentHint": read_only,
                "requiresApproval": requires_approval,
                "version": self.version,
                "category": self.category,
                "classification": self.classification,
                "supportsExecution": self.supports_execution,
            },
        }


def to_mcp_tool_descriptor(spec: ToolSpec) -> MCPToolDescriptor:
    """Convert a validated ``ToolSpec`` into an ``MCPToolDescriptor``."""
    return MCPToolDescriptor(
        name=spec.name,
        title=spec.title,
        description=spec.description,
        input_schema=tool_schema_to_json_schema(spec.input_schema),
        version=spec.version,
        category=spec.category.value,
        classification=spec.classification.value,
        supports_execution=spec.supports_execution,
    )


@dataclass(frozen=True, slots=True)
class MCPToolCallRequest:
    """Normalized MCP ``tools/call`` invocation request."""

    name: str
    arguments: Mapping[str, Any]
    tool_version: str | None = None


@dataclass(frozen=True, slots=True)
class MCPToolCallResult:
    """MCP ``tools/call`` result strictly preserving execution & policy status."""

    is_error: bool
    status: str
    content: tuple[dict[str, Any], ...]
    structured_content: dict[str, Any] | None = None

    def to_mcp_dict(self) -> dict[str, Any]:
        """Serialize into an MCP ``CallToolResult`` JSON payload."""
        payload: dict[str, Any] = {
            "isError": self.is_error,
            "status": self.status,
            "content": list(self.content),
        }
        if self.structured_content is not None:
            payload["structuredContent"] = self.structured_content
        return payload


class MCPToolAdapter:
    """Bridges MCP tool discovery/calls cleanly into ``ToolRegistry`` and execution engine."""

    def __init__(
        self,
        *,
        registry: ToolRegistry,
        execution_engine: Any | None = None,
    ) -> None:
        self._registry = registry
        self._engine = execution_engine

    def list_tools(
        self,
        *,
        context: ToolAuthorizationContext,
    ) -> list[dict[str, Any]]:
        """List visible tools in MCP ``tools/list`` format under server policy (fail-closed)."""
        if not isinstance(context, ToolAuthorizationContext):
            raise ToolValidationError(
                "MCP tool discovery requires a valid ToolAuthorizationContext."
            )
        descriptors = self._registry.discover_for_agent(context)
        return [
            to_mcp_tool_descriptor(self._registry.get(desc.name)).to_mcp_dict()
            for desc in descriptors
        ]

    async def call_tool(
        self,
        request: MCPToolCallRequest,
        *,
        context: ToolAuthorizationContext,
        request_id: str | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> MCPToolCallResult:
        """Execute an MCP tool call strictly through ``ToolExecutionEngine``."""
        if self._engine is None:
            return MCPToolCallResult(
                is_error=True,
                status="unavailable",
                content=({"type": "text", "text": "Tool execution engine is not configured."},),
                structured_content={"error": "engine_unavailable"},
            )

        from nexa_ai.execution import ToolExecutionRequest

        outcome = await self._engine.execute(
            ToolExecutionRequest(
                tool_name=request.name,
                arguments=dict(request.arguments),
                request_id=request_id,
            ),
            context=context,
            cancel_event=cancel_event,
        )
        status = outcome.record.status
        is_error = not outcome.result.ok
        if outcome.result.ok:
            data = dict(outcome.result.data or {})
            text_summary = f"Tool '{outcome.record.tool_name}' completed."
            return MCPToolCallResult(
                is_error=False,
                status=status,
                content=({"type": "text", "text": text_summary},),
                structured_content=data,
            )

        error_text = f"Tool call rejected ({outcome.record.error_category or status})."
        return MCPToolCallResult(
            is_error=is_error,
            status=status,
            content=({"type": "text", "text": error_text},),
            structured_content={
                "status": status,
                "error_category": outcome.record.error_category,
            },
        )


__all__ = [
    "MCPToolAdapter",
    "MCPToolCallRequest",
    "MCPToolCallResult",
    "MCPToolDescriptor",
    "to_mcp_tool_descriptor",
    "tool_schema_to_json_schema",
]
