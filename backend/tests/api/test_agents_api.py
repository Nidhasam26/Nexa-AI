"""End-to-end FastAPI API tests for Phase 3.0c-1 Agent endpoints & conversation binding."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import event

from nexa_ai.agents import DEFAULT_GENERAL_ASSISTANT_ID, Agent, AgentService
from nexa_ai.core.config import Settings
from nexa_ai.core.orm import Base
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.inference import InferenceRequest, MockInferenceProvider
from nexa_ai.main import create_app
from nexa_ai.security import SecurityAuditEvent, User

pytestmark = pytest.mark.api

_TEST_PW = "Phase30c1-Strong-Pass-2026!"


@pytest.fixture(autouse=True)
def _isolate_nexa_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent ambient NEXA_* environment variables from leaking into API tests."""
    for key in list(os.environ):
        if key.startswith("NEXA_"):
            monkeypatch.delenv(key, raising=False)


def _sqlite_url(tmp_path: Path, name: str) -> str:
    return f"sqlite+pysqlite:///{(tmp_path / name).as_posix()}"


def _make_settings(db_url: str, **overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "app_name": "Nexa-AI-Agents-API-Test",
        "env": "testing",
        "secret_key": SecretStr(secrets.token_urlsafe(48)),
        "database_url": SecretStr(db_url),
        "cors_origins": "http://localhost:3000",
        "allowed_hosts": "testserver",
        "log_format": "json",
        "log_level": "INFO",
        "inference_provider": "mock",
        "inference_default_model": "nexa-mock-v1",
        "inference_allowed_models": "nexa-mock-pro",
        "inference_max_output_tokens": 1024,
        "inference_system_prompt": "SECRET_BASELINE_PROMPT_DO_NOT_LEAK",
        "agents_max_per_user": 2,
        "rate_limit_agents_requests": 50,
        "rate_limit_agents_window_seconds": 60,
    }
    defaults.update(overrides)
    return Settings(**defaults)


@asynccontextmanager
async def _open_test_app(
    tmp_path: Path,
    db_name: str = "agents_api.db",
    **setting_overrides: Any,
) -> Any:
    db_url = _sqlite_url(tmp_path, db_name)
    settings = _make_settings(db_url, **setting_overrides)
    app = create_app(settings=settings)
    engine = app.state.db_manager.get_engine()

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            yield app, client


async def _register_user(
    client: httpx.AsyncClient,
    *,
    email: str,
    display_name: str,
) -> tuple[str, dict[str, str]]:
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "display_name": display_name, "password": _TEST_PW},
    )
    assert resp.status_code == 201
    body = resp.json()
    return body["user"]["id"], {"Authorization": f"Bearer {body['access_token']}"}


def _promote_to_admin(app: Any, user_id: str) -> None:
    with create_unit_of_work(app.state.db_manager) as uow:
        user = uow.session.get(User, uuid.UUID(user_id))
        assert user is not None
        user.role = "admin"
        uow.commit()


