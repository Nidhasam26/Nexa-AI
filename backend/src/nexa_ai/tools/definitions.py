"""Initial typed tool definitions for existing NEXA-AI knowledge capabilities.

These contracts describe existing Phase 4.0 / 4.1 read-only capabilities without
duplicating any knowledge services or introducing a second knowledge engine.

Note on execution readiness:
- All initial tools set ``supports_execution=False`` in Phase 4.3a because the
  controlled execution sandbox belongs to Phase 4.3b.
- Write/mutating knowledge capabilities (e.g., fact creation, rule creation,
  document ingestion) are intentionally NOT registered yet; they require
  Phase 4.3b side-effect sandboxing, audit hooks, and explicit approval workflows.
"""

from __future__ import annotations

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
from nexa_ai.tools.registry import ToolRegistry

# 1. Knowledge-base entity search -> KnowledgeGraphService.search_entities
KNOWLEDGE_SEARCH_ENTITIES_TOOL = ToolSpec(
    name="knowledge.search_entities",
    version="1.0.0",
    title="Search Knowledge Entities",
    description=(
        "Search visible structured knowledge entities by name, slug, or alias with "
        "bounded pagination."
    ),
    category=ToolCategory.KNOWLEDGE,
    classification=ToolExecutionClassification.READ_ONLY,
    required_permissions=frozenset({ToolPermission.KNOWLEDGE_READ}),
    input_schema=ToolObjectSchema(
        description="Bounded entity search query.",
        properties={
            "query": ToolFieldSchema(
                value_type="string",
                description="Search query matched against entity name, slug, and aliases.",
                required=False,
                min_length=0,
                max_length=200,
            ),
            "entity_type": ToolFieldSchema(
                value_type="string",
                description="Optional entity type filter.",
                required=False,
                nullable=True,
                min_length=1,
                max_length=64,
            ),
            "scope": ToolFieldSchema(
                value_type="string",
                description="Optional visibility scope filter ('user' or 'system').",
                required=False,
                nullable=True,
                enum=("user", "system"),
            ),
            "limit": ToolFieldSchema(
                value_type="integer",
                description="Maximum number of entities to return (1..50).",
                required=False,
                minimum=1,
                maximum=50,
            ),
            "offset": ToolFieldSchema(
                value_type="integer",
                description="Pagination offset (>= 0).",
                required=False,
                minimum=0,
                maximum=1000,
            ),
        },
    ),
    output_schema=ToolObjectSchema(
        description="Paginated entity search results.",
        properties={
            "total": ToolFieldSchema(
                value_type="integer",
                description="Total matched visible entities.",
                minimum=0,
            ),
            "has_more": ToolFieldSchema(
                value_type="boolean",
                description="True when additional pages exist.",
            ),
            "items": ToolFieldSchema(
                value_type="array",
                description="Matched entity summaries.",
                max_items=50,
                item_schema=ToolFieldSchema(
                    value_type="object",
                    description="Entity summary record.",
                    properties={
                        "id": ToolFieldSchema(value_type="uuid", description="Entity UUID."),
                        "slug": ToolFieldSchema(
                            value_type="string",
                            description="Stable entity slug.",
                            max_length=80,
                        ),
                        "name": ToolFieldSchema(
                            value_type="string",
                            description="Human-readable entity name.",
                            max_length=120,
                        ),
                        "entity_type": ToolFieldSchema(
                            value_type="string",
                            description="Entity classification type.",
                            max_length=64,
                        ),
                        "scope": ToolFieldSchema(
                            value_type="string",
                            description="Visibility scope.",
                            enum=("user", "system"),
                        ),
                    },
                ),
            ),
        },
    ),
    limits=ToolExecutionLimits(timeout_seconds=3.0, max_input_bytes=2_048, max_output_bytes=16_384),
    availability=ToolAvailability.AVAILABLE,
    supports_execution=False,
    tags=("knowledge", "search", "read-only"),
)

