"""End-to-end API tests for Phase 4.2a knowledge-grounded agent execution."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import update

from nexa_ai.core.config import Settings
from nexa_ai.core.orm import Base
from nexa_ai.inference.contracts import (
    InferenceRequest,
    InferenceResponse,
    InferenceStreamDelta,
)
from nexa_ai.inference.providers.mock import MockInferenceProvider
from nexa_ai.main import create_app
from nexa_ai.security.models import User


class _RecordingMockProvider(MockInferenceProvider):
    """Mock provider that records every InferenceRequest for grounding verification."""

    def __init__(self) -> None:
        super().__init__(default_model="nexa-mock-v1")
        self.recorded_requests: list[InferenceRequest] = []

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        self.recorded_requests.append(request)
        return await super().generate(request)

    async def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamDelta]:
        self.recorded_requests.append(request)
        async for delta in super().stream(request):
            yield delta


@asynccontextmanager
async def _open_grounded_app(
    tmp_path: Path,
    *,
    db_name: str = "grounded_api.db",
    knowledge_grounding_enabled: bool = True,
) -> AsyncIterator[tuple[Any, httpx.AsyncClient, _RecordingMockProvider]]:
    db_url = f"sqlite+pysqlite:///{(tmp_path / db_name).as_posix()}"
    settings = Settings(
        env="testing",
        database_url=db_url,  # type: ignore[arg-type]
        secret_key="test-secret-key-for-phase42a-grounded-turns-0123456789",  # type: ignore[arg-type]
        inference_provider="mock",
        inference_default_model="nexa-mock-v1",
        qdrant_url=None,
        embedding_provider="none",
        knowledge_grounding_enabled=knowledge_grounding_enabled,
        rate_limit_turns_requests=100,
        rate_limit_knowledge_mutation_requests=100,
        rate_limit_knowledge_query_requests=100,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(app.state.db_manager.get_engine())
    recorder = _RecordingMockProvider()
    async with app.router.lifespan_context(app):
        app.state.inference_provider = recorder
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            timeout=15.0,
        ) as client:
            yield app, client, recorder


async def _register_and_login(
    client: httpx.AsyncClient,
    *,
    email: str,
    display_name: str,
    password: str = "Phase42a-Strong-Pass-2026!",
) -> tuple[str, str]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "display_name": display_name, "password": password},
    )
    assert reg.status_code == 201, reg.text
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    data = login.json()
    return str(data["access_token"]), str(data["user"]["id"])


def _promote_to_admin(app: Any, user_id: str) -> None:
    sf = app.state.db_manager.get_session_factory()
    with sf() as session:
        session.execute(
            update(User).where(User.id == uuid.UUID(user_id)).values(role="admin")
        )
        session.commit()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _parse_sse_events(body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    current_event: str | None = None
    data_lines: list[str] = []
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            if current_event is not None and data_lines:
                events.append((current_event, json.loads("\n".join(data_lines))))
            current_event = None
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            current_event = line.removeprefix("event:").strip()
        elif line.startswith("data:"):
            data_lines.append(line.removeprefix("data:").strip())
    return events


@pytest.mark.anyio
async def test_grounded_turn_non_streaming_and_streaming_parity_and_read_only(
    tmp_path: Path,
) -> None:
    async with _open_grounded_app(tmp_path) as (_app, client, recorder):
        tok_a, _ = await _register_and_login(
            client,
            email="ground_parity@example.com",
            display_name="Parity User",
        )

        # Seed User A knowledge: verified fact + declarative rule deriving fact + flag.
        src = (
            await client.post(
                "/api/v1/knowledge/sources",
                headers=_auth(tok_a),
                json={"source_type": "manual", "title": "Security Policy"},
            )
        ).json()
        ent = (
            await client.post(
                "/api/v1/knowledge/entities",
                headers=_auth(tok_a),
                json={"slug": "billing-svc", "name": "Billing Service", "entity_type": "service"},
            )
        ).json()
        rel_in = (
            await client.post(
                "/api/v1/knowledge/relations",
                headers=_auth(tok_a),
                json={"slug": "has-risk", "name": "Has Risk"},
            )
        ).json()
        await client.post(
            "/api/v1/knowledge/relations",
            headers=_auth(tok_a),
            json={"slug": "requires-audit", "name": "Requires Audit"},
        )
        fact = (
            await client.post(
                "/api/v1/knowledge/facts",
                headers=_auth(tok_a),
                json={
                    "subject_entity_id": ent["id"],
                    "relation_id": rel_in["id"],
                    "object_value": "critical",
                    "object_datatype": "string",
                    "verification_status": "verified",
                    "evidence": [{"source_id": src["id"], "locator": "pol-1"}],
                },
            )
        ).json()
        rule_resp = await client.post(
            "/api/v1/knowledge/rules",
            headers=_auth(tok_a),
            json={
                "slug": "critical-audit-rule",
                "name": "Critical Audit Rule",
                "condition": {
                    "node_type": "fact_pattern",
                    "subject": {"kind": "var", "name": "?x"},
                    "relation_slug": "has-risk",
                    "object": {"kind": "literal", "value": "critical", "datatype": "string"},
                },
                "conclusions": [
                    {
                        "conclusion_type": "assert_fact",
                        "subject": {"kind": "var", "name": "?x"},
                        "relation_slug": "requires-audit",
                        "object": {"kind": "literal", "value": "true", "datatype": "boolean"},
                    },
                    {
                        "conclusion_type": "emit_flag",
                        "flag_code": "audit-required",
                        "target": {"kind": "var", "name": "?x"},
                        "severity": "warning",
                        "message_template": "Audit required for ?x",
                    },
                ],
            },
        )
        assert rule_resp.status_code == 201, rule_resp.text

        # Create opted-in private agent (even attempting persist_derived=True must be ignored).
        agent = (
            await client.post(
                "/api/v1/agents",
                headers=_auth(tok_a),
                json={
                    "slug": "ops-grounded",
                    "name": "Ops Grounded",
                    "system_instructions": "Be concise and accurate.",
                    "metadata": {"knowledge": {"enabled": True, "persist_derived": True}},
                },
            )
        ).json()

        conv = (
            await client.post(
                "/api/v1/conversations",
                headers=_auth(tok_a),
                json={"title": "Grounded Chat", "agent_id": agent["id"]},
            )
        ).json()

        # 1. Non-streaming turn.
        turn_resp = await client.post(
            f"/api/v1/conversations/{conv['id']}/turns",
            headers=_auth(tok_a),
            json={"content": "What is the risk status of billing-svc?"},
        )
        assert turn_resp.status_code == 201, turn_resp.text
        non_stream_meta = turn_resp.json()["assistant_message"]["metadata"]["knowledge_grounding"]
        assert non_stream_meta["enabled"] is True
        assert non_stream_meta["status"] == "grounded"
        assert non_stream_meta["reasoning_complete"] is True
        assert non_stream_meta["counts"]["verified_facts"] == 1
        assert non_stream_meta["counts"]["derived_facts"] == 1
        assert non_stream_meta["counts"]["emitted_flags"] == 1
        assert fact["id"] in non_stream_meta["fact_ids"]
        assert src["id"] in non_stream_meta["source_ids"]
        assert "critical-audit-rule@v1" in non_stream_meta["rule_refs"]
        assert "audit-required" in non_stream_meta["flag_codes"]

        req_non_stream = recorder.recorded_requests[-1]
        assert req_non_stream.config.system_instruction is not None
        assert "Billing Service (billing-svc)" in req_non_stream.config.system_instruction
        assert "DERIVED (not verified)" in req_non_stream.config.system_instruction
        assert "audit-required" in req_non_stream.config.system_instruction

        # 2. Streaming turn on same conversation: exact parity and NO new SSE event types.
        stream_resp = await client.post(
            f"/api/v1/conversations/{conv['id']}/turns/stream",
            headers=_auth(tok_a),
            json={"content": "Confirm audit requirement for billing-svc"},
        )
        assert stream_resp.status_code == 200, stream_resp.text
        sse_events = _parse_sse_events(stream_resp.text)
        event_names = [name for name, _ in sse_events]
        assert event_names[0] == "turn.started"
        assert event_names[-1] == "turn.completed"
        assert set(event_names) <= {"turn.started", "message.delta", "turn.completed"}

        completed_payload = sse_events[-1][1]
        stream_meta = completed_payload["assistant_message"]["metadata"]["knowledge_grounding"]
        assert stream_meta == non_stream_meta

        req_stream = recorder.recorded_requests[-1]
        assert req_stream.config.system_instruction == req_non_stream.config.system_instruction

        # 3. Strictly read-only: NO derived facts were persisted to DB!
        facts_after = (
            await client.get("/api/v1/knowledge/facts", headers=_auth(tok_a))
        ).json()
        assert facts_after["total"] == 1


@pytest.mark.anyio
async def test_backward_compatibility_and_server_toggle(tmp_path: Path) -> None:
    async with _open_grounded_app(tmp_path, db_name="compat.db") as (_app, client, recorder):
        tok, _ = await _register_and_login(
            client,
            email="compat_u@example.com",
            display_name="Compat User",
        )
        # Legacy conversation without bound agent -> zero grounding.
        conv_legacy = (
            await client.post(
                "/api/v1/conversations",
                headers=_auth(tok),
                json={"title": "Legacy"},
            )
        ).json()
        r_leg = await client.post(
            f"/api/v1/conversations/{conv_legacy['id']}/turns",
            headers=_auth(tok),
            json={"content": "Hello legacy"},
        )
        assert r_leg.status_code == 201
        assert "knowledge_grounding" not in r_leg.json()["assistant_message"]["metadata"]
        assert (
            recorder.recorded_requests[-1].config.system_instruction is None
            or "[Grounded Knowledge Context"
            not in recorder.recorded_requests[-1].config.system_instruction
        )

        # Agent WITHOUT explicit opt-in -> zero grounding.
        plain_agent = (
            await client.post(
                "/api/v1/agents",
                headers=_auth(tok),
                json={"slug": "plain-agent", "name": "Plain Agent"},
            )
        ).json()
        conv_plain = (
            await client.post(
                "/api/v1/conversations",
                headers=_auth(tok),
                json={"title": "Plain", "agent_id": plain_agent["id"]},
            )
        ).json()
        r_plain = await client.post(
            f"/api/v1/conversations/{conv_plain['id']}/turns",
            headers=_auth(tok),
            json={"content": "Hello plain"},
        )
        assert r_plain.status_code == 201
        assert "knowledge_grounding" not in r_plain.json()["assistant_message"]["metadata"]

    # Server master switch disabled -> even opted-in agent has grounding disabled.
    async with _open_grounded_app(
        tmp_path,
        db_name="master_off.db",
        knowledge_grounding_enabled=False,
    ) as (_app, client, recorder):
        tok2, _ = await _register_and_login(
            client,
            email="master_off@example.com",
            display_name="Master Off",
        )
        opted = (
            await client.post(
                "/api/v1/agents",
                headers=_auth(tok2),
                json={
                    "slug": "opted-off",
                    "name": "Opted Off",
                    "metadata": {"knowledge": {"enabled": True}},
                },
            )
        ).json()
        conv_off = (
            await client.post(
                "/api/v1/conversations",
                headers=_auth(tok2),
                json={"title": "Off", "agent_id": opted["id"]},
            )
        ).json()
        r_off = await client.post(
            f"/api/v1/conversations/{conv_off['id']}/turns",
            headers=_auth(tok2),
            json={"content": "Check anything"},
        )
        assert r_off.status_code == 201
        assert "knowledge_grounding" not in r_off.json()["assistant_message"]["metadata"]


@pytest.mark.anyio
async def test_grounded_turn_multi_user_isolation(tmp_path: Path) -> None:
    async with _open_grounded_app(tmp_path, db_name="isolation.db") as (app, client, recorder):
        tok_a, _ = await _register_and_login(
            client,
            email="iso_a@example.com",
            display_name="Iso A",
        )
        tok_b, _ = await _register_and_login(
            client,
            email="iso_b@example.com",
            display_name="Iso B",
        )
        tok_admin, uid_admin = await _register_and_login(
            client,
            email="iso_admin@example.com",
            display_name="Iso Admin",
        )
        _promote_to_admin(app, uid_admin)

        # User A creates private secret entity, fact, and rule.
        src_a = (
            await client.post(
                "/api/v1/knowledge/sources",
                headers=_auth(tok_a),
                json={"source_type": "manual", "title": "User A Secret Doc"},
            )
        ).json()
        ent_a = (
            await client.post(
                "/api/v1/knowledge/entities",
                headers=_auth(tok_a),
                json={"slug": "secret-vault", "name": "Secret Vault", "entity_type": "service"},
            )
        ).json()
        rel_a = (
            await client.post(
                "/api/v1/knowledge/relations",
                headers=_auth(tok_a),
                json={"slug": "secret-code", "name": "Secret Code"},
            )
        ).json()
        await client.post(
            "/api/v1/knowledge/facts",
            headers=_auth(tok_a),
            json={
                "subject_entity_id": ent_a["id"],
                "relation_id": rel_a["id"],
                "object_value": "ALPHA-999",
                "object_datatype": "string",
                "verification_status": "verified",
                "evidence": [{"source_id": src_a["id"], "locator": "s-1"}],
            },
        )

        # Admin creates a shared system agent with knowledge grounding enabled.
        sys_agent = (
            await client.post(
                "/api/v1/agents/system",
                headers=_auth(tok_admin),
                json={
                    "slug": "shared-grounded-sys",
                    "name": "Shared Grounded System Agent",
                    "metadata": {"knowledge": {"enabled": True}},
                },
            )
        ).json()

        # User B runs a turn with the shared system agent asking about User A's secret-vault.
        conv_b = (
            await client.post(
                "/api/v1/conversations",
                headers=_auth(tok_b),
                json={"title": "B Chat", "agent_id": sys_agent["id"]},
            )
        ).json()
        turn_b = await client.post(
            f"/api/v1/conversations/{conv_b['id']}/turns",
            headers=_auth(tok_b),
            json={"content": "What is the secret-code for secret-vault?"},
        )
        assert turn_b.status_code == 201, turn_b.text
        meta_b = turn_b.json()["assistant_message"]["metadata"]["knowledge_grounding"]
        assert meta_b["status"] == "empty"
        assert meta_b["counts"]["verified_facts"] == 0
        assert meta_b["fact_ids"] == []
        sys_instr_b = recorder.recorded_requests[-1].config.system_instruction or ""
        assert "ALPHA-999" not in sys_instr_b
        assert "Secret Vault" not in sys_instr_b


@pytest.mark.anyio
async def test_streaming_cancellation_during_grounding_and_degraded_fallback(
    tmp_path: Path,
) -> None:
    import asyncio

    from nexa_ai.api.dependencies import get_knowledge_grounding_service

    async with _open_grounded_app(tmp_path, db_name="cancel_degrade.db") as (
        app,
        client,
        recorder,
    ):
        tok, uid = await _register_and_login(
            client,
            email="cancel_g@example.com",
            display_name="Cancel G",
        )
        agent = (
            await client.post(
                "/api/v1/agents",
                headers=_auth(tok),
                json={
                    "slug": "cancel-grounded",
                    "name": "Cancel Grounded",
                    "metadata": {"knowledge": {"enabled": True}},
                },
            )
        ).json()
        conv = (
            await client.post(
                "/api/v1/conversations",
                headers=_auth(tok),
                json={"title": "Cancel Chat", "agent_id": agent["id"]},
            )
        ).json()

        # 1. Unexpected grounding error degrades safely AND informs LLM via degraded context_block.
        class _ExplodingGroundingService:
            def resolve_policy(self, agent_snapshot: Any) -> Any:
                from nexa_ai.intelligence.grounding import resolve_grounding_policy

                return resolve_grounding_policy(agent_snapshot, server_enabled=True)

            async def ground_turn(self, **kwargs: Any) -> Any:
                raise RuntimeError("secret-db-internal-boom")

        app.dependency_overrides[get_knowledge_grounding_service] = (
            lambda: _ExplodingGroundingService()
        )
        try:
            resp = await client.post(
                f"/api/v1/conversations/{conv['id']}/turns",
                headers=_auth(tok),
                json={"content": "Check degraded fallback"},
            )
            assert resp.status_code == 201, resp.text
            kg = resp.json()["assistant_message"]["metadata"]["knowledge_grounding"]
            assert kg["status"] == "degraded"
            assert kg["reasoning_complete"] is False
            assert kg["termination_reason"] == "error"
            sys_instr = recorder.recorded_requests[-1].config.system_instruction or ""
            assert "STATUS NOTICE: DEGRADED / UNAVAILABLE" in sys_instr
            assert "secret-db-internal-boom" not in sys_instr
        finally:
            app.dependency_overrides.pop(get_knowledge_grounding_service, None)

        # 2. Streaming cancellation during grounding emits turn.started -> turn.cancelled
        #    without calling LLM or persisting an assistant message.
        calls_before = len(recorder.recorded_requests)

        class _CancellingGroundingService:
            def resolve_policy(self, agent_snapshot: Any) -> Any:
                from nexa_ai.intelligence.grounding import resolve_grounding_policy

                return resolve_grounding_policy(agent_snapshot, server_enabled=True)

            async def ground_turn(self, **kwargs: Any) -> Any:
                app.state.active_turn_guard.request_cancel(
                    uuid.UUID(uid),
                    uuid.UUID(conv["id"]),
                    reason="user_cancelled",
                )
                await asyncio.sleep(0)
                from nexa_ai.intelligence.grounding import KnowledgeGroundingResult

                return KnowledgeGroundingResult(
                    enabled=True,
                    status="degraded",
                    reasoning_complete=False,
                    reasoning_truncated=True,
                    termination_reason="cancelled",
                )

        app.dependency_overrides[get_knowledge_grounding_service] = (
            lambda: _CancellingGroundingService()
        )
        try:
            stream_resp = await client.post(
                f"/api/v1/conversations/{conv['id']}/turns/stream",
                headers=_auth(tok),
                json={"content": "Cancel me during grounding"},
            )
            assert stream_resp.status_code == 200, stream_resp.text
            events = _parse_sse_events(stream_resp.text)
            assert [name for name, _ in events] == ["turn.started", "turn.cancelled"]
            assert len(recorder.recorded_requests) == calls_before
        finally:
            app.dependency_overrides.pop(get_knowledge_grounding_service, None)


@pytest.mark.anyio
async def test_unified_assistant_conversation_auto_routes_intent_and_grounds_turns(
    tmp_path: Path,
) -> None:
    """Unified Nexa-AI conversations route user turns automatically without explicit agent_id."""
    async with _open_grounded_app(
        tmp_path, db_name="unified_routing.db"
    ) as (_app, client, _recorder):
        tok, _ = await _register_and_login(
            client,
            email="unified@example.com",
            display_name="Unified Tester",
        )

        src_resp = await client.post(
            "/api/v1/knowledge/sources",
            headers=_auth(tok),
            json={"source_type": "manual", "title": "HR Policy"},
        )
        assert src_resp.status_code == 201, src_resp.text
        src_id = src_resp.json()["id"]

        ent_s = (
            await client.post(
                "/api/v1/knowledge/entities",
                headers=_auth(tok),
                json={"slug": "remote-work", "name": "Remote Work Policy", "entity_type": "policy"},
            )
        ).json()
        rel = (
            await client.post(
                "/api/v1/knowledge/relations",
                headers=_auth(tok),
                json={"slug": "requires-approval-days", "name": "Requires Approval After Days"},
            )
        ).json()
        fact_resp = await client.post(
            "/api/v1/knowledge/facts",
            headers=_auth(tok),
            json={
                "subject_entity_id": ent_s["id"],
                "relation_id": rel["id"],
                "object_value": "5",
                "object_datatype": "number",
                "verification_status": "verified",
                "evidence": [{"source_id": src_id, "excerpt": "Approval required after 5 days"}],
            },
        )
        assert fact_resp.status_code == 201, fact_resp.text

        # Create unified conversation (agent_id omitted, unified_assistant metadata true).
        conv = (
            await client.post(
                "/api/v1/conversations",
                headers=_auth(tok),
                json={
                    "title": "Unified Assistant Thread",
                    "metadata": {"unified_assistant": True},
                },
            )
        ).json()
        assert conv["agent_id"] is None

        # 1. Fact lookup intent activates grounding & permitted tools with zero denied statuses.
        knowledge_turn = await client.post(
            f"/api/v1/conversations/{conv['id']}/turns",
            headers=_auth(tok),
            json={"content": "How many approval days does Remote Work require?"},
        )
        assert knowledge_turn.status_code == 201, knowledge_turn.text
        meta_k = knowledge_turn.json()["assistant_message"]["metadata"]
        assert meta_k["intent_route"]["intent"] == "fact_lookup"
        assert meta_k["intent_route"]["knowledge_enabled"] is True
        assert meta_k["knowledge_grounding"]["enabled"] is True
        assert meta_k["knowledge_grounding"]["status"] in {"grounded", "empty"}
        assert all(
            rec.get("status") != "denied"
            for rec in meta_k.get("tool_executions", [])
        )

        # 2. Pure greeting routes as general_chat without forcing unnecessary knowledge retrieval.
        chat_turn = await client.post(
            f"/api/v1/conversations/{conv['id']}/turns",
            headers=_auth(tok),
            json={"content": "Hello!"},
        )
        assert chat_turn.status_code == 201, chat_turn.text
        meta_c = chat_turn.json()["assistant_message"]["metadata"]
        assert meta_c["intent_route"]["intent"] == "general_chat"
        assert meta_c["intent_route"]["knowledge_enabled"] is False
        assert "knowledge_grounding" not in meta_c

        # 3. Streaming relationship query completes cleanly with no denied tools or leaked agent_id.
        stream_resp = await client.post(
            f"/api/v1/conversations/{conv['id']}/turns/stream",
            headers=_auth(tok),
            json={"content": "Show relationships linked to Remote Work"},
        )
        assert stream_resp.status_code == 200, stream_resp.text
        events = _parse_sse_events(stream_resp.text)
        completed_events = [data for name, data in events if name == "turn.completed"]
        assert len(completed_events) == 1
        streamed_meta = completed_events[0]["assistant_message"]["metadata"]
        assert streamed_meta["intent_route"]["intent"] == "relationship_query"
        assert "agent_id" not in streamed_meta
        assert all(
            rec.get("status") != "denied"
            for rec in streamed_meta.get("tool_executions", [])
        )

