"""Live PostgreSQL integration tests for Phase 3.0a agent domain, constraints, and migrations."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nexa_ai.agents import (
    DEFAULT_GENERAL_ASSISTANT_ID,
    DEFAULT_GENERAL_ASSISTANT_SLUG,
    Agent,
    AgentPolicyResolver,
    AgentRepository,
    AgentSpec,
    BuiltinAgentInitResult,
    ensure_builtin_agents,
)
from nexa_ai.communication.models import Conversation
from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.exceptions import ConflictError
from nexa_ai.core.migrations import build_alembic_config, get_migration_heads
from nexa_ai.security.models import User

pytestmark = pytest.mark.integration

_PREVIOUS_REVISION = "769402d4c71c"
_CURRENT_AGENT_REVISION = "4903dcfd6486"


def test_agents_schema_constraints_and_partial_unique_indexes_on_live_postgres(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()
    tag = uuid.uuid4().hex[:10]
    created_user_ids: list[uuid.UUID] = []
    created_agent_ids: list[uuid.UUID] = []
    created_convo_ids: list[uuid.UUID] = []

    try:
        # 1. Verify native PostgreSQL column types and partial unique indexes on migrated tables.
        with engine.connect() as conn:
            col_types = {
                (r[0], r[1]): r[2]
                for r in conn.execute(
                    text(
                        """
                        SELECT table_name, column_name, data_type
                        FROM information_schema.columns
                        WHERE table_schema = 'public'
                          AND (
                            table_name = 'agents'
                            OR (table_name = 'conversations' AND column_name = 'agent_id')
                          )
                        """
                    )
                ).all()
            }
            assert col_types[("agents", "id")] == "uuid"
            assert col_types[("agents", "owner_id")] == "uuid"
            assert col_types[("agents", "is_default")] == "boolean"
            assert col_types[("agents", "metadata")] == "jsonb"
            assert col_types[("agents", "created_at")] == "timestamp with time zone"
            assert col_types[("agents", "disabled_at")] == "timestamp with time zone"
            assert col_types[("agents", "deleted_at")] == "timestamp with time zone"
            assert col_types[("conversations", "agent_id")] == "uuid"

            index_defs = {
                r[0]: r[1]
                for r in conn.execute(
                    text(
                        """
                        SELECT indexname, indexdef
                        FROM pg_indexes
                        WHERE schemaname = 'public'
                          AND tablename = 'agents'
                        """
                    )
                ).all()
            }
            assert "uq_agents_system_active_slug" in index_defs
            assert "uq_agents_owner_active_slug" in index_defs
            assert "uq_agents_single_default" in index_defs
            assert "UNIQUE INDEX" in index_defs["uq_agents_system_active_slug"]
            assert "UNIQUE INDEX" in index_defs["uq_agents_owner_active_slug"]
            assert "UNIQUE INDEX" in index_defs["uq_agents_single_default"]

        # 2. Exercise PostgreSQL CHECK constraints, partial unique indexes, and Conversation FK.
        with Session(engine) as session:
            user = User(email=f"p30a-{tag}@example.com", display_name="P30A Tester")
            session.add(user)
            session.commit()
            session.refresh(user)
            created_user_ids.append(user.id)

            invalid_agents = [
                Agent(
                    slug="BadCase",
                    name="Invalid Lower",
                    scope="user",
                    owner_id=user.id,
                    system_instructions="x",
                ),
                Agent(
                    slug="has space",
                    name="Invalid Space",
                    scope="user",
                    owner_id=user.id,
                    system_instructions="x",
                ),
                Agent(
                    slug="-leading",
                    name="Invalid Leading Hyphen",
                    scope="user",
                    owner_id=user.id,
                    system_instructions="x",
                ),
                Agent(
                    slug="double--dash",
                    name="Invalid Double Hyphen",
                    scope="user",
                    owner_id=user.id,
                    system_instructions="x",
                ),
                Agent(
                    slug="blank-name",
                    name="   ",
                    scope="user",
                    owner_id=user.id,
                    system_instructions="x",
                ),
                Agent(
                    slug="untrimmed-name",
                    name="  Untrimmed Name  ",
                    scope="user",
                    owner_id=user.id,
                    system_instructions="x",
                ),
                Agent(
                    slug="user-no-owner",
                    name="Missing Owner",
                    scope="user",
                    owner_id=None,
                    system_instructions="x",
                ),
                Agent(
                    slug="sys-with-owner",
                    name="System With Owner",
                    scope="system",
                    owner_id=user.id,
                    system_instructions="x",
                ),
                Agent(
                    slug="user-model",
                    name="User Model Forbidden",
                    scope="user",
                    owner_id=user.id,
                    model_override="gemini-2.5-pro",
                    system_instructions="x",
                ),
                Agent(
                    slug="sys-blank-model",
                    name="Blank System Model",
                    scope="system",
                    owner_id=None,
                    model_override="   ",
                    system_instructions="x",
                ),
                Agent(
                    slug="sys-untrimmed-model",
                    name="Untrimmed System Model",
                    scope="system",
                    owner_id=None,
                    model_override="  gemini-2.5-pro  ",
                    system_instructions="x",
                ),
                Agent(
                    slug="user-default",
                    name="User Default Forbidden",
                    scope="user",
                    owner_id=user.id,
                    is_default=True,
                    system_instructions="x",
                ),
                Agent(
                    slug="bad-version",
                    name="Bad Version",
                    scope="user",
                    owner_id=user.id,
                    version=0,
                    system_instructions="x",
                ),
                Agent(
                    slug="too-long-instr",
                    name="Long Instructions",
                    scope="user",
                    owner_id=user.id,
                    system_instructions="x" * 8193,
                ),
                Agent(
                    slug="bad-temp",
                    name="Bad Temp",
                    scope="user",
                    owner_id=user.id,
                    temperature=2.5,
                    system_instructions="x",
                ),
                Agent(
                    slug="bad-max-tokens",
                    name="Bad Max Tokens",
                    scope="user",
                    owner_id=user.id,
                    max_output_tokens=8193,
                    system_instructions="x",
                ),
                Agent(
                    slug="bad-top-p",
                    name="Bad Top P",
                    scope="user",
                    owner_id=user.id,
                    top_p=0.0,
                    system_instructions="x",
                ),
                Agent(
                    slug="disabled-no-ts",
                    name="Disabled Missing Timestamp",
                    scope="user",
                    owner_id=user.id,
                    status="disabled",
                    disabled_at=None,
                    system_instructions="x",
                ),
                Agent(
                    slug="deleted-no-ts",
                    name="Deleted Missing Timestamp",
                    scope="user",
                    owner_id=user.id,
                    status="deleted",
                    deleted_at=None,
                    system_instructions="x",
                ),
            ]
            for invalid in invalid_agents:
                session.add(invalid)
                with pytest.raises(IntegrityError):
                    session.commit()
                session.rollback()

            # Valid user agent creation & per-owner slug uniqueness + deleted slug reuse.
            a1 = Agent(
                slug=f"helper-{tag}",
                name="Helper One",
                scope="user",
                owner_id=user.id,
                system_instructions="Help concisely.",
                temperature=0.4,
                max_output_tokens=1024,
                top_p=0.9,
                metadata_json={"tier": "user", "nested": {"flags": ["safe"]}},
            )
            session.add(a1)
            session.commit()
            session.refresh(a1)
            created_agent_ids.append(a1.id)

            dup = Agent(
                slug=f"helper-{tag}",
                name="Duplicate Helper",
                scope="user",
                owner_id=user.id,
                system_instructions="Dup",
            )
            session.add(dup)
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Soft-delete a1 -> slug becomes reusable by owner; include_deleted=True stays safe.
            a1.status = "deleted"
            a1.deleted_at = datetime.now(tz=UTC)
            session.commit()

            a2 = Agent(
                slug=f"helper-{tag}",
                name="Helper Reborn",
                scope="user",
                owner_id=user.id,
                system_instructions="Reborn prompt.",
                max_output_tokens=4096,
            )
            session.add(a2)
            session.commit()
            session.refresh(a2)
            created_agent_ids.append(a2.id)

            repo = AgentRepository(session)
            assert repo.get_by_slug_for_owner(user.id, f"helper-{tag}", include_deleted=True) is a2

            # System partial unique indexes: slug uniqueness, deleted reuse, single default.
            sys_1 = Agent(
                slug=f"sys-temp-{tag}",
                name="System Temp One",
                scope="system",
                owner_id=None,
                is_default=False,
                system_instructions="Sys 1",
            )
            session.add(sys_1)
            session.commit()
            created_agent_ids.append(sys_1.id)

            sys_dup = Agent(
                slug=f"sys-temp-{tag}",
                name="System Temp Duplicate",
                scope="system",
                owner_id=None,
                is_default=False,
                system_instructions="Sys dup",
            )
            session.add(sys_dup)
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            sys_1.status = "deleted"
            sys_1.deleted_at = datetime.now(tz=UTC)
            session.commit()

            sys_2 = Agent(
                slug=f"sys-temp-{tag}",
                name="System Temp Reborn",
                scope="system",
                owner_id=None,
                is_default=False,
                system_instructions="Sys 2",
            )
            session.add(sys_2)
            session.commit()
            created_agent_ids.append(sys_2.id)
            assert (
                repo.get_by_slug_for_system(f"sys-temp-{tag}", include_deleted=True) is sys_2
            )

            # Enforce single default system agent partial unique index (uq_agents_single_default).
            ensure_builtin_agents(session)
            session.commit()
            second_default = Agent(
                slug=f"second-default-{tag}",
                name="Second Default",
                scope="system",
                owner_id=None,
                is_default=True,
                system_instructions="Illegal second default",
            )
            session.add(second_default)
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Policy snapshot works cleanly with live DB ORM projection.
            resolver = AgentPolicyResolver(
                Settings(
                    env="testing",
                    inference_provider="mock",
                    inference_max_output_tokens=1500,
                    inference_system_prompt="Server safety policy.",
                )
            )
            snapshot = resolver.resolve_execution_snapshot(AgentSpec.from_orm_model(a2))
            assert snapshot.generation_config.max_output_tokens == 1500
            assert snapshot.generation_config.system_instruction is not None
            assert snapshot.generation_config.system_instruction.startswith(
                "[Authoritative Server Policy]"
            )

            # Conversation NULL agent_id compatibility & ON DELETE SET NULL.
            legacy_convo = Conversation(owner_id=user.id, title="Null Agent Conversation")
            bound_convo = Conversation(
                owner_id=user.id,
                title="Bound Agent Conversation",
                agent_id=a2.id,
            )
            session.add_all([legacy_convo, bound_convo])
            session.commit()
            created_convo_ids.extend([legacy_convo.id, bound_convo.id])
            assert legacy_convo.agent_id is None
            assert bound_convo.agent_id == a2.id

            # FK RESTRICT on agents.owner_id prevents deleting user while user owns an agent.
            session.delete(user)
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            a2_reloaded = session.get(Agent, a2.id)
            assert a2_reloaded is not None
            session.delete(a2_reloaded)
            session.commit()
            created_agent_ids.remove(a2.id)
            session.refresh(bound_convo)
            assert bound_convo.agent_id is None
    finally:
        with Session(engine) as cleanup:
            if created_convo_ids:
                cleanup.execute(
                    text("DELETE FROM conversations WHERE id = ANY(:ids)"),
                    {"ids": created_convo_ids},
                )
            if created_agent_ids:
                cleanup.execute(
                    text("DELETE FROM agents WHERE id = ANY(:ids)"),
                    {"ids": created_agent_ids},
                )
            if created_user_ids:
                cleanup.execute(
                    text("DELETE FROM users WHERE id = ANY(:ids)"),
                    {"ids": created_user_ids},
                )
            cleanup.commit()
        manager.dispose()


def test_concurrent_builtin_agent_initialization_and_conflict_detection_on_postgres(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()
    rogue_id = uuid.uuid4()

    try:
        # Clear only the canonical system row before synchronized concurrency test.
        with Session(engine) as prep:
            prep.execute(
                text("UPDATE conversations SET agent_id = NULL WHERE agent_id = :aid"),
                {"aid": DEFAULT_GENERAL_ASSISTANT_ID},
            )
            prep.execute(
                text("DELETE FROM agents WHERE id = :aid OR (scope = 'system' AND slug = :slug)"),
                {"aid": DEFAULT_GENERAL_ASSISTANT_ID, "slug": DEFAULT_GENERAL_ASSISTANT_SLUG},
            )
            prep.commit()

        barrier = threading.Barrier(8)

        def _worker() -> BuiltinAgentInitResult:
            barrier.wait(timeout=10.0)
            with Session(engine) as session:
                res = ensure_builtin_agents(session)
                session.commit()
                return res

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: _worker(), range(8)))

        assert sum(len(item.inserted_ids) for item in results) == 1
        assert sum(len(item.existing_ids) for item in results) == 7
        assert all(item.default_agent_id == DEFAULT_GENERAL_ASSISTANT_ID for item in results)

        with Session(engine) as verify_session:
            row = verify_session.get(Agent, DEFAULT_GENERAL_ASSISTANT_ID)
            assert row is not None
            assert row.slug == DEFAULT_GENERAL_ASSISTANT_SLUG
            assert row.scope == "system"
            assert row.is_default is True

        # Verify conflict detection when canonical slug is occupied by wrong UUID on live Postgres.
        with Session(engine) as conflict_session:
            conflict_session.execute(
                text("DELETE FROM agents WHERE id = :aid"),
                {"aid": DEFAULT_GENERAL_ASSISTANT_ID},
            )
            conflict_session.add(
                Agent(
                    id=rogue_id,
                    slug=DEFAULT_GENERAL_ASSISTANT_SLUG,
                    name="Rogue PG Slug",
                    scope="system",
                    owner_id=None,
                    is_default=False,
                    status="active",
                    system_instructions="Rogue",
                )
            )
            conflict_session.commit()

            with pytest.raises(ConflictError) as exc_info:
                ensure_builtin_agents(conflict_session)
            assert exc_info.value.error_code == "builtin_agent_conflict"
            conflict_session.rollback()
    finally:
        with Session(engine) as restore:
            restore.execute(
                text("DELETE FROM agents WHERE id = :rid"),
                {"rid": rogue_id},
            )
            restore.commit()
        with Session(engine) as restore_builtin:
            ensure_builtin_agents(restore_builtin)
            restore_builtin.commit()
        manager.dispose()


def test_alembic_agents_migration_upgrade_downgrade_and_drift_on_postgres(
    live_postgres_settings: Settings,
) -> None:
    cfg = build_alembic_config()
    assert get_migration_heads(cfg) == (_CURRENT_AGENT_REVISION,)

    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()
    tag = uuid.uuid4().hex[:10]
    user_id = uuid.uuid4()
    convo_id = uuid.uuid4()
    downgraded = False

    try:
        # Insert a conversation row before downgrade to verify downgrade preserves existing data.
        with Session(engine) as session:
            session.add(
                User(id=user_id, email=f"mig30a-{tag}@example.com", display_name="Mig User")
            )
            session.flush()
            session.add(Conversation(id=convo_id, owner_id=user_id, title="Survives Downgrade"))
            session.commit()

        # Check zero drift at head.
        command.check(cfg)

        # Downgrade to pre-3.0a revision and verify agents table + conversations.agent_id removed.
        downgraded = True
        command.downgrade(cfg, _PREVIOUS_REVISION)
        with engine.connect() as conn:
            agents_exists: str | None = conn.execute(
                text("SELECT to_regclass('public.agents')")
            ).scalar_one()
            assert agents_exists is None
            agent_id_col = conn.execute(
                text(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'conversations'
                      AND column_name = 'agent_id'
                    """
                )
            ).scalar_one_or_none()
            assert agent_id_col is None
            surviving_title: str = conn.execute(
                text("SELECT title FROM conversations WHERE id = :cid"),
                {"cid": convo_id},
            ).scalar_one()
            assert surviving_title == "Survives Downgrade"

        # Re-upgrade cleanly to head and re-verify zero drift.
        command.upgrade(cfg, "head")
        downgraded = False
        command.check(cfg)
    finally:
        if downgraded:
            command.upgrade(cfg, "head")
        with Session(engine) as cleanup:
            cleanup.execute(text("DELETE FROM conversations WHERE id = :cid"), {"cid": convo_id})
            cleanup.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": user_id})
            cleanup.commit()
        manager.dispose()
