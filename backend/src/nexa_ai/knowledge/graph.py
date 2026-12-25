"""Bounded knowledge graph traversal, shortest-path lookup, and entity search.

This module is strictly independent of LLM inference providers, agents, and
conversational transport. All queries enforce PostgreSQL-backed visibility,
temporal, confidence, and verification-status filters with hard depth, node,
and edge limits enforced at retrieval time.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal

from nexa_ai.core.exceptions import NotFoundError, ValidationError
from nexa_ai.core.repository import PageRequest
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.contracts import (
    FACT_POLARITY_VALUES,
    KNOWLEDGE_SCOPE_VALUES,
    VERIFICATION_STATUS_VALUES,
    FactPolarity,
    KnowledgeEntitySpec,
    KnowledgeFactSpec,
    KnowledgeScope,
    VerificationStatus,
    _require_valid_utf8,
    normalize_entity_type,
    normalize_utc_datetime,
    validate_confidence,
)
from nexa_ai.knowledge.models import KnowledgeEntity, KnowledgeFact
from nexa_ai.knowledge.repositories import (
    KnowledgeEntityRepository,
    KnowledgeFactRepository,
)

GraphDirection = Literal["outgoing", "incoming", "both"]
GRAPH_DIRECTION_VALUES: Final[tuple[GraphDirection, ...]] = (
    "outgoing",
    "incoming",
    "both",
)

MAX_GRAPH_DEPTH: Final[int] = 6
MAX_GRAPH_NODES: Final[int] = 500
MAX_GRAPH_EDGES: Final[int] = 1000
DEFAULT_GRAPH_NODES: Final[int] = 100
DEFAULT_GRAPH_EDGES: Final[int] = 200
MAX_SEARCH_QUERY_LENGTH: Final[int] = 200


def _validate_traversal_bounds(
    *,
    max_depth: int,
    max_nodes: int,
    max_edges: int,
    direction: GraphDirection,
    relation_ids: Sequence[uuid.UUID] | None,
    polarity: FactPolarity | None,
    verification_statuses: Sequence[VerificationStatus] | None,
    min_confidence: float | None,
    as_of: datetime | None,
) -> datetime | None:
    if isinstance(max_depth, bool) or not isinstance(max_depth, int) or not (
        1 <= max_depth <= MAX_GRAPH_DEPTH
    ):
        raise ValidationError(
            f"max_depth must be an integer between 1 and {MAX_GRAPH_DEPTH}.",
            details={"field": "max_depth"},
        )
    if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or not (
        1 <= max_nodes <= MAX_GRAPH_NODES
    ):
        raise ValidationError(
            f"max_nodes must be an integer between 1 and {MAX_GRAPH_NODES}.",
            details={"field": "max_nodes"},
        )
    if isinstance(max_edges, bool) or not isinstance(max_edges, int) or not (
        1 <= max_edges <= MAX_GRAPH_EDGES
    ):
        raise ValidationError(
            f"max_edges must be an integer between 1 and {MAX_GRAPH_EDGES}.",
            details={"field": "max_edges"},
        )
    if direction not in GRAPH_DIRECTION_VALUES:
        raise ValidationError(
            "direction must be one of 'outgoing', 'incoming', or 'both'.",
            details={"field": "direction"},
        )
    if relation_ids is not None:
        if isinstance(relation_ids, (str, bytes)) or not isinstance(relation_ids, Sequence):
            raise ValidationError(
                "relation_ids must be a sequence of UUIDs.",
                details={"field": "relation_ids"},
            )
        for rel_id in relation_ids:
            if not isinstance(rel_id, uuid.UUID):
                raise ValidationError(
                    "relation_ids must contain valid UUID instances.",
                    details={"field": "relation_ids"},
                )
    if polarity is not None and polarity not in FACT_POLARITY_VALUES:
        raise ValidationError("Unsupported polarity filter.", details={"field": "polarity"})
    if verification_statuses is not None:
        if isinstance(verification_statuses, (str, bytes)) or not isinstance(
            verification_statuses, Sequence
        ):
            raise ValidationError(
                "verification_statuses must be a sequence of verification statuses.",
                details={"field": "verification_statuses"},
            )
        for vs in verification_statuses:
            if vs not in VERIFICATION_STATUS_VALUES:
                raise ValidationError(
                    "Unsupported verification_status filter.",
                    details={"field": "verification_statuses"},
                )
    if min_confidence is not None:
        validate_confidence(min_confidence, field="min_confidence")
    return normalize_utc_datetime(as_of, field="as_of")


@dataclass(frozen=True, slots=True)
class GraphTraversalQuery:
    """Validated query parameters for bounded k-hop subgraph traversal."""

    root_entity_id: uuid.UUID
    max_depth: int = 2
    max_nodes: int = DEFAULT_GRAPH_NODES
    max_edges: int = DEFAULT_GRAPH_EDGES
    direction: GraphDirection = "both"
    relation_ids: tuple[uuid.UUID, ...] | None = None
    polarity: FactPolarity | None = None
    verification_statuses: tuple[VerificationStatus, ...] | None = None
    min_confidence: float | None = None
    as_of: datetime | None = None
    include_literals: bool = True
    include_system: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.include_system, bool):
            raise ValidationError(
                "include_system must be a boolean.",
                details={"field": "include_system"},
            )
        norm_as_of = _validate_traversal_bounds(
            max_depth=self.max_depth,
            max_nodes=self.max_nodes,
            max_edges=self.max_edges,
            direction=self.direction,
            relation_ids=self.relation_ids,
            polarity=self.polarity,
            verification_statuses=self.verification_statuses,
            min_confidence=self.min_confidence,
            as_of=self.as_of,
        )
        object.__setattr__(self, "as_of", norm_as_of)


@dataclass(frozen=True, slots=True)
class GraphSubgraph:
    """Deterministic bounded subgraph result with full fact provenance."""

    root_entity_id: uuid.UUID
    nodes: tuple[KnowledgeEntitySpec, ...]
    edges: tuple[KnowledgeFactSpec, ...]
    literal_facts: tuple[KnowledgeFactSpec, ...]
    depth_reached: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class GraphPathQuery:
    """Validated query parameters for bounded shortest-path lookup."""

    source_entity_id: uuid.UUID
    target_entity_id: uuid.UUID
    max_depth: int = 4
    max_nodes: int = DEFAULT_GRAPH_NODES
    max_edges: int = DEFAULT_GRAPH_EDGES
    direction: GraphDirection = "outgoing"
    relation_ids: tuple[uuid.UUID, ...] | None = None
    polarity: FactPolarity | None = "affirmed"
    verification_statuses: tuple[VerificationStatus, ...] | None = None
    min_confidence: float | None = None
    as_of: datetime | None = None
    include_system: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.include_system, bool):
            raise ValidationError(
                "include_system must be a boolean.",
                details={"field": "include_system"},
            )
        norm_as_of = _validate_traversal_bounds(
            max_depth=self.max_depth,
            max_nodes=self.max_nodes,
            max_edges=self.max_edges,
            direction=self.direction,
            relation_ids=self.relation_ids,
            polarity=self.polarity,
            verification_statuses=self.verification_statuses,
            min_confidence=self.min_confidence,
            as_of=self.as_of,
        )
        object.__setattr__(self, "as_of", norm_as_of)


@dataclass(frozen=True, slots=True)
class GraphPathResult:
    """Shortest-path result with ordered path facts, nodes, and truncation flag."""

    source_entity_id: uuid.UUID
    target_entity_id: uuid.UUID
    found: bool
    path: tuple[KnowledgeFactSpec, ...]
    nodes: tuple[KnowledgeEntitySpec, ...]
    truncated: bool


@dataclass(frozen=True, slots=True)
class KnowledgeEntityPage:
    """Paginated slice of immutable ``KnowledgeEntitySpec`` items."""

    items: tuple[KnowledgeEntitySpec, ...]
    total: int
    limit: int
    offset: int


def _neighbor_candidates(
    fact: KnowledgeFact,
    *,
    frontier_set: set[uuid.UUID],
    direction: GraphDirection,
) -> list[uuid.UUID]:
    """Return neighbor entity ID(s) reached from ``frontier_set`` across ``fact``."""
    obj_id = fact.object_entity_id
    if obj_id is None:
        return []
    candidates: list[uuid.UUID] = []
    if direction in ("outgoing", "both") and fact.subject_entity_id in frontier_set:
        candidates.append(obj_id)
    if (
        direction in ("incoming", "both")
        and obj_id in frontier_set
        and fact.subject_entity_id not in candidates
    ):
        candidates.append(fact.subject_entity_id)
    return candidates


class KnowledgeGraphService:
    """Read-only transactional service for bounded knowledge graph queries."""

    def __init__(self, uow_factory: Callable[[], UnitOfWork]) -> None:
        self._uow_factory = uow_factory

    def search_entities(
        self,
        *,
        query: str = "",
        entity_type: str | None = None,
        scope: KnowledgeScope | None = None,
        actor_user_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> KnowledgeEntityPage:
        """Search visible active entities by slug or name with bounded pagination."""
        if not isinstance(query, str):
            raise ValidationError("query must be a string.", details={"field": "query"})
        _require_valid_utf8(query, field="query")
        if "\x00" in query:
            raise ValidationError("query cannot contain NUL bytes.", details={"field": "query"})
        if len(query) > MAX_SEARCH_QUERY_LENGTH:
            raise ValidationError(
                f"query cannot exceed {MAX_SEARCH_QUERY_LENGTH} characters.",
                details={"field": "query"},
            )
        if scope is not None and scope not in KNOWLEDGE_SCOPE_VALUES:
            raise ValidationError("Unsupported knowledge scope.", details={"field": "scope"})
        clean_type = normalize_entity_type(entity_type) if entity_type is not None else None
        page_req = PageRequest(limit=limit, offset=offset)

        with self._uow_factory() as uow:
            entity_repo = KnowledgeEntityRepository(uow.session)
            page = entity_repo.search_visible(
                query=query,
                actor_user_id=actor_user_id,
                page=page_req,
                scope=scope,
                entity_type=clean_type,
            )
            return KnowledgeEntityPage(
                items=tuple(KnowledgeEntitySpec.from_orm_model(item) for item in page.items),
                total=page.total,
                limit=page.limit,
                offset=page.offset,
            )

    def traverse_subgraph(
        self,
        query: GraphTraversalQuery,
        *,
        actor_user_id: uuid.UUID | None = None,
    ) -> GraphSubgraph:
        """Traverse a bounded k-hop subgraph from ``query.root_entity_id``."""
        with self._uow_factory() as uow:
            entity_repo = KnowledgeEntityRepository(uow.session)
            fact_repo = KnowledgeFactRepository(uow.session)

            root = entity_repo.get_visible_by_id(
                query.root_entity_id,
                actor_user_id=actor_user_id,
                include_system=query.include_system,
            )
            if root is None or root.status != "active":
                raise NotFoundError("Knowledge entity not found.")

            loaded_entities: dict[uuid.UUID, KnowledgeEntity] = {root.id: root}
            visited_node_ids: set[uuid.UUID] = {root.id}
            node_order: list[uuid.UUID] = [root.id]
            seen_fact_ids: set[uuid.UUID] = set()
            collected_edges: list[KnowledgeFact] = []
            collected_literals: list[KnowledgeFact] = []
            frontier: list[uuid.UUID] = [root.id]
            depth_reached = 0
            truncated = False

            for depth in range(1, query.max_depth + 1):
                if not frontier:
                    break
                total_collected = len(collected_edges) + len(collected_literals)
                remaining_edges = query.max_edges - total_collected
                if remaining_edges <= 0:
                    truncated = True
                    break

                # Fetch up to remaining_edges + 1 unseen facts to detect truncation accurately.
                raw_batch = fact_repo.list_edges_for_entities(
                    entity_ids=frontier,
                    actor_user_id=actor_user_id,
                    include_system=query.include_system,
                    direction=query.direction,
                    relation_ids=query.relation_ids,
                    polarity=query.polarity,
                    verification_statuses=query.verification_statuses,
                    min_confidence=query.min_confidence,
                    as_of=query.as_of,
                    include_literals=query.include_literals,
                    exclude_fact_ids=tuple(seen_fact_ids),
                    limit=remaining_edges + 1,
                )
                if not raw_batch:
                    break

                frontier_set = set(frontier)
                candidate_ids: list[uuid.UUID] = []
                for fact in raw_batch:
                    for cand in _neighbor_candidates(
                        fact,
                        frontier_set=frontier_set,
                        direction=query.direction,
                    ):
                        if cand not in loaded_entities:
                            candidate_ids.append(cand)

                visible_neighbors = entity_repo.get_visible_by_ids(
                    candidate_ids,
                    actor_user_id=actor_user_id,
                    include_system=query.include_system,
                )
                for nid, ent in visible_neighbors.items():
                    if ent.status == "active":
                        loaded_entities[nid] = ent

                next_frontier: list[uuid.UUID] = []
                admitted_this_depth = 0
                for fact in raw_batch:
                    if fact.id in seen_fact_ids:
                        continue
                    seen_fact_ids.add(fact.id)

                    if fact.object_entity_id is None:
                        if len(collected_edges) + len(collected_literals) >= query.max_edges:
                            truncated = True
                            break
                        collected_literals.append(fact)
                        admitted_this_depth += 1
                        continue

                    neighbors = _neighbor_candidates(
                        fact,
                        frontier_set=frontier_set,
                        direction=query.direction,
                    )
                    if (
                        fact.subject_entity_id not in loaded_entities
                        or fact.object_entity_id not in loaded_entities
                    ):
                        continue

                    if len(collected_edges) + len(collected_literals) >= query.max_edges:
                        truncated = True
                        break

                    added_all_new = True
                    for neighbor_id in neighbors:
                        if neighbor_id not in visited_node_ids:
                            if len(visited_node_ids) >= query.max_nodes:
                                truncated = True
                                added_all_new = False
                                break
                            visited_node_ids.add(neighbor_id)
                            node_order.append(neighbor_id)
                            next_frontier.append(neighbor_id)

                    if added_all_new:
                        collected_edges.append(fact)
                        admitted_this_depth += 1

                if admitted_this_depth > 0:
                    depth_reached = depth
                frontier = next_frontier

            node_specs = tuple(
                KnowledgeEntitySpec.from_orm_model(loaded_entities[nid])
                for nid in node_order
                if nid in loaded_entities
            )
            edge_specs = tuple(
                KnowledgeFactSpec.from_orm_model(fact) for fact in collected_edges
            )
            literal_specs = tuple(
                KnowledgeFactSpec.from_orm_model(fact) for fact in collected_literals
            )

            return GraphSubgraph(
                root_entity_id=root.id,
                nodes=node_specs,
                edges=edge_specs,
                literal_facts=literal_specs,
                depth_reached=depth_reached,
                truncated=truncated,
            )

    def find_shortest_path(
        self,
        query: GraphPathQuery,
        *,
        actor_user_id: uuid.UUID | None = None,
    ) -> GraphPathResult:
        """Find a shortest path between two visible entities within bounded BFS limits."""
        with self._uow_factory() as uow:
            entity_repo = KnowledgeEntityRepository(uow.session)
            fact_repo = KnowledgeFactRepository(uow.session)

            endpoints = entity_repo.get_visible_by_ids(
                [query.source_entity_id, query.target_entity_id],
                actor_user_id=actor_user_id,
                include_system=query.include_system,
            )
            source = endpoints.get(query.source_entity_id)
            target = endpoints.get(query.target_entity_id)
            if (
                source is None
                or source.status != "active"
                or target is None
                or target.status != "active"
            ):
                raise NotFoundError("Knowledge entity not found.")

            if source.id == target.id:
                return GraphPathResult(
                    source_entity_id=source.id,
                    target_entity_id=target.id,
                    found=True,
                    path=(),
                    nodes=(KnowledgeEntitySpec.from_orm_model(source),),
                    truncated=False,
                )

            loaded_entities: dict[uuid.UUID, KnowledgeEntity] = {
                source.id: source,
                target.id: target,
            }
            visited_node_ids: set[uuid.UUID] = {source.id}
            seen_fact_ids: set[uuid.UUID] = set()
            parent_map: dict[uuid.UUID, tuple[uuid.UUID, KnowledgeFact]] = {}
            frontier: list[uuid.UUID] = [source.id]
            edges_inspected = 0
            edge_budget_exceeded = False
            node_limit_hit = False
            found = False

            for _depth in range(1, query.max_depth + 1):
                if not frontier or found or edge_budget_exceeded or node_limit_hit:
                    break
                remaining_edges = query.max_edges - edges_inspected
                if remaining_edges <= 0:
                    edge_budget_exceeded = True
                    break

                raw_batch = fact_repo.list_edges_for_entities(
                    entity_ids=frontier,
                    actor_user_id=actor_user_id,
                    include_system=query.include_system,
                    direction=query.direction,
                    relation_ids=query.relation_ids,
                    polarity=query.polarity,
                    verification_statuses=query.verification_statuses,
                    min_confidence=query.min_confidence,
                    as_of=query.as_of,
                    include_literals=False,
                    exclude_fact_ids=tuple(seen_fact_ids),
                    limit=remaining_edges + 1,
                )
                if not raw_batch:
                    frontier = []
                    break

                frontier_set = set(frontier)
                candidate_ids: list[uuid.UUID] = []
                for fact in raw_batch:
                    for cand in _neighbor_candidates(
                        fact,
                        frontier_set=frontier_set,
                        direction=query.direction,
                    ):
                        if cand not in loaded_entities:
                            candidate_ids.append(cand)

                visible_neighbors = entity_repo.get_visible_by_ids(
                    candidate_ids,
                    actor_user_id=actor_user_id,
                    include_system=query.include_system,
                )
                for nid, ent in visible_neighbors.items():
                    if ent.status == "active":
                        loaded_entities[nid] = ent

                next_frontier: list[uuid.UUID] = []
                for fact in raw_batch:
                    if fact.id in seen_fact_ids:
                        continue
                    seen_fact_ids.add(fact.id)

                    if fact.object_entity_id is None:
                        continue
                    if (
                        fact.subject_entity_id not in loaded_entities
                        or fact.object_entity_id not in loaded_entities
                    ):
                        continue

                    if edges_inspected >= query.max_edges:
                        edge_budget_exceeded = True
                        break
                    edges_inspected += 1

                    for neighbor_id in _neighbor_candidates(
                        fact,
                        frontier_set=frontier_set,
                        direction=query.direction,
                    ):
                        if neighbor_id in visited_node_ids:
                            continue
                        if len(visited_node_ids) >= query.max_nodes:
                            node_limit_hit = True
                            break

                        prev_id = (
                            fact.subject_entity_id
                            if neighbor_id == fact.object_entity_id
                            else fact.object_entity_id
                        )
                        visited_node_ids.add(neighbor_id)
                        parent_map[neighbor_id] = (prev_id, fact)
                        next_frontier.append(neighbor_id)

                        if neighbor_id == target.id:
                            found = True
                            break
                    if found or node_limit_hit:
                        break

                frontier = next_frontier

            if not found:
                truncated = edge_budget_exceeded or node_limit_hit or bool(frontier)
                return GraphPathResult(
                    source_entity_id=source.id,
                    target_entity_id=target.id,
                    found=False,
                    path=(),
                    nodes=(),
                    truncated=truncated,
                )

            rev_facts: list[KnowledgeFact] = []
            rev_node_ids: list[uuid.UUID] = [target.id]
            cursor = target.id
            while cursor != source.id:
                prev_id, fact = parent_map[cursor]
                rev_facts.append(fact)
                rev_node_ids.append(prev_id)
                cursor = prev_id

            path_facts = tuple(KnowledgeFactSpec.from_orm_model(f) for f in reversed(rev_facts))
            path_node_ids = list(reversed(rev_node_ids))
            path_nodes = tuple(
                KnowledgeEntitySpec.from_orm_model(loaded_entities[nid])
                for nid in path_node_ids
                if nid in loaded_entities
            )
            return GraphPathResult(
                source_entity_id=source.id,
                target_entity_id=target.id,
                found=True,
                path=path_facts,
                nodes=path_nodes,
                truncated=False,
            )