# 2. Knowledge graph traversal -> KnowledgeGraphService.traverse_subgraph
KNOWLEDGE_QUERY_GRAPH_TOOL = ToolSpec(
    name="knowledge.query_graph",
    version="1.0.0",
    title="Query Knowledge Graph Neighborhood",
    description=(
        "Traverse a bounded subgraph around a visible root entity, returning active "
        "related entities, edges, literal facts, and truncation status."
    ),
    category=ToolCategory.KNOWLEDGE,
    classification=ToolExecutionClassification.READ_ONLY,
    required_permissions=frozenset(
        {ToolPermission.KNOWLEDGE_READ, ToolPermission.KNOWLEDGE_GRAPH_READ}
    ),
    input_schema=ToolObjectSchema(
        description="Bounded graph traversal parameters.",
        properties={
            "root_entity_id": ToolFieldSchema(
                value_type="uuid",
                description="UUID of the starting entity.",
            ),
            "max_depth": ToolFieldSchema(
                value_type="integer",
                description="Maximum traversal hops (1..6).",
                required=False,
                minimum=1,
                maximum=6,
            ),
            "max_nodes": ToolFieldSchema(
                value_type="integer",
                description="Maximum nodes to collect (1..100).",
                required=False,
                minimum=1,
                maximum=100,
            ),
            "max_edges": ToolFieldSchema(
                value_type="integer",
                description="Maximum edges to collect (1..200).",
                required=False,
                minimum=1,
                maximum=200,
            ),
            "direction": ToolFieldSchema(
                value_type="string",
                description="Traversal direction.",
                required=False,
                enum=("outgoing", "incoming", "both"),
            ),
            "include_literals": ToolFieldSchema(
                value_type="boolean",
                description="Whether to include literal-object facts.",
                required=False,
            ),
        },
    ),
    output_schema=ToolObjectSchema(
        description="Bounded graph traversal result.",
        properties={
            "root_entity_id": ToolFieldSchema(value_type="uuid", description="Root entity UUID."),
            "node_count": ToolFieldSchema(
                value_type="integer",
                description="Number of nodes returned.",
                minimum=0,
            ),
            "edge_count": ToolFieldSchema(
                value_type="integer",
                description="Number of entity-to-entity edges returned.",
                minimum=0,
            ),
            "literal_fact_count": ToolFieldSchema(
                value_type="integer",
                description="Number of literal facts returned.",
                minimum=0,
            ),
            "depth_reached": ToolFieldSchema(
                value_type="integer",
                description="Maximum hop depth reached.",
                minimum=0,
            ),
            "truncated": ToolFieldSchema(
                value_type="boolean",
                description="True if traversal stopped at node, edge, or depth limits.",
            ),
        },
    ),
    limits=ToolExecutionLimits(timeout_seconds=5.0, max_input_bytes=2_048, max_output_bytes=32_768),
    availability=ToolAvailability.AVAILABLE,
    supports_execution=False,
    tags=("knowledge", "graph", "read-only"),
)

# 3. Structured record lookup -> KnowledgeService.get_{entity,relation,fact,source}
KNOWLEDGE_LOOKUP_RECORD_TOOL = ToolSpec(
    name="knowledge.lookup_record",
    version="1.0.0",
    title="Lookup Structured Knowledge Record",
    description=(
        "Retrieve a single visible entity, relation, fact, or source summary by UUID "
        "under caller tenant isolation."
    ),
    category=ToolCategory.KNOWLEDGE,
    classification=ToolExecutionClassification.READ_ONLY,
    required_permissions=frozenset({ToolPermission.KNOWLEDGE_READ}),
    input_schema=ToolObjectSchema(
        description="Structured record lookup request.",
        properties={
            "record_type": ToolFieldSchema(
                value_type="string",
                description="Kind of structured knowledge record to look up.",
                enum=("entity", "relation", "fact", "source"),
            ),
            "record_id": ToolFieldSchema(
                value_type="uuid",
                description="UUID of the target record.",
            ),
        },
    ),
    output_schema=ToolObjectSchema(
        description="Safe summary of a visible structured knowledge record.",
        properties={
            "record_type": ToolFieldSchema(
                value_type="string",
                description="Kind of structured record.",
                enum=("entity", "relation", "fact", "source"),
            ),
            "id": ToolFieldSchema(value_type="uuid", description="Record UUID."),
            "scope": ToolFieldSchema(
                value_type="string",
                description="Visibility scope.",
                enum=("user", "system"),
            ),
            "status": ToolFieldSchema(
                value_type="string",
                description="Lifecycle status.",
                enum=("active", "archived"),
            ),
            "summary": ToolFieldSchema(
                value_type="string",
                description="Sanitized human-readable summary of the record.",
                max_length=300,
            ),
        },
    ),
    limits=ToolExecutionLimits(timeout_seconds=2.0, max_input_bytes=1_024, max_output_bytes=8_192),
    availability=ToolAvailability.AVAILABLE,
    supports_execution=False,
    tags=("knowledge", "lookup", "read-only"),
)

