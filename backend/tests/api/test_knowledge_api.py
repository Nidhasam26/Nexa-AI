"""End-to-end FastAPI API tests for Phase 4.0c Knowledge Management endpoints."""

from __future__ import annotations

import json
import os
import secrets
import uuid
from collections.abc import Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from types import MappingProxyType
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import event

from nexa_ai.core.config import Settings
from nexa_ai.core.orm import Base
from nexa_ai.knowledge import (
    MAX_DOCUMENT_BYTES,
    DeterministicMockEmbeddingProvider,
    SemanticSearchFilter,
    VectorPoint,
    VectorSearchHit,
)
from nexa_ai.main import create_app
from nexa_ai.security import SecurityAuditEvent, User

pytestmark = pytest.mark.api

_TEST_PW = "Phase40c-Strong-Pass-2026!"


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
        "app_name": "Nexa-AI-Knowledge-API-Test",
        "env": "testing",
        "secret_key": SecretStr(secrets.token_urlsafe(48)),
        "database_url": SecretStr(db_url),
        "cors_origins": "http://localhost:3000",
        "allowed_hosts": "testserver",
        "log_format": "json",
        "log_level": "INFO",
        "rate_limit_knowledge_mutation_requests": 100,
        "rate_limit_knowledge_ingestion_requests": 20,
        "rate_limit_knowledge_query_requests": 50,
    }
    defaults.update(overrides)
    return Settings(**defaults)


