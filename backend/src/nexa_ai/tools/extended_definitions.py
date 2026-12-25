"""Extended typed tool definitions for Milestone 10/11 math, memory, research, docs, and code."""

from __future__ import annotations

from dataclasses import replace

from nexa_ai.tools.contracts import (
    ToolAvailability,
    ToolCategory,
    ToolExecutionClassification,
    ToolExecutionLimits,
    ToolFieldSchema,
    ToolObjectSchema,
    ToolPermission,
    ToolSpec,
)
from nexa_ai.tools.definitions import INITIAL_TOOL_DEFINITIONS

MATH_EVALUATE_TOOL = ToolSpec(
    name="math.evaluate_expression",
    version="1.0.0",
    title="Evaluate Arithmetic Expression",
    description=(
        "Safely evaluate a bounded mathematical arithmetic expression without dynamic code "
        "execution (supports +, -, *, /, //, %, **, abs, round, min, max, sqrt, pow, floor, ceil)."
    ),
    category=ToolCategory.REASONING,
    classification=ToolExecutionClassification.READ_ONLY,
    required_permissions=frozenset({ToolPermission.KNOWLEDGE_READ}),
    input_schema=ToolObjectSchema(
        description="Bounded mathematical expression string.",
        properties={
            "expression": ToolFieldSchema(
                value_type="string",
                description="Arithmetic expression to evaluate safely.",
                min_length=1,
                max_length=256,
            ),
        },
    ),
    output_schema=ToolObjectSchema(
        description="Deterministic numeric evaluation output.",
        properties={
            "expression": ToolFieldSchema(
                value_type="string",
                description="Evaluated expression.",
                max_length=256,
            ),
            "result": ToolFieldSchema(
                value_type="number",
                description="Exact finite evaluated numeric result.",
            ),
            "formatted": ToolFieldSchema(
                value_type="string",
                description="Canonical string representation of the result.",
                max_length=64,
            ),
        },
    ),
    limits=ToolExecutionLimits(timeout_seconds=1.0, max_input_bytes=1_024, max_output_bytes=2_048),
    availability=ToolAvailability.AVAILABLE,
    supports_execution=True,
    tags=("math", "reasoning", "read-only"),
)

MEMORY_LOOKUP_TOOL = ToolSpec(
    name="memory.lookup",
    version="1.0.0",
    title="Search Saved User Memory",
    description=(
        "Search the authenticated user's approved persistent memories strictly within owner scope."
    ),
    category=ToolCategory.RETRIEVAL,
    classification=ToolExecutionClassification.READ_ONLY,
    required_permissions=frozenset({ToolPermission.KNOWLEDGE_READ}),
    input_schema=ToolObjectSchema(
        description="Owner-scoped memory query.",
        properties={
            "query": ToolFieldSchema(
                value_type="string",
                description="Optional keyword filter.",
                required=False,
                min_length=0,
                max_length=120,
            ),
            "limit": ToolFieldSchema(
                value_type="integer",
                description="Maximum memories to return (1..20).",
                required=False,
                minimum=1,
                maximum=20,
            ),
        },
    ),
    output_schema=ToolObjectSchema(
        description="Matching owner-scoped memory items.",
        properties={
            "count": ToolFieldSchema(
                value_type="integer", description="Count returned.", minimum=0
            ),
            "items": ToolFieldSchema(
                value_type="array",
                description="Matched memory entries.",
                max_items=20,
                item_schema=ToolFieldSchema(
                    value_type="object",
                    description="Memory entry.",
                    properties={
                        "category": ToolFieldSchema(
                            value_type="string", description="Category.", max_length=32
                        ),
                        "memory_key": ToolFieldSchema(
                            value_type="string", description="Key.", max_length=80
                        ),
                        "content": ToolFieldSchema(
                            value_type="string", description="Content.", max_length=500
                        ),
                    },
                ),
            ),
        },
    ),
    limits=ToolExecutionLimits(timeout_seconds=2.0, max_input_bytes=1_024, max_output_bytes=16_384),
    availability=ToolAvailability.AVAILABLE,
    supports_execution=True,
    tags=("memory", "retrieval", "read-only"),
)