# 4. Deterministic rule inference -> KnowledgeInferenceService.run_forward (persist_derived=False)
KNOWLEDGE_RUN_INFERENCE_TOOL = ToolSpec(
    name="knowledge.run_inference",
    version="1.0.0",
    title="Run Deterministic Rule Inference",
    description=(
        "Evaluate enabled declarative knowledge rules over the caller's visible "
        "knowledge base in strictly read-only mode (no derived facts persisted)."
    ),
    category=ToolCategory.REASONING,
    classification=ToolExecutionClassification.READ_ONLY,
    required_permissions=frozenset(
        {ToolPermission.KNOWLEDGE_READ, ToolPermission.KNOWLEDGE_REASON_READ}
    ),
    input_schema=ToolObjectSchema(
        description="Bounded read-only forward-chaining inference request.",
        properties={
            "include_system": ToolFieldSchema(
                value_type="boolean",
                description="Whether to include system facts and rules alongside user knowledge.",
                required=False,
            ),
            "conflict_policy": ToolFieldSchema(
                value_type="string",
                description="Deterministic conflict resolution policy.",
                required=False,
                enum=(
                    "mark_disputed",
                    "priority_wins_record_conflict",
                    "reject_conflicting",
                ),
            ),
            "rule_ids": ToolFieldSchema(
                value_type="array",
                description="Optional bounded list of specific rule UUIDs to evaluate.",
                required=False,
                max_items=50,
                item_schema=ToolFieldSchema(value_type="uuid", description="Rule UUID."),
            ),
            "max_execution_seconds": ToolFieldSchema(
                value_type="number",
                description="Bounded reasoning timeout in seconds (0.1..10.0).",
                required=False,
                minimum=0.1,
                maximum=10.0,
            ),
        },
    ),
    output_schema=ToolObjectSchema(
        description="Bounded deterministic inference summary (no internal ASTs).",
        properties={
            "complete": ToolFieldSchema(
                value_type="boolean",
                description="True iff reasoning reached fixpoint without truncation.",
            ),
            "truncated": ToolFieldSchema(
                value_type="boolean",
                description="True if reasoning stopped early due to resource or time limits.",
            ),
            "termination_reason": ToolFieldSchema(
                value_type="string",
                description="Why inference terminated.",
                max_length=80,
            ),
            "derived_fact_count": ToolFieldSchema(
                value_type="integer",
                description="Number of deterministically derived facts.",
                minimum=0,
            ),
            "flag_count": ToolFieldSchema(
                value_type="integer",
                description="Number of emitted rule flags.",
                minimum=0,
            ),
            "conflict_count": ToolFieldSchema(
                value_type="integer",
                description="Number of detected conflicts.",
                minimum=0,
            ),
        },
    ),
    limits=ToolExecutionLimits(
        timeout_seconds=10.0,
        max_input_bytes=4_096,
        max_output_bytes=32_768,
        max_calls_per_turn=2,
    ),
    availability=ToolAvailability.AVAILABLE,
    supports_execution=False,
    tags=("reasoning", "rules", "read-only"),
)