@asynccontextmanager
async def _open_test_app(
    tmp_path: Path,
    db_name: str = "knowledge_api.db",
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


def _capture_audit_events(app: Any) -> list[SecurityAuditEvent]:
    captured: list[SecurityAuditEvent] = []

    async def _collector(event: Any) -> None:
        if isinstance(event, SecurityAuditEvent):
            captured.append(event)

    app.state.event_dispatcher.subscribe(SecurityAuditEvent, _collector)
    return captured


async def test_knowledge_auth_rbac_isolation_and_anti_enumeration(tmp_path: Path) -> None:
    async with _open_test_app(tmp_path) as (app, client):
        audit_events = _capture_audit_events(app)

        # Unauthenticated requests rejected with 401.
        assert (await client.get("/api/v1/knowledge/entities")).status_code == 401
        assert (await client.post("/api/v1/knowledge/graph/traverse", json={})).status_code == 401

        tok_a, id_a = await _register_and_login(
            client, email="ka@example.com", display_name="User A"
        )
        tok_b, _id_b = await _register_and_login(
            client, email="kb@example.com", display_name="User B"
        )
        tok_admin, id_admin = await _register_and_login(
            client, email="kadmin@example.com", display_name="Admin"
        )
        _promote_to_admin(app, id_admin)

        # Ordinary user blocked from all /system/* endpoints with 403 + security.rbac audit.
        sys_attempt = await client.post(
            "/api/v1/knowledge/system/entities",
            headers=_auth(tok_a),
            json={"slug": "sys-forbidden", "name": "Nope", "entity_type": "concept"},
        )
        assert sys_attempt.status_code == 403
        assert any(
            ev.action == "security.rbac"
            and ev.actor_user_id == uuid.UUID(id_a)
            and ev.reason == "admin_required"
            for ev in audit_events
        )

        # User A creates private entity, relation, source, and fact.
        ent_resp = await client.post(
            "/api/v1/knowledge/entities",
            headers=_auth(tok_a),
            json={"slug": "alpha-node", "name": "Alpha Node", "entity_type": "concept"},
        )
        assert ent_resp.status_code == 201
        ent_id = ent_resp.json()["id"]

        rel_resp = await client.post(
            "/api/v1/knowledge/relations",
            headers=_auth(tok_a),
            json={"slug": "depends-on", "name": "Depends On"},
        )
        assert rel_resp.status_code == 201
        rel_id = rel_resp.json()["id"]

        src_resp = await client.post(
            "/api/v1/knowledge/sources",
            headers=_auth(tok_a),
            json={"source_type": "manual", "title": "Private Notes"},
        )
        assert src_resp.status_code == 201
        src_id = src_resp.json()["id"]

        # Cross-user access returns 404 anti-enumeration across reads & writes.
        assert (
            await client.get(f"/api/v1/knowledge/entities/{ent_id}", headers=_auth(tok_b))
        ).status_code == 404
        assert (
            await client.patch(
                f"/api/v1/knowledge/entities/{ent_id}",
                headers=_auth(tok_b),
                json={"expected_version": 1, "name": "Hijack"},
            )
        ).status_code == 404
        assert (
            await client.get(f"/api/v1/knowledge/relations/{rel_id}", headers=_auth(tok_b))
        ).status_code == 404
        assert (
            await client.get(f"/api/v1/knowledge/sources/{src_id}", headers=_auth(tok_b))
        ).status_code == 404
        assert (
            await client.post(
                f"/api/v1/knowledge/sources/{src_id}/archive",
                headers=_auth(tok_b),
            )
        ).status_code == 404

        # Admin cannot read or mutate User A's private resource via /system/* or user routes.
        assert (
            await client.get(f"/api/v1/knowledge/entities/{ent_id}", headers=_auth(tok_admin))
        ).status_code == 404
        assert (
            await client.patch(
                f"/api/v1/knowledge/system/entities/{ent_id}",
                headers=_auth(tok_admin),
                json={"expected_version": 1, "name": "Admin Hijack"},
            )
        ).status_code == 404
        assert (
            await client.delete(
                f"/api/v1/knowledge/system/relations/{rel_id}?expected_version=1",
                headers=_auth(tok_admin),
            )
        ).status_code == 404
        assert (
            await client.delete(
                f"/api/v1/knowledge/system/sources/{src_id}",
                headers=_auth(tok_admin),
            )
        ).status_code == 404

        # Admin creates shared system entity; user A can read it, cannot modify it via user route.
        sys_ent = await client.post(
            "/api/v1/knowledge/system/entities",
            headers=_auth(tok_admin),
            json={"slug": "global-policy", "name": "Global Policy", "entity_type": "policy"},
        )
        assert sys_ent.status_code == 201
        sys_ent_id = sys_ent.json()["id"]
        assert sys_ent.json()["scope"] == "system"
        assert (
            await client.get(f"/api/v1/knowledge/entities/{sys_ent_id}", headers=_auth(tok_a))
        ).status_code == 200
        assert (
            await client.patch(
                f"/api/v1/knowledge/entities/{sys_ent_id}",
                headers=_auth(tok_a),
                json={"expected_version": 1, "name": "Tamper"},
            )
        ).status_code == 403


async def test_knowledge_crud_versioning_relations_facts_and_audit_safety(tmp_path: Path) -> None:
    async with _open_test_app(tmp_path) as (app, client):
        audit_events = _capture_audit_events(app)
        tok_u, uid = await _register_and_login(
            client, email="crud@example.com", display_name="CRUD User"
        )

        # Reject extra fields, non-strict int/bool, deleted list filter, explicit null name.
        bad_rel = await client.post(
            "/api/v1/knowledge/relations",
            headers=_auth(tok_u),
            json={"slug": "r1", "name": "R1", "scope": "system"},
        )
        assert bad_rel.status_code == 422
        assert (
            await client.get("/api/v1/knowledge/entities?status=deleted", headers=_auth(tok_u))
        ).status_code == 422

        e1 = (
            await client.post(
                "/api/v1/knowledge/entities",
                headers=_auth(tok_u),
                json={"slug": "n1", "name": "Node 1", "entity_type": "concept"},
            )
        ).json()
        e2 = (
            await client.post(
                "/api/v1/knowledge/entities",
                headers=_auth(tok_u),
                json={"slug": "n2", "name": "Node 2", "entity_type": "concept"},
            )
        ).json()
        rel = (
            await client.post(
                "/api/v1/knowledge/relations",
                headers=_auth(tok_u),
                json={"slug": "links-to", "name": "Links To", "is_functional": True},
            )
        ).json()
        src = (
            await client.post(
                "/api/v1/knowledge/sources",
                headers=_auth(tok_u),
                json={
                    "source_type": "manual",
                    "title": "Evidence Book",
                    "content_hash": "cd" * 32,
                },
            )
        ).json()

        # Duplicate active content_hash returns 409 Conflict (knowledge_source_hash_conflict).
        dup_src = await client.post(
            "/api/v1/knowledge/sources",
            headers=_auth(tok_u),
            json={
                "source_type": "manual",
                "title": "Duplicate",
                "content_hash": "cd" * 32,
            },
        )
        assert dup_src.status_code == 409
        assert dup_src.json()["error"]["code"] == "knowledge_source_hash_conflict"

        # Strict version type (bool/str rejected) and idempotent no-op PATCH (no audit event).
        assert (
            await client.patch(
                f"/api/v1/knowledge/entities/{e1['id']}",
                headers=_auth(tok_u),
                json={"expected_version": True, "name": "Bad"},
            )
        ).status_code == 422

        audit_count_before = len(audit_events)
        noop_patch = await client.patch(
            f"/api/v1/knowledge/entities/{e1['id']}",
            headers=_auth(tok_u),
            json={"expected_version": 1, "name": "Node 1"},
        )
        assert noop_patch.status_code == 200
        assert noop_patch.json()["version"] == 1
        assert len(audit_events) == audit_count_before

        # Stale expected_version returns 409.
        assert (
            await client.patch(
                f"/api/v1/knowledge/entities/{e1['id']}",
                headers=_auth(tok_u),
                json={"expected_version": 99, "name": "Stale"},
            )
        ).status_code == 409

        # Create fact with sensitive excerpt text and verify audit does NOT leak excerpt/title.
        secret_excerpt = "TOP_SECRET_EXCERPT_NEVER_LOG_ME"
        fact_resp = await client.post(
            "/api/v1/knowledge/facts",
            headers=_auth(tok_u),
            json={
                "subject_entity_id": e1["id"],
                "relation_id": rel["id"],
                "object_entity_id": e2["id"],
                "valid_from": "2026-01-01T00:00:00Z",
                "valid_until": "2026-12-31T00:00:00Z",
                "evidence": [
                    {
                        "source_id": src["id"],
                        "excerpt": secret_excerpt,
                        "locator": "sec-1",
                        "source_confidence": 0.9,
                    }
                ],
            },
        )
        assert fact_resp.status_code == 201
        fact = fact_resp.json()
        assert fact["evidence"][0]["excerpt"] == secret_excerpt

        # Relation deletion rejected while active fact references it (409).
        del_rel_busy = await client.delete(
            f"/api/v1/knowledge/relations/{rel['id']}?expected_version={rel['version']}",
            headers=_auth(tok_u),
        )
        assert del_rel_busy.status_code == 409
        assert del_rel_busy.json()["error"]["code"] == "knowledge_relation_in_use"

        # Independent valid_until clear preserves valid_from and advances version.
        patch_fact = await client.patch(
            f"/api/v1/knowledge/facts/{fact['id']}",
            headers=_auth(tok_u),
            json={
                "expected_version": fact["version"],
                "verification_status": "verified",
                "valid_until": None,
            },
        )
        assert patch_fact.status_code == 200
        patched = patch_fact.json()
        assert patched["version"] == 2
        assert patched["verification_status"] == "verified"
        assert patched["verified_by_user_id"] == uid
        assert patched["valid_from"] is not None
        assert patched["valid_until"] is None

        # Verify no audit event metadata ever contains raw excerpt.
        for ev in audit_events:
            for _k, val in ev.metadata:
                assert secret_excerpt not in str(val)


async def test_knowledge_acquisition_graph_semantic_and_rate_limits(tmp_path: Path) -> None:
    async with _open_test_app(
        tmp_path,
        embedding_provider="mock",
        qdrant_url="http://127.0.0.1:6333",
        rate_limit_knowledge_query_requests=3,
        rate_limit_knowledge_query_window_seconds=60,
    ) as (app, client):
        tok_u, _uid = await _register_and_login(
            client, email="graph@example.com", display_name="Graph User"
        )
        tok_admin, id_admin = await _register_and_login(
            client, email="gadmin@example.com", display_name="Graph Admin"
        )
        _promote_to_admin(app, id_admin)

        # CSV acquisition + graph traversal & shortest path.
        csv_text = (
            "subject_slug,relation_slug,object_value,object_datatype\n"
            "node-a,relates-to,hello,string\n"
        )
        acq_csv = await client.post(
            "/api/v1/knowledge/acquire/csv-triples",
            headers=_auth(tok_u),
            json={"title": "CSV Bundle", "raw_csv": csv_text},
        )
        assert acq_csv.status_code == 201
        assert acq_csv.json()["facts_created"] == 1

        ents = await client.get("/api/v1/knowledge/entities?query=node-a", headers=_auth(tok_u))
        assert ents.status_code == 200
        root_id = ents.json()["items"][0]["id"]

        trav = await client.post(
            "/api/v1/knowledge/graph/traverse",
            headers=_auth(tok_u),
            json={"root_entity_id": root_id, "max_depth": 2},
        )
        assert trav.status_code == 200
        assert len(trav.json()["literal_facts"]) == 1

        # Document acquisition & /segments visibility after archive.
        doc_resp = await client.post(
            "/api/v1/knowledge/acquire/document",
            headers=_auth(tok_u),
            json={
                "title": "Architecture Spec",
                "format": "markdown",
                "content": "# Section One\n\nDeterministic rules guide reasoning.",
            },
        )
        assert doc_resp.status_code == 201
        doc_src_id = doc_resp.json()["source"]["id"]
        segs = await client.get(
            f"/api/v1/knowledge/sources/{doc_src_id}/segments",
            headers=_auth(tok_u),
        )
        assert segs.status_code == 200
        assert len(segs.json()) >= 1

        # Admin reindex endpoint works and cleanup guard rejects uncompleted replacement with 409.
        reindex = await client.post(
            "/api/v1/knowledge/system/semantic/reindex",
            headers=_auth(tok_admin),
            json={"batch_size": 10},
        )
        assert reindex.status_code == 200
        assert reindex.json()["sources_scanned"] >= 1

        cleanup_blocked = await client.post(
            "/api/v1/knowledge/system/semantic/cleanup-historical",
            headers=_auth(tok_admin),
            json={"historical_collection_name": "nexa_old_col_16d"},
        )
        assert cleanup_blocked.status_code == 409
        assert cleanup_blocked.json()["error"]["code"] == "reindex_replacement_not_ready"

        # Archiving the document source hides /segments (404).
        arch_doc = await client.post(
            f"/api/v1/knowledge/sources/{doc_src_id}/archive",
            headers=_auth(tok_u),
        )
        assert arch_doc.status_code == 200
        assert arch_doc.json()["status"] == "archived"

        segs_after_archive = await client.get(
            f"/api/v1/knowledge/sources/{doc_src_id}/segments",
            headers=_auth(tok_u),
        )
        assert segs_after_archive.status_code == 404

        # Rate limit enforcement on query endpoints (3 allowed, 4th -> 429 + Retry-After).
        r2 = await client.post(
            "/api/v1/knowledge/graph/shortest-path",
            headers=_auth(tok_u),
            json={"source_entity_id": root_id, "target_entity_id": root_id},
        )
        assert r2.status_code == 200
        r3 = await client.post(
            "/api/v1/knowledge/graph/traverse",
            headers=_auth(tok_u),
            json={"root_entity_id": root_id},
        )
        assert r3.status_code == 200
        r4 = await client.post(
            "/api/v1/knowledge/graph/traverse",
            headers=_auth(tok_u),
            json={"root_entity_id": root_id},
        )
        assert r4.status_code == 429
        assert "Retry-After" in r4.headers


async def test_semantic_search_endpoint_degrades_gracefully_when_unconfigured(
    tmp_path: Path,
) -> None:
    async with _open_test_app(tmp_path) as (_app, client):
        tok_u, _ = await _register_and_login(
            client, email="sem@example.com", display_name="Sem User"
        )
        resp = await client.post(
            "/api/v1/knowledge/search/semantic",
            headers=_auth(tok_u),
            json={"query": "knowledge inference", "limit": 5},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["semantic_available"] is False
        assert body["degraded_reason"] == "not_configured"
        assert body["hits"] == []


class _MockApiSemanticIndex:
    def __init__(self, hits: list[VectorSearchHit]) -> None:
        self._hits = hits

    async def ready(self) -> bool:
        return True

    async def ensure_collection(
        self,
        collection_name: str,
        *,
        vector_size: int,
        distance: Any = "Cosine",
    ) -> None:
        del collection_name, vector_size, distance

    async def upsert_points(
        self,
        collection_name: str,
        points: Sequence[VectorPoint],
        *,
        expected_dimensions: int,
    ) -> None:
        del collection_name, points, expected_dimensions

    async def delete_points(
        self,
        collection_name: str,
        point_ids: Sequence[uuid.UUID],
    ) -> None:
        del collection_name, point_ids

    async def search(
        self,
        collection_name: str,
        *,
        query_vector: Sequence[float],
        search_filter: SemanticSearchFilter,
        limit: int = 10,
        score_threshold: float | None = None,
    ) -> tuple[VectorSearchHit, ...]:
        del collection_name, query_vector, search_filter, score_threshold
        # Intentionally return mixed scopes/owners so PostgreSQL reauthorization must filter them.
        return tuple(self._hits[:limit])

    async def aclose(self) -> None:
        return None


async def test_knowledge_review_remediations_rbac_bounds_validators_and_audit_idempotency(
    tmp_path: Path,
) -> None:
    async with _open_test_app(
        tmp_path,
        embedding_provider="mock",
        qdrant_url="http://127.0.0.1:6333",
        rate_limit_knowledge_mutation_requests=2,
        rate_limit_knowledge_mutation_window_seconds=60,
        rate_limit_knowledge_ingestion_requests=10,
        rate_limit_knowledge_ingestion_window_seconds=60,
        max_request_body_bytes=4 * 1024 * 1024,
    ) as (app, client):
        audit_events = _capture_audit_events(app)
        tok_u, uid_u = await _register_and_login(
            client, email="remu@example.com", display_name="Rem User"
        )
        tok_admin, id_admin = await _register_and_login(
            client, email="remadmin@example.com", display_name="Rem Admin"
        )
        _promote_to_admin(app, id_admin)

        # H1: Non-admin /system/* probes return 403 and do not consume user quota.
        for _ in range(3):
            r_forb = await client.post(
                "/api/v1/knowledge/system/entities",
                headers=_auth(tok_u),
                json={"slug": "nope", "name": "Nope", "entity_type": "concept"},
            )
            assert r_forb.status_code == 403

        # User still has full 2-request mutation quota, then hits 429 on 3rd.
        e1 = await client.post(
            "/api/v1/knowledge/entities",
            headers=_auth(tok_u),
            json={"slug": "quota-e1", "name": "Quota E1", "entity_type": "concept"},
        )
        assert e1.status_code == 201
        e2 = await client.post(
            "/api/v1/knowledge/entities",
            headers=_auth(tok_u),
            json={"slug": "quota-e2", "name": "Quota E2", "entity_type": "concept"},
        )
        assert e2.status_code == 201
        e3 = await client.post(
            "/api/v1/knowledge/entities",
            headers=_auth(tok_u),
            json={"slug": "quota-e3", "name": "Quota E3", "entity_type": "concept"},
        )
        assert e3.status_code == 429
        assert "Retry-After" in e3.headers

        # Even after exhausting mutation quota, /system/* STILL returns 403 + audit (never 429).
        audits_before_rbac = len(audit_events)
        r_forb_after = await client.post(
            "/api/v1/knowledge/system/entities",
            headers=_auth(tok_u),
            json={"slug": "nope2", "name": "Nope 2", "entity_type": "concept"},
        )
        assert r_forb_after.status_code == 403
        assert any(
            ev.action == "security.rbac"
            and ev.actor_user_id == uuid.UUID(uid_u)
            and ev.reason == "admin_required"
            for ev in audit_events[audits_before_rbac:]
        )

        # M1: Admin reindex defaults max_sources=500 when omitted; rejects null with 422.
        reindex_ok = await client.post(
            "/api/v1/knowledge/system/semantic/reindex",
            headers=_auth(tok_admin),
            json={},
        )
        assert reindex_ok.status_code == 200
        reindex_null = await client.post(
            "/api/v1/knowledge/system/semantic/reindex",
            headers=_auth(tok_admin),
            json={"max_sources": None},
        )
        assert reindex_null.status_code == 422

        # M3: Unvalidated collection name rejected at DTO layer with 422.
        bad_col = await client.post(
            "/api/v1/knowledge/system/semantic/cleanup-historical",
            headers=_auth(tok_admin),
            json={"historical_collection_name": "bad\nname"},
        )
        assert bad_col.status_code == 422

        # M2: Multi-byte UTF-8 > MAX_DOCUMENT_BYTES bytes (with fewer chars) -> 422.
        oversized_utf8 = "😀" * (MAX_DOCUMENT_BYTES // 4 + 10)
        assert len(oversized_utf8) < MAX_DOCUMENT_BYTES
        for path, payload in (
            (
                "/api/v1/knowledge/acquire/document",
                {"title": "Big", "format": "plain_text", "content": oversized_utf8},
            ),
            (
                "/api/v1/knowledge/acquire/json-bundle",
                {"title": "BigJ", "raw_json": oversized_utf8},
            ),
            (
                "/api/v1/knowledge/acquire/csv-triples",
                {"title": "BigC", "raw_csv": oversized_utf8},
            ),
        ):
            r_big = await client.post(path, headers=_auth(tok_u), json=payload)
            assert r_big.status_code == 422

        # M4: Deduplicated acquire/* does NOT emit a second ingestion audit event.
        # Non-admin calling /system/acquire/* returns 403 without consuming user ingestion quota.
        assert (
            await client.post(
                "/api/v1/knowledge/system/acquire/document",
                headers=_auth(tok_u),
                json={"title": "ForbDoc", "format": "plain_text", "content": "Forbidden."},
            )
        ).status_code == 403

        doc_payload = {
            "title": "Dedup Doc",
            "format": "plain_text",
            "content": "Deterministic knowledge grounding text.",
        }
        acq1 = await client.post(
            "/api/v1/knowledge/acquire/document",
            headers=_auth(tok_u),
            json=doc_payload,
        )
        assert acq1.status_code == 201
        assert acq1.json()["deduplicated"] is False
        audits_after_first = len(audit_events)
        acq2 = await client.post(
            "/api/v1/knowledge/acquire/document",
            headers=_auth(tok_u),
            json=doc_payload,
        )
        assert acq2.status_code == 201
        assert acq2.json()["deduplicated"] is True
        assert len(audit_events) == audits_after_first

        # Also verify deduplicated json-bundle skips audit (using tok_admin).
        bundle_payload = {
            "title": "Admin Bundle",
            "raw_json": '{"entities":[{"slug":"sys-a","name":"Sys A","entity_type":"concept"}],'
            '"relations":[{"slug":"uses","name":"Uses"}],'
            '"facts":[{"subject_slug":"sys-a","relation_slug":"uses","object_value":"rules","object_datatype":"string"}]}',
        }
        jb1 = await client.post(
            "/api/v1/knowledge/system/acquire/json-bundle",
            headers=_auth(tok_admin),
            json=bundle_payload,
        )
        assert jb1.status_code == 201
        assert jb1.json()["deduplicated"] is False
        audits_after_jb1 = len(audit_events)
        jb2 = await client.post(
            "/api/v1/knowledge/system/acquire/json-bundle",
            headers=_auth(tok_admin),
            json=bundle_payload,
        )
        assert jb2.status_code == 201
        assert jb2.json()["deduplicated"] is True
        assert len(audit_events) == audits_after_jb1

        # L1: Reject NaN in SemanticSearchRequest at DTO layer.
        nan_resp = await client.post(
            "/api/v1/knowledge/search/semantic",
            headers={**_auth(tok_u), "Content-Type": "application/json"},
            content=b'{"query": "test", "score_threshold": NaN}',
        )
        assert nan_resp.status_code == 422

        # L3: Naive as_of on GET /facts returns 422 with field='as_of'.
        naive_as_of = await client.get(
            "/api/v1/knowledge/facts?as_of=2026-01-01T00:00:00",
            headers=_auth(tok_u),
        )
        assert naive_as_of.status_code == 422
        assert naive_as_of.json()["error"]["details"].get("field") == "as_of"


async def test_knowledge_admin_private_isolation_evidence_temporal_and_semantic_reauth(
    tmp_path: Path,
) -> None:
    async with _open_test_app(
        tmp_path,
        embedding_provider="mock",
        qdrant_url="http://127.0.0.1:6333",
    ) as (app, client):
        audit_events = _capture_audit_events(app)
        tok_a, _ = await _register_and_login(
            client, email="iso_a@example.com", display_name="Iso A"
        )
        tok_b, _ = await _register_and_login(
            client, email="iso_b@example.com", display_name="Iso B"
        )
        tok_admin, id_admin = await _register_and_login(
            client, email="iso_admin@example.com", display_name="Iso Admin"
        )
        _promote_to_admin(app, id_admin)

        # Admin creates their OWN private user-scoped resources via user routes.
        adm_priv_e1 = (
            await client.post(
                "/api/v1/knowledge/entities",
                headers=_auth(tok_admin),
                json={"slug": "adm-priv-1", "name": "Admin Priv 1", "entity_type": "concept"},
            )
        ).json()
        adm_priv_rel = (
            await client.post(
                "/api/v1/knowledge/relations",
                headers=_auth(tok_admin),
                json={"slug": "adm-priv-rel", "name": "Admin Priv Rel"},
            )
        ).json()
        adm_priv_src = (
            await client.post(
                "/api/v1/knowledge/sources",
                headers=_auth(tok_admin),
                json={"source_type": "manual", "title": "Admin Priv Src"},
            )
        ).json()
        adm_priv_fact = (
            await client.post(
                "/api/v1/knowledge/facts",
                headers=_auth(tok_admin),
                json={
                    "subject_entity_id": adm_priv_e1["id"],
                    "relation_id": adm_priv_rel["id"],
                    "object_value": "priv-val",
                    "object_datatype": "string",
                    "evidence": [{"source_id": adm_priv_src["id"], "locator": "loc-1"}],
                },
            )
        ).json()

        # Admin /system/* routes cannot mutate admin's OWN private resources (404).
        assert (
            await client.patch(
                f"/api/v1/knowledge/system/entities/{adm_priv_e1['id']}",
                headers=_auth(tok_admin),
                json={"expected_version": 1, "name": "Nope"},
            )
        ).status_code == 404
        assert (
            await client.delete(
                f"/api/v1/knowledge/system/relations/{adm_priv_rel['id']}?expected_version=1",
                headers=_auth(tok_admin),
            )
        ).status_code == 404
        assert (
            await client.post(
                f"/api/v1/knowledge/system/sources/{adm_priv_src['id']}/archive",
                headers=_auth(tok_admin),
            )
        ).status_code == 404
        assert (
            await client.patch(
                f"/api/v1/knowledge/system/facts/{adm_priv_fact['id']}",
                headers=_auth(tok_admin),
                json={"expected_version": 1, "confidence": 0.5},
            )
        ).status_code == 404
        # Admin's own private entity/source in POST /system/facts -> 422; other user -> 404.
        sys_rel = (
            await client.post(
                "/api/v1/knowledge/system/relations",
                headers=_auth(tok_admin),
                json={"slug": "sys-fact-rel", "name": "Sys Fact Rel"},
            )
        ).json()
        sys_src = (
            await client.post(
                "/api/v1/knowledge/system/sources",
                headers=_auth(tok_admin),
                json={"source_type": "system_seed", "title": "Sys Src"},
            )
        ).json()
        assert (
            await client.post(
                "/api/v1/knowledge/system/facts",
                headers=_auth(tok_admin),
                json={
                    "subject_entity_id": adm_priv_e1["id"],
                    "relation_id": sys_rel["id"],
                    "object_value": "cross-scope",
                    "object_datatype": "string",
                    "evidence": [{"source_id": sys_src["id"], "locator": "bad-scope"}],
                },
            )
        ).status_code == 422
        user_a_ent = (
            await client.post(
                "/api/v1/knowledge/entities",
                headers=_auth(tok_a),
                json={"slug": "user-a-ent", "name": "User A Ent", "entity_type": "concept"},
            )
        ).json()
        assert (
            await client.post(
                "/api/v1/knowledge/system/facts",
                headers=_auth(tok_admin),
                json={
                    "subject_entity_id": user_a_ent["id"],
                    "relation_id": sys_rel["id"],
                    "object_value": "other-user",
                    "object_datatype": "string",
                    "evidence": [{"source_id": sys_src["id"], "locator": "not-found"}],
                },
            )
        ).status_code == 404

        # L2: DTO bounds match contracts (4500-char value ok; slug>80 & aliases>32 -> 422).
        sys_ent_l2 = (
            await client.post(
                "/api/v1/knowledge/system/entities",
                headers=_auth(tok_admin),
                json={"slug": "sys-ent-l2", "name": "Sys Ent L2", "entity_type": "concept"},
            )
        ).json()
        assert (
            await client.post(
                "/api/v1/knowledge/system/facts",
                headers=_auth(tok_admin),
                json={
                    "subject_entity_id": sys_ent_l2["id"],
                    "relation_id": sys_rel["id"],
                    "object_value": "x" * 4500,
                    "object_datatype": "string",
                    "evidence": [{"source_id": sys_src["id"], "locator": "long-val"}],
                },
            )
        ).status_code == 201
        assert (
            await client.post(
                "/api/v1/knowledge/system/entities",
                headers=_auth(tok_admin),
                json={"slug": "a" * 81, "name": "Too Long Slug", "entity_type": "concept"},
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/v1/knowledge/system/entities",
                headers=_auth(tok_admin),
                json={
                    "slug": "too-many-aliases",
                    "name": "Aliases",
                    "entity_type": "concept",
                    "aliases": [f"al-{i}" for i in range(33)],
                },
            )
        ).status_code == 422

        # Fact evidence addition + duplicate locator 409 + temporal PATCH edge cases.
        ev_added = await client.post(
            f"/api/v1/knowledge/facts/{adm_priv_fact['id']}/evidence",
            headers=_auth(tok_admin),
            json={"source_id": adm_priv_src["id"], "locator": "loc-2", "excerpt": "second"},
        )
        assert ev_added.status_code == 201
        assert len(ev_added.json()["evidence"]) == 2
        ev_dup = await client.post(
            f"/api/v1/knowledge/facts/{adm_priv_fact['id']}/evidence",
            headers=_auth(tok_admin),
            json={"source_id": adm_priv_src["id"], "locator": "loc-2", "excerpt": "dup"},
        )
        assert ev_dup.status_code == 409

        t_set = await client.patch(
            f"/api/v1/knowledge/facts/{adm_priv_fact['id']}",
            headers=_auth(tok_admin),
            json={
                "expected_version": 1,
                "valid_from": "2026-02-01T00:00:00Z",
                "valid_until": "2026-10-01T00:00:00Z",
            },
        )
        assert t_set.status_code == 200
        assert t_set.json()["version"] == 2
        t_clear_from = await client.patch(
            f"/api/v1/knowledge/facts/{adm_priv_fact['id']}",
            headers=_auth(tok_admin),
            json={"expected_version": 2, "valid_from": None},
        )
        assert t_clear_from.status_code == 200
        assert t_clear_from.json()["version"] == 3
        assert t_clear_from.json()["valid_from"] is None
        assert t_clear_from.json()["valid_until"] is not None
        assert (
            await client.patch(
                f"/api/v1/knowledge/facts/{adm_priv_fact['id']}",
                headers=_auth(tok_admin),
                json={"expected_version": 3, "valid_from": "2027-01-01T00:00:00Z"},
            )
        ).status_code == 422
        assert (
            await client.patch(
                f"/api/v1/knowledge/facts/{adm_priv_fact['id']}",
                headers=_auth(tok_admin),
                json={"expected_version": 3, "valid_from": "2026-01-01T00:00:00"},
            )
        ).status_code == 422
        audits_before_noop = len(audit_events)
        t_noop = await client.patch(
            f"/api/v1/knowledge/facts/{adm_priv_fact['id']}",
            headers=_auth(tok_admin),
            json={"expected_version": 3, "valid_from": None},
        )
        assert t_noop.status_code == 200
        assert t_noop.json()["version"] == 3
        assert len(audit_events) == audits_before_noop

        # Idempotent second archive (no audit) & repeated delete (404).
        audits_before_arch1 = len(audit_events)
        assert (
            await client.post(
                f"/api/v1/knowledge/sources/{adm_priv_src['id']}/archive",
                headers=_auth(tok_admin),
            )
        ).status_code == 200
        assert len(audit_events) == audits_before_arch1 + 1
        assert (
            await client.post(
                f"/api/v1/knowledge/sources/{adm_priv_src['id']}/archive",
                headers=_auth(tok_admin),
            )
        ).status_code == 200
        assert len(audit_events) == audits_before_arch1 + 1
        assert (
            await client.delete(
                f"/api/v1/knowledge/sources/{adm_priv_src['id']}",
                headers=_auth(tok_admin),
            )
        ).status_code == 204
        assert (
            await client.delete(
                f"/api/v1/knowledge/sources/{adm_priv_src['id']}",
                headers=_auth(tok_admin),
            )
        ).status_code == 404

        # Active semantic search PG reauthorization across A, archived A, B, and System.
        doc_a_active = (
            await client.post(
                "/api/v1/knowledge/acquire/document",
                headers=_auth(tok_a),
                json={"title": "A Active", "format": "plain_text", "content": "User A active."},
            )
        ).json()
        doc_a_arch = (
            await client.post(
                "/api/v1/knowledge/acquire/document",
                headers=_auth(tok_a),
                json={"title": "A Archived", "format": "plain_text", "content": "User A archived."},
            )
        ).json()
        await client.post(
            f"/api/v1/knowledge/sources/{doc_a_arch['source']['id']}/archive",
            headers=_auth(tok_a),
        )
        doc_b = (
            await client.post(
                "/api/v1/knowledge/acquire/document",
                headers=_auth(tok_b),
                json={"title": "B Private", "format": "plain_text", "content": "User B private."},
            )
        ).json()
        doc_sys = (
            await client.post(
                "/api/v1/knowledge/system/acquire/document",
                headers=_auth(tok_admin),
                json={"title": "Sys Active", "format": "plain_text", "content": "System active."},
            )
        ).json()

        app.state.embedding_provider = DeterministicMockEmbeddingProvider(dimensions=16)
        app.state.qdrant_index = _MockApiSemanticIndex(
            [
                VectorSearchHit(
                    point_id=uuid.UUID(doc_a_active["segments"][0]["id"]),
                    score=0.99,
                    payload=MappingProxyType({"source_id": doc_a_active["source"]["id"]}),
                ),
                VectorSearchHit(
                    point_id=uuid.UUID(doc_a_arch["segments"][0]["id"]),
                    score=0.98,
                    payload=MappingProxyType({"source_id": doc_a_arch["source"]["id"]}),
                ),
                VectorSearchHit(
                    point_id=uuid.UUID(doc_b["segments"][0]["id"]),
                    score=0.97,
                    payload=MappingProxyType({"source_id": doc_b["source"]["id"]}),
                ),
                VectorSearchHit(
                    point_id=uuid.UUID(doc_sys["segments"][0]["id"]),
                    score=0.96,
                    payload=MappingProxyType({"source_id": doc_sys["source"]["id"]}),
                ),
            ]
        )

        sem_with_sys = await client.post(
            "/api/v1/knowledge/search/semantic",
            headers=_auth(tok_a),
            json={"query": "active", "include_system": True, "limit": 10},
        )
        assert sem_with_sys.status_code == 200
        assert sem_with_sys.json()["semantic_available"] is True
        returned_sources = {h["source"]["id"] for h in sem_with_sys.json()["hits"]}
        assert returned_sources == {
            doc_a_active["source"]["id"],
            doc_sys["source"]["id"],
        }

        sem_user_only = await client.post(
            "/api/v1/knowledge/search/semantic",
            headers=_auth(tok_a),
            json={"query": "active", "include_system": False, "limit": 10},
        )
        assert sem_user_only.status_code == 200
        assert [h["source"]["id"] for h in sem_user_only.json()["hits"]] == [
            doc_a_active["source"]["id"]
        ]


async def test_json_bundle_datatype_validation_atomicity_and_student_domain_bundle(
    tmp_path: Path,
) -> None:
    async with _open_test_app(tmp_path, db_name="datatype_acq.db") as (_app, client):
        tok, _uid = await _register_and_login(
            client,
            email="acq-dtype@example.com",
            display_name="Datatype User",
        )

        # Preserve pre-existing document across failed acquisition attempts.
        base_doc = await client.post(
            "/api/v1/knowledge/acquire/document",
            headers=_auth(tok),
            json={
                "title": "Existing Baseline Doc",
                "format": "plain_text",
                "content": "Preserved baseline policy document.",
            },
        )
        assert base_doc.status_code == 201

        for bad_dtype in ("entity_ref", "integer", "percent"):
            safe_slug = bad_dtype.replace("_", "-")
            bad_bundle = {
                "title": f"Bad Bundle {bad_dtype}",
                "raw_json": json.dumps(
                    {
                        "entities": [
                            {
                                "slug": f"orphan-{safe_slug}",
                                "name": "Orphan",
                                "entity_type": "student",
                            }
                        ],
                        "relations": [{"slug": f"rel-{safe_slug}", "name": "Rel"}],
                        "facts": [
                            {
                                "subject_slug": f"orphan-{safe_slug}",
                                "relation_slug": f"rel-{safe_slug}",
                                "object_value": "68",
                                "object_datatype": bad_dtype,
                            }
                        ],
                    }
                ),
            }
            bad_resp = await client.post(
                "/api/v1/knowledge/acquire/json-bundle",
                headers=_auth(tok),
                json=bad_bundle,
            )
            assert bad_resp.status_code == 422
            assert bad_resp.json()["error"]["message"] == "Unsupported object_datatype."

        # Confirm zero partial entities/sources persisted and baseline document remains intact.
        sources_resp = await client.get("/api/v1/knowledge/sources", headers=_auth(tok))
        assert sources_resp.status_code == 200
        assert [s["title"] for s in sources_resp.json()["items"]] == ["Existing Baseline Doc"]
        ents_resp = await client.get("/api/v1/knowledge/entities", headers=_auth(tok))
        assert ents_resp.status_code == 200
        assert ents_resp.json()["total"] == 0

        # Valid Student / Section Q / Dr. Velk / Attendance JSON bundle succeeds cleanly.
        valid_bundle = {
            "title": "Section Q Attendance Policy",
            "raw_json": json.dumps(
                {
                    "entities": [
                        {"slug": "student", "name": "Student", "entity_type": "student"},
                        {"slug": "section-q", "name": "Section Q", "entity_type": "section"},
                        {"slug": "dr-velk", "name": "Dr. Velk", "entity_type": "faculty"},
                    ],
                    "relations": [
                        {"slug": "attendance", "name": "Attendance", "is_functional": True},
                        {"slug": "belongs-to", "name": "Belongs To"},
                        {"slug": "mentored-by", "name": "Mentored By"},
                        {
                            "slug": "min-attendance-requirement",
                            "name": "Minimum Attendance Requirement",
                            "is_functional": True,
                        },
                    ],
                    "facts": [
                        {
                            "subject_slug": "student",
                            "relation_slug": "attendance",
                            "object_value": "68",
                            "object_datatype": "number",
                            "verification_status": "verified",
                            "excerpt": "Student attendance: 68",
                        },
                        {
                            "subject_slug": "student",
                            "relation_slug": "belongs-to",
                            "object_slug": "section-q",
                            "verification_status": "verified",
                            "excerpt": "Student belongs to Section Q",
                        },
                        {
                            "subject_slug": "section-q",
                            "relation_slug": "mentored-by",
                            "object_slug": "dr-velk",
                            "verification_status": "verified",
                            "excerpt": "Section Q mentored by Dr. Velk",
                        },
                        {
                            "subject_slug": "section-q",
                            "relation_slug": "min-attendance-requirement",
                            "object_value": "75",
                            "object_datatype": "number",
                            "verification_status": "verified",
                            "excerpt": "Minimum attendance requirement: 75",
                        },
                    ],
                }
            ),
        }
        ok_resp = await client.post(
            "/api/v1/knowledge/acquire/json-bundle",
            headers=_auth(tok),
            json=valid_bundle,
        )
        assert ok_resp.status_code == 201
        body = ok_resp.json()
        assert body["entities_created"] == 3
        assert body["relations_created"] == 4
        assert body["facts_created"] == 4
