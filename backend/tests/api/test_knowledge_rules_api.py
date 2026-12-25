"""End-to-end FastAPI API tests for Phase 4.1c Rule Management & Deterministic Reasoning."""

from __future__ import annotations

import asyncio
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

from nexa_ai.api.v1.knowledge_rules import _run_cancellable_reasoning
from nexa_ai.core.config import Settings
from nexa_ai.core.orm import Base
from nexa_ai.main import create_app
from nexa_ai.security import SecurityAuditEvent, User

pytestmark = pytest.mark.api

_TEST_PW = "Phase41c-Strong-Pass-2026!"


@pytest.fixture(autouse=True)
def _isolate_nexa_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("NEXA_"):
            monkeypatch.delenv(key, raising=False)


def _sqlite_url(tmp_path: Path, name: str) -> str:
    return f"sqlite+pysqlite:///{(tmp_path / name).as_posix()}"


def _make_settings(db_url: str, **overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "app_name": "Nexa-AI-Rules-API-Test",
        "env": "testing",
        "secret_key": SecretStr(secrets.token_urlsafe(48)),
        "database_url": SecretStr(db_url),
        "cors_origins": "http://localhost:3000",
        "allowed_hosts": "testserver",
        "log_format": "json",
        "log_level": "INFO",
        "rate_limit_knowledge_mutation_requests": 100,
        "rate_limit_knowledge_ingestion_requests": 20,
        "rate_limit_knowledge_query_requests": 100,
    }
    defaults.update(overrides)
    return Settings(**defaults)


@asynccontextmanager
async def _open_test_app(
    tmp_path: Path,
    db_name: str = "knowledge_rules_api.db",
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
            timeout=15.0,
        ) as client:
            yield app, client


async def _register_and_login(
    client: httpx.AsyncClient,
    *,
    email: str,
    display_name: str,
) -> tuple[str, str]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "display_name": display_name, "password": _TEST_PW},
    )
    assert reg.status_code == 201, reg.text
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": _TEST_PW},
    )
    assert login.status_code == 200, login.text
    data = login.json()
    return str(data["access_token"]), str(data["user"]["id"])


def _promote_to_admin(app: Any, user_id: str) -> None:
    session_factory = app.state.db_manager.get_session_factory()
    with session_factory() as session:
        user = session.get(User, uuid.UUID(user_id))
        assert user is not None
        user.role = "admin"
        session.commit()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _simple_condition(rel_slug: str = "has-risk", val: str = "high") -> dict[str, Any]:
    return {
        "node_type": "and",
        "children": [
            {
                "node_type": "entity_type",
                "entity": {"kind": "var", "name": "?x"},
                "entity_type": "service",
            },
            {
                "node_type": "fact_pattern",
                "subject": {"kind": "var", "name": "?x"},
                "relation_slug": rel_slug,
                "object": {"kind": "literal", "value": val, "datatype": "string"},
            },
        ],
    }


def _simple_conclusions(rel_slug: str = "needs-review", flag_code: str = "review") -> list[Any]:
    return [
        {
            "conclusion_type": "assert_fact",
            "subject": {"kind": "var", "name": "?x"},
            "relation_slug": rel_slug,
            "object": {"kind": "literal", "value": "true", "datatype": "boolean"},
            "confidence_mode": "min_premise",
            "confidence_value": 0.9,
        },
        {
            "conclusion_type": "emit_flag",
            "flag_code": flag_code,
            "target": {"kind": "var", "name": "?x"},
            "severity": "warning",
            "message_template": "Review service ?x",
        },
    ]