# 5. Document retrieval -> SemanticSearchService.search
KNOWLEDGE_RETRIEVE_DOCUMENTS_TOOL = ToolSpec(
    name="knowledge.retrieve_documents",
    version="1.0.0",
    title="Retrieve Grounded Document Excerpts",
    description=(
        "Perform optional secondary semantic retrieval over PostgreSQL-revalidated "
        "document segments with safe degradation when semantic indexing is unavailable."
    ),
    category=ToolCategory.RETRIEVAL,
    classification=ToolExecutionClassification.READ_ONLY,
    required_permissions=frozenset(
        {ToolPermission.KNOWLEDGE_READ, ToolPermission.KNOWLEDGE_DOCUMENT_READ}
    ),
    input_schema=ToolObjectSchema(
        description="Bounded semantic document retrieval request.",
        properties={
            "query": ToolFieldSchema(
                value_type="string",
                description="Natural-language search query.",
                min_length=1,
                max_length=500,
            ),
            "include_system": ToolFieldSchema(
                value_type="boolean",
                description="Whether to include system-scoped document segments.",
                required=False,
            ),
            "source_id": ToolFieldSchema(
                value_type="uuid",
                description="Optional source UUID filter.",
                required=False,
                nullable=True,
            ),
            "limit": ToolFieldSchema(
                value_type="integer",
                description="Maximum excerpts to return (1..20).",
                required=False,
                minimum=1,
                maximum=20,
            ),
            "score_threshold": ToolFieldSchema(
                value_type="number",
                description="Optional minimum similarity score (0.0..1.0).",
                required=False,
                nullable=True,
                minimum=0.0,
                maximum=1.0,
            ),
        },
    ),
    output_schema=ToolObjectSchema(
        description="Bounded document retrieval result.",
        properties={
            "semantic_available": ToolFieldSchema(
                value_type="boolean",
                description="Whether semantic retrieval was available.",
            ),
            "degraded_reason": ToolFieldSchema(
                value_type="string",
                description="Reason semantic retrieval was unavailable, if degraded.",
                required=False,
                nullable=True,
                enum=("not_configured", "unavailable"),
            ),
            "hit_count": ToolFieldSchema(
                value_type="integer",
                description="Number of revalidated document excerpts returned.",
                minimum=0,
            ),
            "hits": ToolFieldSchema(
                value_type="array",
                description="Revalidated document excerpt summaries.",
                max_items=20,
                item_schema=ToolFieldSchema(
                    value_type="object",
                    description="Single document excerpt hit.",
                    properties={
                        "source_id": ToolFieldSchema(value_type="uuid", description="Source UUID."),
                        "source_title": ToolFieldSchema(
                            value_type="string",
                            description="Source title.",
                            max_length=160,
                        ),
                        "excerpt": ToolFieldSchema(
                            value_type="string",
                            description="Bounded document excerpt text.",
                            max_length=500,
                        ),
                        "score": ToolFieldSchema(
                            value_type="number",
                            description="Similarity score.",
                            minimum=0.0,
                            maximum=1.0,
                        ),
                    },
                ),
            ),
        },
    ),
    limits=ToolExecutionLimits(timeout_seconds=5.0, max_input_bytes=2_048, max_output_bytes=32_768),
    availability=ToolAvailability.AVAILABLE,
    supports_execution=False,
    tags=("retrieval", "documents", "read-only"),
)

INITIAL_TOOL_DEFINITIONS: tuple[ToolSpec, ...] = (
    KNOWLEDGE_SEARCH_ENTITIES_TOOL,
    KNOWLEDGE_QUERY_GRAPH_TOOL,
    KNOWLEDGE_LOOKUP_RECORD_TOOL,
    KNOWLEDGE_RUN_INFERENCE_TOOL,
    KNOWLEDGE_RETRIEVE_DOCUMENTS_TOOL,
)


def create_default_tool_registry() -> ToolRegistry:
    """Create a ToolRegistry pre-populated with initial read-only knowledge tool contracts."""
    return ToolRegistry(INITIAL_TOOL_DEFINITIONS)
