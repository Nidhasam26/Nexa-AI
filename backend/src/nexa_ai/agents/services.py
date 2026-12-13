"""Transactional domain service for NEXA-AI agents.

Concurrency & Canonical Global Lock Ordering:
    Every transactional write acquires locks strictly in ascending hierarchy order
    to guarantee zero deadlocks under concurrent PostgreSQL execution:
      - Level 0: PostgreSQL ``pg_advisory_xact_lock`` (acquired first in
        ``set_default_system_agent`` and ``create_system_agent(..., is_default=True)``)
      - Level 1: ``users`` row lock via ``UserRepository.get_by_id_for_update``
      - Level 2: ``conversations`` row lock (owned by ``communication``)
      - Level 3: ``agents`` row lock(s) in a single ``ORDER BY id ASC FOR UPDATE`` query

Security Boundaries:
    - Non-admin actors can manage only their own private ``scope='user'`` agents
      and can never supply ``model_override`` or ``is_default``.
    - Built-in system agents (``BUILTIN_AGENT_IDS``) cannot be soft-deleted or
      renamed to a different ``slug``.
    - The active default system agent cannot be disabled or soft-deleted without
      first promoting another active system agent.
    - All ``IntegrityError`` constraint races translate to HTTP ``409 Conflict``.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final, cast

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nexa_ai.agents.builtins import BUILTIN_AGENT_IDS
from nexa_ai.agents.contracts import (
    AgentScope,
    AgentStatus,
    normalize_agent_description,
    normalize_agent_name,
    normalize_agent_slug,
)
from nexa_ai.agents.models import Agent
from nexa_ai.agents.policy import AgentPolicyResolver
from nexa_ai.agents.repositories import AgentRepository
from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from nexa_ai.core.orm import utc_now
from nexa_ai.core.repository import Page, PageRequest
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.security.repositories import UserRepository


class _UnsetType:
    """Sentinel type distinguishing omitted patch fields from explicit None."""


UNSET: Final[_UnsetType] = _UnsetType()


def _resolve_patch[ValueT](value: ValueT | _UnsetType, current: ValueT) -> ValueT:
    if isinstance(value, _UnsetType):
        return current
    return value


def _require_expected_version(expected_version: object) -> int:
    if (
        isinstance(expected_version, bool)
        or not isinstance(expected_version, int)
        or expected_version < 1
    ):
        raise ValidationError(
            "expected_version must be an integer >= 1.",
            details={"field": "expected_version"},
        )
    return expected_version


def _require_editable_status(status: AgentStatus) -> AgentStatus:
    if status not in ("active", "disabled"):
        raise ValidationError(
            "Agent status transition must be 'active' or 'disabled'.",
            details={"field": "status"},
        )
    return status


def _translate_integrity_error(
    exc: IntegrityError,
    *,
    default_code: str = "agent_conflict",
) -> ConflictError:
    if exc.orig is None:
        return ConflictError(
            "Agent operation conflicted with a concurrent state change.",
            error_code=default_code,
        )
    raw = str(exc.orig).lower()
    if "uq_agents_single_default" in raw or "agents.is_default" in raw:
        return ConflictError(
            "Concurrent default system agent modification conflict.",
            error_code="default_agent_conflict",
        )
    if (
        "uq_agents_owner_active_slug" in raw
        or "uq_agents_system_active_slug" in raw
        or "agents.slug" in raw
    ):
        return ConflictError(
            "An active agent with this slug already exists.",
            error_code="agent_slug_conflict",
            details={"field": "slug"},
        )
    return ConflictError(
        "Agent operation conflicted with a concurrent state change.",
        error_code=default_code,
    )


@dataclass(frozen=True, slots=True)
class PrivateAgentUpdateResult:
    """Result of private-agent update distinguishing config vs. status changes."""

    agent: Agent
    previous_status: AgentStatus
    new_status: AgentStatus
    config_changed: bool
    status_changed: bool


@dataclass(frozen=True, slots=True)
class SystemAgentCreateResult:
    """Result of admin system-agent creation including any displaced default ID."""

    agent: Agent
    previous_default_agent_id: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class SystemAgentUpdateResult:
    """Result of admin system-agent update distinguishing config vs. status changes."""

    agent: Agent
    previous_status: AgentStatus
    new_status: AgentStatus
    config_changed: bool
    status_changed: bool


@dataclass(frozen=True, slots=True)
class DefaultAgentChangeResult:
    """Result of promoting a system agent to default (``changed=False`` on no-op)."""

    agent: Agent
    changed: bool
    previous_default_agent_id: uuid.UUID | None


class AgentService:
    """Application service orchestrating validated, transactionally safe agent operations."""

    def __init__(
        self,
        *,
        db_manager: DatabaseManager,
        policy_resolver: AgentPolicyResolver,
    ) -> None:
        self._db_manager = db_manager
        self._policy_resolver = policy_resolver

    @property
    def policy_resolver(self) -> AgentPolicyResolver:
        """Return the ``AgentPolicyResolver`` governing configuration limits."""
        return self._policy_resolver

    def get_system_options(self) -> dict[str, Any]:
        """Return sanitized server capabilities and model allowlist for admin UI."""
        settings = self._policy_resolver.settings
        return {
            "default_model": settings.resolved_inference_model,
            "allowed_models": sorted(settings.allowed_inference_model_set),
            "max_output_tokens": settings.inference_max_output_tokens,
            "max_instructions_length": settings.agent_max_instructions_length,
            "max_agents_per_user": settings.agents_max_per_user,
        }

    def list_agents(
        self,
        *,
        actor_id: uuid.UUID,
        is_admin: bool,
        scope: AgentScope | None = None,
        status: AgentStatus | None = None,
        page: PageRequest | None = None,
    ) -> Page[Agent]:
        """List bounded pages of non-deleted agents visible to ``actor_id``."""
        with create_unit_of_work(self._db_manager) as uow:
            result = AgentRepository(uow.session).list_accessible(
                actor_id,
                scope=scope,
                status=status,
                is_admin=is_admin,
                page=page,
            )
            for item in result.items:
                uow.session.expunge(item)
            return result

    def get_agent(
        self,
        *,
        agent_id: uuid.UUID,
        actor_id: uuid.UUID,
        is_admin: bool,
    ) -> Agent:
        """Retrieve a single non-deleted agent accessible to ``actor_id`` (404 otherwise)."""
        with create_unit_of_work(self._db_manager) as uow:
            agent = AgentRepository(uow.session).get_accessible_by_id(
                agent_id,
                actor_id=actor_id,
                is_admin=is_admin,
                include_disabled=True,
            )
            if agent is None:
                raise NotFoundError(
                    "Agent was not found.",
                    details={"entity": "Agent"},
                )
            uow.session.expunge(agent)
            return agent

    def get_bound_agents_map(
        self,
        agent_ids: Sequence[uuid.UUID],
        *,
        owner_id: uuid.UUID,
    ) -> dict[uuid.UUID, Agent]:
        """Batch-fetch bound agents (including disabled/deleted) visible to ``owner_id``."""
        if not agent_ids:
            return {}
        with create_unit_of_work(self._db_manager) as uow:
            bound = AgentRepository(uow.session).get_bound_by_ids(
                agent_ids,
                owner_id=owner_id,
            )
            for agent in bound.values():
                uow.session.expunge(agent)
            return bound

    def assert_bindable_in_session(
        self,
        session: Session,
        agent_id: uuid.UUID,
        owner_id: uuid.UUID,
    ) -> None:
        """Validate inside caller's ``Session`` that ``owner_id`` may bind ``agent_id``.

        Raises ``NotFoundError`` (404) when the agent does not exist or is a private
        agent owned by another user, and ``ConflictError`` (409 ``agent_unavailable``)
        when a visible system/owned agent is ``disabled`` or ``deleted``.
        """
        agent = AgentRepository(session).get_by_id_fresh(agent_id)
        is_visible = agent is not None and (
            agent.scope == "system"
            or (agent.scope == "user" and agent.owner_id == owner_id)
        )
        if not is_visible:
            raise NotFoundError(
                "Agent was not found.",
                details={"entity": "Agent"},
            )
        assert agent is not None
        if agent.status != "active":
            raise ConflictError(
                "Agent is not active and cannot be bound to a conversation.",
                error_code="agent_unavailable",
                details={"agent_id": str(agent.id), "status": agent.status},
            )

    async def create_private_agent(
        self,
        *,
        owner_id: uuid.UUID,
        slug: str,
        name: str,
        description: str | None = "",
        system_instructions: str,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
        top_p: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Agent:
        """Create an active private user agent with locked per-user quota enforcement."""
        normalized_slug = normalize_agent_slug(slug)
        normalized_name = normalize_agent_name(name)
        normalized_desc = normalize_agent_description(description)
        validated_cfg = self._policy_resolver.validate_configuration(
            scope="user",
            system_instructions=system_instructions,
            model_override=None,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            top_p=top_p,
            metadata=metadata,
        )
        max_per_user = self._policy_resolver.settings.agents_max_per_user

        def _create_tx() -> Agent:
            try:
                with create_unit_of_work(self._db_manager) as uow:
                    # Level 1 lock on user prevents concurrent quota-bypass races.
                    user = UserRepository(uow.session).get_by_id_for_update(owner_id)
                    if user is None:
                        raise NotFoundError(
                            "User account was not found.",
                            details={"entity": "User"},
                        )
                    if user.status != "active":
                        raise ConflictError("Inactive accounts cannot create agents.")

                    repo = AgentRepository(uow.session)
                    current_count = repo.count_for_owner(owner_id, include_deleted=False)
                    if current_count >= max_per_user:
                        raise ConflictError(
                            f"Private agent limit reached ({max_per_user} maximum).",
                            error_code="agent_quota_exceeded",
                            details={"max_agents_per_user": max_per_user},
                        )

                    if repo.get_by_slug_for_owner(owner_id, normalized_slug) is not None:
                        raise ConflictError(
                            "An active private agent with this slug already exists.",
                            error_code="agent_slug_conflict",
                            details={"field": "slug"},
                        )

                    created = repo.add(
                        Agent(
                            slug=normalized_slug,
                            name=normalized_name,
                            description=normalized_desc,
                            scope="user",
                            owner_id=owner_id,
                            is_default=False,
                            status="active",
                            version=1,
                            system_instructions=validated_cfg.system_instructions,
                            model_override=None,
                            temperature=validated_cfg.temperature,
                            max_output_tokens=validated_cfg.max_output_tokens,
                            top_p=validated_cfg.top_p,
                            metadata_json=validated_cfg.metadata,
                        ),
                        flush=True,
                    )
                    uow.commit()
                    return created
            except IntegrityError as exc:
                raise _translate_integrity_error(exc) from exc

        return await asyncio.to_thread(_create_tx)

    async def update_private_agent(
        self,
        *,
        agent_id: uuid.UUID,
        owner_id: uuid.UUID,
        expected_version: int,
        name: str | _UnsetType = UNSET,
        description: str | None | _UnsetType = UNSET,
        system_instructions: str | _UnsetType = UNSET,
        temperature: float | None | _UnsetType = UNSET,
        max_output_tokens: int | None | _UnsetType = UNSET,
        top_p: float | None | _UnsetType = UNSET,
        metadata: dict[str, Any] | None | _UnsetType = UNSET,
        status: AgentStatus | _UnsetType = UNSET,
    ) -> PrivateAgentUpdateResult:
        """Update an owned private agent with mandatory optimistic concurrency checking.

        Same-value updates are idempotent no-ops: version is not incremented and no database
        write or audit event is produced.
        """
        checked_version = _require_expected_version(expected_version)
        if all(
            isinstance(field, _UnsetType)
            for field in (
                name,
                description,
                system_instructions,
                temperature,
                max_output_tokens,
                top_p,
                metadata,
                status,
            )
        ):
            raise ValidationError("At least one updatable field must be provided.")

        def _update_tx() -> PrivateAgentUpdateResult:
            try:
                with create_unit_of_work(self._db_manager) as uow:
                    agent = AgentRepository(uow.session).get_for_owner(
                        agent_id,
                        owner_id,
                        include_deleted=False,
                        for_update=True,
                    )
                    if agent is None:
                        raise NotFoundError(
                            "Agent was not found.",
                            details={"entity": "Agent"},
                        )
                    if agent.version != checked_version:
                        raise ConflictError(
                            "Agent has been modified concurrently.",
                            error_code="agent_version_conflict",
                            details={
                                "expected_version": checked_version,
                                "current_version": agent.version,
                            },
                        )

                    target_name = normalize_agent_name(_resolve_patch(name, agent.name))
                    target_desc = normalize_agent_description(
                        _resolve_patch(description, agent.description)
                    )
                    target_status = cast(AgentStatus, agent.status)
                    if not isinstance(status, _UnsetType):
                        target_status = _require_editable_status(status)

                    validated_cfg = self._policy_resolver.validate_configuration(
                        scope="user",
                        system_instructions=_resolve_patch(
                            system_instructions, agent.system_instructions
                        ),
                        model_override=None,
                        temperature=_resolve_patch(temperature, agent.temperature),
                        max_output_tokens=_resolve_patch(
                            max_output_tokens, agent.max_output_tokens
                        ),
                        top_p=_resolve_patch(top_p, agent.top_p),
                        metadata=_resolve_patch(metadata, agent.metadata_json),
                    )

                    previous_status = cast(AgentStatus, agent.status)
                    config_changed = (
                        target_name != agent.name
                        or target_desc != agent.description
                        or validated_cfg.system_instructions != agent.system_instructions
                        or validated_cfg.temperature != agent.temperature
                        or validated_cfg.max_output_tokens != agent.max_output_tokens
                        or validated_cfg.top_p != agent.top_p
                        or validated_cfg.metadata != agent.metadata_json
                    )
                    status_changed = target_status != previous_status

                    if not config_changed and not status_changed:
                        uow.session.expunge(agent)
                        return PrivateAgentUpdateResult(
                            agent=agent,
                            previous_status=previous_status,
                            new_status=target_status,
                            config_changed=False,
                            status_changed=False,
                        )

                    agent.name = target_name
                    agent.description = target_desc
                    agent.system_instructions = validated_cfg.system_instructions
                    agent.temperature = validated_cfg.temperature
                    agent.max_output_tokens = validated_cfg.max_output_tokens
                    agent.top_p = validated_cfg.top_p
                    agent.metadata_json = validated_cfg.metadata
                    agent.status = target_status
                    if status_changed:
                        agent.disabled_at = utc_now() if target_status == "disabled" else None
                    agent.version += 1
                    uow.flush()
                    uow.commit()
                    return PrivateAgentUpdateResult(
                        agent=agent,
                        previous_status=previous_status,
                        new_status=target_status,
                        config_changed=config_changed,
                        status_changed=status_changed,
                    )
            except IntegrityError as exc:
                raise _translate_integrity_error(exc) from exc

        return await asyncio.to_thread(_update_tx)

    async def delete_private_agent(
        self,
        *,
        agent_id: uuid.UUID,
        owner_id: uuid.UUID,
    ) -> Agent:
        """Soft-delete an owned private agent while retaining conversation references."""

        def _delete_tx() -> Agent:
            with create_unit_of_work(self._db_manager) as uow:
                agent = AgentRepository(uow.session).get_for_owner(
                    agent_id,
                    owner_id,
                    include_deleted=False,
                    for_update=True,
                )
                if agent is None:
                    raise NotFoundError(
                        "Agent was not found.",
                        details={"entity": "Agent"},
                    )
                agent.status = "deleted"
                agent.deleted_at = utc_now()
                agent.disabled_at = None
                agent.version += 1
                uow.flush()
                uow.commit()
                return agent

        return await asyncio.to_thread(_delete_tx)

    async def create_system_agent(
        self,
        *,
        slug: str,
        name: str,
        description: str | None = "",
        system_instructions: str,
        model_override: str | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
        top_p: float | None = None,
        metadata: dict[str, Any] | None = None,
        is_default: bool = False,
    ) -> SystemAgentCreateResult:
        """Create a system-scoped agent (admin only), optionally promoting it to default."""
        normalized_slug = normalize_agent_slug(slug)
        normalized_name = normalize_agent_name(name)
        normalized_desc = normalize_agent_description(description)
        validated_cfg = self._policy_resolver.validate_configuration(
            scope="system",
            system_instructions=system_instructions,
            model_override=model_override,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            top_p=top_p,
            metadata=metadata,
        )

        def _create_tx() -> SystemAgentCreateResult:
            try:
                with create_unit_of_work(self._db_manager) as uow:
                    repo = AgentRepository(uow.session)
                    prev_default_id: uuid.UUID | None = None
                    existing_default: Agent | None = None

                    if is_default:
                        # Level 0 advisory lock before any Level 3 row lock.
                        repo.acquire_system_default_lock()
                        existing_default = repo.get_default_system_agent(for_update=True)

                    if repo.get_by_slug_for_system(normalized_slug, include_deleted=False):
                        raise ConflictError(
                            "An active system agent with this slug already exists.",
                            error_code="agent_slug_conflict",
                            details={"field": "slug"},
                        )

                    if is_default and existing_default is not None:
                        prev_default_id = existing_default.id
                        existing_default.is_default = False
                        existing_default.version += 1
                        # Flush before inserting new default to satisfy uq_agents_single_default.
                        uow.flush()

                    created = repo.add(
                        Agent(
                            slug=normalized_slug,
                            name=normalized_name,
                            description=normalized_desc,
                            scope="system",
                            owner_id=None,
                            is_default=is_default,
                            status="active",
                            version=1,
                            system_instructions=validated_cfg.system_instructions,
                            model_override=validated_cfg.model_override,
                            temperature=validated_cfg.temperature,
                            max_output_tokens=validated_cfg.max_output_tokens,
                            top_p=validated_cfg.top_p,
                            metadata_json=validated_cfg.metadata,
                        ),
                        flush=True,
                    )
                    uow.commit()
                    return SystemAgentCreateResult(
                        agent=created,
                        previous_default_agent_id=prev_default_id,
                    )
            except IntegrityError as exc:
                raise _translate_integrity_error(exc) from exc

        return await asyncio.to_thread(_create_tx)

    async def update_system_agent(
        self,
        *,
        agent_id: uuid.UUID,
        expected_version: int,
        slug: str | _UnsetType = UNSET,
        name: str | _UnsetType = UNSET,
        description: str | None | _UnsetType = UNSET,
        system_instructions: str | _UnsetType = UNSET,
        model_override: str | None | _UnsetType = UNSET,
        temperature: float | None | _UnsetType = UNSET,
        max_output_tokens: int | None | _UnsetType = UNSET,
        top_p: float | None | _UnsetType = UNSET,
        metadata: dict[str, Any] | None | _UnsetType = UNSET,
        status: AgentStatus | _UnsetType = UNSET,
    ) -> SystemAgentUpdateResult:
        """Update a system agent (admin only), enforcing built-in and default protections."""
        checked_version = _require_expected_version(expected_version)
        config_fields_supplied = any(
            not isinstance(field, _UnsetType)
            for field in (
                slug,
                name,
                description,
                system_instructions,
                model_override,
                temperature,
                max_output_tokens,
                top_p,
                metadata,
            )
        )
        if not config_fields_supplied and isinstance(status, _UnsetType):
            raise ValidationError("At least one updatable field must be provided.")

        def _update_tx() -> SystemAgentUpdateResult:
            try:
                with create_unit_of_work(self._db_manager) as uow:
                    repo = AgentRepository(uow.session)
                    agent = repo.get_system_for_update(agent_id, include_deleted=False)
                    if agent is None:
                        raise NotFoundError(
                            "Agent was not found.",
                            details={"entity": "Agent"},
                        )
                    if agent.version != checked_version:
                        raise ConflictError(
                            "Agent has been modified concurrently.",
                            error_code="agent_version_conflict",
                            details={
                                "expected_version": checked_version,
                                "current_version": agent.version,
                            },
                        )

                    target_slug = agent.slug
                    if not isinstance(slug, _UnsetType):
                        normalized_slug = normalize_agent_slug(slug)
                        if agent.id in BUILTIN_AGENT_IDS and normalized_slug != agent.slug:
                            raise ConflictError(
                                "Built-in system agent slugs cannot be changed.",
                                error_code="builtin_agent_protected",
                                details={"agent_id": str(agent.id)},
                            )
                        if normalized_slug != agent.slug:
                            existing = repo.get_by_slug_for_system(
                                normalized_slug, include_deleted=False
                            )
                            if existing is not None and existing.id != agent.id:
                                raise ConflictError(
                                    "An active system agent with this slug already exists.",
                                    error_code="agent_slug_conflict",
                                    details={"field": "slug"},
                                )
                        target_slug = normalized_slug

                    previous_status = cast(AgentStatus, agent.status)
                    new_status = previous_status
                    if not isinstance(status, _UnsetType):
                        new_status = _require_editable_status(status)

                    if new_status == "disabled" and agent.is_default:
                        raise ConflictError(
                            "The default system agent cannot be disabled. "
                            "Promote another default first.",
                            error_code="default_agent_protected",
                            details={"agent_id": str(agent.id)},
                        )

                    target_name = normalize_agent_name(_resolve_patch(name, agent.name))
                    target_desc = normalize_agent_description(
                        _resolve_patch(description, agent.description)
                    )
                    validated_cfg = self._policy_resolver.validate_configuration(
                        scope="system",
                        system_instructions=_resolve_patch(
                            system_instructions, agent.system_instructions
                        ),
                        model_override=_resolve_patch(model_override, agent.model_override),
                        temperature=_resolve_patch(temperature, agent.temperature),
                        max_output_tokens=_resolve_patch(
                            max_output_tokens, agent.max_output_tokens
                        ),
                        top_p=_resolve_patch(top_p, agent.top_p),
                        metadata=_resolve_patch(metadata, agent.metadata_json),
                    )

                    config_changed = (
                        target_slug != agent.slug
                        or target_name != agent.name
                        or target_desc != agent.description
                        or validated_cfg.system_instructions != agent.system_instructions
                        or validated_cfg.model_override != agent.model_override
                        or validated_cfg.temperature != agent.temperature
                        or validated_cfg.max_output_tokens != agent.max_output_tokens
                        or validated_cfg.top_p != agent.top_p
                        or validated_cfg.metadata != agent.metadata_json
                    )
                    status_changed = new_status != previous_status

                    if not config_changed and not status_changed:
                        uow.session.expunge(agent)
                        return SystemAgentUpdateResult(
                            agent=agent,
                            previous_status=previous_status,
                            new_status=new_status,
                            config_changed=False,
                            status_changed=False,
                        )

                    agent.slug = target_slug
                    agent.name = target_name
                    agent.description = target_desc
                    agent.system_instructions = validated_cfg.system_instructions
                    agent.model_override = validated_cfg.model_override
                    agent.temperature = validated_cfg.temperature
                    agent.max_output_tokens = validated_cfg.max_output_tokens
                    agent.top_p = validated_cfg.top_p
                    agent.metadata_json = validated_cfg.metadata
                    agent.status = new_status
                    if status_changed:
                        agent.disabled_at = utc_now() if new_status == "disabled" else None
                    agent.version += 1
                    uow.flush()
                    uow.commit()
                    return SystemAgentUpdateResult(
                        agent=agent,
                        previous_status=previous_status,
                        new_status=new_status,
                        config_changed=config_changed,
                        status_changed=status_changed,
                    )
            except IntegrityError as exc:
                raise _translate_integrity_error(exc) from exc

        return await asyncio.to_thread(_update_tx)

    async def set_default_system_agent(
        self,
        *,
        agent_id: uuid.UUID,
        expected_version: int,
    ) -> DefaultAgentChangeResult:
        """Promote an active system agent to default, or no-op if already default."""
        checked_version = _require_expected_version(expected_version)

        def _promote_tx() -> DefaultAgentChangeResult:
            try:
                with create_unit_of_work(self._db_manager) as uow:
                    repo = AgentRepository(uow.session)
                    # Level 0 advisory lock serializes all default promotions/creations,
                    # followed by a single ORDER BY id ASC FOR UPDATE lock query (Level 3).
                    repo.acquire_system_default_lock()
                    current_default, target = repo.lock_system_default_and_target(agent_id)
                    if target is None:
                        raise NotFoundError(
                            "Agent was not found.",
                            details={"entity": "Agent"},
                        )
                    if target.status != "active":
                        raise ConflictError(
                            "Only active system agents can be set as default.",
                            error_code="agent_unavailable",
                            details={"agent_id": str(target.id), "status": target.status},
                        )
                    if target.version != checked_version:
                        raise ConflictError(
                            "Agent has been modified concurrently.",
                            error_code="agent_version_conflict",
                            details={
                                "expected_version": checked_version,
                                "current_version": target.version,
                            },
                        )

                    if target.is_default:
                        # Idempotent no-op: do not bump version, write, or emit audit event.
                        uow.session.expunge(target)
                        return DefaultAgentChangeResult(
                            agent=target,
                            changed=False,
                            previous_default_agent_id=None,
                        )

                    prev_default_id: uuid.UUID | None = None
                    if current_default is not None and current_default.id != target.id:
                        prev_default_id = current_default.id
                        current_default.is_default = False
                        current_default.version += 1
                        # Flush clearing prior default before promoting target to satisfy
                        # partial unique index uq_agents_single_default.
                        uow.flush()

                    target.is_default = True
                    target.version += 1
                    uow.flush()
                    uow.commit()
                    return DefaultAgentChangeResult(
                        agent=target,
                        changed=True,
                        previous_default_agent_id=prev_default_id,
                    )
            except IntegrityError as exc:
                raise _translate_integrity_error(
                    exc, default_code="default_agent_conflict"
                ) from exc

        return await asyncio.to_thread(_promote_tx)

    async def delete_system_agent(
        self,
        *,
        agent_id: uuid.UUID,
    ) -> Agent:
        """Soft-delete a non-built-in, non-default system agent (admin only)."""

        def _delete_tx() -> Agent:
            with create_unit_of_work(self._db_manager) as uow:
                agent = AgentRepository(uow.session).get_system_for_update(
                    agent_id,
                    include_deleted=False,
                )
                if agent is None:
                    raise NotFoundError(
                        "Agent was not found.",
                        details={"entity": "Agent"},
                    )
                if agent.id in BUILTIN_AGENT_IDS:
                    raise ConflictError(
                        "Built-in system agents cannot be deleted.",
                        error_code="builtin_agent_protected",
                        details={"agent_id": str(agent.id)},
                    )
                if agent.is_default:
                    raise ConflictError(
                        "The default system agent cannot be deleted. "
                        "Promote another default first.",
                        error_code="default_agent_protected",
                        details={"agent_id": str(agent.id)},
                    )
                agent.status = "deleted"
                agent.deleted_at = utc_now()
                agent.disabled_at = None
                agent.version += 1
                uow.flush()
                uow.commit()
                return agent

        return await asyncio.to_thread(_delete_tx)


__all__ = [
    "UNSET",
    "AgentService",
    "DefaultAgentChangeResult",
    "SystemAgentCreateResult",
    "SystemAgentUpdateResult",
]
