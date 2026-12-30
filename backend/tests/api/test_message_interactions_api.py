"""API tests for owner-scoped message feedback, edit, and delete endpoints."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import event

from nexa_ai.core.config import Settings
from nexa_ai.core.orm import Base
from nexa_ai.main import create_app

pytestmark = pytest.mark.api

_TEST_PW = "Strong-Message-Actions-Pass-2026!"


@asynccontextmanager
async def _open_sqlite_api_app(tmp_path: Path) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    db_file = tmp_path / "message_interactions_api.db"
    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Message-Actions-Test",
        env="testing",
        debug=False,
        database_url=SecretStr(f"sqlite+pysqlite:///{db_file.as_posix()}"),
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        inference_provider="mock",
    )
    app = create_app(settings=settings)
    engine = app.state.db_manager.get_engine()

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        yield app, client


async def _register(
    client: httpx.AsyncClient,
    *,
    email: str,
    display_name: str,
) -> tuple[uuid.UUID, dict[str, str]]:
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "display_name": display_name, "password": _TEST_PW},
    )
    assert resp.status_code == 201
    body = resp.json()
    return uuid.UUID(body["user"]["id"]), {"Authorization": f"Bearer {body['access_token']}"}


async def test_message_feedback_edit_delete_and_isolation(tmp_path: Path) -> None:
    async with _open_sqlite_api_app(tmp_path) as (_, client):
        _, owner_headers = await _register(
            client, email="owner_msg@example.com", display_name="Owner User"
        )
        _, other_headers = await _register(
            client, email="other_msg@example.com", display_name="Other User"
        )

        convo_resp = await client.post(
            "/api/v1/conversations",
            json={"title": "Message Actions Thread"},
            headers=owner_headers,
        )
        assert convo_resp.status_code == 201
        convo_id = convo_resp.json()["id"]

        turn_resp = await client.post(
            f"/api/v1/conversations/{convo_id}/turns",
            json={"content": "First question"},
            headers=owner_headers,
        )
        assert turn_resp.status_code == 201
        turn_body = turn_resp.json()
        u1_id = turn_body["user_message"]["id"]
        a1_id = turn_body["assistant_message"]["id"]

        u2 = await client.post(
            f"/api/v1/conversations/{convo_id}/messages",
            json={"content": "Follow-up question"},
            headers=owner_headers,
        )
        assert u2.status_code == 201
        u2_id = u2.json()["id"]

        # 1. Assistant feedback: like -> dislike -> clear null; rejects user messages
        like_resp = await client.patch(
            f"/api/v1/conversations/{convo_id}/messages/{a1_id}/feedback",
            json={"rating": "like", "reason": "Helpful and clear"},
            headers=owner_headers,
        )
        assert like_resp.status_code == 200
        assert like_resp.json()["metadata"]["feedback"]["rating"] == "like"
        assert like_resp.json()["metadata"]["feedback"]["reason"] == "Helpful and clear"

        dislike_resp = await client.patch(
            f"/api/v1/conversations/{convo_id}/messages/{a1_id}/feedback",
            json={"rating": "dislike"},
            headers=owner_headers,
        )
        assert dislike_resp.status_code == 200
        assert dislike_resp.json()["metadata"]["feedback"]["rating"] == "dislike"

        clear_resp = await client.patch(
            f"/api/v1/conversations/{convo_id}/messages/{a1_id}/feedback",
            json={"rating": None},
            headers=owner_headers,
        )
        assert clear_resp.status_code == 200
        assert "feedback" not in clear_resp.json()["metadata"]

        user_fb = await client.patch(
            f"/api/v1/conversations/{convo_id}/messages/{u1_id}/feedback",
            json={"rating": "like"},
            headers=owner_headers,
        )
        assert user_fb.status_code == 409

        # 2. Cross-user isolation: another user gets 404 on feedback, edit, delete
        assert (
            await client.patch(
                f"/api/v1/conversations/{convo_id}/messages/{a1_id}/feedback",
                json={"rating": "like"},
                headers=other_headers,
            )
        ).status_code == 404
        assert (
            await client.patch(
                f"/api/v1/conversations/{convo_id}/messages/{u1_id}",
                json={"content": "Tampered"},
                headers=other_headers,
            )
        ).status_code == 404
        assert (
            await client.delete(
                f"/api/v1/conversations/{convo_id}/messages/{u1_id}",
                headers=other_headers,
            )
        ).status_code == 404

        # 3. Edit user message works & records edited metadata; rejects editing assistant message
        edit_resp = await client.patch(
            f"/api/v1/conversations/{convo_id}/messages/{u1_id}",
            json={"content": "Edited first question"},
            headers=owner_headers,
        )
        assert edit_resp.status_code == 200
        assert edit_resp.json()["content"] == "Edited first question"
        assert edit_resp.json()["metadata"]["edited"] is True
        assert isinstance(edit_resp.json()["metadata"]["edited_at"], str)

        assert (
            await client.patch(
                f"/api/v1/conversations/{convo_id}/messages/{a1_id}",
                json={"content": "Cannot edit assistant"},
                headers=owner_headers,
            )
        ).status_code == 409

        # 4. Delete single message & delete with truncate_following=true
        del_single = await client.delete(
            f"/api/v1/conversations/{convo_id}/messages/{u2_id}",
            headers=owner_headers,
        )
        assert del_single.status_code == 200
        assert del_single.json()["deleted_count"] == 1

        # Add another turn then truncate from u1_id
        u3 = await client.post(
            f"/api/v1/conversations/{convo_id}/messages",
            json={"content": "Third message"},
            headers=owner_headers,
        )
        assert u3.status_code == 201

        del_branch = await client.delete(
            f"/api/v1/conversations/{convo_id}/messages/{u1_id}?truncate_following=true",
            headers=owner_headers,
        )
        assert del_branch.status_code == 200
        assert del_branch.json()["deleted_count"] == 3

        remaining = await client.get(
            f"/api/v1/conversations/{convo_id}/messages",
            headers=owner_headers,
        )
        assert remaining.status_code == 200
        assert remaining.json()["total"] == 0

        # 5. Archived conversation rejects edit and delete
        pre_arch = await client.post(
            f"/api/v1/conversations/{convo_id}/messages",
            json={"content": "Message before archive"},
            headers=owner_headers,
        )
        assert pre_arch.status_code == 201
        pre_arch_id = pre_arch.json()["id"]

        arch = await client.post(f"/api/v1/conversations/{convo_id}/archive", headers=owner_headers)
        assert arch.status_code == 200

        arch_patch = await client.patch(
            f"/api/v1/conversations/{convo_id}/messages/{pre_arch_id}",
            json={"content": "Should fail while archived"},
            headers=owner_headers,
        )
        assert arch_patch.status_code == 409

        arch_del = await client.delete(
            f"/api/v1/conversations/{convo_id}/messages/{pre_arch_id}",
            headers=owner_headers,
        )
        assert arch_del.status_code == 409

        arch_post = await client.post(
            f"/api/v1/conversations/{convo_id}/messages",
            json={"content": "Should fail while archived"},
            headers=owner_headers,
        )
        assert arch_post.status_code == 409


async def test_active_turn_guard_blocks_edit_and_delete(tmp_path: Path) -> None:
    async with _open_sqlite_api_app(tmp_path) as (app, client):
        owner_id, owner_headers = await _register(
            client, email="guard_owner@example.com", display_name="Guard Owner"
        )
        convo_resp = await client.post(
            "/api/v1/conversations",
            json={"title": "Guard Check"},
            headers=owner_headers,
        )
        convo_id = convo_resp.json()["id"]
        u1 = await client.post(
            f"/api/v1/conversations/{convo_id}/messages",
            json={"content": "Locked while streaming"},
            headers=owner_headers,
        )
        msg_id = u1.json()["id"]

        handle = app.state.active_turn_guard.acquire(owner_id, uuid.UUID(convo_id))
        try:
            edit_conflict = await client.patch(
                f"/api/v1/conversations/{convo_id}/messages/{msg_id}",
                json={"content": "Attempt during stream"},
                headers=owner_headers,
            )
            assert edit_conflict.status_code == 409
            assert edit_conflict.json()["error"]["code"] == "active_turn_in_progress"

            del_conflict = await client.delete(
                f"/api/v1/conversations/{convo_id}/messages/{msg_id}",
                headers=owner_headers,
            )
            assert del_conflict.status_code == 409
            assert del_conflict.json()["error"]["code"] == "active_turn_in_progress"
        finally:
            app.state.active_turn_guard.release(
                owner_id, uuid.UUID(convo_id), turn_id=handle.turn_id
            )
