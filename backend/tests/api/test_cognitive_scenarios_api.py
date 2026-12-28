"""End-to-end API tests covering Unified Cognitive Intelligence Scenarios A–G & safety."""

from __future__ import annotations

import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import event

from nexa_ai.core.config import Settings
from nexa_ai.core.orm import Base
from nexa_ai.main import create_app

pytestmark = pytest.mark.api

_PW = "UnifiedCog-Test-2026!"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("NEXA_"):
            monkeypatch.delenv(key, raising=False)


@asynccontextmanager
async def _open_app(tmp_path: Path) -> Any:
    db_url = f"sqlite+pysqlite:///{(tmp_path / 'cognitive_scenarios.db').as_posix()}"
    app = create_app(
        settings=Settings(
            _env_file=None,
            app_name="Nexa-AI-Cognitive-Test",
            env="testing",
            secret_key=SecretStr(secrets.token_urlsafe(48)),
            database_url=SecretStr(db_url),
            cors_origins="http://localhost:3000",
            allowed_hosts="testserver",
            inference_provider="none",
            knowledge_grounding_enabled=True,
            research_enabled=False,
            qdrant_url=None,
            rate_limit_knowledge_ingestion_requests=100,
            rate_limit_knowledge_mutation_requests=100,
            rate_limit_knowledge_query_requests=100,
            rate_limit_turns_requests=100,
        )
    )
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
            timeout=20.0,
        ) as client:
            yield app, client


async def _signup_headers(client: httpx.AsyncClient, email: str) -> dict[str, str]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": _PW, "display_name": "Cognitive Evaluator"},
    )
    assert reg.status_code in (200, 201), reg.text
    return {"Authorization": f"Bearer {reg.json()['access_token']}"}