@pytest.mark.anyio
async def test_rule_crud_system_endpoints_rbac_isolation_and_audit(tmp_path: Path) -> None:
    async with _open_test_app(tmp_path) as (app, client):
        audit_events: list[SecurityAuditEvent] = []

        async def _capture_audit(ev: SecurityAuditEvent) -> None:
            audit_events.append(ev)

        app.state.event_dispatcher.subscribe(SecurityAuditEvent, _capture_audit)

        # Unauthenticated rejected with 401.
        assert (await client.get("/api/v1/knowledge/rules")).status_code == 401
        assert (await client.get("/api/v1/knowledge/system/rules")).status_code == 401
        assert (
            await client.post("/api/v1/knowledge/reasoning/forward", json={})
        ).status_code == 401

        tok_a, uid_a = await _register_and_login(
            client,
            email="rules_a@example.com",
            display_name="Rules A",
        )
        tok_b, _ = await _register_and_login(
            client,
            email="rules_b@example.com",
            display_name="Rules B",
        )
        tok_admin, uid_admin = await _register_and_login(
            client,
            email="rules_admin@example.com",
            display_name="Rules Admin",
        )
        _promote_to_admin(app, uid_admin)

        # Non-admin blocked from all /system/rules endpoints with 403.
        assert (
            await client.get("/api/v1/knowledge/system/rules", headers=_auth(tok_a))
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/knowledge/system/rules",
                headers=_auth(tok_a),
                json={
                    "slug": "sys-forbidden",
                    "name": "Forbidden",
                    "condition": _simple_condition(),
                    "conclusions": _simple_conclusions(),
                },
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/knowledge/system/reasoning/forward",
                headers=_auth(tok_a),
                json={},
            )
        ).status_code == 403

        # User A creates a source and a private rule linked to that source.
        src_u = (
            await client.post(
                "/api/v1/knowledge/sources",
                headers=_auth(tok_a),
                json={"source_type": "manual", "title": "User Rule Source"},
            )
        ).json()
        create_u = await client.post(
            "/api/v1/knowledge/rules",
            headers=_auth(tok_a),
            json={
                "slug": "user-risk-rule",
                "name": "User Risk Rule",
                "description": "Flags high risk services.",
                "condition": _simple_condition(),
                "conclusions": _simple_conclusions(),
                "priority": 40,
                "source_id": src_u["id"],
                "source_locator": "section-1",
            },
        )
        assert create_u.status_code == 201, create_u.text
        u_rule = create_u.json()
        assert u_rule["scope"] == "user"
        assert u_rule["owner_id"] == uid_a
        assert u_rule["version"] == 1
        assert u_rule["is_enabled"] is True
        assert u_rule["source_id"] == src_u["id"]
        assert u_rule["source_locator"] == "section-1"

        # Admin creates a system rule.
        create_s = await client.post(
            "/api/v1/knowledge/system/rules",
            headers=_auth(tok_admin),
            json={
                "slug": "sys-policy-rule",
                "name": "System Policy Rule",
                "condition": _simple_condition(),
                "conclusions": _simple_conclusions(),
                "priority": 100,
            },
        )
        assert create_s.status_code == 201, create_s.text
        s_rule = create_s.json()
        assert s_rule["scope"] == "system"
        assert s_rule["owner_id"] is None

        # System GET endpoints return ONLY system rules and hide private user rules (404).
        sys_list = await client.get("/api/v1/knowledge/system/rules", headers=_auth(tok_admin))
        assert sys_list.status_code == 200
        assert [r["id"] for r in sys_list.json()["items"]] == [s_rule["id"]]

        sys_get_ok = await client.get(
            f"/api/v1/knowledge/system/rules/{s_rule['id']}",
            headers=_auth(tok_admin),
        )
        assert sys_get_ok.status_code == 200
        assert sys_get_ok.json()["id"] == s_rule["id"]

        sys_get_priv = await client.get(
            f"/api/v1/knowledge/system/rules/{u_rule['id']}",
            headers=_auth(tok_admin),
        )
        assert sys_get_priv.status_code == 404

        # Cross-user anti-enumeration (User B gets 404 on User A's rule; sees system rule).
        assert (
            await client.get(f"/api/v1/knowledge/rules/{u_rule['id']}", headers=_auth(tok_b))
        ).status_code == 404
        assert (
            await client.get(f"/api/v1/knowledge/rules/{s_rule['id']}", headers=_auth(tok_b))
        ).status_code == 200

        # User routes cannot mutate system rules (404 due to required_scope="user").
        assert (
            await client.patch(
                f"/api/v1/knowledge/rules/{s_rule['id']}",
                headers=_auth(tok_a),
                json={"expected_version": 1, "name": "Tamper"},
            )
        ).status_code == 404

        # Admin system routes cannot mutate private user rules (404 due to required_scope="system").
        assert (
            await client.patch(
                f"/api/v1/knowledge/system/rules/{u_rule['id']}",
                headers=_auth(tok_admin),
                json={"expected_version": 1, "name": "Admin Tamper"},
            )
        ).status_code == 404

        # User PATCH: explicit null on required field -> 422; nullable field clearing works.
        null_name = await client.patch(
            f"/api/v1/knowledge/rules/{u_rule['id']}",
            headers=_auth(tok_a),
            json={"expected_version": 1, "name": None},
        )
        assert null_name.status_code == 422

        upd_u = await client.patch(
            f"/api/v1/knowledge/rules/{u_rule['id']}",
            headers=_auth(tok_a),
            json={
                "expected_version": 1,
                "name": "Renamed User Rule",
                "priority": 55,
                "source_id": None,
                "source_locator": None,
            },
        )
        assert upd_u.status_code == 200
        assert upd_u.json()["version"] == 2
        assert upd_u.json()["priority"] == 55
        assert upd_u.json()["source_id"] is None
        assert upd_u.json()["source_locator"] == ""

        stale_u = await client.patch(
            f"/api/v1/knowledge/rules/{u_rule['id']}",
            headers=_auth(tok_a),
            json={"expected_version": 1, "name": "Stale"},
        )
        assert stale_u.status_code == 409

        # Stale expected_version on archive -> 409.
        stale_arch = await client.post(
            f"/api/v1/knowledge/rules/{u_rule['id']}/archive",
            headers=_auth(tok_a),
            json={"expected_version": 1},
        )
        assert stale_arch.status_code == 409

        arch_u = await client.post(
            f"/api/v1/knowledge/rules/{u_rule['id']}/archive",
            headers=_auth(tok_a),
            json={"expected_version": 2},
        )
        assert arch_u.status_code == 200
        assert arch_u.json()["status"] == "archived"
        assert arch_u.json()["is_enabled"] is False
        assert arch_u.json()["version"] == 3

        # Re-archiving an already-archived rule is an idempotent no-op
        # (no version bump or duplicate audit event).
        arch_audits_before = sum(1 for ev in audit_events if ev.action == "knowledge.rule_archived")
        arch_u_again = await client.post(
            f"/api/v1/knowledge/rules/{u_rule['id']}/archive",
            headers=_auth(tok_a),
            json={"expected_version": 3},
        )
        assert arch_u_again.status_code == 200
        assert arch_u_again.json()["version"] == 3
        assert (
            sum(1 for ev in audit_events if ev.action == "knowledge.rule_archived")
            == arch_audits_before
        )

        # Stale expected_version on DELETE -> 409.
        stale_del = await client.delete(
            f"/api/v1/knowledge/rules/{u_rule['id']}",
            params={"expected_version": 2},
            headers=_auth(tok_a),
        )
        assert stale_del.status_code == 409

        del_u = await client.delete(
            f"/api/v1/knowledge/rules/{u_rule['id']}",
            params={"expected_version": 3},
            headers=_auth(tok_a),
        )
        assert del_u.status_code == 204
        assert (
            await client.get(f"/api/v1/knowledge/rules/{u_rule['id']}", headers=_auth(tok_a))
        ).status_code == 404

        # Admin PATCH, archive, DELETE on system rule.
        upd_s = await client.patch(
            f"/api/v1/knowledge/system/rules/{s_rule['id']}",
            headers=_auth(tok_admin),
            json={"expected_version": 1, "is_enabled": False},
        )
        assert upd_s.status_code == 200
        assert upd_s.json()["version"] == 2
        assert upd_s.json()["is_enabled"] is False

        arch_s = await client.post(
            f"/api/v1/knowledge/system/rules/{s_rule['id']}/archive",
            headers=_auth(tok_admin),
            json={"expected_version": 2},
        )
        assert arch_s.status_code == 200
        assert arch_s.json()["version"] == 3

        del_s = await client.delete(
            f"/api/v1/knowledge/system/rules/{s_rule['id']}",
            params={"expected_version": 3},
            headers=_auth(tok_admin),
        )
        assert del_s.status_code == 204

        # Audit events recorded with safe metadata only.
        actions = {ev.action for ev in audit_events}
        assert {
            "knowledge.rule_created",
            "knowledge.rule_updated",
            "knowledge.rule_archived",
            "knowledge.rule_deleted",
            "admin.knowledge_rule_created",
            "admin.knowledge_rule_updated",
            "admin.knowledge_rule_archived",
            "admin.knowledge_rule_deleted",
        }.issubset(actions)


