"""API tests for Phase 2.0c user, conversation, and message REST endpoints."""

from __future__ import annotations

import secrets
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

from nexa_ai.api.dependencies import ACTOR_HEADER_NAME
from nexa_ai.core.config import Settings
from nexa_ai.core.orm import Base
from nexa_ai.main import create_app
from nexa_ai.security import UserService

pytestmark = pytest.mark.api


@asynccontextmanager
async def _open_sqlite_api_app(tmp_path: Path) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    db_file = tmp_path / "phase20c_api.db"
    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Domain-API-Test",
        env="testing",
        debug=False,
        database_url=SecretStr(f"sqlite+pysqlite:///{db_file.as_posix()}"),
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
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


async def test_user_registration_duplicate_email_profile_and_disallowed_fields(
    tmp_path: Path,
) -> None:
    async with _open_sqlite_api_app(tmp_path) as (_, client):
        # 1. Register user with mixed-case email -> normalized 201 response.
        reg = await client.post(
            "/api/v1/users",
            json={"email": "  Alice@Example.COM ", "display_name": "  Alice  "},
            headers={"X-Request-ID": "req-reg-001"},
        )
        assert reg.status_code == 201
        assert reg.headers["X-Request-ID"] == "req-reg-001"
        assert reg.headers["X-Content-Type-Options"] == "nosniff"
        body = reg.json()
        assert body["email"] == "alice@example.com"
        assert body["display_name"] == "Alice"
        assert body["status"] == "active"
        assert set(body.keys()) == {
            "id",
            "email",
            "display_name",
            "status",
            "created_at",
            "updated_at",
        }
        alice_id = body["id"]

        # 2. Duplicate active email -> 409 conflict envelope.
        dup = await client.post(
            "/api/v1/users",
            json={"email": "alice@example.com", "display_name": "Clone"},
            headers={"X-Request-ID": "req-reg-dup"},
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "conflict"
        assert dup.json()["request_id"] == "req-reg-dup"

        # 3. Attempting to supply status on registration is rejected (extra="forbid").
        spoof_status = await client.post(
            "/api/v1/users",
            json={
                "email": "spoof@example.com",
                "display_name": "Spoof",
                "status": "suspended",
            },
        )
        assert spoof_status.status_code == 422
        assert spoof_status.json()["error"]["code"] == "request_validation_error"

        # 4. Retrieve current user profile via X-Nexa-User-ID.
        me = await client.get(
            "/api/v1/users/me",
            headers={ACTOR_HEADER_NAME: alice_id},
        )
        assert me.status_code == 200
        assert me.json()["id"] == alice_id
        assert me.json()["email"] == "alice@example.com"

        # 5. Update display name succeeds; patching status or email is rejected.
        patched = await client.patch(
            "/api/v1/users/me",
            json={"display_name": "Alice Updated"},
            headers={ACTOR_HEADER_NAME: alice_id},
        )
        assert patched.status_code == 200
        assert patched.json()["display_name"] == "Alice Updated"

        for forbidden_payload in (
            {"display_name": "Alice", "status": "suspended"},
            {"display_name": "Alice", "email": "new@example.com"},
        ):
            bad_patch = await client.patch(
                "/api/v1/users/me",
                json=forbidden_payload,
                headers={ACTOR_HEADER_NAME: alice_id},
            )
            assert bad_patch.status_code == 422
            assert bad_patch.json()["error"]["code"] == "request_validation_error"

        # 6. No public user listing or arbitrary user lookup endpoints exist.
        list_users = await client.get(
            "/api/v1/users",
            headers={ACTOR_HEADER_NAME: alice_id},
        )
        assert list_users.status_code == 405
        assert list_users.json()["error"]["code"] == "method_not_allowed"

        get_by_id = await client.get(
            f"/api/v1/users/{alice_id}",
            headers={ACTOR_HEADER_NAME: alice_id},
        )
        assert get_by_id.status_code == 404
        assert get_by_id.json()["error"]["code"] == "not_found"


async def test_actor_header_rejects_missing_invalid_unknown_suspended_and_deleted_users(
    tmp_path: Path,
) -> None:
    async with _open_sqlite_api_app(tmp_path) as (app, client):
        # 1. Missing, malformed, or nonexistent actor header -> 403 permission_denied.
        for headers in (
            {},
            {ACTOR_HEADER_NAME: "not-a-valid-uuid"},
            {ACTOR_HEADER_NAME: str(uuid.uuid4())},
        ):
            resp = await client.get("/api/v1/users/me", headers=headers)
            assert resp.status_code == 403
            assert resp.json()["error"]["code"] == "permission_denied"

        # 2. Register active user, then suspend via internal UserService -> blocked with 403.
        reg = await client.post(
            "/api/v1/users",
            json={"email": "statuscheck@example.com", "display_name": "Status Check"},
        )
        user_id = uuid.UUID(reg.json()["id"])
        user_service = UserService(
            db_manager=app.state.db_manager,
            event_publisher=app.state.event_dispatcher,
        )

        await user_service.suspend_user(user_id)
        for method, path in (
            ("GET", "/api/v1/users/me"),
            ("GET", "/api/v1/conversations"),
        ):
            suspended_resp = await client.request(
                method,
                path,
                headers={ACTOR_HEADER_NAME: str(user_id)},
            )
            assert suspended_resp.status_code == 403
            assert suspended_resp.json()["error"]["code"] == "permission_denied"

        # 3. Soft-delete user -> blocked with 403, and email can register again cleanly.
        await user_service.soft_delete_user(user_id)
        deleted_resp = await client.get(
            "/api/v1/users/me",
            headers={ACTOR_HEADER_NAME: str(user_id)},
        )
        assert deleted_resp.status_code == 403
        assert deleted_resp.json()["error"]["code"] == "permission_denied"

        re_reg = await client.post(
            "/api/v1/users",
            json={"email": "statuscheck@example.com", "display_name": "Reborn"},
        )
        assert re_reg.status_code == 201
        assert re_reg.json()["id"] != str(user_id)


async def test_conversation_crud_lifecycle_pagination_and_messages(tmp_path: Path) -> None:
    async with _open_sqlite_api_app(tmp_path) as (app, client):
        reg = await client.post(
            "/api/v1/users",
            json={"email": "owner@example.com", "display_name": "Owner"},
        )
        owner_id = reg.json()["id"]
        headers = {ACTOR_HEADER_NAME: owner_id}

        # 1. Create two conversations.
        c1_resp = await client.post(
            "/api/v1/conversations",
            json={"title": "First Thread", "metadata": {"channel": "web"}},
            headers=headers,
        )
        assert c1_resp.status_code == 201
        c1 = c1_resp.json()
        assert c1["title"] == "First Thread"
        assert c1["status"] == "active"
        assert c1["owner_id"] == owner_id
        assert c1["metadata"] == {"channel": "web"}
        assert c1["last_message_at"] is None

        c2_resp = await client.post("/api/v1/conversations", json={}, headers=headers)
        assert c2_resp.status_code == 201
        assert c2_resp.json()["title"] == "New conversation"
        c1_id = c1["id"]
        c2_id = c2_resp.json()["id"]

        # 2. Pagination and status filter validation.
        page_1 = await client.get("/api/v1/conversations?limit=1&offset=0", headers=headers)
        assert page_1.status_code == 200
        assert page_1.json()["total"] == 2
        assert page_1.json()["has_more"] is True
        assert len(page_1.json()["items"]) == 1

        for bad_query in ("?limit=0", "?limit=201", "?offset=-1", "?status=deleted"):
            bad = await client.get(f"/api/v1/conversations{bad_query}", headers=headers)
            assert bad.status_code == 422
            assert bad.json()["error"]["code"] == "request_validation_error"

        # 3. Retrieve and rename conversation.
        fetched = await client.get(f"/api/v1/conversations/{c1_id}", headers=headers)
        assert fetched.status_code == 200 and fetched.json()["id"] == c1_id

        renamed = await client.patch(
            f"/api/v1/conversations/{c1_id}",
            json={"title": "Renamed Thread"},
            headers=headers,
        )
        assert renamed.status_code == 200 and renamed.json()["title"] == "Renamed Thread"

        # 4. Submit user messages and verify role spoofing is impossible.
        m1_resp = await client.post(
            f"/api/v1/conversations/{c1_id}/messages",
            json={"content": "First user message", "metadata": {"client": "test"}},
            headers=headers,
        )
        assert m1_resp.status_code == 201
        m1 = m1_resp.json()
        assert m1["role"] == "user"
        assert m1["sender_user_id"] == owner_id
        assert m1["sequence_number"] == 1
        assert m1["metadata"] == {"client": "test"}

        m2_resp = await client.post(
            f"/api/v1/conversations/{c1_id}/messages",
            json={"content": "Second user message"},
            headers=headers,
        )
        assert m2_resp.status_code == 201
        assert m2_resp.json()["sequence_number"] == 2

        for spoof_role in ("assistant", "system", "tool"):
            spoof = await client.post(
                f"/api/v1/conversations/{c1_id}/messages",
                json={"content": "Spoofed", "role": spoof_role},
                headers=headers,
            )
            assert spoof.status_code == 422
            assert spoof.json()["error"]["code"] == "request_validation_error"

        # Verify no public route exists for generated messages in OpenAPI schema.
        schema_paths = app.openapi()["paths"]
        assert all("generated" not in path and "assistant" not in path for path in schema_paths)

        # Verify last_message_at updated and messages paginate in ascending sequence order.
        refreshed = await client.get(f"/api/v1/conversations/{c1_id}", headers=headers)
        assert refreshed.json()["last_message_at"] is not None

        msg_p1 = await client.get(
            f"/api/v1/conversations/{c1_id}/messages?limit=1&offset=0",
            headers=headers,
        )
        msg_p2 = await client.get(
            f"/api/v1/conversations/{c1_id}/messages?limit=1&offset=1",
            headers=headers,
        )
        assert msg_p1.status_code == 200 and msg_p1.json()["total"] == 2
        assert msg_p1.json()["has_more"] is True
        assert msg_p1.json()["items"][0]["sequence_number"] == 1
        assert msg_p2.json()["has_more"] is False
        assert msg_p2.json()["items"][0]["sequence_number"] == 2

        # 5. Archive blocks new messages (409) while allowing message reads; unarchive restores.
        archived = await client.post(f"/api/v1/conversations/{c1_id}/archive", headers=headers)
        assert archived.status_code == 200
        assert archived.json()["status"] == "archived"
        assert archived.json()["archived_at"] is not None

        double_arch = await client.post(f"/api/v1/conversations/{c1_id}/archive", headers=headers)
        assert double_arch.status_code == 409

        blocked_msg = await client.post(
            f"/api/v1/conversations/{c1_id}/messages",
            json={"content": "Cannot append to archived"},
            headers=headers,
        )
        assert blocked_msg.status_code == 409
        assert blocked_msg.json()["error"]["code"] == "conflict"

        archived_msgs = await client.get(
            f"/api/v1/conversations/{c1_id}/messages",
            headers=headers,
        )
        assert archived_msgs.status_code == 200 and archived_msgs.json()["total"] == 2

        archived_filter = await client.get(
            "/api/v1/conversations?status=archived",
            headers=headers,
        )
        assert archived_filter.json()["total"] == 1
        assert archived_filter.json()["items"][0]["id"] == c1_id

        unarchived = await client.post(
            f"/api/v1/conversations/{c1_id}/unarchive",
            headers=headers,
        )
        assert unarchived.status_code == 200
        assert unarchived.json()["status"] == "active"
        assert unarchived.json()["archived_at"] is None

        double_unarch = await client.post(
            f"/api/v1/conversations/{c1_id}/unarchive",
            headers=headers,
        )
        assert double_unarch.status_code == 409

        # 6. Soft-delete returns 200 OK with updated resource DTO and hides conversation.
        deleted = await client.delete(f"/api/v1/conversations/{c2_id}", headers=headers)
        assert deleted.status_code == 200
        assert deleted.json()["status"] == "deleted"
        assert deleted.json()["deleted_at"] is not None

        assert (
            await client.get(f"/api/v1/conversations/{c2_id}", headers=headers)
        ).status_code == 404
        assert (
            await client.get(f"/api/v1/conversations/{c2_id}/messages", headers=headers)
        ).status_code == 404


async def test_cross_user_ownership_isolation_returns_404_anti_enumeration(
    tmp_path: Path,
) -> None:
    async with _open_sqlite_api_app(tmp_path) as (_, client):
        alice = (
            await client.post(
                "/api/v1/users",
                json={"email": "alice@example.com", "display_name": "Alice"},
            )
        ).json()
        bob = (
            await client.post(
                "/api/v1/users",
                json={"email": "bob@example.com", "display_name": "Bob"},
            )
        ).json()

        alice_headers = {ACTOR_HEADER_NAME: alice["id"]}
        bob_headers = {ACTOR_HEADER_NAME: bob["id"]}

        convo = (
            await client.post(
                "/api/v1/conversations",
                json={"title": "Alice Secret"},
                headers=alice_headers,
            )
        ).json()
        cid = convo["id"]

        await client.post(
            f"/api/v1/conversations/{cid}/messages",
            json={"content": "Private note"},
            headers=alice_headers,
        )

        # Every cross-user conversation & message endpoint must return 404 not_found.
        cross_user_calls = [
            ("GET", f"/api/v1/conversations/{cid}", None),
            ("PATCH", f"/api/v1/conversations/{cid}", {"title": "Hijacked"}),
            ("POST", f"/api/v1/conversations/{cid}/archive", None),
            ("POST", f"/api/v1/conversations/{cid}/unarchive", None),
            ("DELETE", f"/api/v1/conversations/{cid}", None),
            ("GET", f"/api/v1/conversations/{cid}/messages", None),
            ("POST", f"/api/v1/conversations/{cid}/messages", {"content": "Injected"}),
        ]
        for method, path, body in cross_user_calls:
            resp = await client.request(method, path, json=body, headers=bob_headers)
            assert resp.status_code == 404, (
                f"Expected 404 for {method} {path}, got {resp.status_code}"
            )
            assert resp.json()["error"]["code"] == "not_found"

        bob_list = await client.get("/api/v1/conversations", headers=bob_headers)
        assert bob_list.status_code == 200
        assert bob_list.json()["total"] == 0


async def test_production_and_staging_domain_endpoints_fail_closed_and_hide_docs() -> None:
    strong_secret = SecretStr(secrets.token_urlsafe(48))
    spoof_headers = {ACTOR_HEADER_NAME: str(uuid.uuid4())}

    for env_name in ("production", "staging"):
        app = create_app(
            settings=Settings(
                _env_file=None,
                env=env_name,  # type: ignore[arg-type]
                debug=False,
                db_echo=False,
                secret_key=strong_secret,
                cors_origins="https://app.nexa.example",
                allowed_hosts="api.nexa.example",
            )
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="https://api.nexa.example",
            ) as client,
        ):
            # Health works; docs remain disabled in production.
            assert (await client.get("/api/v1/health")).status_code == 200
            if env_name == "production":
                assert (await client.get("/docs")).status_code == 404
                assert (await client.get("/openapi.json")).status_code == 404

            # Every domain endpoint fails closed with 403 regardless of X-Nexa-User-ID.
            for method, path, payload in (
                ("POST", "/api/v1/users", {"email": "x@example.com", "display_name": "X"}),
                ("GET", "/api/v1/users/me", None),
                ("PATCH", "/api/v1/users/me", {"display_name": "X"}),
                ("GET", "/api/v1/conversations", None),
                ("POST", "/api/v1/conversations", {"title": "Blocked"}),
            ):
                resp = await client.request(
                    method,
                    path,
                    json=payload,
                    headers=spoof_headers,
                )
                assert resp.status_code == 403
                assert resp.json()["error"]["code"] == "permission_denied"


async def test_domain_endpoints_return_503_when_database_unconfigured(
    async_client: httpx.AsyncClient,
) -> None:
    reg = await async_client.post(
        "/api/v1/users",
        json={"email": "nodb@example.com", "display_name": "No DB"},
        headers={"X-Request-ID": "req-nodb-503"},
    )
    assert reg.status_code == 503
    assert reg.headers["X-Request-ID"] == "req-nodb-503"
    assert reg.headers["X-Content-Type-Options"] == "nosniff"
    assert reg.json()["error"]["code"] == "service_unavailable"

    convos = await async_client.get(
        "/api/v1/conversations",
        headers={ACTOR_HEADER_NAME: str(uuid.uuid4()), "X-Request-ID": "req-nodb-conv"},
    )
    assert convos.status_code == 503
    assert convos.json()["error"]["code"] == "service_unavailable"
