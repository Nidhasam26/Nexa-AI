"""Live PostgreSQL API integration tests for authenticated domain REST endpoints."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import text

from nexa_ai.communication.domain_events import MessageCreatedEvent
from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.security.events import UserCreatedEvent

pytestmark = pytest.mark.integration

_PG_TEST_PW = "Live-Postgres-Domain-Pass-2026!"


async def test_domain_api_end_to_end_concurrent_messages_events_and_isolation_on_live_postgres(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    created_user_ids: list[uuid.UUID] = []
    observed_user_events: list[tuple[uuid.UUID, str | None]] = []
    observed_msg_events: list[tuple[int, str | None]] = []

    async def _on_user_created(event: UserCreatedEvent) -> None:
        observed_user_events.append((event.user_id, event.correlation_id))

    async def _on_message_created(event: MessageCreatedEvent) -> None:
        observed_msg_events.append((event.sequence_number, event.correlation_id))

    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Domain-API-PG-IT",
        env="testing",
        database_url=live_postgres_settings.database_url,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
    )
    suffix = uuid.uuid4().hex[:10]

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            app.state.event_dispatcher.subscribe(UserCreatedEvent, _on_user_created)
            app.state.event_dispatcher.subscribe(MessageCreatedEvent, _on_message_created)

            # 1. Register Alice and Bob via credential auth -> PostgreSQL + correlated events.
            alice_resp = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": f"  P20C-Alice-{suffix}@example.com  ",
                    "display_name": "Alice PG",
                    "password": _PG_TEST_PW,
                },
                headers={"X-Request-ID": "req-pg-alice"},
            )
            assert alice_resp.status_code == 201
            alice_data = alice_resp.json()
            alice = alice_data["user"]
            alice_id = uuid.UUID(alice["id"])
            created_user_ids.append(alice_id)
            assert alice["email"] == f"p20c-alice-{suffix}@example.com"

            bob_resp = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": f"p20c-bob-{suffix}@example.com",
                    "display_name": "Bob PG",
                    "password": _PG_TEST_PW,
                },
                headers={"X-Request-ID": "req-pg-bob"},
            )
            assert bob_resp.status_code == 201
            bob_data = bob_resp.json()
            bob_id = uuid.UUID(bob_data["user"]["id"])
            created_user_ids.append(bob_id)

            assert observed_user_events == [
                (alice_id, "req-pg-alice"),
                (bob_id, "req-pg-bob"),
            ]

            alice_headers = {"Authorization": f"Bearer {alice_data['access_token']}"}
            bob_headers = {"Authorization": f"Bearer {bob_data['access_token']}"}

            # 2. Alice creates a conversation and sends 6 concurrent HTTP message POSTs.
            convo_resp = await client.post(
                "/api/v1/conversations",
                json={"title": "PG Concurrent HTTP Chat", "metadata": {"env": "pg"}},
                headers=alice_headers,
            )
            assert convo_resp.status_code == 201
            convo_id = convo_resp.json()["id"]

            async def _post_message(idx: int) -> Any:
                return await client.post(
                    f"/api/v1/conversations/{convo_id}/messages",
                    json={"content": f"Concurrent HTTP message {idx}"},
                    headers={
                        **alice_headers,
                        "X-Request-ID": f"req-pg-msg-{idx}",
                    },
                )

            responses = await asyncio.gather(*(_post_message(i) for i in range(6)))
            assert all(r.status_code == 201 for r in responses)
            assigned_seqs = sorted(r.json()["sequence_number"] for r in responses)
            assert assigned_seqs == [1, 2, 3, 4, 5, 6]
            assert len(observed_msg_events) == 6
            assert sorted(seq for seq, _ in observed_msg_events) == [1, 2, 3, 4, 5, 6]

            # 3. Verify ordered pagination on live PostgreSQL.
            page = await client.get(
                f"/api/v1/conversations/{convo_id}/messages?limit=3&offset=3",
                headers=alice_headers,
            )
            assert page.status_code == 200
            assert page.json()["total"] == 6
            assert page.json()["has_more"] is False
            assert [m["sequence_number"] for m in page.json()["items"]] == [4, 5, 6]

            # 4. Verify Bob gets 404 anti-enumeration on Alice's PostgreSQL conversation.
            assert (
                await client.get(f"/api/v1/conversations/{convo_id}", headers=bob_headers)
            ).status_code == 404
            assert (
                await client.get(f"/api/v1/conversations/{convo_id}/messages", headers=bob_headers)
            ).status_code == 404

            # 5. Archive -> 409 on message -> unarchive -> soft-delete (200 OK) -> 404.
            assert (
                await client.post(
                    f"/api/v1/conversations/{convo_id}/archive",
                    headers=alice_headers,
                )
            ).status_code == 200
            assert (
                await client.post(
                    f"/api/v1/conversations/{convo_id}/messages",
                    json={"content": "Blocked while archived"},
                    headers=alice_headers,
                )
            ).status_code == 409
            assert (
                await client.post(
                    f"/api/v1/conversations/{convo_id}/unarchive",
                    headers=alice_headers,
                )
            ).status_code == 200

            deleted = await client.delete(
                f"/api/v1/conversations/{convo_id}",
                headers=alice_headers,
            )
            assert deleted.status_code == 200
            assert deleted.json()["status"] == "deleted"
            assert deleted.json()["deleted_at"] is not None
            assert (
                await client.get(f"/api/v1/conversations/{convo_id}", headers=alice_headers)
            ).status_code == 404
    finally:
        cleanup_mgr = create_database_manager(live_postgres_settings)
        try:
            with cleanup_mgr.get_engine().begin() as conn:
                for uid in created_user_ids:
                    conn.execute(
                        text("DELETE FROM conversations WHERE owner_id = :uid"),
                        {"uid": uid},
                    )
                    conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
        finally:
            cleanup_mgr.dispose()