@pytest.mark.anyio
async def test_reasoning_endpoints_validation_conflicts_persistence_and_system_isolation(
    tmp_path: Path,
) -> None:
    async with _open_test_app(tmp_path, db_name="reasoning_api.db") as (app, client):
        audit_events: list[SecurityAuditEvent] = []

        async def _capture_audit(ev: SecurityAuditEvent) -> None:
            audit_events.append(ev)

        app.state.event_dispatcher.subscribe(SecurityAuditEvent, _capture_audit)

        tok_u, _ = await _register_and_login(
            client,
            email="reason_u@example.com",
            display_name="Reason User",
        )
        tok_admin, uid_admin = await _register_and_login(
            client,
            email="reason_admin@example.com",
            display_name="Reason Admin",
        )
        _promote_to_admin(app, uid_admin)

        # Invalid Datalog AST (unbound variable in conclusion) -> 422.
        bad_ast = await client.post(
            "/api/v1/knowledge/rules",
            headers=_auth(tok_u),
            json={
                "slug": "bad-datalog",
                "name": "Bad Datalog",
                "condition": _simple_condition(),
                "conclusions": [
                    {
                        "conclusion_type": "emit_flag",
                        "flag_code": "bad",
                        "target": {"kind": "var", "name": "?unbound"},
                    }
                ],
            },
        )
        assert bad_ast.status_code == 422

        # Invalid limits (> 30s) and invalid backward target combinations -> 422.
        assert (
            await client.post(
                "/api/v1/knowledge/reasoning/forward",
                headers=_auth(tok_u),
                json={"limits": {"max_execution_seconds": 31.0}},
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/v1/knowledge/reasoning/backward",
                headers=_auth(tok_u),
                json={
                    "subject_entity_id": str(uuid.uuid4()),
                    "relation_id": str(uuid.uuid4()),
                    "object_entity_id": str(uuid.uuid4()),
                    "object_value": "x",
                    "object_datatype": "string",
                },
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/v1/knowledge/reasoning/backward",
                headers=_auth(tok_u),
                json={
                    "subject_entity_id": str(uuid.uuid4()),
                    "relation_id": str(uuid.uuid4()),
                },
            )
        ).status_code == 422

        # Set up User KB entities, relations, source, facts, and rules.
        src = (
            await client.post(
                "/api/v1/knowledge/sources",
                headers=_auth(tok_u),
                json={"source_type": "manual", "title": "Ops Src"},
            )
        ).json()
        svc = (
            await client.post(
                "/api/v1/knowledge/entities",
                headers=_auth(tok_u),
                json={"slug": "api-svc", "name": "API Service", "entity_type": "service"},
            )
        ).json()
        rel_risk = (
            await client.post(
                "/api/v1/knowledge/relations",
                headers=_auth(tok_u),
                json={"slug": "has-risk", "name": "Has Risk"},
            )
        ).json()
        rel_review = (
            await client.post(
                "/api/v1/knowledge/relations",
                headers=_auth(tok_u),
                json={"slug": "needs-review", "name": "Needs Review", "is_functional": True},
            )
        ).json()
        await client.post(
            "/api/v1/knowledge/facts",
            headers=_auth(tok_u),
            json={
                "subject_entity_id": svc["id"],
                "relation_id": rel_risk["id"],
                "object_value": "high",
                "object_datatype": "string",
                "confidence": 0.9,
                "evidence": [{"source_id": src["id"], "locator": "f1"}],
            },
        )
        r_rev = (
            await client.post(
                "/api/v1/knowledge/rules",
                headers=_auth(tok_u),
                json={
                    "slug": "review-rule",
                    "name": "Review Rule",
                    "condition": _simple_condition("has-risk", "high"),
                    "conclusions": _simple_conclusions("needs-review", "review-flag"),
                    "priority": 50,
                },
            )
        ).json()

        # Forward chaining default persist_derived=False does NOT mutate DB.
        fwd = await client.post(
            "/api/v1/knowledge/reasoning/forward",
            headers=_auth(tok_u),
            json={},
        )
        assert fwd.status_code == 200, fwd.text
        fwd_data = fwd.json()
        assert fwd_data["complete"] is True
        assert fwd_data["truncated"] is False
        assert fwd_data["termination_reason"] == "fixpoint"
        assert len(fwd_data["derived_facts"]) == 1
        assert fwd_data["derived_facts"][0]["persisted_fact_id"] is None
        assert len(fwd_data["emitted_flags"]) == 1
        assert fwd_data["emitted_flags"][0]["message"] == "Review service api-svc"

        # Backward chaining proves needs-review(api-svc, true) via rule.
        bc = await client.post(
            "/api/v1/knowledge/reasoning/backward",
            headers=_auth(tok_u),
            json={
                "subject_entity_id": svc["id"],
                "relation_id": rel_review["id"],
                "object_value": "true",
                "object_datatype": "boolean",
            },
        )
        assert bc.status_code == 200, bc.text
        bc_data = bc.json()
        assert bc_data["proved"] is True
        assert bc_data["status"] == "proved"
        assert bc_data["proof_tree"]["kind"] == "rule"

        # Explicit persist_derived=True persists once and emits audit event; re-run is idempotent.
        fwd_p = await client.post(
            "/api/v1/knowledge/reasoning/forward",
            headers=_auth(tok_u),
            json={"persist_derived": True, "rule_ids": [r_rev["id"]]},
        )
        assert fwd_p.status_code == 200
        assert fwd_p.json()["derived_facts"][0]["persisted_fact_id"] is not None
        assert any(ev.action == "knowledge.reasoning_persisted" for ev in audit_events)

        fwd_p2 = await client.post(
            "/api/v1/knowledge/reasoning/forward",
            headers=_auth(tok_u),
            json={"persist_derived": True, "rule_ids": [r_rev["id"]]},
        )
        assert fwd_p2.status_code == 200
        assert fwd_p2.json()["derived_facts"] == []

        # Conflict policies & InferenceConflictResponse serialization across all 3 modes.
        await client.post(
            "/api/v1/knowledge/relations",
            headers=_auth(tok_u),
            json={"slug": "allow-deploy", "name": "Allow Deploy"},
        )
        r_pos = (
            await client.post(
                "/api/v1/knowledge/rules",
                headers=_auth(tok_u),
                json={
                    "slug": "rule-allow-pos",
                    "name": "Allow Pos",
                    "priority": 10,
                    "condition": _simple_condition("has-risk", "high"),
                    "conclusions": [
                        {
                            "conclusion_type": "assert_fact",
                            "subject": {"kind": "var", "name": "?x"},
                            "relation_slug": "allow-deploy",
                            "object": {"kind": "literal", "value": "true", "datatype": "boolean"},
                            "polarity": "affirmed",
                        }
                    ],
                },
            )
        ).json()
        r_neg = (
            await client.post(
                "/api/v1/knowledge/rules",
                headers=_auth(tok_u),
                json={
                    "slug": "rule-allow-neg",
                    "name": "Allow Neg",
                    "priority": 90,
                    "condition": _simple_condition("has-risk", "high"),
                    "conclusions": [
                        {
                            "conclusion_type": "assert_fact",
                            "subject": {"kind": "var", "name": "?x"},
                            "relation_slug": "allow-deploy",
                            "object": {"kind": "literal", "value": "true", "datatype": "boolean"},
                            "polarity": "negated",
                        }
                    ],
                },
            )
        ).json()

        conflict_rule_ids = [r_pos["id"], r_neg["id"]]
        c_disp = await client.post(
            "/api/v1/knowledge/reasoning/forward",
            headers=_auth(tok_u),
            json={"rule_ids": conflict_rule_ids, "conflict_policy": "mark_disputed"},
        )
        assert c_disp.status_code == 200
        c_disp_data = c_disp.json()
        assert len(c_disp_data["conflicts"]) == 1
        assert c_disp_data["conflicts"][0]["conflict_type"] == "polarity_conflict"
        assert c_disp_data["conflicts"][0]["resolution"] == "marked_disputed"
        assert all(d["verification_status"] == "disputed" for d in c_disp_data["derived_facts"])

        c_prio = await client.post(
            "/api/v1/knowledge/reasoning/forward",
            headers=_auth(tok_u),
            json={
                "rule_ids": conflict_rule_ids,
                "conflict_policy": "priority_wins_record_conflict",
            },
        )
        assert c_prio.status_code == 200
        c_prio_data = c_prio.json()
        assert len(c_prio_data["conflicts"]) == 1
        assert c_prio_data["conflicts"][0]["resolution"] == "suppressed_candidate"
        assert len(c_prio_data["derived_facts"]) == 1
        assert c_prio_data["derived_facts"][0]["polarity"] == "negated"

        c_rej = await client.post(
            "/api/v1/knowledge/reasoning/forward",
            headers=_auth(tok_u),
            json={"rule_ids": conflict_rule_ids, "conflict_policy": "reject_conflicting"},
        )
        assert c_rej.status_code == 200
        c_rej_data = c_rej.json()
        assert len(c_rej_data["conflicts"]) == 1
        assert c_rej_data["conflicts"][0]["resolution"] in {
            "rejected_candidate",
            "retracted_conflicting",
        }
        assert c_rej_data["derived_facts"] == []

        # Truncated/incomplete reasoning response via tight resource limits.
        trunc_resp = await client.post(
            "/api/v1/knowledge/reasoning/forward",
            headers=_auth(tok_u),
            json={
                "rule_ids": conflict_rule_ids,
                "limits": {"max_rule_evaluations": 1},
            },
        )
        assert trunc_resp.status_code == 200
        trunc_data = trunc_resp.json()
        assert trunc_data["complete"] is False
        assert trunc_data["truncated"] is True
        assert trunc_data["termination_reason"] == "max_rule_evaluations"

        # System-scope reasoning isolation: even ADMIN's own private user fact MUST NOT
        # influence system-scope reasoning or persistence!
        sys_ent = (
            await client.post(
                "/api/v1/knowledge/system/entities",
                headers=_auth(tok_admin),
                json={"slug": "sys-svc", "name": "Sys Service", "entity_type": "service"},
            )
        ).json()
        sys_rel_in = (
            await client.post(
                "/api/v1/knowledge/system/relations",
                headers=_auth(tok_admin),
                json={"slug": "sys-in", "name": "Sys In"},
            )
        ).json()
        await client.post(
            "/api/v1/knowledge/system/relations",
            headers=_auth(tok_admin),
            json={"slug": "sys-out", "name": "Sys Out"},
        )
        # Admin creates a PRIVATE user source + PRIVATE user fact on sys-svc.
        admin_priv_src = (
            await client.post(
                "/api/v1/knowledge/sources",
                headers=_auth(tok_admin),
                json={"source_type": "manual", "title": "Admin Private"},
            )
        ).json()
        await client.post(
            "/api/v1/knowledge/facts",
            headers=_auth(tok_admin),
            json={
                "subject_entity_id": sys_ent["id"],
                "relation_id": sys_rel_in["id"],
                "object_value": "yes",
                "object_datatype": "string",
                "evidence": [{"source_id": admin_priv_src["id"], "locator": "priv-1"}],
            },
        )
        await client.post(
            "/api/v1/knowledge/system/rules",
            headers=_auth(tok_admin),
            json={
                "slug": "sys-derive-out",
                "name": "Sys Derive Out",
                "condition": _simple_condition("sys-in", "yes"),
                "conclusions": _simple_conclusions("sys-out", "sys-flag"),
            },
        )

        # System reasoning MUST NOT see admin's private user fact!
        sys_fwd_isolated = await client.post(
            "/api/v1/knowledge/system/reasoning/forward",
            headers=_auth(tok_admin),
            json={"persist_derived": True},
        )
        assert sys_fwd_isolated.status_code == 200
        assert sys_fwd_isolated.json()["derived_facts"] == []

        # Adding a true SYSTEM fact allows system reasoning to derive and persist into system scope.
        sys_src = (
            await client.post(
                "/api/v1/knowledge/system/sources",
                headers=_auth(tok_admin),
                json={"source_type": "system_seed", "title": "Sys Seed"},
            )
        ).json()
        await client.post(
            "/api/v1/knowledge/system/facts",
            headers=_auth(tok_admin),
            json={
                "subject_entity_id": sys_ent["id"],
                "relation_id": sys_rel_in["id"],
                "object_value": "yes",
                "object_datatype": "string",
                "evidence": [{"source_id": sys_src["id"], "locator": "sys-1"}],
            },
        )
        sys_fwd_ok = await client.post(
            "/api/v1/knowledge/system/reasoning/forward",
            headers=_auth(tok_admin),
            json={"persist_derived": True},
        )
        assert sys_fwd_ok.status_code == 200
        assert len(sys_fwd_ok.json()["derived_facts"]) == 1
        assert sys_fwd_ok.json()["derived_facts"][0]["persisted_fact_id"] is not None
        assert any(ev.action == "admin.knowledge_reasoning_persisted" for ev in audit_events)


