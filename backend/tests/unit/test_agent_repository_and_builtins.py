"""SQLite-backed unit tests for ``Agent`` ORM constraints, ``AgentRepository``, and builtins."""

from __future__ import annotations

import subprocess
import sys
import uuid
from collections.abc import Generator
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nexa_ai.agents import (
    DEFAULT_GENERAL_ASSISTANT_ID,
    DEFAULT_GENERAL_ASSISTANT_SLUG,
    Agent,
    AgentRepository,
    ensure_builtin_agents,
)
from nexa_ai.communication.models import Conversation
from nexa_ai.core.exceptions import ConflictError, ValidationError
from nexa_ai.core.models import discover_models
from nexa_ai.core.orm import Base
from nexa_ai.core.repository import PageRequest
from nexa_ai.security.models import User

pytestmark = pytest.mark.unit


@pytest.fixture
def db_engine() -> Generator[Engine, None, None]:
    discover_models()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection: object, _record: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def _create_user(session: Session, suffix: str) -> User:
    user = User(email=f"user-{suffix}@example.com", display_name=f"User {suffix}")
    session.add(user)
    session.flush()
    return user


def test_isolated_metadata_create_all_without_discover_models() -> None:
    """Reproduces isolated import of communication+security models followed by create_all."""
    script = (
        "from sqlalchemy import create_engine\n"
        "from nexa_ai.core.orm import Base\n"
        "import nexa_ai.security.models\n"
        "import nexa_ai.communication.models\n"
        "engine = create_engine('sqlite+pysqlite:///:memory:', future=True)\n"
        "Base.metadata.create_all(engine)\n"
        "assert 'agents' in Base.metadata.tables\n"
        "assert 'conversations' in Base.metadata.tables\n"
        "engine.dispose()\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Isolated create_all failed: {proc.stderr}"


def test_ensure_builtin_agents_idempotency_stale_identity_and_transaction_ownership(
    db_engine: Engine,
) -> None:
    # 1. Transaction ownership: rollback after ensure_builtin_agents leaves zero rows.
    with Session(db_engine) as session:
        result = ensure_builtin_agents(session)
        assert result.inserted_ids == (DEFAULT_GENERAL_ASSISTANT_ID,)
        assert result.existing_ids == ()
        assert result.default_agent_id == DEFAULT_GENERAL_ASSISTANT_ID
        session.rollback()

    with Session(db_engine) as session:
        assert AgentRepository(session).get_by_id(DEFAULT_GENERAL_ASSISTANT_ID) is None

        # 2. Caller commits; subsequent call is idempotent and preserves customizations.
        first = ensure_builtin_agents(session)
        assert first.inserted_ids == (DEFAULT_GENERAL_ASSISTANT_ID,)
        session.commit()

        repo = AgentRepository(session)
        builtin = repo.get_by_id(DEFAULT_GENERAL_ASSISTANT_ID)
        assert builtin is not None
        builtin.description = "Admin tuned description"
        builtin.version = 2
        session.commit()

        second = ensure_builtin_agents(session)
        assert second.inserted_ids == ()
        assert second.existing_ids == (DEFAULT_GENERAL_ASSISTANT_ID,)
        assert second.default_agent_id == DEFAULT_GENERAL_ASSISTANT_ID
        session.commit()

        reloaded = repo.get_by_id(DEFAULT_GENERAL_ASSISTANT_ID)
        assert reloaded is not None
        assert reloaded.description == "Admin tuned description"
        assert reloaded.version == 2

    # 3. Identity-map staleness: canonical row preloaded in session, then tampered out-of-band.
    with Session(db_engine) as stale_session:
        cached = stale_session.get(Agent, DEFAULT_GENERAL_ASSISTANT_ID)
        assert cached is not None
        assert cached.slug == DEFAULT_GENERAL_ASSISTANT_SLUG
        stale_session.execute(
            text("UPDATE agents SET slug = 'tampered-out-of-band' WHERE id = :aid"),
            {"aid": str(DEFAULT_GENERAL_ASSISTANT_ID).replace("-", "")},
        )
        with pytest.raises(ConflictError) as exc_info:
            ensure_builtin_agents(stale_session)
        assert exc_info.value.error_code == "builtin_agent_conflict"
        stale_session.rollback()


def test_ensure_builtin_agents_conflict_and_default_reassignment_scenarios(
    db_engine: Engine,
) -> None:
    # Case A: Pre-existing non-canonical system agent holds slug="general-assistant".
    with Session(db_engine) as session:
        rogue = Agent(
            id=uuid.uuid4(),
            slug=DEFAULT_GENERAL_ASSISTANT_SLUG,
            name="Rogue Default Slug",
            scope="system",
            owner_id=None,
            is_default=False,
            status="active",
            system_instructions="Rogue",
        )
        session.add(rogue)
        session.commit()

        with pytest.raises(ConflictError) as exc_info:
            ensure_builtin_agents(session)
        assert exc_info.value.error_code == "builtin_agent_conflict"
        session.rollback()

    # Case B: Pre-existing non-canonical system agent already holds is_default=True.
    with Session(db_engine) as session:
        for row in session.query(Agent).all():
            session.delete(row)
        session.commit()

        other_default = Agent(
            id=uuid.uuid4(),
            slug="custom-default-before-init",
            name="Other Default",
            scope="system",
            owner_id=None,
            is_default=True,
            status="active",
            system_instructions="Other",
        )
        session.add(other_default)
        session.commit()

        with pytest.raises(ConflictError) as exc_info:
            ensure_builtin_agents(session)
        assert exc_info.value.error_code == "builtin_agent_conflict"
        session.rollback()

    # Case C: Canonical ID exists with wrong slug.
    with Session(db_engine) as session:
        for row in session.query(Agent).all():
            session.delete(row)
        session.commit()

        tampered = Agent(
            id=DEFAULT_GENERAL_ASSISTANT_ID,
            slug="wrong-slug",
            name="Tampered",
            scope="system",
            owner_id=None,
            is_default=True,
            status="active",
            system_instructions="Tampered",
        )
        session.add(tampered)
        session.commit()

        with pytest.raises(ConflictError) as exc_info:
            ensure_builtin_agents(session)
        assert exc_info.value.error_code == "builtin_agent_conflict"
        session.rollback()

    # Case D: Soft-deleted canonical general-assistant fails initialization.
    with Session(db_engine) as session:
        for row in session.query(Agent).all():
            session.delete(row)
        session.commit()

        deleted_canonical = Agent(
            id=DEFAULT_GENERAL_ASSISTANT_ID,
            slug=DEFAULT_GENERAL_ASSISTANT_SLUG,
            name="Deleted Canonical",
            scope="system",
            owner_id=None,
            is_default=False,
            status="deleted",
            deleted_at=datetime.now(tz=UTC),
            system_instructions="Deleted",
        )
        session.add(deleted_canonical)
        session.commit()

        with pytest.raises(ConflictError) as exc_info:
            ensure_builtin_agents(session)
        assert exc_info.value.error_code == "builtin_agent_conflict"
        session.rollback()

    # Case E: Disabled canonical general-assistant without replacement default fails.
    with Session(db_engine) as session:
        for row in session.query(Agent).all():
            session.delete(row)
        session.commit()

        disabled_canonical = Agent(
            id=DEFAULT_GENERAL_ASSISTANT_ID,
            slug=DEFAULT_GENERAL_ASSISTANT_SLUG,
            name="Disabled Canonical",
            scope="system",
            owner_id=None,
            is_default=False,
            status="disabled",
            disabled_at=datetime.now(tz=UTC),
            system_instructions="Disabled",
        )
        session.add(disabled_canonical)
        session.commit()

        with pytest.raises(ConflictError) as exc_info:
            ensure_builtin_agents(session)
        assert exc_info.value.error_code == "builtin_agent_conflict"
        session.rollback()

    # Case F: Admin reassigns is_default=True to another active system agent
    # (both when general-assistant stays active non-default and when disabled).
    with Session(db_engine) as session:
        for row in session.query(Agent).all():
            session.delete(row)
        session.commit()

        ensure_builtin_agents(session)
        session.commit()

        repo = AgentRepository(session)
        canonical = repo.get_by_id_fresh(DEFAULT_GENERAL_ASSISTANT_ID)
        assert canonical is not None
        canonical.is_default = False
        session.flush()

        replacement = Agent(
            id=uuid.uuid4(),
            slug="enterprise-default",
            name="Enterprise Default",
            scope="system",
            owner_id=None,
            is_default=True,
            status="active",
            system_instructions="Enterprise policy",
        )
        session.add(replacement)
        session.commit()

        reassigned_res = ensure_builtin_agents(session)
        assert reassigned_res.inserted_ids == ()
        assert reassigned_res.existing_ids == (DEFAULT_GENERAL_ASSISTANT_ID,)
        assert reassigned_res.default_agent_id == replacement.id

        # Disabling canonical while replacement stays default also succeeds cleanly.
        canonical.status = "disabled"
        canonical.disabled_at = datetime.now(tz=UTC)
        session.commit()
        disabled_canonical_res = ensure_builtin_agents(session)
        assert disabled_canonical_res.default_agent_id == replacement.id


def test_agent_repository_scoping_slug_reuse_admin_visibility_and_conversation_fk(
    db_engine: Engine,
) -> None:
    with Session(db_engine) as session:
        ensure_builtin_agents(session)
        owner_a = _create_user(session, "a")
        owner_b = _create_user(session, "b")
        admin_user = User(
            email="admin-agents@example.com",
            display_name="Admin User",
            role="admin",
        )
        session.add(admin_user)
        session.flush()

        repo = AgentRepository(session)
        agent_a1 = Agent(
            slug="coder",
            name="Coder",
            scope="user",
            owner_id=owner_a.id,
            status="active",
            system_instructions="Write clean code.",
        )
        agent_a2 = Agent(
            slug="paused",
            name="Paused Agent",
            scope="user",
            owner_id=owner_a.id,
            status="disabled",
            disabled_at=datetime.now(tz=UTC),
            system_instructions="Paused.",
        )
        agent_a_deleted_1 = Agent(
            slug="coder",
            name="Deleted Coder 1",
            scope="user",
            owner_id=owner_a.id,
            status="deleted",
            deleted_at=datetime.now(tz=UTC),
            system_instructions="Deleted 1.",
        )
        older_ts = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        newer_ts = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
        agent_a_deleted_2 = Agent(
            slug="retired",
            name="Deleted Retired 1",
            scope="user",
            owner_id=owner_a.id,
            status="deleted",
            created_at=older_ts,
            updated_at=older_ts,
            deleted_at=older_ts,
            system_instructions="Retired 1.",
        )
        agent_a_deleted_3 = Agent(
            slug="retired",
            name="Deleted Retired 2",
            scope="user",
            owner_id=owner_a.id,
            status="deleted",
            created_at=newer_ts,
            updated_at=newer_ts,
            deleted_at=newer_ts,
            system_instructions="Retired 2.",
        )
        agent_b1 = Agent(
            slug="coder",
            name="Owner B Coder",
            scope="user",
            owner_id=owner_b.id,
            status="active",
            system_instructions="Owner B prompt.",
        )
        disabled_system = Agent(
            slug="beta-system",
            name="Beta System",
            scope="system",
            owner_id=None,
            is_default=False,
            status="disabled",
            disabled_at=datetime.now(tz=UTC),
            system_instructions="Internal beta.",
        )
        deleted_system_1 = Agent(
            slug="legacy-system",
            name="Legacy System 1",
            scope="system",
            owner_id=None,
            is_default=False,
            status="deleted",
            created_at=older_ts,
            updated_at=older_ts,
            deleted_at=older_ts,
            system_instructions="Legacy 1.",
        )
        deleted_system_2 = Agent(
            slug="legacy-system",
            name="Legacy System 2",
            scope="system",
            owner_id=None,
            is_default=False,
            status="deleted",
            created_at=newer_ts,
            updated_at=newer_ts,
            deleted_at=newer_ts,
            system_instructions="Legacy 2.",
        )
        repo.add_all(
            (
                agent_a1,
                agent_a2,
                agent_a_deleted_1,
                agent_a_deleted_2,
                agent_a_deleted_3,
                agent_b1,
                disabled_system,
                deleted_system_1,
                deleted_system_2,
            ),
            flush=True,
        )

        # Slug lookups with include_deleted=True never raise MultipleResultsFound after reuse
        # and deterministically select non-deleted rows first, then the most recently deleted row.
        owner_reused = repo.get_by_slug_for_owner(owner_a.id, "coder", include_deleted=True)
        assert owner_reused is agent_a1
        assert repo.get_by_slug_for_owner(owner_a.id, "retired", include_deleted=False) is None
        assert (
            repo.get_by_slug_for_owner(owner_a.id, "retired", include_deleted=True)
            is agent_a_deleted_3
        )
        assert repo.get_by_slug_for_system("legacy-system", include_deleted=False) is None
        assert (
            repo.get_by_slug_for_system("legacy-system", include_deleted=True)
            is deleted_system_2
        )

        # Owner isolation & anti-enumeration (even admin cannot view another user's private agent).
        assert repo.get_accessible_by_id(agent_b1.id, actor_id=owner_a.id) is None
        assert (
            repo.get_accessible_by_id(
                agent_b1.id,
                actor_id=admin_user.id,
                is_admin=True,
                include_disabled=True,
            )
            is None
        )
        assert repo.get_for_owner(agent_b1.id, owner_a.id) is None
        assert repo.get_accessible_by_id(agent_a1.id, actor_id=owner_a.id) is agent_a1
        assert repo.get_accessible_by_id(agent_a2.id, actor_id=owner_a.id) is None
        assert (
            repo.get_accessible_by_id(
                agent_a2.id,
                actor_id=owner_a.id,
                include_disabled=True,
            )
            is agent_a2
        )

        # System agent visibility: disabled system agent hidden from non-admins, visible to admins.
        assert (
            repo.get_accessible_by_id(
                disabled_system.id,
                actor_id=owner_a.id,
                is_admin=False,
                include_disabled=True,
            )
            is None
        )
        assert (
            repo.get_accessible_by_id(
                disabled_system.id,
                actor_id=admin_user.id,
                is_admin=True,
                include_disabled=False,
            )
            is None
        )
        assert (
            repo.get_accessible_by_id(
                disabled_system.id,
                actor_id=admin_user.id,
                is_admin=True,
                include_disabled=True,
            )
            is disabled_system
        )

        # Quota count excludes deleted records.
        assert repo.count_for_owner(owner_a.id) == 2
        assert repo.count_for_owner(owner_a.id, include_deleted=True) == 5

        # Deterministic listing, pagination, scope/status filtering, and admin visibility.
        page_1 = repo.list_accessible(owner_a.id, page=PageRequest(limit=2, offset=0))
        page_2 = repo.list_accessible(owner_a.id, page=PageRequest(limit=2, offset=2))
        assert page_1.total == 3
        assert page_1.has_more is True
        assert page_2.has_more is False
        all_owner_a_ids = [item.id for item in (*page_1.items, *page_2.items)]
        assert all_owner_a_ids[0] == DEFAULT_GENERAL_ASSISTANT_ID
        assert set(all_owner_a_ids) == {DEFAULT_GENERAL_ASSISTANT_ID, agent_a1.id, agent_a2.id}

        # Scope & status filters.
        assert {
            a.id for a in repo.list_accessible(owner_a.id, scope="user").items
        } == {agent_a1.id, agent_a2.id}
        assert {
            a.id for a in repo.list_accessible(owner_a.id, status="active").items
        } == {DEFAULT_GENERAL_ASSISTANT_ID, agent_a1.id}
        assert {
            a.id for a in repo.list_accessible(owner_a.id, scope="system", status="disabled").items
        } == set()
        assert {
            a.id
            for a in repo.list_accessible(
                admin_user.id,
                scope="system",
                status="disabled",
                is_admin=True,
            ).items
        } == {disabled_system.id}
        assert {
            a.id for a in repo.list_accessible(admin_user.id, is_admin=True).items
        } == {DEFAULT_GENERAL_ASSISTANT_ID, disabled_system.id}

        # Fail closed on invalid scope/status filters.
        with pytest.raises(ValidationError):
            repo.list_accessible(owner_a.id, scope="admin")  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            repo.list_accessible(owner_a.id, status="deleted")
        with pytest.raises(ValidationError):
            repo.list_accessible(owner_a.id, status="bogus")  # type: ignore[arg-type]

        # Conversation backward compatibility: NULL agent_id and valid FK agent_id.
        legacy_convo = Conversation(owner_id=owner_a.id, title="Legacy Unbound")
        bound_convo = Conversation(
            owner_id=owner_a.id,
            title="Agent Bound",
            agent_id=agent_a1.id,
        )
        session.add_all([legacy_convo, bound_convo])
        session.commit()

        assert legacy_convo.agent_id is None
        assert bound_convo.agent_id == agent_a1.id


def test_agent_sqlite_check_constraints_reject_invalid_states(db_engine: Engine) -> None:
    with Session(db_engine) as session:
        owner = _create_user(session, "constraints")
        session.commit()

        invalid_rows = [
            Agent(
                slug="Upper",
                name="Bad Slug",
                scope="user",
                owner_id=owner.id,
                system_instructions="",
            ),
            Agent(
                slug="double--dash",
                name="Bad Slug",
                scope="user",
                owner_id=owner.id,
                system_instructions="",
            ),
            Agent(
                slug="untrimmed-name",
                name="  Untrimmed Name  ",
                scope="user",
                owner_id=owner.id,
                system_instructions="",
            ),
            Agent(
                slug="user-model-override",
                name="No Model Override",
                scope="user",
                owner_id=owner.id,
                model_override="gemini-2.5-pro",
                system_instructions="",
            ),
            Agent(
                slug="system-untrimmed-model",
                name="Untrimmed Model",
                scope="system",
                owner_id=None,
                model_override="  gemini-2.5-pro  ",
                system_instructions="",
            ),
            Agent(
                slug="system-with-owner",
                name="Bad Scope Owner",
                scope="system",
                owner_id=owner.id,
                system_instructions="",
            ),
            Agent(
                slug="user-default",
                name="Bad Default",
                scope="user",
                owner_id=owner.id,
                is_default=True,
                system_instructions="",
            ),
        ]
        for bad_agent in invalid_rows:
            session.add(bad_agent)
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
