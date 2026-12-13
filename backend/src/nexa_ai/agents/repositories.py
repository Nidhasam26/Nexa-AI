"""SQLAlchemy 2.0 repository for ``Agent`` entities.

Repositories encapsulate persistence queries and stage mutations against an
injected SQLAlchemy ``Session``. They never commit or roll back transactions;
transaction ownership belongs strictly to the calling service or ``UnitOfWork``.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import and_, case, func, or_, text
from sqlalchemy.dialects import postgresql, sqlite

from nexa_ai.agents.contracts import (
    AGENT_SCOPE_VALUES,
    AgentScope,
    AgentStatus,
    BuiltinAgentDefinition,
    normalize_agent_slug,
    thaw_json_value,
)
from nexa_ai.agents.models import Agent
from nexa_ai.core.exceptions import ConfigurationError, ValidationError
from nexa_ai.core.repository import BaseRepository, Page, PageRequest


class AgentRepository(BaseRepository[Agent, uuid.UUID]):
    """Scope- and owner-aware persistence queries for ``Agent`` definitions."""

    model = Agent
    filterable_fields = frozenset({"scope", "owner_id", "status", "is_default"})
    _SYSTEM_DEFAULT_ADVISORY_LOCK_KEY: int = 4_903_202_601

    def acquire_system_default_lock(self) -> None:
        """Acquire Level 0 PostgreSQL transaction-scoped advisory lock for default mutations.

        Guarantees strict serialization across concurrent default promotions and
        concurrent default system-agent creations, automatically released on commit
        or rollback and bounded by ``lock_timeout``. No-op on SQLite.
        """
        if self._session.get_bind().dialect.name == "postgresql":
            self._session.execute(
                text("SELECT pg_advisory_xact_lock(:lock_key)"),
                {"lock_key": self._SYSTEM_DEFAULT_ADVISORY_LOCK_KEY},
            )

    def get_by_id_fresh(self, agent_id: uuid.UUID) -> Agent | None:
        """Fetch an agent directly from the database, refreshing any cached identity-map state."""
        stmt = (
            self._base_select()
            .where(Agent.id == agent_id)
            .execution_options(populate_existing=True)
        )
        return self._execute_scalar_one_or_none(stmt)

    def get_by_slug_for_system(
        self,
        slug: str,
        *,
        include_deleted: bool = False,
        populate_existing: bool = False,
    ) -> Agent | None:
        """Fetch a system-scoped agent by canonical lowercase slug.

        When ``include_deleted=True`` and historical soft-deleted rows share
        the reused slug, prefers non-deleted rows first, then the most recently
        updated/deleted record deterministically rather than raising
        ``MultipleResultsFound``.
        """
        normalized_slug = normalize_agent_slug(slug)
        stmt = self._base_select().where(
            Agent.scope == "system",
            Agent.slug == normalized_slug,
        )
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        if not include_deleted:
            stmt = stmt.where(Agent.status != "deleted")
            return self._execute_scalar_one_or_none(stmt)

        non_deleted_rank = case((Agent.status != "deleted", 0), else_=1)
        stmt = stmt.order_by(
            non_deleted_rank.asc(),
            Agent.updated_at.desc(),
            Agent.deleted_at.desc(),
            Agent.id.asc(),
        ).limit(1)
        return self._session.scalars(stmt).first()

    def get_by_slug_for_owner(
        self,
        owner_id: uuid.UUID,
        slug: str,
        *,
        include_deleted: bool = False,
    ) -> Agent | None:
        """Fetch a user-scoped agent owned by ``owner_id`` using its canonical slug.

        When ``include_deleted=True`` and historical soft-deleted rows share
        the reused slug, prefers non-deleted rows first, then the most recently
        updated/deleted record deterministically.
        """
        normalized_slug = normalize_agent_slug(slug)
        stmt = self._base_select().where(
            Agent.scope == "user",
            Agent.owner_id == owner_id,
            Agent.slug == normalized_slug,
        )
        if not include_deleted:
            stmt = stmt.where(Agent.status != "deleted")
            return self._execute_scalar_one_or_none(stmt)

        non_deleted_rank = case((Agent.status != "deleted", 0), else_=1)
        stmt = stmt.order_by(
            non_deleted_rank.asc(),
            Agent.updated_at.desc(),
            Agent.deleted_at.desc(),
            Agent.id.asc(),
        ).limit(1)
        return self._session.scalars(stmt).first()

    def get_default_system_agent(self, *, for_update: bool = False) -> Agent | None:
        """Fetch the single active default system agent, if configured."""
        stmt = (
            self._base_select()
            .where(
                Agent.scope == "system",
                Agent.status == "active",
                Agent.is_default.is_(True),
            )
            .order_by(Agent.id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self._execute_scalar_one_or_none(stmt)

    def get_system_for_update(
        self,
        agent_id: uuid.UUID,
        *,
        include_deleted: bool = False,
    ) -> Agent | None:
        """Fetch and row-lock a system-scoped agent cleanly for mutation."""
        stmt = (
            self._base_select()
            .where(
                Agent.id == agent_id,
                Agent.scope == "system",
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if not include_deleted:
            stmt = stmt.where(Agent.status != "deleted")
        return self._execute_scalar_one_or_none(stmt)

    def lock_system_default_and_target(
        self,
        target_id: uuid.UUID,
    ) -> tuple[Agent | None, Agent | None]:
        """Atomically lock the current default and target system agent in ascending ID order.

        Executes a single deterministic ``ORDER BY id ASC FOR UPDATE`` statement so
        concurrent transactions can never acquire Level 3 agent row locks out of order.
        """
        stmt = (
            self._base_select()
            .where(
                Agent.scope == "system",
                Agent.status != "deleted",
                or_(Agent.is_default.is_(True), Agent.id == target_id),
            )
            .order_by(Agent.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        rows = list(self._session.scalars(stmt).all())
        current_default: Agent | None = None
        target: Agent | None = None
        for row in rows:
            if row.is_default:
                current_default = row
            if row.id == target_id:
                target = row
        return current_default, target

    def get_bound_by_ids(
        self,
        agent_ids: Sequence[uuid.UUID],
        *,
        owner_id: uuid.UUID,
    ) -> dict[uuid.UUID, Agent]:
        """Batch-fetch bound agents visible to ``owner_id`` including disabled/deleted states.

        System agents and ``owner_id``'s own private agents are returned regardless
        of lifecycle status so conversation responses can surface ``disabled`` or
        ``deleted`` status safely. Other users' private agents are strictly excluded.
        """
        unique_ids = tuple(dict.fromkeys(agent_ids))
        if not unique_ids:
            return {}
        stmt = self._base_select().where(
            Agent.id.in_(unique_ids),
            or_(
                Agent.scope == "system",
                and_(Agent.scope == "user", Agent.owner_id == owner_id),
            ),
        )
        rows = list(self._session.scalars(stmt).all())
        return {row.id: row for row in rows}

    def get_for_owner(
        self,
        agent_id: uuid.UUID,
        owner_id: uuid.UUID,
        *,
        include_deleted: bool = False,
        for_update: bool = False,
    ) -> Agent | None:
        """Fetch a private user agent strictly scoped to ``owner_id``."""
        stmt = self._base_select().where(
            Agent.id == agent_id,
            Agent.scope == "user",
            Agent.owner_id == owner_id,
        )
        if not include_deleted:
            stmt = stmt.where(Agent.status != "deleted")
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self._execute_scalar_one_or_none(stmt)

    def get_accessible_by_id(
        self,
        agent_id: uuid.UUID,
        *,
        actor_id: uuid.UUID,
        is_admin: bool = False,
        include_disabled: bool = False,
    ) -> Agent | None:
        """Fetch a non-deleted agent visible to ``actor_id``.

        Visibility rules:
        - System agents: visible to all active actors when ``status == 'active'``;
          disabled system agents are visible only to admins (when ``include_disabled=True``).
        - User agents: visible strictly to ``owner_id == actor_id`` (anti-enumeration:
          non-owners, including admins, receive ``None``).
        """
        system_clause = (
            and_(Agent.scope == "system", Agent.status != "deleted")
            if (is_admin and include_disabled)
            else and_(Agent.scope == "system", Agent.status == "active")
        )
        user_statuses = ("active", "disabled") if include_disabled else ("active",)
        user_clause = and_(
            Agent.scope == "user",
            Agent.owner_id == actor_id,
            Agent.status.in_(user_statuses),
        )
        stmt = self._base_select().where(
            Agent.id == agent_id,
            or_(system_clause, user_clause),
        )
        return self._execute_scalar_one_or_none(stmt)

    def list_accessible(
        self,
        actor_id: uuid.UUID,
        *,
        scope: AgentScope | None = None,
        status: AgentStatus | None = None,
        is_admin: bool = False,
        page: PageRequest | None = None,
    ) -> Page[Agent]:
        """List deterministic bounded pages of non-deleted agents accessible to ``actor_id``."""
        if scope is not None and scope not in AGENT_SCOPE_VALUES:
            raise ValidationError(
                "Unsupported agent scope filter.",
                details={"field": "scope"},
            )
        if status == "deleted":
            raise ValidationError(
                "Filtering by deleted agent status is not permitted.",
                details={"field": "status"},
            )
        if status is not None and status not in ("active", "disabled"):
            raise ValidationError(
                "Unsupported agent status filter.",
                details={"field": "status"},
            )

        if scope == "system":
            visibility_clause = (
                Agent.scope == "system"
                if is_admin
                else and_(Agent.scope == "system", Agent.status == "active")
            )
        elif scope == "user":
            visibility_clause = and_(Agent.scope == "user", Agent.owner_id == actor_id)
        else:
            system_part = (
                Agent.scope == "system"
                if is_admin
                else and_(Agent.scope == "system", Agent.status == "active")
            )
            visibility_clause = or_(
                system_part,
                and_(Agent.scope == "user", Agent.owner_id == actor_id),
            )

        stmt = self._base_select().where(visibility_clause, Agent.status != "deleted")
        if status is not None:
            stmt = stmt.where(Agent.status == status)

        scope_rank = case((Agent.scope == "system", 0), else_=1)
        stmt = stmt.order_by(
            Agent.is_default.desc(),
            scope_rank.asc(),
            func.coalesce(Agent.updated_at, Agent.created_at).desc(),
            Agent.id.asc(),
        )
        return self._execute_page(stmt, page=page, apply_default_ordering=False)

    def count_for_owner(
        self,
        owner_id: uuid.UUID,
        *,
        include_deleted: bool = False,
    ) -> int:
        """Count user-scoped agents belonging to ``owner_id`` for quota checks."""
        stmt = self._base_select().where(
            Agent.scope == "user",
            Agent.owner_id == owner_id,
        )
        if not include_deleted:
            stmt = stmt.where(Agent.status != "deleted")
        return self._execute_count(stmt)

    def insert_builtin_if_absent(self, definition: BuiltinAgentDefinition) -> bool:
        """Atomically insert a built-in system agent if no conflicting row exists.

        Uses dialect-native ``ON CONFLICT DO NOTHING ... RETURNING id`` on
        PostgreSQL and SQLite so concurrent initializers never abort the
        caller's transaction or overwrite customized built-in records. Never
        commits or rolls back the session.
        """
        bind = self._session.get_bind()
        dialect_name = bind.dialect.name
        values: dict[str, object] = {
            "id": definition.id,
            "slug": definition.slug,
            "name": definition.name,
            "description": definition.description,
            "scope": "system",
            "owner_id": None,
            "is_default": definition.is_default,
            "status": "active",
            "version": 1,
            "system_instructions": definition.system_instructions,
            "model_override": None,
            "temperature": definition.temperature,
            "max_output_tokens": definition.max_output_tokens,
            "top_p": definition.top_p,
            "metadata_json": thaw_json_value(definition.metadata),
            "disabled_at": None,
            "deleted_at": None,
        }

        if dialect_name == "postgresql":
            pg_stmt = (
                postgresql.insert(Agent)
                .values(**values)
                .on_conflict_do_nothing()
                .returning(Agent.id)
            )
            inserted_id = self._session.execute(pg_stmt).scalar_one_or_none()
            return inserted_id is not None

        if dialect_name == "sqlite":
            sqlite_stmt = (
                sqlite.insert(Agent)
                .values(**values)
                .on_conflict_do_nothing()
                .returning(Agent.id)
            )
            inserted_id = self._session.execute(sqlite_stmt).scalar_one_or_none()
            return inserted_id is not None

        raise ConfigurationError(
            f"Unsupported SQL dialect '{dialect_name}' for built-in agent initialization.",
            details={"dialect": dialect_name},
        )


__all__ = ["AgentRepository"]