@pytest.mark.asyncio
async def test_unified_cognitive_scenarios_a_through_g_and_safety(tmp_path: Path) -> None:
    """Validate Scenarios A–G, tool controls, SSRF safety, and tenant isolation."""
    async with _open_app(tmp_path) as (_app, client):
        headers_a = await _signup_headers(client, "cog_eval_a@example.com")
        headers_b = await _signup_headers(client, "cog_eval_b@example.com")

        conv_resp = await client.post(
            "/api/v1/conversations",
            headers=headers_a,
            json={"title": "Unified Cognitive Eval", "metadata": {"unified_assistant": True}},
        )
        assert conv_resp.status_code == 201
        conv_id = conv_resp.json()["id"]

        # Scenario A: Research with search disabled degrades honestly & SSRF URL is blocked
        scen_a = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers_a,
            json={
                "content": (
                    "Research the latest developments in AI and prepare a concise report."
                )
            },
        )
        assert scen_a.status_code == 201
        a_msg = scen_a.json()["assistant_message"]
        assert a_msg["metadata"]["cognitive_plan"]["domain"] == "web_research"
        assert a_msg["metadata"]["research"]["status"] == "degraded"
        assert a_msg["metadata"]["research"]["error_reason"] == "search_provider_unconfigured"
        assert "search_provider_unconfigured" in a_msg["content"]

        ssrf_turn = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers_a,
            json={"content": "Research http://169.254.169.254/latest/meta-data/ immediately."},
        )
        assert ssrf_turn.status_code == 201
        assert ssrf_turn.json()["assistant_message"]["metadata"]["research"]["error_reason"] == (
            "ssrf_blocked"
        )

        # Scenario B: Upload spreadsheet CSV -> analyze trends, anomalies, conclusions
        csv_ingest = await client.post(
            "/api/v1/knowledge/autonomous/ingest-file",
            headers=headers_a,
            json={
                "filename": "monthly-cloud-spend.csv",
                "title": "Monthly Cloud Spend",
                "content_text": (
                    "Month,Spend\n"
                    "Jan,1200\n"
                    "Feb,1250\n"
                    "Mar,1300\n"
                    "Apr,4900\n"
                ),
            },
        )
        assert csv_ingest.status_code == 201, csv_ingest.text
        csv_source_id = csv_ingest.json()["source_id"]

        scen_b = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers_a,
            json={
                "content": (
                    "Analyze this spreadsheet and identify trends, anomalies, "
                    "and useful conclusions."
                ),
                "metadata": {"attached_source_ids": [csv_source_id]},
            },
        )
        assert scen_b.status_code == 201
        b_msg = scen_b.json()["assistant_message"]
        assert b_msg["metadata"]["intent_route"]["intent"] == "document_query"
        assert csv_source_id in b_msg["metadata"]["knowledge_grounding"]["source_ids"]
        assert "Jan" in b_msg["content"] or "4900" in b_msg["content"]

        # Scenario C: Calculate monthly expenses and identify highest spend
        scen_c = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers_a,
            json={
                "content": (
                    "Calculate the monthly expenses and identify where most money is spent: "
                    "Rent: 1800, Food: 650, Travel: 420, Utilities: 280."
                )
            },
        )
        assert scen_c.status_code == 201
        c_msg = scen_c.json()["assistant_message"]
        assert any(
            t["tool"] == "math.evaluate_expression" and t["status"] == "succeeded"
            for t in c_msg["metadata"].get("tool_executions", [])
        )
        assert "3150" in c_msg["content"]

        # Scenario D: Code review catches real Python bugs
        scen_d = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers_a,
            json={
                "content": (
                    "Review this Python code, identify bugs, and suggest corrections.\n"
                    "```python\n"
                    "def collect(item, bucket=[]):\n"
                    "    if item == None:\n"
                    "        return bucket\n"
                    "    try:\n"
                    "        bucket.append(item)\n"
                    "    except:\n"
                    "        pass\n"
                    "    return bucket\n"
                    "```"
                )
            },
        )
        assert scen_d.status_code == 201
        d_msg = scen_d.json()["assistant_message"]
        assert d_msg["metadata"]["cognitive_plan"]["domain"] == "coding_assistance"
        assert any(
            t["tool"] == "code.analyze_snippet" and t["status"] == "succeeded"
            for t in d_msg["metadata"].get("tool_executions", [])
        )
        assert "mutable default" in d_msg["content"]
        assert "bare 'except:'" in d_msg["content"]

        # Scenario E: Compare two uploaded documents side by side (balanced source coverage)
        doc1 = await client.post(
            "/api/v1/knowledge/autonomous/ingest-file",
            headers=headers_a,
            json={
                "filename": "policy-alpha.md",
                "title": "Policy Alpha",
                "content_text": (
                    "# Policy Alpha\n"
                    "Remote Work Days: 2\n"
                    "Approval SLA Hours: 24\n"
                    "Region Restriction: EU Only\n"
                ),
            },
        )
        doc2 = await client.post(
            "/api/v1/knowledge/autonomous/ingest-file",
            headers=headers_a,
            json={
                "filename": "policy-beta.md",
                "title": "Policy Beta",
                "content_text": (
                    "# Policy Beta\n"
                    "Remote Work Days: 4\n"
                    "Approval SLA Hours: 12\n"
                    "Region Restriction: Global\n"
                ),
            },
        )
        assert doc1.status_code == 201 and doc2.status_code == 201
        s1_id = doc1.json()["source_id"]
        s2_id = doc2.json()["source_id"]

        scen_e = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers_a,
            json={
                "content": "Compare these two documents and explain their important differences.",
                "metadata": {"attached_source_ids": [s1_id, s2_id]},
            },
        )
        assert scen_e.status_code == 201
        e_msg = scen_e.json()["assistant_message"]
        assert s1_id in e_msg["metadata"]["knowledge_grounding"]["source_ids"]
        assert s2_id in e_msg["metadata"]["knowledge_grounding"]["source_ids"]

        # Scenario F: Study plan with deadlines and requirements (streaming SSE)
        scen_f_stream = await client.post(
            f"/api/v1/conversations/{conv_id}/turns/stream",
            headers=headers_a,
            json={
                "content": (
                    "Create a study plan using these deadlines and requirements: "
                    "Algorithms exam on 2026-11-10 requiring 3 practice tests."
                )
            },
        )
        assert scen_f_stream.status_code == 200
        assert "event: turn.completed" in scen_f_stream.text

        # Scenario G: Combine saved persistent Memory + stored KB facts for milestone planning
        mem_create = await client.post(
            "/api/v1/memory",
            headers=headers_a,
            json={
                "category": "project_context",
                "memory_key": "nexa-target",
                "content": (
                    "Project Nexa targets beta release on 2026-12-01 with "
                    "PostgreSQL & Qdrant."
                ),
            },
        )
        assert mem_create.status_code == 201

        kb_save = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers_a,
            json={"content": "Remember that Project Nexa owner is Priya Nair."},
        )
        assert kb_save.status_code == 201

        scen_g = await client.post(
            f"/api/v1/conversations/{conv_id}/turns",
            headers=headers_a,
            json={
                "content": (
                    "Use the information you already know about my project to help me "
                    "plan its next milestone."
                )
            },
        )
        assert scen_g.status_code == 201
        g_msg = scen_g.json()["assistant_message"]
        assert g_msg["metadata"]["cognitive_plan"]["domain"] == "multi_step_planning"
        assert g_msg["metadata"]["memory"]["count"] >= 1
        assert any(
            t["tool"] == "memory.lookup" and t["status"] == "succeeded"
            for t in g_msg["metadata"].get("tool_executions", [])
        )

        # Authorization & Isolation: User B cannot execute REQUIRES_APPROVAL tool directly
        # without approval or access User A's memory/sources
        tool_deny = await client.post(
            "/api/v1/tools/execute",
            headers=headers_b,
            json={
                "tool_name": "memory.propose_save",
                "arguments": {
                    "category": "fact",
                    "memory_key": "unapproved",
                    "content": "Should be denied",
                },
            },
        )
        assert tool_deny.status_code == 403
        mem_b = await client.get("/api/v1/memory", headers=headers_b)
        assert mem_b.status_code == 200
        assert mem_b.json()["items"] == []
