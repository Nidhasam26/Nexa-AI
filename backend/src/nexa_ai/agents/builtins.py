"""Deterministic built-in system agent definitions and idempotent initializer.

Transaction Ownership Contract:
- ``ensure_builtin_agents(session)`` operates strictly inside the caller-owned
  SQLAlchemy ``Session`` / transaction boundary (for example, inside
  ``with create_unit_of_work(db_manager) as uow:`` or a managed ``Session``).
- It NEVER calls ``session.commit()`` and NEVER calls ``session.rollback()``.
  If an unrecoverable conflict or database error occurs, it raises cleanly so
  the caller retains full control over rollback or retry.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy.orm import Session

from nexa_ai.agents.contracts import BuiltinAgentDefinition
from nexa_ai.agents.repositories import AgentRepository
from nexa_ai.core.exceptions import ConflictError

AGENT_BUILTIN_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_DNS, "agents.nexa-ai.internal")
DEFAULT_GENERAL_ASSISTANT_SLUG = "general-assistant"
DEFAULT_GENERAL_ASSISTANT_ID = uuid.uuid5(
    AGENT_BUILTIN_NAMESPACE,
    f"system:{DEFAULT_GENERAL_ASSISTANT_SLUG}",
)

BUILTIN_GENERAL_ASSISTANT = BuiltinAgentDefinition(
    id=DEFAULT_GENERAL_ASSISTANT_ID,
    slug=DEFAULT_GENERAL_ASSISTANT_SLUG,
    name="General Assistant",
    description="Default general-purpose Nexa-AI system assistant.",
    is_default=True,
    system_instructions=(
        "You are Nexa-AI's General Assistant. Provide clear, accurate, concise, "
        "and well-structured responses while honestly stating uncertainty or missing context."
    ),
    temperature=None,
    max_output_tokens=None,
    top_p=None,
    metadata={"builtin": True, "canonical_slug": DEFAULT_GENERAL_ASSISTANT_SLUG},
)

BUILTIN_SYSTEM_AGENTS: tuple[BuiltinAgentDefinition, ...] = (BUILTIN_GENERAL_ASSISTANT,)
BUILTIN_AGENT_IDS: frozenset[uuid.UUID] = frozenset(d.id for d in BUILTIN_SYSTEM_AGENTS)


@dataclass(frozen=True, slots=True)
class BuiltinAgentInitResult:
    """Structured outcome returned by ``ensure_builtin_agents``."""

    inserted_ids: tuple[uuid.UUID, ...]
    existing_ids: tuple[uuid.UUID, ...]
    default_agent_id: uuid.UUID


def ensure_builtin_agents(
    session: Session,
    *,
    definitions: Sequence[BuiltinAgentDefinition] = BUILTIN_SYSTEM_AGENTS,
) -> BuiltinAgentInitResult:
    """Idempotently ensure built-in system agents exist inside caller's transaction.

    Concurrently safe across multiple workers/threads via ``ON CONFLICT DO NOTHING``
    under PostgreSQL's default ``READ COMMITTED`` isolation (under stricter snapshot
    isolation levels such as ``REPEATABLE READ`` or ``SERIALIZABLE``, callers
    should handle transient serialization or conflict retries). Existing built-in
    rows are never overwritten so admin customizations remain intact. After
    ``ON CONFLICT DO NOTHING``, refreshes from the database and verifies
    unconditionally that the deterministic UUID and expected slug resolve to the
    exact same non-deleted system agent; raises ``ConflictError``
    (``error_code="builtin_agent_conflict"``) if any unique constraint collision
    blocked canonical initialization.
    """
    repo = AgentRepository(session)
    inserted_ids: list[uuid.UUID] = []
    existing_ids: list[uuid.UUID] = []

    for definition in definitions:
        was_inserted = repo.insert_builtin_if_absent(definition)

        by_id = repo.get_by_id_fresh(definition.id)
        by_slug = repo.get_by_slug_for_system(
            definition.slug,
            include_deleted=False,
            populate_existing=True,
        )

        if by_id is None:
            raise ConflictError(
                "Built-in system agent initialization collided with an existing "
                "conflicting record.",
                error_code="builtin_agent_conflict",
                details={
                    "agent_id": str(definition.id),
                    "slug": definition.slug,
                },
            )

        if (
            by_id.scope != "system"
            or by_id.owner_id is not None
            or by_id.status == "deleted"
            or by_id.slug != definition.slug
            or by_slug is None
            or by_slug.id != by_id.id
        ):
            raise ConflictError(
                "Canonical built-in UUID and expected slug do not identify the same "
                "non-deleted system agent.",
                error_code="builtin_agent_conflict",
                details={
                    "expected_agent_id": str(definition.id),
                    "expected_slug": definition.slug,
                    "observed_slug": by_id.slug,
                    "slug_agent_id": str(by_slug.id) if by_slug is not None else None,
                },
            )

        if was_inserted:
            inserted_ids.append(definition.id)
        else:
            existing_ids.append(definition.id)

    default_agent = repo.get_default_system_agent()
    if default_agent is None:
        raise ConflictError(
            "No active default system agent is available after built-in initialization.",
            error_code="builtin_agent_conflict",
        )

    return BuiltinAgentInitResult(
        inserted_ids=tuple(inserted_ids),
        existing_ids=tuple(existing_ids),
        default_agent_id=default_agent.id,
    )


__all__ = [
    "AGENT_BUILTIN_NAMESPACE",
    "BUILTIN_AGENT_IDS",
    "BUILTIN_GENERAL_ASSISTANT",
    "BUILTIN_SYSTEM_AGENTS",
    "DEFAULT_GENERAL_ASSISTANT_ID",
    "DEFAULT_GENERAL_ASSISTANT_SLUG",
    "BuiltinAgentInitResult",
    "ensure_builtin_agents",
]
