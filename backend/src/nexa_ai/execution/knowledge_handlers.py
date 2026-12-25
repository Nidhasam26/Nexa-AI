"""Read-only knowledge tool handlers wired to existing NEXA-AI knowledge services.

All five Phase 4.3a knowledge tool contracts are connected directly to the
existing authoritative services (``KnowledgeService``, ``KnowledgeGraphService``,
``KnowledgeInferenceService``, and optional ``SemanticSearchService``):
- Zero duplicated knowledge or inference logic.
- Strict tenant isolation via ``actor_user_id=ctx.actor_user_id``.
- Strictly read-only execution (``persist_derived=False``, ``is_admin=False``).
- Bounded, sanitized outputs validated by ``ToolExecutionEngine`` before return.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from nexa_ai.core.exceptions import NotFoundError
from nexa_ai.execution.contracts import (
    ExecutionRecordCallback,
    ToolHandlerContext,
)
from nexa_ai.execution.engine import (
    DEFAULT_MAX_CONCURRENT_EXECUTIONS,
    DEFAULT_MAX_QUEUED_EXECUTIONS,
    ToolExecutionEngine,
)
from nexa_ai.execution.errors import ToolCancelledError
from nexa_ai.knowledge.graph import GraphTraversalQuery, KnowledgeGraphService
from nexa_ai.knowledge.inference import InferenceLimits
from nexa_ai.knowledge.inference_service import KnowledgeInferenceService
from nexa_ai.knowledge.semantic import SemanticSearchService
from nexa_ai.knowledge.services import KnowledgeService
from nexa_ai.tools.contracts import ToolSpec
from nexa_ai.tools.definitions import (
    INITIAL_TOOL_DEFINITIONS,
    KNOWLEDGE_LOOKUP_RECORD_TOOL,
    KNOWLEDGE_QUERY_GRAPH_TOOL,
    KNOWLEDGE_RETRIEVE_DOCUMENTS_TOOL,
    KNOWLEDGE_RUN_INFERENCE_TOOL,
    KNOWLEDGE_SEARCH_ENTITIES_TOOL,
)
from nexa_ai.tools.registry import ToolRegistry


async def _run_sync_with_cancel_guard[T](
    ctx: ToolHandlerContext,
    func: Callable[..., T],
    /,
    *args: Any,
    **kwargs: Any,
) -> T:
    """Execute sync service work in the engine's bounded pool with cancel checks."""

    def _guarded() -> T:
        if ctx.is_cancelled():
            raise ToolCancelledError(ctx.tool_name)
        result = func(*args, **kwargs)
        if ctx.is_cancelled():
            raise ToolCancelledError(ctx.tool_name)
        return result

    return await ctx.run_blocking(_guarded)


def _sanitize_text(value: str, max_length: int) -> str:
    """Replace control characters, collapse whitespace, and truncate cleanly."""
    cleaned = "".join(" " if (ord(ch) < 32 or ord(ch) == 127) else ch for ch in value)
    collapsed = " ".join(cleaned.split())
    if len(collapsed) <= max_length:
        return collapsed
    if max_length <= 3:
        return collapsed[:max_length]
    return f"{collapsed[: max_length - 3]}..."


def create_executable_knowledge_tool_specs() -> tuple[ToolSpec, ...]:
    """Return executable copies of the initial read-only knowledge ToolSpecs.

    ``INITIAL_TOOL_DEFINITIONS`` keeps ``supports_execution=False`` for pure
    contract discovery registries without bound handlers. This helper produces
    executable specs paired with server-registered handlers in
    ``create_knowledge_tool_execution_engine()``.
    """
    return tuple(
        dataclasses.replace(spec, supports_execution=True) for spec in INITIAL_TOOL_DEFINITIONS
    )


