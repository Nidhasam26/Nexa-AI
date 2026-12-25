"""API tests for Milestone 10 controlled tool discovery and approval-gated execution."""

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
async def _open_tools_app(
    tmp_path: Path,
    *,
    db_name: str = "tools_api.db",
    rate_limit_enabled: bool = False,
    rate_limit_turns_requests: int = 20,
) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    db_url = f"sqlite+pysqlite:///{(tmp_path / db_name).as_posix()}"
    settings = Settings(
        env="testing",
        database_url=db_url,  # type: ignore[arg-type]
        secret_key="test-secret-key-for-tools-api-execution-0123456789",  # type: ignore[arg-type]
        inference_provider="mock",
        inference_default_model="nexa-mock-v1",
        qdrant_url=None,
        embedding_provider="none",
        rate_limit_enabled=rate_limit_enabled,
        rate_limit_turns_requests=rate_limit_turns_requests,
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


async def _auth_headers(client: httpx.AsyncClient, email: str) -> dict[str, str]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "ToolsApiPassword!2026",
            "display_name": "Tools Tester",
        },
    )
    assert reg.status_code == 201, reg.text
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "ToolsApiPassword!2026"},
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


@pytest.mark.anyio
async def test_tools_api_discovery_math_code_and_approval_gating(tmp_path: Path) -> None:
    async with _open_tools_app(tmp_path) as (_app, client):
        headers = await _auth_headers(client, "toolsapi@example.com")

        list_res = await client.get("/api/v1/tools", headers=headers)
        assert list_res.status_code == 200, list_res.text
        names = {t["name"] for t in list_res.json()["tools"]}
        assert "math.evaluate_expression" in names
        assert "code.analyze_snippet" in names
        assert "document.analyze_text" in names
        assert "memory.propose_save" in names

        # 1. Execute safe math tool
        math_res = await client.post(
            "/api/v1/tools/execute",
            headers=headers,
            json={
                "tool_name": "math.evaluate_expression",
                "arguments": {"expression": "25 * 4 + 10"},
            },
        )
        assert math_res.status_code == 200, math_res.text
        assert math_res.json()["ok"] is True
        assert math_res.json()["data"]["formatted"] == "110"

        # 2. REQUIRES_APPROVAL fails with 403 when approved=False
        denied_res = await client.post(
            "/api/v1/tools/execute",
            headers=headers,
            json={
                "tool_name": "memory.propose_save",
                "arguments": {
                    "category": "preference",
                    "memory_key": "theme",
                    "content": "Dark mode",
                },
                "approved": False,
            },
        )
        assert denied_res.status_code == 403

        # 3. Succeeds when approved=True
        ok_save = await client.post(
            "/api/v1/tools/execute",
            headers=headers,
            json={
                "tool_name": "memory.propose_save",
                "arguments": {
                    "category": "preference",
                    "memory_key": "theme",
                    "content": "Dark mode",
                },
                "approved": True,
            },
        )
        assert ok_save.status_code == 200, ok_save.text
        assert ok_save.json()["ok"] is True
        assert ok_save.json()["data"]["memory_key"] == "theme"


@pytest.mark.anyio
async def test_tools_execute_disabled_research_and_rate_limit(tmp_path: Path) -> None:
    async with _open_tools_app(
        tmp_path,
        db_name="tools_rl.db",
        rate_limit_enabled=True,
        rate_limit_turns_requests=2,
    ) as (_, client):
        headers = await _auth_headers(client, "tools_rl@example.com")

        # Disabled research.inspect_url must fail closed with 403 tool_disabled
        res_disabled = await client.post(
            "/api/v1/tools/execute",
            headers=headers,
            json={
                "tool_name": "research.inspect_url",
                "arguments": {"url": "https://example.org"},
            },
        )
        assert res_disabled.status_code == 403
        assert res_disabled.json()["error"]["code"] == "tool_disabled"

        ok_math = await client.post(
            "/api/v1/tools/execute",
            headers=headers,
            json={
                "tool_name": "math.evaluate_expression",
                "arguments": {"expression": "1 + 1"},
            },
        )
        assert ok_math.status_code == 200

        throttled = await client.post(
            "/api/v1/tools/execute",
            headers=headers,
            json={
                "tool_name": "math.evaluate_expression",
                "arguments": {"expression": "2 + 2"},
            },
        )
        assert throttled.status_code == 429
