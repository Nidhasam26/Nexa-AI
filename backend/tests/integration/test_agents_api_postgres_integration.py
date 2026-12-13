"""Live PostgreSQL concurrency & API integration tests for Phase 3.0c-1."""

from __future__ import annotations

import asyncio
import secrets
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import text

from nexa_ai.agents import DEFAULT_GENERAL_ASSISTANT_ID, Agent
from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.inference import InferenceRequest, MockInferenceProvider
from nexa_ai.security import User

pytestmark = pytest.mark.integration

_PG_PW = "PG-Agent-API-30c1-Pass-2026!"


def _cleanup_pg_state(
    settings: Settings,
    *,
    user_ids: list[uuid.UUID],
    agent_ids: list[uuid.UUID],
    slug_tag: str,
) -> None:
    mgr = create_database_manager(settings)
    slug_pattern = f"%{slug_tag}%"
    try:
        with mgr.get_engine().begin() as conn:
            # Resolve all test-owned or tag-scoped agents even if an assertion failed before append.
            rows = conn.execute(
                text(
                    "SELECT id FROM agents WHERE id = ANY(:aids) "
                    "OR owner_id = ANY(:uids) OR slug LIKE :slug_pattern"
                ),
                {"aids": agent_ids, "uids": user_ids, "slug_pattern": slug_pattern},
            ).scalars().all()
            all_agent_ids = list({*agent_ids, *rows})

            if all_agent_ids:
                conn.execute(
                    text("UPDATE conversations SET agent_id = NULL WHERE agent_id = ANY(:aids)"),
                    {"aids": all_agent_ids},
                )
                conn.execute(
                    text("UPDATE agents SET is_default = FALSE WHERE id = ANY(:aids)"),
                    {"aids": all_agent_ids},
                )
            if user_ids:
                conn.execute(
                    text("DELETE FROM conversations WHERE owner_id = ANY(:uids)"),
                    {"uids": user_ids},
                )
            if all_agent_ids:
                conn.execute(
                    text("DELETE FROM agents WHERE id = ANY(:aids)"),
                    {"aids": all_agent_ids},
                )
            if user_ids:
                conn.execute(
                    text("DELETE FROM users WHERE id = ANY(:uids)"),
                    {"uids": user_ids},
                )
            # Ensure canonical built-in remains default after concurrency cleanup.
            conn.execute(
                text(
                    "UPDATE agents SET is_default = FALSE "
                    "WHERE scope = 'system' AND id != :ga_id AND is_default IS TRUE"
                ),
                {"ga_id": DEFAULT_GENERAL_ASSISTANT_ID},
            )
            conn.execute(
                text("UPDATE agents SET is_default = TRUE WHERE id = :ga_id"),
                {"ga_id": DEFAULT_GENERAL_ASSISTANT_ID},
            )
    finally:
        mgr.dispose()