@pytest.mark.anyio
async def test_rate_limits_and_client_disconnect_cancellation(tmp_path: Path) -> None:
    async with _open_test_app(
        tmp_path,
        db_name="rules_ratelimit.db",
        rate_limit_knowledge_query_requests=2,
        rate_limit_knowledge_mutation_requests=2,
    ) as (_, client):
        tok, _ = await _register_and_login(
            client,
            email="rl_rules@example.com",
            display_name="RL User",
        )
        # Query rate limit -> 429 on 3rd request.
        assert (await client.get("/api/v1/knowledge/rules", headers=_auth(tok))).status_code == 200
        assert (await client.get("/api/v1/knowledge/rules", headers=_auth(tok))).status_code == 200
        r3 = await client.get("/api/v1/knowledge/rules", headers=_auth(tok))
        assert r3.status_code == 429
        assert "Retry-After" in r3.headers

        # Mutation rate limit -> 429 on 3rd mutation (2 rule creates + 3rd create).
        for idx in range(2):
            cr = await client.post(
                "/api/v1/knowledge/rules",
                headers=_auth(tok),
                json={
                    "slug": f"rl-rule-{idx}",
                    "name": f"RL Rule {idx}",
                    "condition": _simple_condition(),
                    "conclusions": _simple_conclusions(),
                },
            )
            assert cr.status_code == 201, cr.text
        cr3 = await client.post(
            "/api/v1/knowledge/rules",
            headers=_auth(tok),
            json={
                "slug": "rl-rule-2",
                "name": "RL Rule 2",
                "condition": _simple_condition(),
                "conclusions": _simple_conclusions(),
            },
        )
        assert cr3.status_code == 429
        assert "Retry-After" in cr3.headers

    # Also verify persist_derived=True is governed by the mutation rate-limit bucket.
    async with _open_test_app(
        tmp_path,
        db_name="rules_ratelimit_persist.db",
        rate_limit_knowledge_query_requests=10,
        rate_limit_knowledge_mutation_requests=1,
    ) as (_, client):
        tok_p, _ = await _register_and_login(
            client,
            email="rl_persist@example.com",
            display_name="RL Persist",
        )
        p1 = await client.post(
            "/api/v1/knowledge/reasoning/forward",
            headers=_auth(tok_p),
            json={"persist_derived": True},
        )
        assert p1.status_code == 200
        p2 = await client.post(
            "/api/v1/knowledge/reasoning/forward",
            headers=_auth(tok_p),
            json={"persist_derived": True},
        )
        assert p2.status_code == 429
        assert "Retry-After" in p2.headers

    # Client-disconnect cancellation helper propagates disconnect to cancel_check.
    class _FakeDisconnectedRequest:
        async def is_disconnected(self) -> bool:
            return True

    observed_cancelled = False

    def _blocking_work(*, cancel_check: Any) -> bool:
        nonlocal observed_cancelled
        for _ in range(50):
            if cancel_check():
                observed_cancelled = True
                return True
            import time

            time.sleep(0.01)
        return False

    res = await _run_cancellable_reasoning(_FakeDisconnectedRequest(), _blocking_work)  # type: ignore[arg-type]
    assert res is True
    assert observed_cancelled is True

    # Disconnect watcher failure must NOT mask the primary reasoning result.
    class _FakeBrokenDisconnectRequest:
        async def is_disconnected(self) -> bool:
            raise RuntimeError("transport error")

    def _ok_work(*, cancel_check: Any) -> str:
        assert cancel_check() is False
        return "ok"

    assert (
        await _run_cancellable_reasoning(_FakeBrokenDisconnectRequest(), _ok_work)  # type: ignore[arg-type]
        == "ok"
    )
    await asyncio.sleep(0)