MEMORY_PROPOSE_SAVE_TOOL = ToolSpec(
    name="memory.propose_save",
    version="1.0.0",
    title="Save Approved Memory",
    description=(
        "Save an explicitly user-approved persistent memory entry. Always requires explicit "
        "user approval before execution."
    ),
    category=ToolCategory.WORKFLOW,
    classification=ToolExecutionClassification.REQUIRES_APPROVAL,
    required_permissions=frozenset({ToolPermission.KNOWLEDGE_WRITE}),
    input_schema=ToolObjectSchema(
        description="Approved memory creation payload.",
        properties={
            "category": ToolFieldSchema(
                value_type="string",
                description="Memory category.",
                enum=("preference", "fact", "project_context", "goal", "constraint"),
            ),
            "memory_key": ToolFieldSchema(
                value_type="string",
                description="Normalized memory key.",
                min_length=1,
                max_length=80,
            ),
            "content": ToolFieldSchema(
                value_type="string",
                description="Approved memory content.",
                min_length=1,
                max_length=1000,
            ),
            "overwrite_existing": ToolFieldSchema(
                value_type="boolean",
                description="Whether to supersede an active entry with the same key.",
                required=False,
            ),
        },
    ),
    output_schema=ToolObjectSchema(
        description="Persisted memory confirmation.",
        properties={
            "id": ToolFieldSchema(value_type="uuid", description="Saved memory ID."),
            "memory_key": ToolFieldSchema(
                value_type="string", description="Memory key.", max_length=80
            ),
            "deduplicated": ToolFieldSchema(
                value_type="boolean", description="True if already stored."
            ),
        },
    ),
    limits=ToolExecutionLimits(timeout_seconds=3.0, max_input_bytes=2_048, max_output_bytes=4_096),
    availability=ToolAvailability.AVAILABLE,
    supports_execution=True,
    tags=("memory", "approval-required"),
)

RESEARCH_INSPECT_URL_TOOL = ToolSpec(
    name="research.inspect_url",
    version="1.0.0",
    title="Inspect Public Research URL",
    description=(
        "Safely fetch and summarize text from a validated public HTTP/HTTPS URL (SSRF-guarded)."
    ),
    category=ToolCategory.RETRIEVAL,
    classification=ToolExecutionClassification.READ_ONLY,
    required_permissions=frozenset({ToolPermission.KNOWLEDGE_READ}),
    input_schema=ToolObjectSchema(
        description="Public HTTP/HTTPS URL to inspect.",
        properties={
            "url": ToolFieldSchema(
                value_type="string",
                description="Public HTTP/HTTPS URL.",
                min_length=8,
                max_length=1024,
            ),
        },
    ),
    output_schema=ToolObjectSchema(
        description="Sanitized webpage title and text excerpt.",
        properties={
            "title": ToolFieldSchema(
                value_type="string", description="Extracted title.", max_length=160
            ),
            "url": ToolFieldSchema(
                value_type="string", description="Resolved URL.", max_length=1024
            ),
            "domain": ToolFieldSchema(value_type="string", description="Hostname.", max_length=128),
            "snippet": ToolFieldSchema(
                value_type="string", description="Sanitized text.", max_length=800
            ),
        },
    ),
    limits=ToolExecutionLimits(timeout_seconds=6.0, max_input_bytes=2_048, max_output_bytes=16_384),
    availability=ToolAvailability.AVAILABLE,
    supports_execution=True,
    tags=("research", "read-only"),
)

CODE_ANALYZE_TOOL = ToolSpec(
    name="code.analyze_snippet",
    version="1.0.0",
    title="Analyze Code Snippet",
    description=(
        "Perform static syntax validation, symbol inventory, and security hygiene checks on a "
        "code snippet without executing untrusted code."
    ),
    category=ToolCategory.ANALYSIS,
    classification=ToolExecutionClassification.READ_ONLY,
    required_permissions=frozenset({ToolPermission.KNOWLEDGE_READ}),
    input_schema=ToolObjectSchema(
        description="Code snippet analysis payload.",
        properties={
            "language": ToolFieldSchema(
                value_type="string",
                description="Target language.",
                enum=("python", "typescript", "javascript", "sql", "json"),
            ),
            "code": ToolFieldSchema(
                value_type="string",
                description="Bounded source snippet to inspect.",
                min_length=1,
                max_length=8_192,
            ),
        },
    ),
    output_schema=ToolObjectSchema(
        description="Static syntax, structure, and security check results.",
        properties={
            "language": ToolFieldSchema(
                value_type="string", description="Language.", max_length=32
            ),
            "syntax_valid": ToolFieldSchema(value_type="boolean", description="Syntax valid flag."),
            "line_count": ToolFieldSchema(
                value_type="integer", description="Total lines.", minimum=1
            ),
            "symbols": ToolFieldSchema(
                value_type="array",
                description="Extracted function/class/table symbols.",
                max_items=30,
                item_schema=ToolFieldSchema(
                    value_type="string", description="Symbol name.", max_length=80
                ),
            ),
            "warnings": ToolFieldSchema(
                value_type="array",
                description="Static syntax or security findings.",
                max_items=20,
                item_schema=ToolFieldSchema(
                    value_type="string", description="Finding message.", max_length=240
                ),
            ),
        },
    ),
    limits=ToolExecutionLimits(
        timeout_seconds=2.0, max_input_bytes=12_288, max_output_bytes=16_384
    ),
    availability=ToolAvailability.AVAILABLE,
    supports_execution=True,
    tags=("coding", "analysis", "read-only"),
)

