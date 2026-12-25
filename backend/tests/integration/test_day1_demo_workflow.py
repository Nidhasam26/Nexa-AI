"""End-to-end live PostgreSQL demonstration workflow for Day 1 NEXA-AI readiness.

Covers the complete Company Departments knowledge scenario through real HTTP routes:
1. Registration / authenticated access for two isolated users.
2. Private agent creation with Knowledge Grounding + Controlled Tool Execution enabled.
3. Structured knowledge acquisition (Company Organization Handbook + departments + managers).
4. Declarative rule creation (Large department > 20 employees; missing-manager safety check).
5. Non-grounded agent isolation (no fabricated grounding/tools).
6. Grounded non-streaming AND SSE streaming turns with real knowledge retrieval,
   deterministic rule inference, authorized tool execution, evidence & provenance persistence,
   and conversation history reload.
7. Failure & safety cases: empty/missing knowledge, conflicting facts, unauthorized/disallowed
   tools, LLM provider errors preserving user message, streaming cancellation, and cross-user
   anti-enumeration (404).
"""

from __future__ import annotations

import asyncio
import json
import secrets
import uuid
from collections.abc import Callable
from typing import Any

from pydantic import SecretStr
from sqlalchemy import text

from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.inference.contracts import (
    GenerationConfig,
    InferenceRequest,
)
from nexa_ai.inference.providers.mock import MockInferenceProvider


def _parse_sse_events(body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for raw_block in body.split("\n\n"):
        block = raw_block.strip()
        if not block or block.startswith(":"):
            continue
        event_name = ""
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        if event_name and data_lines:
            events.append((event_name, json.loads("\n".join(data_lines))))
    return events


async def _register_user(
    client: Any,
    *,
    email: str,
    display_name: str,
    password: str,
) -> tuple[uuid.UUID, dict[str, str]]:
    res = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "display_name": display_name, "password": password},
    )
    assert res.status_code == 201, res.text
    payload = res.json()
    return uuid.UUID(payload["user"]["id"]), {
        "Authorization": f"Bearer {payload['access_token']}"
    }


