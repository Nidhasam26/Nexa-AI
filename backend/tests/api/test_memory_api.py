"""API tests for Milestone 8 persistent memory endpoints and cross-tenant isolation."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from nexa_ai.core.config import Settings
from nexa_ai.core.orm import Base
from nexa_ai.main import create_app

pytestmark = pytest.mark.api


@asynccontextmanager
async def _open_memory_app(
    tmp_path: Path,
    *,
    db_name: str = "memory_api.db",
    rate_limit_enabled: bool = False,
    rate_limit_knowledge_mutation_requests: int = 60,
) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    db_url = f"sqlite+pysqlite:///{(tmp_path / db_name).as_posix()}"
    settings = Settings(
        env="testing",
        database_url=db_url,  # type: ignore[arg-type]
        secret_key="test-secret-key-for-memory-api-isolation-tests-0123456789",  # type: ignore[arg-type]
        inference_provider="mock",
        inference_default_model="nexa-mock-v1",
        qdrant_url=None,
        embedding_provider="none",
        rate_limit_enabled=rate_limit_enabled,
        rate_limit_knowledge_mutation_requests=rate_limit_knowledge_mutation_requests,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(app.state.db_manager.get_engine())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            timeout=15.0,
        ) as client:
            yield app, client


async def _register_token(client: httpx.AsyncClient, *, email: str) -> str:
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "MemoryTestPassword!2026",
            "display_name": email.split("@", 1)[0],
        },
    )
    assert reg.status_code == 201, reg.text
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "MemoryTestPassword!2026"},
    )
    assert login.status_code == 200, login.text
    return str(login.json()["access_token"])


@pytest.mark.anyio
async def test_memory_api_crud_conflict_resolution_and_cross_user_isolation(
    tmp_path: Path,
) -> None:
    async with _open_memory_app(tmp_path) as (_app, client):
        token_a = await _register_token(client, email="mema@example.com")
        token_b = await _register_token(client, email="memb@example.com")
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}

        # 1. Sensitive rejection returns 422 before DB write
        bad_res = await client.post(
            "/api/v1/memory",
            headers=headers_a,
            json={
                "category": "fact",
                "memory_key": "creds",
                "content": "password=UltraSecretValue1234",
            },
        )
        assert bad_res.status_code == 422

        # 2. Save approved memory
        c_res = await client.post(
            "/api/v1/memory",
            headers=headers_a,
            json={
                "category": "preference",
                "memory_key": "code_style",
                "content": "Use typed Python 3.12 dataclasses.",
            },
        )
        assert c_res.status_code == 201, c_res.text
        body = c_res.json()
        mem_id = body["item"]["id"]
        assert body["item"]["version"] == 1
        assert body["deduplicated"] is False

        # 3. Conflict without overwrite_existing -> 409; with overwrite_existing -> supersedes
        conf_res = await client.post(
            "/api/v1/memory",
            headers=headers_a,
            json={
                "category": "preference",
                "memory_key": "code_style",
                "content": "Use Pydantic v2 models.",
            },
        )
        assert conf_res.status_code == 409

        over_res = await client.post(
            "/api/v1/memory",
            headers=headers_a,
            json={
                "category": "preference",
                "memory_key": "code_style",
                "content": "Use Pydantic v2 models.",
                "overwrite_existing": True,
            },
        )
        assert over_res.status_code == 201
        assert over_res.json()["superseded_id"] == mem_id
        new_id = over_res.json()["item"]["id"]

        # 4. Update with optimistic version check
        upd_res = await client.patch(
            f"/api/v1/memory/{new_id}",
            headers=headers_a,
            json={"expected_version": 1, "content": "Use Pydantic v2 with strict extra=forbid."},
        )
        assert upd_res.status_code == 200
        assert upd_res.json()["version"] == 2

        stale_res = await client.patch(
            f"/api/v1/memory/{new_id}",
            headers=headers_a,
            json={"expected_version": 1, "content": "Stale write"},
        )
        assert stale_res.status_code == 409

        # 5. Strict user isolation & anti-enumeration (User B sees 0 items and 404 on User A's ID)
        list_b = await client.get("/api/v1/memory", headers=headers_b)
        assert list_b.status_code == 200
        assert list_b.json()["items"] == []

        cross_del = await client.delete(f"/api/v1/memory/{new_id}", headers=headers_b)
        assert cross_del.status_code == 404

        cross_patch = await client.patch(
            f"/api/v1/memory/{new_id}",
            headers=headers_b,
            json={"expected_version": 2, "content": "Hijack"},
        )
        assert cross_patch.status_code == 404

        # 6. Clear User A memories leaves User B untouched
        await client.post(
            "/api/v1/memory",
            headers=headers_b,
            json={"category": "goal", "memory_key": "goal_b", "content": "Ship v2 safely"},
        )
        clr = await client.delete("/api/v1/memory", headers=headers_a)
        assert clr.status_code == 200
        assert clr.json()["cleared_count"] == 2
        assert (await client.get("/api/v1/memory", headers=headers_b)).json()["total"] == 1


@pytest.mark.anyio
async def test_memory_endpoints_enforce_rate_limiting(tmp_path: Path) -> None:
    async with _open_memory_app(
        tmp_path,
        db_name="memory_rl.db",
        rate_limit_enabled=True,
        rate_limit_knowledge_mutation_requests=2,
    ) as (_, client):
        token = await _register_token(client, email="mem_rl@example.com")
        headers = {"Authorization": f"Bearer {token}"}

        for i in range(2):
            res = await client.post(
                "/api/v1/memory",
                headers=headers,
                json={"category": "preference", "memory_key": f"k{i}", "content": f"v{i}"},
            )
            assert res.status_code == 201

        throttled = await client.post(
            "/api/v1/memory",
            headers=headers,
            json={"category": "preference", "memory_key": "k2", "content": "v2"},
        )
        assert throttled.status_code == 429