DOCUMENT_ANALYZE_TOOL = ToolSpec(
    name="document.analyze_text",
    version="1.0.0",
    title="Analyze Document Text",
    description=(
        "Extract headings, key sections, numeric assertions, and concise summary points from "
        "a bounded document or uploaded text attachment."
    ),
    category=ToolCategory.ANALYSIS,
    classification=ToolExecutionClassification.READ_ONLY,
    required_permissions=frozenset({ToolPermission.KNOWLEDGE_DOCUMENT_READ}),
    input_schema=ToolObjectSchema(
        description="Document analysis payload.",
        properties={
            "title": ToolFieldSchema(
                value_type="string",
                description="Optional document title or filename.",
                required=False,
                min_length=1,
                max_length=160,
            ),
            "content": ToolFieldSchema(
                value_type="string",
                description="Bounded document text.",
                min_length=1,
                max_length=8_192,
            ),
        },
    ),
    output_schema=ToolObjectSchema(
        description="Structured document breakdown.",
        properties={
            "title": ToolFieldSchema(
                value_type="string", description="Document title.", max_length=160
            ),
            "word_count": ToolFieldSchema(
                value_type="integer", description="Word count.", minimum=0
            ),
            "line_count": ToolFieldSchema(
                value_type="integer", description="Line count.", minimum=0
            ),
            "headings": ToolFieldSchema(
                value_type="array",
                description="Extracted headings.",
                max_items=15,
                item_schema=ToolFieldSchema(
                    value_type="string", description="Heading text.", max_length=120
                ),
            ),
            "highlights": ToolFieldSchema(
                value_type="array",
                description="Representative summary points.",
                max_items=8,
                item_schema=ToolFieldSchema(
                    value_type="string", description="Excerpt point.", max_length=240
                ),
            ),
        },
    ),
    limits=ToolExecutionLimits(
        timeout_seconds=2.0, max_input_bytes=12_288, max_output_bytes=16_384
    ),
    availability=ToolAvailability.AVAILABLE,
    supports_execution=True,
    tags=("document", "analysis", "read-only"),
)

EXTENDED_TOOL_DEFINITIONS: tuple[ToolSpec, ...] = (
    MATH_EVALUATE_TOOL,
    MEMORY_LOOKUP_TOOL,
    MEMORY_PROPOSE_SAVE_TOOL,
    RESEARCH_INSPECT_URL_TOOL,
    CODE_ANALYZE_TOOL,
    DOCUMENT_ANALYZE_TOOL,
)


def create_all_executable_tool_specs() -> tuple[ToolSpec, ...]:
    """Return executable copies of initial knowledge tools plus extended tools."""
    knowledge_exec = tuple(
        replace(spec, supports_execution=True) for spec in INITIAL_TOOL_DEFINITIONS
    )
    return knowledge_exec + EXTENDED_TOOL_DEFINITIONS


__all__ = [
    "CODE_ANALYZE_TOOL",
    "DOCUMENT_ANALYZE_TOOL",
    "EXTENDED_TOOL_DEFINITIONS",
    "MATH_EVALUATE_TOOL",
    "MEMORY_LOOKUP_TOOL",
    "MEMORY_PROPOSE_SAVE_TOOL",
    "RESEARCH_INSPECT_URL_TOOL",
    "create_all_executable_tool_specs",
]