async def test_private_agent_api_auth_isolation_validation_quota_and_audits(
    tmp_path: Path,
) -> None:
    async with _open_test_app(tmp_path, "private_api.db") as (app, client):
        recorded_audits: list[SecurityAuditEvent] = []

        async def _capture_audit(ev: SecurityAuditEvent) -> None:
            recorded_audits.append(ev)

        app.state.event_dispatcher.subscribe(SecurityAuditEvent, _capture_audit)

        # Unauthenticated requests fail cleanly (401).
        unauth_list = await client.get("/api/v1/agents")
        assert unauth_list.status_code == 401
        unauth_create = await client.post(
            "/api/v1/agents",
            json={"slug": "no-auth", "name": "No Auth", "system_instructions": "Hi"},
        )
        assert unauth_create.status_code == 401

        alice_id, alice_headers = await _register_user(
            client, email="alice@example.com", display_name="Alice"
        )
        _bob_id, bob_headers = await _register_user(
            client, email="bob@example.com", display_name="Bob"
        )

        # Non-admin cannot reach any admin /agents/system* endpoint (403).
        for method, path, body in (
            ("GET", "/api/v1/agents/system/options", None),
            (
                "POST",
                "/api/v1/agents/system",
                {"slug": "blocked-sys", "name": "Blocked", "system_instructions": "Sys"},
            ),
            (
                "PATCH",
                f"/api/v1/agents/system/{DEFAULT_GENERAL_ASSISTANT_ID}",
                {"expected_version": 1, "name": "Hacked"},
            ),
            (
                "POST",
                f"/api/v1/agents/system/{DEFAULT_GENERAL_ASSISTANT_ID}/set-default",
                {"expected_version": 1},
            ),
            ("DELETE", f"/api/v1/agents/system/{DEFAULT_GENERAL_ASSISTANT_ID}", None),
        ):
            r = await client.request(method, path, json=body, headers=alice_headers)
            assert r.status_code == 403

        # Private agent creation forbids model_override, scope, is_default, owner_id -> 422.
        for extra_field in (
            {"model_override": "nexa-mock-pro"},
            {"scope": "system"},
            {"is_default": True},
            {"owner_id": alice_id},
        ):
            bad_create = await client.post(
                "/api/v1/agents",
                json={
                    "slug": "bad-priv",
                    "name": "Bad Priv",
                    "system_instructions": "Hi",
                    **extra_field,
                },
                headers=alice_headers,
            )
            assert bad_create.status_code == 422

        recorded_audits.clear()

        # Valid private creation succeeds (201) and emits agent.created post-commit.
        create_1 = await client.post(
            "/api/v1/agents",
            json={
                "slug": "alice-writer",
                "name": "Alice Writer",
                "description": "Drafts concise docs.",
                "system_instructions": "Write clearly.",
                "temperature": 0.4,
                "max_output_tokens": 512,
                "metadata": {"team": "docs"},
            },
            headers=alice_headers,
        )
        assert create_1.status_code == 201
        agent_1 = create_1.json()
        assert agent_1["scope"] == "user"
        assert agent_1["owner_id"] == alice_id
        assert agent_1["version"] == 1
        assert agent_1["model_override"] is None
        assert agent_1["is_builtin"] is False
        assert "SECRET_BASELINE_PROMPT_DO_NOT_LEAK" not in json.dumps(agent_1)
        assert any(
            e.action == "agent.created" and e.outcome == "success" for e in recorded_audits
        )

        # Duplicate slug fails (409) without emitting any success audit event.
        audits_before_dup = len(recorded_audits)
        dup_create = await client.post(
            "/api/v1/agents",
            json={
                "slug": "alice-writer",
                "name": "Duplicate Writer",
                "system_instructions": "Duplicate.",
            },
            headers=alice_headers,
        )
        assert dup_create.status_code == 409
        assert dup_create.json()["error"]["code"] == "agent_slug_conflict"
        assert all(e.outcome != "success" for e in recorded_audits[audits_before_dup:])

        # Create 2nd private agent (reaches quota=2), then 3rd fails with 409 agent_quota_exceeded.
        create_2 = await client.post(
            "/api/v1/agents",
            json={
                "slug": "alice-coder",
                "name": "Alice Coder",
                "system_instructions": "Review Python.",
            },
            headers=alice_headers,
        )
        assert create_2.status_code == 201
        agent_2 = create_2.json()

        audits_before_quota = len(recorded_audits)
        create_3 = await client.post(
            "/api/v1/agents",
            json={
                "slug": "alice-over-quota",
                "name": "Over Quota",
                "system_instructions": "Should fail.",
            },
            headers=alice_headers,
        )
        assert create_3.status_code == 409
        assert create_3.json()["error"]["code"] == "agent_quota_exceeded"
        assert any(
            e.action == "agent.created"
            and e.outcome == "denied"
            and e.reason == "agent_quota_exceeded"
            for e in recorded_audits[audits_before_quota:]
        )
        assert all(e.outcome != "success" for e in recorded_audits[audits_before_quota:])

        # Mandatory expected_version & immutable slug enforcement on PATCH.
        missing_ver = await client.patch(
            f"/api/v1/agents/{agent_1['id']}",
            json={"name": "Missing Version"},
            headers=alice_headers,
        )
        assert missing_ver.status_code == 422

        bool_ver = await client.patch(
            f"/api/v1/agents/{agent_1['id']}",
            json={"expected_version": True, "name": "Bool Version"},
            headers=alice_headers,
        )
        assert bool_ver.status_code == 422

        slug_edit = await client.patch(
            f"/api/v1/agents/{agent_1['id']}",
            json={"expected_version": 1, "slug": "renamed-slug"},
            headers=alice_headers,
        )
        assert slug_edit.status_code == 422

        # Cross-user isolation (Bob gets 404 on GET/PATCH/DELETE and cannot list Alice's agents).
        for method, path, payload in (
            ("GET", f"/api/v1/agents/{agent_1['id']}", None),
            (
                "PATCH",
                f"/api/v1/agents/{agent_1['id']}",
                {"expected_version": 1, "name": "Bob Hack"},
            ),
            ("DELETE", f"/api/v1/agents/{agent_1['id']}", None),
        ):
            r = await client.request(method, path, json=payload, headers=bob_headers)
            assert r.status_code == 404

        bob_list = await client.get("/api/v1/agents", headers=bob_headers)
        assert bob_list.status_code == 200
        bob_ids = {item["id"] for item in bob_list.json()["items"]}
        assert str(DEFAULT_GENERAL_ASSISTANT_ID) in bob_ids
        assert agent_1["id"] not in bob_ids

        # Alice updates agent_1 -> version=2; stale version=1 returns 409 agent_version_conflict.
        patch_ok = await client.patch(
            f"/api/v1/agents/{agent_1['id']}",
            json={"expected_version": 1, "name": "Alice Writer v2", "temperature": None},
            headers=alice_headers,
        )
        assert patch_ok.status_code == 200
        assert patch_ok.json()["version"] == 2
        assert patch_ok.json()["temperature"] is None

        # Same-value PATCH is an idempotent no-op: keeps version=2 and emits no agent.updated.
        audits_before_noop = len(recorded_audits)
        noop_patch = await client.patch(
            f"/api/v1/agents/{agent_1['id']}",
            json={
                "expected_version": 2,
                "name": "Alice Writer v2",
                "temperature": None,
                "status": "active",
            },
            headers=alice_headers,
        )
        assert noop_patch.status_code == 200
        assert noop_patch.json()["version"] == 2
        assert noop_patch.json()["temperature"] is None
        assert all(
            e.action != "agent.updated" for e in recorded_audits[audits_before_noop:]
        )

        # Stale expected_version with same-value fields still returns 409 agent_version_conflict.
        stale_noop_patch = await client.patch(
            f"/api/v1/agents/{agent_1['id']}",
            json={"expected_version": 1, "name": "Alice Writer v2"},
            headers=alice_headers,
        )
        assert stale_noop_patch.status_code == 409
        assert stale_noop_patch.json()["error"]["code"] == "agent_version_conflict"

        stale_patch = await client.patch(
            f"/api/v1/agents/{agent_1['id']}",
            json={"expected_version": 1, "name": "Stale"},
            headers=alice_headers,
        )
        assert stale_patch.status_code == 409
        assert stale_patch.json()["error"]["code"] == "agent_version_conflict"

        # Soft delete frees quota cleanly and removes from GET /agents.
        del_resp = await client.delete(f"/api/v1/agents/{agent_2['id']}", headers=alice_headers)
        assert del_resp.status_code == 204
        assert (
            await client.get(f"/api/v1/agents/{agent_2['id']}", headers=alice_headers)
        ).status_code == 404

        # M-3 & empty/null PATCH checks on private create/update endpoints:
        # Strict validation rejects booleans/strings for temperature/top_p and invalid nulls.
        for invalid_payload in (
            {"slug": "bad-bool-temp", "name": "Bad", "temperature": True},
            {"slug": "bad-bool-temp2", "name": "Bad", "temperature": False},
            {"slug": "bad-str-temp", "name": "Bad", "temperature": "0.5"},
            {"slug": "bad-bool-topp", "name": "Bad", "top_p": True},
            {"slug": "bad-str-topp", "name": "Bad", "top_p": "0.9"},
        ):
            r_bad = await client.post("/api/v1/agents", json=invalid_payload, headers=alice_headers)
            assert r_bad.status_code == 422

        for bad_patch in (
            {"expected_version": 2},
            {"expected_version": 2, "name": None},
            {"expected_version": 2, "system_instructions": None},
            {"expected_version": 2, "status": None},
            {"expected_version": 2, "temperature": True},
            {"expected_version": 2, "top_p": "0.5"},
        ):
            r_patch_bad = await client.patch(
                f"/api/v1/agents/{agent_1['id']}",
                json=bad_patch,
                headers=alice_headers,
            )
            assert r_patch_bad.status_code == 422

        # Valid JSON int sampling params (temperature=0, top_p=1) accepted and normalized.
        ok_int_priv = await client.post(
            "/api/v1/agents",
            json={
                "slug": "alice-int-params",
                "name": "Alice Int Params",
                "system_instructions": "Help.",
                "temperature": 0,
                "top_p": 1,
            },
            headers=alice_headers,
        )
        assert ok_int_priv.status_code == 201
        assert ok_int_priv.json()["temperature"] == 0.0
        assert ok_int_priv.json()["top_p"] == 1.0

        # L-1: GET /api/v1/agents?status=deleted fails with 422 and OpenAPI restricts enum.
        deleted_filter_resp = await client.get(
            "/api/v1/agents?status=deleted",
            headers=alice_headers,
        )
        assert deleted_filter_resp.status_code == 422
        openapi_doc = app.openapi()
        list_params = openapi_doc["paths"]["/api/v1/agents"]["get"]["parameters"]
        status_param = next(p for p in list_params if p["name"] == "status")
        status_schema = status_param["schema"]
        enum_values: list[str] = []
        for branch in status_schema.get("anyOf", []):
            if "enum" in branch:
                enum_values.extend(branch["enum"])
        assert enum_values == ["active", "disabled"]