async def test_postgres_concurrent_quota_default_promotions_and_e2e_binding(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    created_user_ids: list[uuid.UUID] = []
    created_agent_ids: list[uuid.UUID] = []
    tag = uuid.uuid4().hex[:8]

    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Agents-API-PG-IT",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        inference_provider="mock",
        inference_default_model="nexa-mock-v1",
        inference_allowed_models="nexa-mock-pro",
        inference_max_output_tokens=1024,
        agents_max_per_user=2,
        rate_limit_agents_requests=100,
        rate_limit_agents_window_seconds=60,
    )

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            reg_user = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": f"pg-u-{tag}@example.com",
                    "display_name": "PG User",
                    "password": _PG_PW,
                },
            )
            assert reg_user.status_code == 201
            u_id = uuid.UUID(reg_user.json()["user"]["id"])
            created_user_ids.append(u_id)
            user_headers = {"Authorization": f"Bearer {reg_user.json()['access_token']}"}

            reg_admin = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": f"pg-admin-{tag}@example.com",
                    "display_name": "PG Admin",
                    "password": _PG_PW,
                },
            )
            assert reg_admin.status_code == 201
            admin_id = uuid.UUID(reg_admin.json()["user"]["id"])
            created_user_ids.append(admin_id)
            admin_headers = {"Authorization": f"Bearer {reg_admin.json()['access_token']}"}

            with create_unit_of_work(app.state.db_manager) as uow:
                admin_row = uow.session.get(User, admin_id)
                assert admin_row is not None
                admin_row.role = "admin"
                uow.commit()

            # 1. Concurrent quota enforcement (5 simultaneous creates with cap=2).
            quota_resps = await asyncio.gather(
                *[
                    client.post(
                        "/api/v1/agents",
                        json={
                            "slug": f"pg-quota-{tag}-{idx}",
                            "name": f"Quota Agent {idx}",
                            "system_instructions": "Be helpful.",
                        },
                        headers=user_headers,
                    )
                    for idx in range(5)
                ]
            )
            created_private = [r for r in quota_resps if r.status_code == 201]
            for r in created_private:
                created_agent_ids.append(uuid.UUID(r.json()["id"]))
            rejected_quota = [r for r in quota_resps if r.status_code == 409]
            assert len(created_private) == 2
            assert len(rejected_quota) == 3
            assert all(r.json()["error"]["code"] == "agent_quota_exceeded" for r in rejected_quota)

            primary_priv_id = created_private[0].json()["id"]
            primary_priv_slug = created_private[0].json()["slug"]

            # 2. Concurrent default-agent promotions + concurrent create(..., is_default=True).
            sys_a = (
                await client.post(
                    "/api/v1/agents/system",
                    json={
                        "slug": f"pg-sys-a-{tag}",
                        "name": "PG Sys A",
                        "system_instructions": "Sys A.",
                        "model_override": "nexa-mock-pro",
                    },
                    headers=admin_headers,
                )
            ).json()
            sys_b = (
                await client.post(
                    "/api/v1/agents/system",
                    json={
                        "slug": f"pg-sys-b-{tag}",
                        "name": "PG Sys B",
                        "system_instructions": "Sys B.",
                    },
                    headers=admin_headers,
                )
            ).json()
            created_agent_ids.extend([uuid.UUID(sys_a["id"]), uuid.UUID(sys_b["id"])])

            # Simultaneously promote sys_a (twice with same expected_version=1), promote sys_b,
            # AND create a new system agent with is_default=True.
            concurrent_default_resps = await asyncio.gather(
                client.post(
                    f"/api/v1/agents/system/{sys_a['id']}/set-default",
                    json={"expected_version": 1},
                    headers=admin_headers,
                ),
                client.post(
                    f"/api/v1/agents/system/{sys_a['id']}/set-default",
                    json={"expected_version": 1},
                    headers=admin_headers,
                ),
                client.post(
                    f"/api/v1/agents/system/{sys_b['id']}/set-default",
                    json={"expected_version": 1},
                    headers=admin_headers,
                ),
                client.post(
                    "/api/v1/agents/system",
                    json={
                        "slug": f"pg-sys-c-{tag}",
                        "name": "PG Sys C Default",
                        "system_instructions": "Sys C.",
                        "is_default": True,
                    },
                    headers=admin_headers,
                ),
            )
            if concurrent_default_resps[3].status_code == 201:
                created_agent_ids.append(uuid.UUID(concurrent_default_resps[3].json()["id"]))
            for resp in concurrent_default_resps:
                assert resp.status_code in (200, 201, 409)

            # Duplicate promote of sys_a with stale expected_version=1 must have exactly one 409.
            sys_a_statuses = {
                concurrent_default_resps[0].status_code,
                concurrent_default_resps[1].status_code,
            }
            assert sys_a_statuses == {200, 409}

            # DB invariant: strictly ONE active default system agent exists after all races.
            with create_unit_of_work(app.state.db_manager) as verify_uow:
                default_rows = (
                    verify_uow.session.query(Agent)
                    .filter(Agent.scope == "system", Agent.is_default.is_(True))
                    .all()
                )
                assert len(default_rows) == 1
                assert default_rows[0].status == "active"

            # 2b. Concurrent update / delete racing against set-default on PostgreSQL.
            sys_d = (
                await client.post(
                    "/api/v1/agents/system",
                    json={
                        "slug": f"pg-sys-d-{tag}",
                        "name": "PG Sys D",
                        "system_instructions": "Sys D.",
                    },
                    headers=admin_headers,
                )
            ).json()
            created_agent_ids.append(uuid.UUID(sys_d["id"]))
            race_up_prom_del = await asyncio.gather(
                client.patch(
                    f"/api/v1/agents/system/{sys_d['id']}",
                    json={"expected_version": 1, "description": "Raced update"},
                    headers=admin_headers,
                ),
                client.post(
                    f"/api/v1/agents/system/{sys_d['id']}/set-default",
                    json={"expected_version": 1},
                    headers=admin_headers,
                ),
                client.delete(
                    f"/api/v1/agents/system/{sys_d['id']}",
                    headers=admin_headers,
                ),
            )
            for r in race_up_prom_del:
                assert r.status_code in (200, 204, 404, 409)
            with create_unit_of_work(app.state.db_manager) as verify_uow_2:
                default_rows_2 = (
                    verify_uow_2.session.query(Agent)
                    .filter(Agent.scope == "system", Agent.is_default.is_(True))
                    .all()
                )
                assert len(default_rows_2) == 1
                assert default_rows_2[0].status == "active"

            # 3. Live PostgreSQL bound conversation lifecycle, concurrent active-turn rebind block,
            #    soft-delete safe summary, 409 on new deleted bind, and recovery via PATCH /agent.
            convo = (
                await client.post(
                    "/api/v1/conversations",
                    json={"title": "PG Bound Chat", "agent_id": primary_priv_id},
                    headers=user_headers,
                )
            ).json()
            convo_id = convo["id"]
            assert convo["agent"]["id"] == primary_priv_id
            assert convo["agent"]["status"] == "active"

            stream_resp = await client.post(
                f"/api/v1/conversations/{convo_id}/turns/stream",
                json={"content": "Stream bound reply"},
                headers=user_headers,
            )
            assert stream_resp.status_code == 200
            assert primary_priv_slug in stream_resp.text

            # Concurrent active-turn + PATCH /conversations/{id}/agent race.
            mock_provider: MockInferenceProvider = app.state.inference_provider
            turn_entered = asyncio.Event()
            release_turn = asyncio.Event()
            orig_generate = mock_provider.generate

            async def _gated_generate(req: InferenceRequest) -> Any:
                turn_entered.set()
                await asyncio.wait_for(release_turn.wait(), timeout=5.0)
                return await orig_generate(req)

            mock_provider.generate = _gated_generate  # type: ignore[method-assign]
            try:
                in_flight = asyncio.create_task(
                    client.post(
                        f"/api/v1/conversations/{convo_id}/turns",
                        json={"content": "Concurrent turn"},
                        headers=user_headers,
                    )
                )
                await asyncio.wait_for(turn_entered.wait(), timeout=5.0)
                rebind_during_turn = await client.patch(
                    f"/api/v1/conversations/{convo_id}/agent",
                    json={"agent_id": str(DEFAULT_GENERAL_ASSISTANT_ID)},
                    headers=user_headers,
                )
                assert rebind_during_turn.status_code == 409
                assert rebind_during_turn.json()["error"]["code"] == "active_turn_in_progress"
            finally:
                release_turn.set()
                mock_provider.generate = orig_generate  # type: ignore[method-assign]
            assert (await in_flight).status_code == 201

            # Soft-delete private agent -> existing convo shows safe status='deleted',
            # new conversation bind returns 409 agent_unavailable.
            assert (
                await client.delete(f"/api/v1/agents/{primary_priv_id}", headers=user_headers)
            ).status_code == 204

            convo_after_del = (
                await client.get(f"/api/v1/conversations/{convo_id}", headers=user_headers)
            ).json()
            assert convo_after_del["agent_id"] == primary_priv_id
            assert convo_after_del["agent"]["status"] == "deleted"

            new_bind_deleted = await client.post(
                "/api/v1/conversations",
                json={"title": "Should Fail Deleted", "agent_id": primary_priv_id},
                headers=user_headers,
            )
            assert new_bind_deleted.status_code == 409
            assert new_bind_deleted.json()["error"]["code"] == "agent_unavailable"

            # Recover by rebinding to active system agent & resume streaming; old msg keeps v1 slug.
            rebound = await client.patch(
                f"/api/v1/conversations/{convo_id}/agent",
                json={"agent_id": sys_a["id"]},
                headers=user_headers,
            )
            assert rebound.status_code == 200
            assert rebound.json()["agent_id"] == sys_a["id"]

            recovered_stream = await client.post(
                f"/api/v1/conversations/{convo_id}/turns/stream",
                json={"content": "Stream after recovery"},
                headers=user_headers,
            )
            assert recovered_stream.status_code == 200
            assert f"pg-sys-a-{tag}" in recovered_stream.text

            messages = (
                await client.get(f"/api/v1/conversations/{convo_id}/messages", headers=user_headers)
            ).json()["items"]
            assistant_msgs = [m for m in messages if m["role"] == "assistant"]
            assert assistant_msgs[0]["metadata"]["agent_slug"] == primary_priv_slug
            assert assistant_msgs[-1]["metadata"]["agent_slug"] == f"pg-sys-a-{tag}"
    finally:
        _cleanup_pg_state(
            live_postgres_settings,
            user_ids=created_user_ids,
            agent_ids=created_agent_ids,
            slug_tag=tag,
        )