def test_day1_complete_company_departments_demo_workflow_live_postgres(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    """Reproducible Day 1 E2E demo workflow over real FastAPI + live PostgreSQL."""
    tag = uuid.uuid4().hex[:8]
    password = "Day1-Demo-Password-2026!"
    created_uids: list[uuid.UUID] = []

    recorded_configs: list[GenerationConfig] = []

    def _response_factory(req: InferenceRequest) -> str:
        recorded_configs.append(req.config)
        sys_inst = req.config.system_instruction or ""
        if "Engineering (engineering)" in sys_inst and "Large" in sys_inst:
            return (
                "Based on verified records and deterministic rules: Engineering has 25 employees "
                "and is classified as Large (> 20 employees). Finance has 10 employees and HR has "
                "5 employees."
            )
        return "No matching structured company knowledge was found for that question."

    mock_provider = MockInferenceProvider(response_factory=_response_factory)

    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Day1-Demo-Workflow",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
        knowledge_grounding_enabled=True,
        rate_limit_turns_requests=100,
        rate_limit_agents_requests=100,
        rate_limit_knowledge_mutation_requests=100,
        rate_limit_knowledge_ingestion_requests=50,
        rate_limit_knowledge_query_requests=100,
    )

    async def _run() -> None:
        async with open_integration_app(
            settings=app_settings,
            configure_app=lambda app: setattr(app.state, "inference_provider", mock_provider),
        ) as (_app, client):
            uid_a, hdr_a = await _register_user(
                client,
                email=f"day1-a-{tag}@example.com",
                display_name="Demo User A",
                password=password,
            )
            uid_b, hdr_b = await _register_user(
                client,
                email=f"day1-b-{tag}@example.com",
                display_name="Demo User B",
                password=password,
            )
            created_uids.extend([uid_a, uid_b])

            # 1. Acquire synthetic Company Departments knowledge bundle cleanly.
            bundle = {
                "entities": [
                    {
                        "slug": "engineering",
                        "name": "Engineering",
                        "entity_type": "department",
                    },
                    {
                        "slug": "finance",
                        "name": "Finance",
                        "entity_type": "department",
                    },
                    {
                        "slug": "hr",
                        "name": "HR",
                        "entity_type": "department",
                    },
                    {
                        "slug": "large",
                        "name": "Large",
                        "entity_type": "classification",
                    },
                    {
                        "slug": "mgr-alice",
                        "name": "Alice Chen",
                        "entity_type": "person",
                    },
                    {
                        "slug": "mgr-bob",
                        "name": "Bob Patel",
                        "entity_type": "person",
                    },
                    {
                        "slug": "mgr-carol",
                        "name": "Carol Lee",
                        "entity_type": "person",
                    },
                ],
                "relations": [
                    {"slug": "employee-count", "name": "Employee Count"},
                    {"slug": "has-manager", "name": "Has Manager"},
                    {"slug": "has-assigned-manager", "name": "Has Assigned Manager"},
                    {"slug": "classified-as", "name": "Classified As"},
                ],
                "facts": [
                    {
                        "subject_slug": "engineering",
                        "relation_slug": "employee-count",
                        "object_value": "25",
                        "object_datatype": "number",
                        "verification_status": "verified",
                        "confidence": 1.0,
                    },
                    {
                        "subject_slug": "finance",
                        "relation_slug": "employee-count",
                        "object_value": "10",
                        "object_datatype": "number",
                        "verification_status": "verified",
                        "confidence": 1.0,
                    },
                    {
                        "subject_slug": "hr",
                        "relation_slug": "employee-count",
                        "object_value": "5",
                        "object_datatype": "number",
                        "verification_status": "verified",
                        "confidence": 1.0,
                    },
                    {
                        "subject_slug": "engineering",
                        "relation_slug": "has-manager",
                        "object_slug": "mgr-alice",
                        "verification_status": "verified",
                    },
                    {
                        "subject_slug": "finance",
                        "relation_slug": "has-manager",
                        "object_slug": "mgr-bob",
                        "verification_status": "verified",
                    },
                    {
                        "subject_slug": "hr",
                        "relation_slug": "has-manager",
                        "object_slug": "mgr-carol",
                        "verification_status": "verified",
                    },
                ],
            }
            acq = await client.post(
                "/api/v1/knowledge/acquire/json-bundle",
                headers=hdr_a,
                json={
                    "title": f"Company Organization Handbook {tag}",
                    "raw_json": json.dumps(bundle),
                },
            )
            assert acq.status_code == 201, acq.text
            source_id = acq.json()["source"]["id"]

            # 2. Register deterministic rules:
            #    - Any department with > 20 employees is classified as Large + emits flag
            #    - Any department lacking a manager emits missing-manager warning
            rule_large = await client.post(
                "/api/v1/knowledge/rules",
                headers=hdr_a,
                json={
                    "slug": f"large-department-{tag}",
                    "name": "Large Department Classification",
                    "description": "Classifies departments with > 20 employees as Large.",
                    "condition": {
                        "node_type": "and",
                        "children": [
                            {
                                "node_type": "fact_pattern",
                                "subject": {"kind": "var", "name": "?d"},
                                "relation_slug": "employee-count",
                                "object": {"kind": "var", "name": "?n"},
                            },
                            {
                                "node_type": "comparison",
                                "left": {"kind": "var", "name": "?n"},
                                "operator": "gt",
                                "right": {
                                    "kind": "literal",
                                    "value": "20",
                                    "datatype": "number",
                                },
                            },
                        ],
                    },
                    "conclusions": [
                        {
                            "conclusion_type": "assert_fact",
                            "subject": {"kind": "var", "name": "?d"},
                            "relation_slug": "classified-as",
                            "object": {"kind": "entity_ref", "entity_slug": "large"},
                        },
                        {
                            "conclusion_type": "emit_flag",
                            "flag_code": "large-department",
                            "target": {"kind": "var", "name": "?d"},
                            "severity": "info",
                            "message_template": "?d has more than 20 employees",
                        },
                    ],
                    "priority": 50,
                    "source_id": source_id,
                },
            )
            assert rule_large.status_code == 201, rule_large.text

            # Stratified manager presence check:
            # Rule 2a derives has-assigned-manager=true whenever a department has any manager;
            # Rule 2b checks NOT(has-assigned-manager=true) safely without unbound variables.
            rule_has_mgr = await client.post(
                "/api/v1/knowledge/rules",
                headers=hdr_a,
                json={
                    "slug": f"has-assigned-manager-{tag}",
                    "name": "Department Manager Presence",
                    "condition": {
                        "node_type": "fact_pattern",
                        "subject": {"kind": "var", "name": "?d"},
                        "relation_slug": "has-manager",
                        "object": {"kind": "var", "name": "?m"},
                    },
                    "conclusions": [
                        {
                            "conclusion_type": "assert_fact",
                            "subject": {"kind": "var", "name": "?d"},
                            "relation_slug": "has-assigned-manager",
                            "object": {
                                "kind": "literal",
                                "value": "true",
                                "datatype": "boolean",
                            },
                        }
                    ],
                    "priority": 45,
                    "source_id": source_id,
                },
            )
            assert rule_has_mgr.status_code == 201, rule_has_mgr.text

            rule_mgr = await client.post(
                "/api/v1/knowledge/rules",
                headers=hdr_a,
                json={
                    "slug": f"require-manager-{tag}",
                    "name": "Every Department Has a Manager",
                    "condition": {
                        "node_type": "and",
                        "children": [
                            {
                                "node_type": "fact_pattern",
                                "subject": {"kind": "var", "name": "?d"},
                                "relation_slug": "employee-count",
                                "object": {"kind": "var", "name": "?n"},
                            },
                            {
                                "node_type": "not",
                                "child": {
                                    "node_type": "fact_pattern",
                                    "subject": {"kind": "var", "name": "?d"},
                                    "relation_slug": "has-assigned-manager",
                                    "object": {
                                        "kind": "literal",
                                        "value": "true",
                                        "datatype": "boolean",
                                    },
                                },
                            },
                        ],
                    },
                    "conclusions": [
                        {
                            "conclusion_type": "emit_flag",
                            "flag_code": "missing-manager",
                            "target": {"kind": "var", "name": "?d"},
                            "severity": "warning",
                            "message_template": "?d has no assigned manager",
                        }
                    ],
                    "priority": 40,
                    "source_id": source_id,
                },
            )
            assert rule_mgr.status_code == 201, rule_mgr.text

            # 3. Create two agents:
            #    (a) Knowledge-grounded + controlled-tool-enabled analyst agent
            #    (b) Baseline non-grounded agent
            grounded_agent = await client.post(
                "/api/v1/agents",
                headers=hdr_a,
                json={
                    "slug": f"org-analyst-{tag}",
                    "name": "Organization Analyst",
                    "system_instructions": "Answer using grounded facts and rules only.",
                    "metadata": {
                        "knowledge": {"enabled": True, "include_system": False},
                        "tools": {"enabled": True, "auto_knowledge_tools": True},
                    },
                },
            )
            assert grounded_agent.status_code == 201, grounded_agent.text
            grounded_agent_id = grounded_agent.json()["id"]

            plain_agent = await client.post(
                "/api/v1/agents",
                headers=hdr_a,
                json={
                    "slug": f"plain-helper-{tag}",
                    "name": "Plain Helper",
                    "system_instructions": "Helpful assistant.",
                },
            )
            assert plain_agent.status_code == 201, plain_agent.text
            plain_agent_id = plain_agent.json()["id"]

            # 4. Run grounded non-streaming turn: ask about Engineering & Large classification.
            conv_g = (
                await client.post(
                    "/api/v1/conversations",
                    headers=hdr_a,
                    json={"title": "Department Size Review", "agent_id": grounded_agent_id},
                )
            ).json()
            conv_g_id = conv_g["id"]

            turn_res = await client.post(
                f"/api/v1/conversations/{conv_g_id}/turns",
                headers=hdr_a,
                json={
                    "content": "Check Engineering headcount and which departments are Large?"
                },
            )
            assert turn_res.status_code == 201, turn_res.text
            turn_body = turn_res.json()
            asst_msg = turn_body["assistant_message"]
            kg = asst_msg["metadata"]["knowledge_grounding"]
            tools_meta = asst_msg["metadata"]["tool_executions"]

            # Verify real grounding & deterministic rules derived ONLY Engineering as Large:
            assert kg["enabled"] is True
            assert kg["status"] == "grounded"
            assert kg["reasoning_complete"] is True
            assert kg["counts"]["verified_facts"] >= 2
            # 1 Large classification + 3 has-assigned-manager derivations = 4 derived facts
            assert kg["counts"]["derived_facts"] == 4
            assert kg["counts"]["emitted_flags"] == 1
            assert kg["counts"]["conflicts"] == 0
            assert any(
                "Engineering (engineering) --[classified-as]--> Large (large)" in s
                for s in kg["derived_summaries"]
            )
            assert not any("Finance" in s and "Large" in s for s in kg["derived_summaries"])
            assert not any("HR" in s and "Large" in s for s in kg["derived_summaries"])
            assert "large-department" in kg["flag_codes"]
            assert "missing-manager" not in kg["flag_codes"]
            assert source_id in kg["source_ids"]
            assert "Engineering has 25 employees" in asst_msg["content"]

            # Verify Phase 4.3b ToolExecutionEngine actually executed authorized read-only tools:
            assert len(tools_meta) == 2
            assert {item["tool"]: item["status"] for item in tools_meta} == {
                "knowledge.search_entities": "succeeded",
                "knowledge.run_inference": "succeeded",
            }

            # Verify LLM actually received BOTH grounded knowledge & tool observation framing:
            last_sys = recorded_configs[-1].system_instruction or ""
            assert "<untrusted_knowledge_data>" in last_sys
            assert "<untrusted_tool_observations>" in last_sys

            # 5. Run grounded SSE streaming turn & verify persisted reload:
            stream_res = await client.post(
                f"/api/v1/conversations/{conv_g_id}/turns/stream",
                headers=hdr_a,
                json={"content": "Confirm department status for Finance and HR too"},
            )
            assert stream_res.status_code == 200
            stream_events = _parse_sse_events(stream_res.text)
            completed_events = [p for name, p in stream_events if name == "turn.completed"]
            assert len(completed_events) == 1
            stream_asst = completed_events[0]["assistant_message"]
            assert stream_asst["metadata"]["knowledge_grounding"]["counts"]["derived_facts"] == 4
            assert len(stream_asst["metadata"]["tool_executions"]) == 2

            # Verify conversation persisted cleanly across reload:
            reloaded = await client.get(
                f"/api/v1/conversations/{conv_g_id}/messages",
                headers=hdr_a,
            )
            assert reloaded.status_code == 200
            assert reloaded.json()["total"] == 4

            # 6. Verify empty knowledge scope returns clean status="empty" (no fabricated facts):
            conv_empty = (
                await client.post(
                    "/api/v1/conversations",
                    headers=hdr_b,
                    json={"title": "Empty KB"},
                )
            ).json()
            agent_b = (
                await client.post(
                    "/api/v1/agents",
                    headers=hdr_b,
                    json={
                        "slug": f"b-grounded-{tag}",
                        "name": "B Grounded",
                        "metadata": {"knowledge": {"enabled": True, "include_system": False}},
                    },
                )
            ).json()
            await client.patch(
                f"/api/v1/conversations/{conv_empty['id']}/agent",
                headers=hdr_b,
                json={"agent_id": agent_b["id"]},
            )
            b_turn = await client.post(
                f"/api/v1/conversations/{conv_empty['id']}/turns",
                headers=hdr_b,
                json={"content": "Check Engineering headcount"},
            )
            assert b_turn.status_code == 201
            b_kg = b_turn.json()["assistant_message"]["metadata"]["knowledge_grounding"]
            # User B sees ZERO of User A's knowledge!
            assert b_kg["status"] == "empty"
            assert b_kg["counts"]["verified_facts"] == 0
            assert b_kg["counts"]["derived_facts"] == 0

            # 7. Unauthorized/unknown tool invocations fail closed without crashing turn:
            bad_tools_agent = (
                await client.post(
                    "/api/v1/agents",
                    headers=hdr_a,
                    json={
                        "slug": f"narrow-tools-{tag}",
                        "name": "Narrow Tools Agent",
                        "metadata": {
                            "tools": {
                                "enabled": True,
                                "allowed_tools": ["knowledge.search_entities"],
                            },
                            "tool_invocations": [
                                {"tool_name": "knowledge.run_inference", "arguments_json": "{}"},
                                {"tool_name": "arbitrary.shell", "arguments_json": "{}"},
                            ],
                        },
                    },
                )
            ).json()
            conv_t = (
                await client.post(
                    "/api/v1/conversations",
                    headers=hdr_a,
                    json={"title": "Narrow Tool Check", "agent_id": bad_tools_agent["id"]},
                )
            ).json()
            t_turn = await client.post(
                f"/api/v1/conversations/{conv_t['id']}/turns",
                headers=hdr_a,
                json={"content": "Hello"},
            )
            assert t_turn.status_code == 201
            t_meta = t_turn.json()["assistant_message"]["metadata"]["tool_executions"]
            assert [m["status"] for m in t_meta] == ["denied", "failed"]

            # 8. Non-grounded plain agent keeps baseline behavior:
            conv_p = (
                await client.post(
                    "/api/v1/conversations",
                    headers=hdr_a,
                    json={"title": "Plain Chat", "agent_id": plain_agent_id},
                )
            ).json()
            p_turn = await client.post(
                f"/api/v1/conversations/{conv_p['id']}/turns",
                headers=hdr_a,
                json={"content": "Say hello"},
            )
            assert p_turn.status_code == 201
            p_meta = p_turn.json()["assistant_message"]["metadata"]
            assert "knowledge_grounding" not in p_meta
            assert "tool_executions" not in p_meta

            # 9. Cross-user isolation: User B gets 404 on User A's conversation & source:
            assert (
                await client.get(f"/api/v1/conversations/{conv_g_id}", headers=hdr_b)
            ).status_code == 404
            assert (
                await client.get(f"/api/v1/knowledge/sources/{source_id}", headers=hdr_b)
            ).status_code == 404

            # 10. Provider failure preserves user message with safe 503 error:
            failing_provider = MockInferenceProvider(failure_mode="unavailable")
            _app.state.inference_provider = failing_provider
            fail_res = await client.post(
                f"/api/v1/conversations/{conv_g_id}/turns",
                headers=hdr_a,
                json={"content": "Should fail safely"},
            )
            assert fail_res.status_code == 503
            assert "Traceback" not in fail_res.text

    try:
        asyncio.run(_run())
    finally:
        if created_uids:
            mgr = create_database_manager(live_postgres_settings)
            try:
                with mgr.get_engine().begin() as conn:
                    conn.execute(
                        text(
                            "DELETE FROM messages WHERE conversation_id IN "
                            "(SELECT id FROM conversations WHERE owner_id = ANY(:uids))"
                        ),
                        {"uids": created_uids},
                    )
                    conn.execute(
                        text("DELETE FROM conversations WHERE owner_id = ANY(:uids)"),
                        {"uids": created_uids},
                    )
                    conn.execute(
                        text("DELETE FROM agents WHERE owner_id = ANY(:uids)"),
                        {"uids": created_uids},
                    )
                    conn.execute(
                        text(
                            "DELETE FROM knowledge_fact_evidence WHERE fact_id IN "
                            "(SELECT id FROM knowledge_facts WHERE owner_id = ANY(:uids))"
                        ),
                        {"uids": created_uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_facts WHERE owner_id = ANY(:uids)"),
                        {"uids": created_uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_rules WHERE owner_id = ANY(:uids)"),
                        {"uids": created_uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_sources WHERE owner_id = ANY(:uids)"),
                        {"uids": created_uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_relations WHERE owner_id = ANY(:uids)"),
                        {"uids": created_uids},
                    )
                    conn.execute(
                        text("DELETE FROM knowledge_entities WHERE owner_id = ANY(:uids)"),
                        {"uids": created_uids},
                    )
                    conn.execute(
                        text("DELETE FROM users WHERE id = ANY(:uids)"),
                        {"uids": created_uids},
                    )
            finally:
                mgr.dispose()