async def test_system_agent_admin_rbac_status_audit_and_default_noop(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with _open_test_app(tmp_path, "system_api.db") as (app, client):
        audits: list[SecurityAuditEvent] = []

        async def _capture_sys_audit(ev: SecurityAuditEvent) -> None:
            audits.append(ev)

        app.state.event_dispatcher.subscribe(SecurityAuditEvent, _capture_sys_audit)

        admin_id, admin_headers = await _register_user(
            client, email="admin@example.com", display_name="Admin User"
        )
        _promote_to_admin(app, admin_id)
        _user_id, user_headers = await _register_user(
            client, email="normal@example.com", display_name="Normal User"
        )

        capsys.readouterr()  # Clear registration logs

        # 1. GET /agents/system/options exposes sanitized allowlist without secrets.
        opts_resp = await client.get("/api/v1/agents/system/options", headers=admin_headers)
        assert opts_resp.status_code == 200
        opts = opts_resp.json()
        assert opts["default_model"] == "nexa-mock-v1"
        assert opts["allowed_models"] == ["nexa-mock-pro", "nexa-mock-v1"]
        assert "SECRET_BASELINE_PROMPT_DO_NOT_LEAK" not in json.dumps(opts)

        # 2. Promoting already-default general-assistant is an idempotent no-op:
        #    returns 200, same version=1, is_default=True, ZERO admin.agent_default_changed events!
        audits.clear()
        noop_resp = await client.post(
            f"/api/v1/agents/system/{DEFAULT_GENERAL_ASSISTANT_ID}/set-default",
            json={"expected_version": 1},
            headers=admin_headers,
        )
        assert noop_resp.status_code == 200
        assert noop_resp.json()["version"] == 1
        assert noop_resp.json()["is_default"] is True
        assert not any(e.action == "admin.agent_default_changed" for e in audits)

        # Missing or stale expected_version still returns 422 / 409.
        assert (
            await client.post(
                f"/api/v1/agents/system/{DEFAULT_GENERAL_ASSISTANT_ID}/set-default",
                json={},
                headers=admin_headers,
            )
        ).status_code == 422
        stale_default = await client.post(
            f"/api/v1/agents/system/{DEFAULT_GENERAL_ASSISTANT_ID}/set-default",
            json={"expected_version": 2},
            headers=admin_headers,
        )
        assert stale_default.status_code == 409
        assert stale_default.json()["error"]["code"] == "agent_version_conflict"

        # 3. Create system agent -> disable -> re-enable, verifying admin.agent_status_changed
        #    retains BOTH previous_status and new_status in event metadata & structured logs.
        sys_create = await client.post(
            "/api/v1/agents/system",
            json={
                "slug": "sys-specialist",
                "name": "System Specialist",
                "system_instructions": "Provide specialist advice.",
                "model_override": "nexa-mock-pro",
            },
            headers=admin_headers,
        )
        assert sys_create.status_code == 201
        sys_agent = sys_create.json()
        assert sys_agent["version"] == 1
        assert sys_agent["model_override"] == "nexa-mock-pro"

        # M-1: Same-status-only and same-config PATCH on system agent are idempotent no-ops:
        #      version does not increment and ZERO audit events are emitted.
        audits.clear()
        noop_status = await client.patch(
            f"/api/v1/agents/system/{sys_agent['id']}",
            json={"expected_version": 1, "status": "active"},
            headers=admin_headers,
        )
        assert noop_status.status_code == 200
        assert noop_status.json()["version"] == 1
        noop_cfg = await client.patch(
            f"/api/v1/agents/system/{sys_agent['id']}",
            json={"expected_version": 1, "name": "System Specialist"},
            headers=admin_headers,
        )
        assert noop_cfg.status_code == 200
        assert noop_cfg.json()["version"] == 1
        assert audits == []

        # M-3 & null/empty PATCH validation on system endpoints.
        for bad_sys_create in (
            {"slug": "sys-b1", "name": "B1", "system_instructions": "S", "temperature": True},
            {"slug": "sys-b2", "name": "B2", "system_instructions": "S", "top_p": "0.8"},
            {"slug": "sys-b3", "name": "B3", "system_instructions": "S", "is_default": "true"},
            {"slug": "sys-b4", "name": "B4", "system_instructions": "S", "is_default": 1},
        ):
            r_bad_sys = await client.post(
                "/api/v1/agents/system",
                json=bad_sys_create,
                headers=admin_headers,
            )
            assert r_bad_sys.status_code == 422

        for bad_sys_patch in (
            {"expected_version": 1},
            {"expected_version": 1, "name": None},
            {"expected_version": 1, "slug": None},
            {"expected_version": 1, "status": None},
            {"expected_version": 1, "temperature": False},
            {"expected_version": 1, "top_p": True},
        ):
            assert (
                await client.patch(
                    f"/api/v1/agents/system/{sys_agent['id']}",
                    json=bad_sys_patch,
                    headers=admin_headers,
                )
            ).status_code == 422

        audits.clear()
        capsys.readouterr()
        disable_resp = await client.patch(
            f"/api/v1/agents/system/{sys_agent['id']}",
            json={"expected_version": 1, "status": "disabled"},
            headers=admin_headers,
        )
        assert disable_resp.status_code == 200
        assert disable_resp.json()["status"] == "disabled"
        assert disable_resp.json()["version"] == 2

        status_events = [e for e in audits if e.action == "admin.agent_status_changed"]
        assert len(status_events) == 1
        meta_dict = dict(status_events[0].metadata)
        assert meta_dict["previous_status"] == "active"
        assert meta_dict["new_status"] == "disabled"
        assert meta_dict["agent_id"] == sys_agent["id"]
        assert meta_dict["agent_scope"] == "system"
        assert meta_dict["agent_version"] == 2

        # Verify structured JSON log output emitted by SecurityAuditSubscriber retains both fields.
        log_output = capsys.readouterr().out
        audit_logs = [
            json.loads(line)
            for line in log_output.splitlines()
            if '"admin.agent_status_changed"' in line
        ]
        assert len(audit_logs) == 1
        log_meta = audit_logs[0]["context"]["audit_metadata"]
        assert log_meta["previous_status"] == "active"
        assert log_meta["new_status"] == "disabled"

        # Non-admin does not see disabled system agents; admin does.
        user_list = (await client.get("/api/v1/agents", headers=user_headers)).json()["items"]
        assert all(item["id"] != sys_agent["id"] for item in user_list)
        assert (
            await client.get(f"/api/v1/agents/{sys_agent['id']}", headers=user_headers)
        ).status_code == 404
        admin_list = (await client.get("/api/v1/agents", headers=admin_headers)).json()["items"]
        assert any(item["id"] == sys_agent["id"] for item in admin_list)
        assert (
            await client.get(f"/api/v1/agents/{sys_agent['id']}", headers=admin_headers)
        ).status_code == 200

        # Admin GET of another user's private agent returns 404.
        user_priv_resp = await client.post(
            "/api/v1/agents",
            json={
                "slug": "normal-user-private",
                "name": "Normal User Private",
                "system_instructions": "Keep private.",
            },
            headers=user_headers,
        )
        assert user_priv_resp.status_code == 201
        assert (
            await client.get(
                f"/api/v1/agents/{user_priv_resp.json()['id']}",
                headers=admin_headers,
            )
        ).status_code == 404

        # Re-enable + update config together -> emits BOTH admin.agent_status_changed
        # and admin.agent_updated strictly post-commit.
        audits.clear()
        enable_resp = await client.patch(
            f"/api/v1/agents/system/{sys_agent['id']}",
            json={
                "expected_version": 2,
                "status": "active",
                "name": "System Specialist Updated",
                "temperature": 0,
                "top_p": 1,
            },
            headers=admin_headers,
        )
        assert enable_resp.status_code == 200
        assert enable_resp.json()["version"] == 3
        assert enable_resp.json()["temperature"] == 0.0
        assert enable_resp.json()["top_p"] == 1.0
        assert any(
            e.action == "admin.agent_status_changed"
            and dict(e.metadata)["previous_status"] == "disabled"
            and dict(e.metadata)["new_status"] == "active"
            for e in audits
        )
        assert any(e.action == "admin.agent_updated" for e in audits)

        # Config-only update emits admin.agent_updated (and NOT admin.agent_status_changed).
        audits.clear()
        cfg_only = await client.patch(
            f"/api/v1/agents/system/{sys_agent['id']}",
            json={"expected_version": 3, "description": "Updated desc"},
            headers=admin_headers,
        )
        assert cfg_only.status_code == 200
        assert cfg_only.json()["version"] == 4
        assert [e.action for e in audits] == ["admin.agent_updated"]

        # 4. Promote sys-specialist to default -> clears general-assistant, emits audit.
        audits.clear()
        promote_resp = await client.post(
            f"/api/v1/agents/system/{sys_agent['id']}/set-default",
            json={"expected_version": 4},
            headers=admin_headers,
        )
        assert promote_resp.status_code == 200
        assert promote_resp.json()["is_default"] is True
        assert promote_resp.json()["version"] == 5
        promote_events = [e for e in audits if e.action == "admin.agent_default_changed"]
        assert len(promote_events) == 1
        assert dict(promote_events[0].metadata)["previous_default_agent_id"] == str(
            DEFAULT_GENERAL_ASSISTANT_ID
        )

        # M-2 (Scenario A): POST /api/v1/agents/system with is_default=True replacing prior default
        # emits admin.agent_created and admin.agent_default_changed with previous_default.
        audits.clear()
        sys_default_replace = await client.post(
            "/api/v1/agents/system",
            json={
                "slug": "sys-default-replacer",
                "name": "Replacer",
                "system_instructions": "Default prompt.",
                "is_default": True,
            },
            headers=admin_headers,
        )
        assert sys_default_replace.status_code == 201
        replacer = sys_default_replace.json()
        assert replacer["is_default"] is True
        assert any(e.action == "admin.agent_created" for e in audits)
        replacer_default_events = [e for e in audits if e.action == "admin.agent_default_changed"]
        assert len(replacer_default_events) == 1
        assert dict(replacer_default_events[0].metadata)["previous_default_agent_id"] == (
            sys_agent["id"]
        )

        # Non-default system agent deletion emits admin.agent_deleted; protected failures emit none.
        audits.clear()
        assert (
            await client.delete(
                f"/api/v1/agents/system/{DEFAULT_GENERAL_ASSISTANT_ID}",
                headers=admin_headers,
            )
        ).status_code == 409
        assert audits == []

        del_sys_resp = await client.delete(
            f"/api/v1/agents/system/{sys_agent['id']}",
            headers=admin_headers,
        )
        assert del_sys_resp.status_code == 204
        assert [e.action for e in audits] == ["admin.agent_deleted"]

        # M-2 (Scenario B): POST /api/v1/agents/system with is_default=True when NO prior default
        # exists still emits admin.agent_default_changed (omitting previous_default_agent_id).
        with create_unit_of_work(app.state.db_manager) as clear_uow:
            cur_def = clear_uow.session.get(Agent, uuid.UUID(replacer["id"]))
            assert cur_def is not None
            cur_def.is_default = False
            clear_uow.commit()

        audits.clear()
        first_default_resp = await client.post(
            "/api/v1/agents/system",
            json={
                "slug": "first-ever-default",
                "name": "First Ever Default",
                "system_instructions": "Primary.",
                "is_default": True,
                "temperature": 1,
                "top_p": 1,
            },
            headers=admin_headers,
        )
        assert first_default_resp.status_code == 201
        assert first_default_resp.json()["is_default"] is True
        first_def_events = [e for e in audits if e.action == "admin.agent_default_changed"]
        assert len(first_def_events) == 1
        assert "previous_default_agent_id" not in dict(first_def_events[0].metadata)

        # Live role revocation immediately blocks admin routes (403).
        with create_unit_of_work(app.state.db_manager) as uow:
            u = uow.session.get(User, uuid.UUID(admin_id))
            assert u is not None
            u.role = "user"
            uow.commit()
        revoked_resp = await client.get("/api/v1/agents/system/options", headers=admin_headers)
        assert revoked_resp.status_code == 403


async def test_conversation_binding_deleted_summary_recovery_rate_limit_and_active_turn_lock(
    tmp_path: Path,
) -> None:
    async with _open_test_app(
        tmp_path,
        "convo_binding.db",
        rate_limit_agents_requests=8,
        rate_limit_agents_window_seconds=60,
    ) as (app, client):
        alice_id, alice_headers = await _register_user(
            client, email="bind-alice@example.com", display_name="Bind Alice"
        )
        _bob_id, bob_headers = await _register_user(
            client, email="bind-bob@example.com", display_name="Bind Bob"
        )

        # Create Bob's private agent (used to test cross-user anti-enumeration).
        bob_agent_id = (
            await client.post(
                "/api/v1/agents",
                json={
                    "slug": "bob-secret",
                    "name": "Bob Secret",
                    "system_instructions": "Top secret.",
                },
                headers=bob_headers,
            )
        ).json()["id"]

        # Create Alice's private agent (uses mutation #1).
        alice_agent_id = (
            await client.post(
                "/api/v1/agents",
                json={
                    "slug": "alice-bound",
                    "name": "Alice Bound",
                    "system_instructions": "Help Alice.",
                },
                headers=alice_headers,
            )
        ).json()["id"]

        # 1. Backward compatibility: omitted agent_id creates legacy unbound conversation.
        legacy_resp = await client.post(
            "/api/v1/conversations",
            json={"title": "Legacy"},
            headers=alice_headers,
        )
        legacy_convo = legacy_resp.json()
        assert legacy_convo["agent_id"] is None
        assert legacy_convo["agent"] is None

        # 2. Binding to Bob's private agent returns 404 anti-enumeration.
        cross_bind = await client.post(
            "/api/v1/conversations",
            json={"title": "Stolen", "agent_id": bob_agent_id},
            headers=alice_headers,
        )
        assert cross_bind.status_code == 404

        # 3. Create bound conversation + send turn -> verify provenance in message.
        bound_convo = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "Agent Chat", "agent_id": alice_agent_id},
                headers=alice_headers,
            )
        ).json()
        convo_id = bound_convo["id"]
        assert bound_convo["agent_id"] == alice_agent_id
        assert bound_convo["agent"]["slug"] == "alice-bound"
        assert bound_convo["agent"]["status"] == "active"

        turn_1 = await client.post(
            f"/api/v1/conversations/{convo_id}/turns",
            json={"content": "First message"},
            headers=alice_headers,
        )
        assert turn_1.status_code == 201
        assert turn_1.json()["assistant_message"]["metadata"]["agent_id"] == alice_agent_id

        # 4. Deterministic active-turn protection: pause provider -> PATCH /agent returns 409.
        entered = asyncio.Event()
        release = asyncio.Event()
        orig_provider = app.state.inference_provider

        class _PausedProvider(MockInferenceProvider):
            async def generate(self, request: InferenceRequest) -> Any:
                entered.set()
                await asyncio.wait_for(release.wait(), timeout=5.0)
                return await super().generate(request)

        app.state.inference_provider = _PausedProvider(default_model="nexa-mock-v1")
        try:
            turn_task = asyncio.create_task(
                client.post(
                    f"/api/v1/conversations/{convo_id}/turns",
                    json={"content": "Pause mid-turn"},
                    headers=alice_headers,
                )
            )
            await asyncio.wait_for(entered.wait(), timeout=5.0)

            active_block = await client.patch(
                f"/api/v1/conversations/{convo_id}/agent",
                json={"agent_id": None},
                headers=alice_headers,
            )
            assert active_block.status_code == 409
            assert active_block.json()["error"]["code"] == "active_turn_in_progress"
        finally:
            release.set()
            app.state.inference_provider = orig_provider
        assert (await turn_task).status_code == 201

        # Also exercise pre_commit_guard race inside transaction when turn starts after lock.
        race_handles: list[Any] = []
        orig_bindable = AgentService.assert_bindable_in_session

        def _simulate_race(
            self_svc: AgentService,
            session: Any,
            agent_id: uuid.UUID,
            owner_id: uuid.UUID,
        ) -> None:
            orig_bindable(self_svc, session, agent_id, owner_id)
            race_handles.append(
                app.state.active_turn_guard.acquire(uuid.UUID(alice_id), uuid.UUID(convo_id))
            )

        AgentService.assert_bindable_in_session = _simulate_race  # type: ignore[method-assign]
        try:
            race_block = await client.patch(
                f"/api/v1/conversations/{convo_id}/agent",
                json={"agent_id": str(DEFAULT_GENERAL_ASSISTANT_ID)},
                headers=alice_headers,
            )
            assert race_block.status_code == 409
            assert race_block.json()["error"]["code"] == "active_turn_in_progress"
            after_race = (
                await client.get(f"/api/v1/conversations/{convo_id}", headers=alice_headers)
            ).json()
            assert after_race["agent_id"] == alice_agent_id
        finally:
            AgentService.assert_bindable_in_session = orig_bindable  # type: ignore[method-assign]
            for h in race_handles:
                app.state.active_turn_guard.release(
                    uuid.UUID(alice_id),
                    uuid.UUID(convo_id),
                    turn_id=h.turn_id,
                )

        # 5. Soft-delete Alice's bound agent (mutation #2):
        #    - Existing conversation retains binding and exposes safe summary status='deleted'.
        #    - Binding a NEW conversation to that deleted agent returns 409 agent_unavailable.
        del_resp = await client.delete(
            f"/api/v1/agents/{alice_agent_id}",
            headers=alice_headers,
        )
        assert del_resp.status_code == 204

        fetched = (
            await client.get(f"/api/v1/conversations/{convo_id}", headers=alice_headers)
        ).json()
        assert fetched["agent_id"] == alice_agent_id
        assert fetched["agent"]["status"] == "deleted"
        assert fetched["agent"]["slug"] == "alice-bound"

        list_items = (await client.get("/api/v1/conversations", headers=alice_headers)).json()[
            "items"
        ]
        matched = next(item for item in list_items if item["id"] == convo_id)
        assert matched["agent"]["status"] == "deleted"

        new_deleted_bind = await client.post(
            "/api/v1/conversations",
            json={"title": "Deleted Agent Chat", "agent_id": alice_agent_id},
            headers=alice_headers,
        )
        assert new_deleted_bind.status_code == 409
        assert new_deleted_bind.json()["error"]["code"] == "agent_unavailable"

        # 6. Recover by switching to general-assistant (mutation #3), then unbind to None (#4),
        #    preserving all prior messages & historical provenance.
        switch_resp = await client.patch(
            f"/api/v1/conversations/{convo_id}/agent",
            json={"agent_id": str(DEFAULT_GENERAL_ASSISTANT_ID)},
            headers=alice_headers,
        )
        assert switch_resp.status_code == 200
        assert switch_resp.json()["agent_id"] == str(DEFAULT_GENERAL_ASSISTANT_ID)
        assert switch_resp.json()["agent"]["status"] == "active"

        turn_after_recover = await client.post(
            f"/api/v1/conversations/{convo_id}/turns",
            json={"content": "After recovery"},
            headers=alice_headers,
        )
        assert turn_after_recover.status_code == 201
        assert turn_after_recover.json()["assistant_message"]["metadata"]["agent_id"] == str(
            DEFAULT_GENERAL_ASSISTANT_ID
        )

        unbind_resp = await client.patch(
            f"/api/v1/conversations/{convo_id}/agent",
            json={"agent_id": None},
            headers=alice_headers,
        )
        assert unbind_resp.status_code == 200
        assert unbind_resp.json()["agent_id"] is None
        assert unbind_resp.json()["agent"] is None

        msgs = (
            await client.get(f"/api/v1/conversations/{convo_id}/messages", headers=alice_headers)
        ).json()["items"]
        assert msgs[1]["metadata"]["agent_id"] == alice_agent_id  # Old provenance intact

        # Simulate a legacy cross-user private agent FK on DB -> response never leaks agent info.
        with create_unit_of_work(app.state.db_manager) as uow:
            # Verify Agent ORM exists; swap convo temporarily to Bob's private agent on DB
            from nexa_ai.communication.models import Conversation

            row = uow.session.get(Conversation, uuid.UUID(convo_id))
            assert row is not None
            assert uow.session.get(Agent, uuid.UUID(bob_agent_id)) is not None
            row.agent_id = uuid.UUID(bob_agent_id)
            uow.commit()
        hidden = (
            await client.get(f"/api/v1/conversations/{convo_id}", headers=alice_headers)
        ).json()
        assert hidden["agent"] is None

        # Restore back to None (mutation #5), archive blocks rebinding (#6 -> 409).
        assert (
            await client.patch(
                f"/api/v1/conversations/{convo_id}/agent",
                json={"agent_id": None},
                headers=alice_headers,
            )
        ).status_code == 200
        assert (
            await client.post(f"/api/v1/conversations/{convo_id}/archive", headers=alice_headers)
        ).status_code == 200

        # L-2: DELETE /api/v1/conversations/{id} hydrates bound agent summary.
        bound_del_convo = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "To Delete Bound", "agent_id": str(DEFAULT_GENERAL_ASSISTANT_ID)},
                headers=bob_headers,
            )
        ).json()
        soft_del_convo = await client.delete(
            f"/api/v1/conversations/{bound_del_convo['id']}",
            headers=bob_headers,
        )
        assert soft_del_convo.status_code == 200
        assert soft_del_convo.json()["agent_id"] == str(DEFAULT_GENERAL_ASSISTANT_ID)
        assert soft_del_convo.json()["agent"]["slug"] == "general-assistant"

        # Archived blocks rebinding (#8 -> 409); 9th hits rate_limit_agents_requests=8 -> 429.
        archived_bind = await client.patch(
            f"/api/v1/conversations/{convo_id}/agent",
            json={"agent_id": str(DEFAULT_GENERAL_ASSISTANT_ID)},
            headers=alice_headers,
        )
        assert archived_bind.status_code == 409

        rate_limited = await client.patch(
            f"/api/v1/conversations/{convo_id}/agent",
            json={"agent_id": str(DEFAULT_GENERAL_ASSISTANT_ID)},
            headers=alice_headers,
        )
        assert rate_limited.status_code == 429
        assert "Retry-After" in rate_limited.headers
        assert app.state.metrics.snapshot().throttle_events.get("agent_rate_limited", 0) >= 1
        assert alice_id  # owner confirmed
