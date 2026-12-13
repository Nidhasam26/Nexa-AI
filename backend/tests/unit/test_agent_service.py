"""Unit tests for Phase 3.0c-1 AgentService, locking/version invariants, and boundaries."""

from __future__ import annotations

import ast
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as OrmSession

from nexa_ai.agents import (
    DEFAULT_GENERAL_ASSISTANT_ID,
    DEFAULT_GENERAL_ASSISTANT_SLUG,
    MODULE_STATUS,
    AgentPolicyResolver,
    AgentService,
    ensure_builtin_agents,
)
from nexa_ai.agents.services import _translate_integrity_error
from nexa_ai.communication import repositories as comm_repositories
from nexa_ai.communication import services as comm_services
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.exceptions import ConflictError, NotFoundError, ValidationError
from nexa_ai.core.orm import Base
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.security import UserService

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolate_nexa_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent ambient NEXA_* environment variables from leaking into unit tests."""
    for key in list(os.environ):
        if key.startswith("NEXA_"):
            monkeypatch.delenv(key, raising=False)


def _make_sqlite_db(tmp_path: Path, filename: str = "agent_service_unit.db") -> DatabaseManager:
    db_file = tmp_path / filename
    manager = DatabaseManager(f"sqlite+pysqlite:///{db_file.as_posix()}")
    engine = manager.get_engine()

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return manager


def _make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "env": "testing",
        "inference_provider": "mock",
        "inference_default_model": "nexa-mock-v1",
        "inference_allowed_models": "nexa-mock-pro",
        "inference_max_output_tokens": 1024,
        "agent_max_instructions_length": 1000,
        "agents_max_per_user": 2,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_communication_module_has_zero_imports_from_agents() -> None:
    assert MODULE_STATUS == "active"
    for module in (comm_services, comm_repositories):
        source = Path(module.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("nexa_ai.agents"), (
                        f"{module.__name__} must not import {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                assert not node.module.startswith("nexa_ai.agents"), (
                    f"{module.__name__} must not import from {node.module}"
                )


async def test_private_agent_crud_quota_versioning_and_soft_delete_slug_reuse(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db(tmp_path, "private_crud.db")
    user_service = UserService(db_manager=db_manager)
    service = AgentService(
        db_manager=db_manager,
        policy_resolver=AgentPolicyResolver(_make_settings(agents_max_per_user=2)),
    )

    try:
        owner = await user_service.create_user(email="owner@example.com", display_name="Owner")
        other = await user_service.create_user(email="other@example.com", display_name="Other")

        first = await service.create_private_agent(
            owner_id=owner.id,
            slug="code-helper",
            name="Code Helper",
            description="Reviews code carefully.",
            system_instructions="Be concise.",
            temperature=0.3,
            max_output_tokens=512,
        )
        assert first.scope == "user"
        assert first.version == 1
        assert first.model_override is None

        # Duplicate slug for same owner is rejected (409 agent_slug_conflict).
        with pytest.raises(ConflictError) as dup_exc:
            await service.create_private_agent(
                owner_id=owner.id,
                slug="code-helper",
                name="Duplicate",
                system_instructions="Duplicate",
            )
        assert dup_exc.value.error_code == "agent_slug_conflict"

        second = await service.create_private_agent(
            owner_id=owner.id,
            slug="second-helper",
            name="Second Helper",
            system_instructions="Help write tests.",
        )

        # Quota cap (2) blocks 3rd private agent creation (409 agent_quota_exceeded).
        with pytest.raises(ConflictError) as quota_exc:
            await service.create_private_agent(
                owner_id=owner.id,
                slug="third-helper",
                name="Third Helper",
                system_instructions="Over quota.",
            )
        assert quota_exc.value.error_code == "agent_quota_exceeded"

        # Invalid expected_version or empty patch rejected cleanly.
        for bad_ver in (0, -1, True):
            with pytest.raises(ValidationError):
                await service.update_private_agent(
                    agent_id=first.id,
                    owner_id=owner.id,
                    expected_version=bad_ver,
                    name="Valid Name",
                )
        with pytest.raises(ValidationError):
            await service.update_private_agent(
                agent_id=first.id,
                owner_id=owner.id,
                expected_version=1,
            )

        # Partial update preserves unset fields and clears explicit None sampling overrides.
        updated_res = await service.update_private_agent(
            agent_id=first.id,
            owner_id=owner.id,
            expected_version=1,
            name="Code Helper v2",
            temperature=None,
            status="disabled",
        )
        assert updated_res.config_changed is True
        assert updated_res.status_changed is True
        assert updated_res.previous_status == "active"
        assert updated_res.new_status == "disabled"
        updated = updated_res.agent
        assert updated.version == 2
        assert updated.name == "Code Helper v2"
        assert updated.temperature is None
        assert updated.max_output_tokens == 512
        assert updated.status == "disabled"
        assert updated.disabled_at is not None

        # Same-value update is an idempotent no-op (no version bump, preserves disabled_at).
        noop_res = await service.update_private_agent(
            agent_id=first.id,
            owner_id=owner.id,
            expected_version=2,
            name="Code Helper v2",
            temperature=None,
            status="disabled",
        )
        assert noop_res.config_changed is False
        assert noop_res.status_changed is False
        assert noop_res.agent.version == 2
        assert noop_res.agent.disabled_at is not None
        assert updated.disabled_at is not None
        assert noop_res.agent.disabled_at.replace(tzinfo=None) == updated.disabled_at.replace(
            tzinfo=None
        )
        persisted = service.get_agent(agent_id=first.id, actor_id=owner.id, is_admin=False)
        assert persisted.version == 2
        assert persisted.disabled_at == noop_res.agent.disabled_at

        # Invalid status transition is still rejected even when other fields match.
        with pytest.raises(ValidationError):
            await service.update_private_agent(
                agent_id=first.id,
                owner_id=owner.id,
                expected_version=2,
                name="Code Helper v2",
                status="deleted",
            )

        # Stale expected_version fails with 409 agent_version_conflict even for same-value fields.
        with pytest.raises(ConflictError) as stale_exc:
            await service.update_private_agent(
                agent_id=first.id,
                owner_id=owner.id,
                expected_version=1,
                name="Code Helper v2",
            )
        assert stale_exc.value.error_code == "agent_version_conflict"

        # Cross-owner access & get_bound_agents_map never expose another user's private agent.
        with pytest.raises(NotFoundError):
            service.get_agent(agent_id=first.id, actor_id=other.id, is_admin=True)
        assert service.get_bound_agents_map((first.id,), owner_id=other.id) == {}

        # Soft-deleting from 'disabled' state succeeds (clears disabled_at) and frees quota & slug.
        deleted = await service.delete_private_agent(agent_id=first.id, owner_id=owner.id)
        assert deleted.status == "deleted"
        assert deleted.deleted_at is not None
        assert deleted.disabled_at is None

        bound_map = service.get_bound_agents_map((first.id, second.id), owner_id=owner.id)
        assert bound_map[first.id].status == "deleted"
        assert bound_map[second.id].status == "active"

        recreated = await service.create_private_agent(
            owner_id=owner.id,
            slug="code-helper",
            name="Recreated Code Helper",
            system_instructions="Fresh v1.",
        )
        assert recreated.id != first.id
        assert recreated.version == 1
    finally:
        db_manager.dispose()


async def test_system_agent_lifecycle_builtin_protection_default_noop_and_integrity_translation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_manager = _make_sqlite_db(tmp_path, "system_lifecycle.db")
    service = AgentService(
        db_manager=db_manager,
        policy_resolver=AgentPolicyResolver(_make_settings()),
    )

    try:
        with create_unit_of_work(db_manager) as uow:
            ensure_builtin_agents(uow.session)
            uow.commit()

        # 1. Built-in agent cannot be deleted or have its slug changed or be disabled while default.
        with pytest.raises(ConflictError) as builtin_del_exc:
            await service.delete_system_agent(agent_id=DEFAULT_GENERAL_ASSISTANT_ID)
        assert builtin_del_exc.value.error_code == "builtin_agent_protected"

        with pytest.raises(ConflictError) as builtin_slug_exc:
            await service.update_system_agent(
                agent_id=DEFAULT_GENERAL_ASSISTANT_ID,
                expected_version=1,
                slug="renamed-general",
            )
        assert builtin_slug_exc.value.error_code == "builtin_agent_protected"

        with pytest.raises(ConflictError) as default_disable_exc:
            await service.update_system_agent(
                agent_id=DEFAULT_GENERAL_ASSISTANT_ID,
                expected_version=1,
                status="disabled",
            )
        assert default_disable_exc.value.error_code == "default_agent_protected"

        # 2. Promoting the already-default agent is an idempotent no-op (version unchanged).
        noop_res = await service.set_default_system_agent(
            agent_id=DEFAULT_GENERAL_ASSISTANT_ID,
            expected_version=1,
        )
        assert noop_res.changed is False
        assert noop_res.previous_default_agent_id is None
        assert noop_res.agent.version == 1
        assert noop_res.agent.is_default is True

        # Stale expected_version on already-default agent still raises 409.
        with pytest.raises(ConflictError) as stale_default_exc:
            await service.set_default_system_agent(
                agent_id=DEFAULT_GENERAL_ASSISTANT_ID,
                expected_version=99,
            )
        assert stale_default_exc.value.error_code == "agent_version_conflict"

        # 2b. update_system_agent no-op with same-value status or config does not bump version,
        #     while stale expected_version or invalid status protection still runs first.
        same_status_noop = await service.update_system_agent(
            agent_id=DEFAULT_GENERAL_ASSISTANT_ID,
            expected_version=1,
            status="active",
        )
        assert same_status_noop.config_changed is False
        assert same_status_noop.status_changed is False
        assert same_status_noop.agent.version == 1

        same_config_noop = await service.update_system_agent(
            agent_id=DEFAULT_GENERAL_ASSISTANT_ID,
            expected_version=1,
            slug=DEFAULT_GENERAL_ASSISTANT_SLUG,
            name="General Assistant",
        )
        assert same_config_noop.config_changed is False
        assert same_config_noop.status_changed is False
        assert same_config_noop.agent.version == 1

        # 3. Create non-default system agent with allowlisted model_override.
        specialist_res = await service.create_system_agent(
            slug="pro-analyst",
            name="Pro Analyst",
            description="Structured analyst.",
            system_instructions="Analyze thoroughly.",
            model_override="nexa-mock-pro",
            is_default=False,
        )
        specialist = specialist_res.agent
        assert specialist_res.previous_default_agent_id is None
        assert specialist.model_override == "nexa-mock-pro"
        assert specialist.version == 1

        # 4. Promote specialist to default -> clears general-assistant, bumps versions.
        promote_res = await service.set_default_system_agent(
            agent_id=specialist.id,
            expected_version=1,
        )
        assert promote_res.changed is True
        assert promote_res.previous_default_agent_id == DEFAULT_GENERAL_ASSISTANT_ID
        assert promote_res.agent.is_default is True
        assert promote_res.agent.version == 2

        old_default = service.get_agent(
            agent_id=DEFAULT_GENERAL_ASSISTANT_ID,
            actor_id=uuid.uuid4(),
            is_admin=True,
        )
        assert old_default.is_default is False
        assert old_default.version == 2
        assert old_default.slug == DEFAULT_GENERAL_ASSISTANT_SLUG

        # Disabled system agent cannot be promoted to default.
        # First restore general-assistant as default so specialist can be disabled.
        await service.set_default_system_agent(
            agent_id=DEFAULT_GENERAL_ASSISTANT_ID,
            expected_version=2,
        )
        status_res = await service.update_system_agent(
            agent_id=specialist.id,
            expected_version=3,
            status="disabled",
        )
        assert status_res.previous_status == "active"
        assert status_res.new_status == "disabled"
        assert status_res.status_changed is True
        assert status_res.config_changed is False

        with pytest.raises(ConflictError) as disabled_promote_exc:
            await service.set_default_system_agent(
                agent_id=specialist.id,
                expected_version=status_res.agent.version,
            )
        assert disabled_promote_exc.value.error_code == "agent_unavailable"

        # 5. Create system agent with is_default=True displaces current default cleanly.
        new_default_res = await service.create_system_agent(
            slug="replacement-default",
            name="Replacement Default",
            system_instructions="New default.",
            is_default=True,
        )
        assert new_default_res.previous_default_agent_id == DEFAULT_GENERAL_ASSISTANT_ID
        assert new_default_res.agent.is_default is True

        # Non-builtin, non-default system agent can be soft-deleted; default cannot.
        with pytest.raises(ConflictError) as del_default_exc:
            await service.delete_system_agent(agent_id=new_default_res.agent.id)
        assert del_default_exc.value.error_code == "default_agent_protected"

        deleted_sys = await service.delete_system_agent(agent_id=specialist.id)
        assert deleted_sys.status == "deleted"
        assert deleted_sys.disabled_at is None

        # 6. IntegrityError translation produces 409 ConflictError (never 500/503).
        class _FakeOrigError(Exception):
            pass

        fake_exc = IntegrityError(
            "INSERT INTO agents ...",
            {},
            _FakeOrigError(
                "duplicate key value violates unique constraint uq_agents_single_default"
            ),
        )

        def _raise_integrity(*_args: Any, **_kwargs: Any) -> None:
            raise fake_exc

        monkeypatch.setattr(OrmSession, "commit", _raise_integrity)
        with pytest.raises(ConflictError) as translated_exc:
            await service.set_default_system_agent(
                agent_id=DEFAULT_GENERAL_ASSISTANT_ID,
                expected_version=4,
            )
        assert translated_exc.value.error_code == "default_agent_conflict"

        # 7. Precise _translate_integrity_error matching never falls back to SQL statement text.
        no_orig_exc = IntegrityError(
            "INSERT INTO agents (slug, is_default) VALUES (:slug, :is_default)",
            {},
            None,  # type: ignore[arg-type]
        )
        assert _translate_integrity_error(no_orig_exc).error_code == "agent_conflict"

        check_slug_exc = IntegrityError(
            "UPDATE agents SET slug = :slug",
            {},
            _FakeOrigError("CHECK constraint failed: ck_agents_slug_format_portable"),
        )
        assert _translate_integrity_error(check_slug_exc).error_code == "agent_conflict"

        owner_slug_exc = IntegrityError(
            "INSERT INTO agents ...",
            {},
            _FakeOrigError(
                "duplicate key value violates unique constraint uq_agents_owner_active_slug"
            ),
        )
        assert _translate_integrity_error(owner_slug_exc).error_code == "agent_slug_conflict"
    finally:
        db_manager.dispose()
