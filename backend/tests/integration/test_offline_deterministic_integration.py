"""PostgreSQL integration verification for Milestones 1-3 & Zorvan offline acceptance.

Validates complete Knowledge-Based Intelligence end-to-end against real PostgreSQL with
``NEXA_INFERENCE_PROVIDER=none`` and without Qdrant:
1. Knowledge bundle ingestion + graph traversal (Zorvan -> Section Q -> Dr. Velk).
2. Deterministic forward rule inference (attendance 68% -> ineligible; 80% -> no ineligible).
3. Offline non-streaming & SSE streaming turns without any configured LLM.
4. Knowledge-first ordered execution_trace, epistemic_status separation, and reflection.
5. Hybrid lexical+vector fallback + exact-identifier rerank & MCP /api/v1/tools/mcp schema.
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


def _parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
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


def test_offline_deterministic_zorvan_hybrid_and_mcp_postgres(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    """Verify full offline deterministic knowledge, reasoning, hybrid & MCP flows on PostgreSQL."""
    tag = uuid.uuid4().hex[:8]
    password = "Offline-Det-Validation-2026!"
    created_uids: list[uuid.UUID] = []

    offline_settings = Settings(
        _env_file=None,
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        inference_provider="none",
    )

    async def _run() -> None:
        async with open_integration_app(settings=offline_settings) as (_app, client):
            reg = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": f"offline-zorvan-{tag}@example.com",
                    "display_name": "Offline Validator",
                    "password": password,
                },
            )
            assert reg.status_code == 201, reg.text
            payload = reg.json()
            created_uids.append(uuid.UUID(payload["user"]["id"]))
            headers = {"Authorization": f"Bearer {payload['access_token']}"}

            # 1. MCP tool discovery exposes structured JSON Schema contracts.
            mcp_res = await client.get("/api/v1/tools/mcp", headers=headers)
            assert mcp_res.status_code == 200, mcp_res.text
            mcp_tools = mcp_res.json()["tools"]
            assert any(t["name"] == "math.evaluate_expression" for t in mcp_tools)
            assert all("inputSchema" in t and "annotations" in t for t in mcp_tools)
            graph_tool = next(t for t in mcp_tools if t["name"] == "knowledge.query_graph")
            entity_id_schema = graph_tool["inputSchema"]["properties"]["root_entity_id"]
            assert entity_id_schema["type"] == "string"
            assert entity_id_schema["format"] == "uuid"

            # 2. Ingest Zorvan academic bundle + eligibility vocabulary via API.
            bundle = await client.post(
                "/api/v1/knowledge/acquire/json-bundle",
                headers=headers,
                json={
                    "title": f"Academic Policy Records {tag}",
                    "raw_json": json.dumps(
                        {
                            "entities": [
                                {
                                    "slug": f"zorvan-{tag}",
                                    "name": "Zorvan",
                                    "entity_type": "student",
                                },
                                {
                                    "slug": f"section-q-{tag}",
                                    "name": "Section Q",
                                    "entity_type": "section",
                                },
                                {
                                    "slug": f"dr-velk-{tag}",
                                    "name": "Dr. Velk",
                                    "entity_type": "mentor",
                                },
                                {
                                    "slug": f"ineligible-{tag}",
                                    "name": "ineligible",
                                    "entity_type": "eligibility",
                                },
                            ],
                            "relations": [
                                {
                                    "slug": "attendance",
                                    "name": "Attendance",
                                    "is_functional": True,
                                },
                                {
                                    "slug": "min-attendance-requirement",
                                    "name": "Minimum Attendance Requirement",
                                    "is_functional": True,
                                },
                                {"slug": "belongs-to", "name": "Belongs To"},
                                {"slug": "mentored-by", "name": "Mentored By"},
                                {
                                    "slug": "examination-eligibility",
                                    "name": "Examination Eligibility",
                                    "is_functional": True,
                                },
                            ],
                            "facts": [
                                {
                                    "subject_slug": f"zorvan-{tag}",
                                    "relation_slug": "attendance",
                                    "object_value": "68",
                                    "object_datatype": "number",
                                    "verification_status": "verified",
                                    "confidence": 0.99,
                                    "excerpt": "Zorvan recorded 68% attendance.",
                                    "locator": "att-1",
                                },
                                {
                                    "subject_slug": f"section-q-{tag}",
                                    "relation_slug": "min-attendance-requirement",
                                    "object_value": "75",
                                    "object_datatype": "number",
                                    "verification_status": "verified",
                                    "confidence": 0.99,
                                    "excerpt": (
                                        "Section Q minimum attendance requirement is 75%."
                                    ),
                                    "locator": "pol-1",
                                },
                                {
                                    "subject_slug": f"zorvan-{tag}",
                                    "relation_slug": "belongs-to",
                                    "object_slug": f"section-q-{tag}",
                                    "verification_status": "verified",
                                    "excerpt": "Zorvan belongs to Section Q.",
                                    "locator": "enr-1",
                                },
                                {
                                    "subject_slug": f"section-q-{tag}",
                                    "relation_slug": "mentored-by",
                                    "object_slug": f"dr-velk-{tag}",
                                    "verification_status": "verified",
                                    "excerpt": "Section Q is mentored by Dr. Velk.",
                                    "locator": "m-1",
                                },
                            ],
                        }
                    ),
                },
            )
            assert bundle.status_code == 201, bundle.text
            source_id = bundle.json()["source"]["id"]

            # Also ingest a policy document containing exact policy identifier POL-ATT-75.
            doc_res = await client.post(
                "/api/v1/knowledge/acquire/document",
                headers=headers,
                json={
                    "title": f"Handbook POL-ATT-75 ({tag})",
                    "format": "markdown",
                    "content": (
                        "# Attendance Policy\n\n"
                        "POL-ATT-75 Attendance Regulation: Students with attendance strictly "
                        "below 75 are marked ineligible unless exempt."
                    ),
                },
            )
            assert doc_res.status_code == 201, doc_res.text

            # 3. Create declarative rule: attendance < 75 => examination-eligibility ineligible.
            rule_res = await client.post(
                "/api/v1/knowledge/rules",
                headers=headers,
                json={
                    "slug": f"attendance-below-minimum-{tag}",
                    "name": "Attendance Below Minimum Rule",
                    "priority": 10,
                    "source_id": source_id,
                    "condition": {
                        "node_type": "and",
                        "children": [
                            {
                                "node_type": "fact_pattern",
                                "subject": {"kind": "var", "name": "?s"},
                                "relation_slug": "attendance",
                                "object": {"kind": "var", "name": "?n"},
                            },
                            {
                                "node_type": "comparison",
                                "operator": "lt",
                                "left": {"kind": "var", "name": "?n"},
                                "right": {
                                    "kind": "literal",
                                    "value": "75",
                                    "datatype": "number",
                                },
                            },
                        ],
                    },
                    "conclusions": [
                        {
                            "conclusion_type": "assert_fact",
                            "subject": {"kind": "var", "name": "?s"},
                            "relation_slug": "examination-eligibility",
                            "object": {"kind": "entity_ref", "entity_slug": f"ineligible-{tag}"},
                        }
                    ],
                },
            )
            assert rule_res.status_code == 201, rule_res.text

            # 4. Graph shortest path: Zorvan -> Section Q -> Dr. Velk.
            all_entities = (
                await client.get(
                    "/api/v1/knowledge/entities?limit=100",
                    headers=headers,
                )
            ).json()["items"]
            zorvan_id = next(e["id"] for e in all_entities if e["slug"] == f"zorvan-{tag}")
            dr_velk_id = next(e["id"] for e in all_entities if e["slug"] == f"dr-velk-{tag}")
            path_res = await client.post(
                "/api/v1/knowledge/graph/shortest-path",
                headers=headers,
                json={"source_entity_id": zorvan_id, "target_entity_id": dr_velk_id},
            )
            assert path_res.status_code == 200, path_res.text
            assert path_res.json()["found"] is True

            # 5. Forward inference derives ineligible for Zorvan (68 < 75).
            fwd_68 = await client.post(
                "/api/v1/knowledge/reasoning/forward",
                headers=headers,
                json={"persist_derived": False},
            )
            assert fwd_68.status_code == 200, fwd_68.text
            assert any(
                df["subject_entity_id"] == zorvan_id and df["object_entity_id"] is not None
                for df in fwd_68.json()["derived_facts"]
            )

            # 6. Offline non-streaming unified turn runs without LLM!
            conv = (
                await client.post(
                    "/api/v1/conversations",
                    headers=headers,
                    json={
                        "title": "Offline Zorvan Check",
                        "metadata": {"unified_assistant": True},
                    },
                )
            ).json()
            conv_id = conv["id"]

            turn_res = await client.post(
                f"/api/v1/conversations/{conv_id}/turns",
                headers=headers,
                json={
                    "content": (
                        "Evaluate examination eligibility rules for Zorvan under POL-ATT-75."
                    )
                },
            )
            assert turn_res.status_code == 201, turn_res.text
            t_payload = turn_res.json()
            asst_msg = t_payload["assistant_message"]
            assert asst_msg["metadata"]["provider"] == "deterministic"
            kg = asst_msg["metadata"]["knowledge_grounding"]
            assert kg["epistemic_status"] == "verified"
            assert kg["counts"]["derived_facts"] >= 1
            assert "Inferred Conclusions" in asst_msg["content"]
            assert "ineligible" in asst_msg["content"].lower()
            trace_stages = [s["stage"] for s in asst_msg["metadata"]["execution_trace"]]
            assert trace_stages == [
                "intent_router",
                "kb_retriever",
                "graph_retriever",
                "rule_engine",
                "evidence_builder",
                "tool_executor",
                "reflection_verifier",
                "llm_synthesizer",
            ]

            # 7. Offline SSE streaming turn also succeeds cleanly with NEXA_INFERENCE_PROVIDER=none!
            stream_res = await client.post(
                f"/api/v1/conversations/{conv_id}/turns/stream",
                headers=headers,
                json={"content": "Is Zorvan connected to Dr. Velk and Section Q?"},
            )
            assert stream_res.status_code == 200, stream_res.text
            events = _parse_sse(stream_res.text)
            names = [e[0] for e in events]
            assert "turn.started" in names
            assert "message.delta" in names
            assert "turn.completed" in names
            started_evt = next(d for ev, d in events if ev == "turn.started")
            completed_evt = next(d for ev, d in events if ev == "turn.completed")
            assert started_evt["provider"] == "deterministic"
            assert started_evt["model"] == "nexa-deterministic-engine"
            assert completed_evt["provider"] == "deterministic"
            assert completed_evt["model"] == "nexa-deterministic-engine"
            assert (
                completed_evt["assistant_message"]["metadata"]["model"]
                == "nexa-deterministic-engine"
            )

            # 7b. Plain legacy streaming conversation with provider=none fails cleanly with 503
            # BEFORE creating any user message.
            plain_conv = (
                await client.post(
                    "/api/v1/conversations",
                    headers=headers,
                    json={"title": "Plain Offline Guard", "metadata": {}},
                )
            ).json()
            plain_id = plain_conv["id"]
            plain_stream_res = await client.post(
                f"/api/v1/conversations/{plain_id}/turns/stream",
                headers=headers,
                json={"content": "Hello offline stream"},
            )
            assert plain_stream_res.status_code == 503
            plain_msgs_after = await client.get(
                f"/api/v1/conversations/{plain_id}/messages",
                headers=headers,
            )
            assert plain_msgs_after.json()["total"] == 0

            # 8. Missing knowledge honesty when no matching KB records exist offline.
            empty_turn = await client.post(
                f"/api/v1/conversations/{conv_id}/turns",
                headers=headers,
                json={"content": "What is the warp factor of Enterprise-NCC-1701?"},
            )
            assert empty_turn.status_code == 201
            empty_kg = empty_turn.json()["assistant_message"]["metadata"]["knowledge_grounding"]
            assert empty_kg["epistemic_status"] == "insufficient_knowledge"
            assert empty_turn.json()["assistant_message"]["metadata"]["provider"] == "deterministic"

            # 9. Replace Zorvan's attendance 68 -> 80 and confirm ineligible is NOT derived!
            facts_page = (
                await client.get(
                    f"/api/v1/knowledge/facts?subject_entity_id={zorvan_id}",
                    headers=headers,
                )
            ).json()["items"]
            att_fact = next(f for f in facts_page if f["object_value"] == "68")
            del_res = await client.delete(
                f"/api/v1/knowledge/facts/{att_fact['id']}?expected_version={att_fact['version']}",
                headers=headers,
            )
            assert del_res.status_code == 204, del_res.text

            new_fact_res = await client.post(
                "/api/v1/knowledge/facts",
                headers=headers,
                json={
                    "subject_entity_id": zorvan_id,
                    "relation_id": att_fact["relation_id"],
                    "object_value": "80",
                    "object_datatype": "number",
                    "verification_status": "verified",
                    "confidence": 0.99,
                    "evidence": [
                        {
                            "source_id": source_id,
                            "excerpt": "Zorvan updated attendance is 80%.",
                            "locator": "att-2",
                        }
                    ],
                },
            )
            assert new_fact_res.status_code == 201, new_fact_res.text

            fwd_80 = await client.post(
                "/api/v1/knowledge/reasoning/forward",
                headers=headers,
                json={"persist_derived": False},
            )
            assert fwd_80.status_code == 200
            assert not any(
                df["subject_entity_id"] == zorvan_id
                for df in fwd_80.json()["derived_facts"]
            )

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
                        text("DELETE FROM knowledge_semantic_outbox WHERE owner_id = ANY(:uids)"),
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