def register_knowledge_tool_handlers(
    engine: ToolExecutionEngine,
    *,
    knowledge_service: KnowledgeService,
    graph_service: KnowledgeGraphService,
    inference_service: KnowledgeInferenceService,
    semantic_search_service: SemanticSearchService | None = None,
) -> None:
    """Register the five read-only knowledge handlers onto an existing ``ToolExecutionEngine``."""

    # 1. knowledge.search_entities -> KnowledgeGraphService.search_entities
    async def handle_search_entities(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        query = validated_input.get("query", "")
        entity_type = validated_input.get("entity_type")
        scope = validated_input.get("scope")
        limit = validated_input.get("limit", 20)
        offset = validated_input.get("offset", 0)

        page = await _run_sync_with_cancel_guard(
            ctx,
            graph_service.search_entities,
            query=query,
            entity_type=entity_type,
            scope=scope,
            actor_user_id=ctx.actor_user_id,
            limit=limit,
            offset=offset,
        )
        items = [
            {
                "id": str(item.id),
                "slug": _sanitize_text(item.slug, 80),
                "name": _sanitize_text(item.name, 120),
                "entity_type": _sanitize_text(item.entity_type, 64),
                "scope": item.scope,
            }
            for item in page.items
        ]
        return {
            "total": page.total,
            "has_more": (page.offset + len(page.items)) < page.total,
            "items": items,
        }

    # 2. knowledge.query_graph -> KnowledgeGraphService.traverse_subgraph
    async def handle_query_graph(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        root_entity_id = uuid.UUID(validated_input["root_entity_id"])
        traversal_query = GraphTraversalQuery(
            root_entity_id=root_entity_id,
            max_depth=validated_input.get("max_depth", 2),
            max_nodes=validated_input.get("max_nodes", 50),
            max_edges=validated_input.get("max_edges", 100),
            direction=validated_input.get("direction", "both"),
            include_literals=validated_input.get("include_literals", True),
        )
        subgraph = await _run_sync_with_cancel_guard(
            ctx,
            graph_service.traverse_subgraph,
            traversal_query,
            actor_user_id=ctx.actor_user_id,
        )
        return {
            "root_entity_id": str(subgraph.root_entity_id),
            "node_count": len(subgraph.nodes),
            "edge_count": len(subgraph.edges),
            "literal_fact_count": len(subgraph.literal_facts),
            "depth_reached": subgraph.depth_reached,
            "truncated": subgraph.truncated,
        }

    # 3. knowledge.lookup_record -> KnowledgeService.get_{entity,relation,fact,source}
    async def handle_lookup_record(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        record_type: str = validated_input["record_type"]
        record_id = uuid.UUID(validated_input["record_id"])

        if record_type == "entity":
            entity = await _run_sync_with_cancel_guard(
                ctx,
                knowledge_service.get_entity,
                record_id,
                actor_user_id=ctx.actor_user_id,
            )
            if entity.status not in ("active", "archived"):
                raise NotFoundError("Knowledge entity not found.")
            summary = _sanitize_text(
                f"{entity.name} ({entity.entity_type}, slug={entity.slug})",
                300,
            )
            return {
                "record_type": "entity",
                "id": str(entity.id),
                "scope": entity.scope,
                "status": entity.status,
                "summary": summary,
            }

        if record_type == "relation":
            relation = await _run_sync_with_cancel_guard(
                ctx,
                knowledge_service.get_relation,
                record_id,
                actor_user_id=ctx.actor_user_id,
            )
            if relation.status not in ("active", "archived"):
                raise NotFoundError("Knowledge relation not found.")
            summary = _sanitize_text(
                f"{relation.name} (slug={relation.slug})",
                300,
            )
            return {
                "record_type": "relation",
                "id": str(relation.id),
                "scope": relation.scope,
                "status": relation.status,
                "summary": summary,
            }

        if record_type == "fact":
            fact = await _run_sync_with_cancel_guard(
                ctx,
                knowledge_service.get_fact,
                record_id,
                actor_user_id=ctx.actor_user_id,
            )
            if fact.status not in ("active", "archived"):
                raise NotFoundError("Knowledge fact not found.")
            target_desc = (
                f"entity:{fact.object_entity_id}"
                if fact.object_entity_id is not None
                else f"literal:{_sanitize_text(str(fact.object_value or ''), 120)}"
            )
            summary = _sanitize_text(
                f"fact {fact.polarity} [{fact.verification_status}, "
                f"confidence={fact.confidence:.2f}] -> {target_desc}",
                300,
            )
            return {
                "record_type": "fact",
                "id": str(fact.id),
                "scope": fact.scope,
                "status": fact.status,
                "summary": summary,
            }

        source = await _run_sync_with_cancel_guard(
            ctx,
            knowledge_service.get_source,
            record_id,
            actor_user_id=ctx.actor_user_id,
        )
        if source.status not in ("active", "archived"):
            raise NotFoundError("Knowledge source not found.")
        summary = _sanitize_text(
            f"{source.title} ({source.source_type})",
            300,
        )
        return {
            "record_type": "source",
            "id": str(source.id),
            "scope": source.scope,
            "status": source.status,
            "summary": summary,
        }

    # 4. knowledge.run_inference -> KnowledgeInferenceService.run_forward (read-only)
    async def handle_run_inference(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        include_system: bool = validated_input.get("include_system", True)
        conflict_policy = validated_input.get("conflict_policy", "mark_disputed")
        raw_rule_ids = validated_input.get("rule_ids")
        rule_ids = (
            tuple(uuid.UUID(rid) for rid in raw_rule_ids)
            if raw_rule_ids is not None
            else None
        )
        requested_timeout = float(
            validated_input.get("max_execution_seconds", ctx.timeout_seconds)
        )
        clamped_timeout = max(0.1, min(requested_timeout, ctx.timeout_seconds))

        # Strictly read-only: persist_derived=False and is_admin=False are hardcoded.
        result = await _run_sync_with_cancel_guard(
            ctx,
            inference_service.run_forward,
            actor_user_id=ctx.actor_user_id,
            is_admin=False,
            include_system=include_system,
            rule_ids=rule_ids,
            conflict_policy=conflict_policy,
            persist_derived=False,
            limits=InferenceLimits(max_execution_seconds=clamped_timeout),
            cancel_check=ctx.is_cancelled,
        )
        if result.termination_reason == "cancelled":
            raise ToolCancelledError(ctx.tool_name)

        return {
            "complete": result.complete,
            "truncated": result.truncated,
            "termination_reason": _sanitize_text(result.termination_reason, 80),
            "derived_fact_count": len(result.derived_facts),
            "flag_count": len(result.emitted_flags),
            "conflict_count": len(result.conflicts),
        }

    # 5. knowledge.retrieve_documents -> SemanticSearchService.search (optional)
    async def handle_retrieve_documents(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        if semantic_search_service is None:
            return {
                "semantic_available": False,
                "degraded_reason": "not_configured",
                "hit_count": 0,
                "hits": [],
            }

        raw_source_id = validated_input.get("source_id")
        source_id = uuid.UUID(raw_source_id) if raw_source_id is not None else None
        search_result = await semantic_search_service.search(
            query=validated_input["query"],
            actor_user_id=ctx.actor_user_id,
            include_system=validated_input.get("include_system", True),
            source_id=source_id,
            limit=validated_input.get("limit", 10),
            score_threshold=validated_input.get("score_threshold"),
        )
        hits = [
            {
                "source_id": str(hit.source.id),
                "source_title": _sanitize_text(hit.source.title, 160),
                "excerpt": _sanitize_text(hit.segment.content, 500),
                "score": min(1.0, max(0.0, float(hit.score))),
            }
            for hit in search_result.hits
        ]
        return {
            "semantic_available": search_result.semantic_available,
            "degraded_reason": search_result.degraded_reason,
            "hit_count": len(hits),
            "hits": hits,
        }

    engine.register_handler(KNOWLEDGE_SEARCH_ENTITIES_TOOL.name, handle_search_entities)
    engine.register_handler(KNOWLEDGE_QUERY_GRAPH_TOOL.name, handle_query_graph)
    engine.register_handler(KNOWLEDGE_LOOKUP_RECORD_TOOL.name, handle_lookup_record)
    engine.register_handler(KNOWLEDGE_RUN_INFERENCE_TOOL.name, handle_run_inference)
    engine.register_handler(KNOWLEDGE_RETRIEVE_DOCUMENTS_TOOL.name, handle_retrieve_documents)


def create_knowledge_tool_execution_engine(
    *,
    knowledge_service: KnowledgeService,
    graph_service: KnowledgeGraphService,
    inference_service: KnowledgeInferenceService,
    semantic_search_service: SemanticSearchService | None = None,
    max_concurrent_executions: int = DEFAULT_MAX_CONCURRENT_EXECUTIONS,
    max_queued_executions: int = DEFAULT_MAX_QUEUED_EXECUTIONS,
    on_execution_record: ExecutionRecordCallback | None = None,
) -> ToolExecutionEngine:
    """Build a ``ToolExecutionEngine`` pre-bound with all five read-only knowledge handlers."""
    registry = ToolRegistry(create_executable_knowledge_tool_specs())
    engine = ToolExecutionEngine(
        registry,
        max_concurrent_executions=max_concurrent_executions,
        max_queued_executions=max_queued_executions,
        on_execution_record=on_execution_record,
    )
    register_knowledge_tool_handlers(
        engine,
        knowledge_service=knowledge_service,
        graph_service=graph_service,
        inference_service=inference_service,
        semantic_search_service=semantic_search_service,
    )
    return engine
