"""API tests for Phase 2.1 authentication, refresh rotation, CSRF, RBAC, and production auth."""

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

from nexa_ai.api.dependencies import CSRF_HEADER_NAME
from nexa_ai.core.config import Settings
from nexa_ai.core.orm import Base
from nexa_ai.main import create_app
from nexa_ai.security import UserService

pytestmark = pytest.mark.api


@asynccontextmanager
async def _open_auth_app(
    tmp_path: Path,
    *,
    env: str = "testing",
    base_url: str = "http://testserver",
    allowed_hosts: str = "testserver",
    cors_origins: str = "http://localhost:3000",
    secret_key: SecretStr | None = None,
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    db_file = tmp_path / f"phase21_api_{uuid.uuid4().hex[:8]}.db"
    settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Auth-API-Test",
        env=env,  # type: ignore[arg-type]
        debug=False,
        db_echo=False,
        secret_key=secret_key,
        database_url=SecretStr(f"sqlite+pysqlite:///{db_file.as_posix()}"),
        cors_origins=cors_origins,
        allowed_hosts=allowed_hosts,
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
            base_url=base_url,
        ) as client,
    ):
        yield app, client


async def test_auth_register_login_refresh_reuse_logout_and_passwordless_removed(
    tmp_path: Path,
) -> None:
    async with _open_auth_app(tmp_path) as (_, client):
        # 1. Legacy unauthenticated passwordless POST /api/v1/users must not exist.
        legacy = await client.post(
            "/api/v1/users",
            json={"email": "legacy@example.com", "display_name": "Legacy"},
        )
        assert legacy.status_code in {404, 405}

        # 2. Public registration cannot assign admin role or status (extra="forbid").
        for bad_payload in (
            {
                "email": "evil@example.com",
                "display_name": "Evil",
                "password": "Valid-Password-1234!",
                "role": "admin",
            },
            {
                "email": "evil2@example.com",
                "display_name": "Evil",
                "password": "Valid-Password-1234!",
                "status": "suspended",
            },
        ):
            bad_reg = await client.post("/api/v1/auth/register", json=bad_payload)
            assert bad_reg.status_code == 422

        # 3. Register standard user; inspect cookies and JWT response.
        pw = "Strong-Account-Pass-2026!"
        reg = await client.post(
            "/api/v1/auth/register",
            json={"email": "Alice@Example.com", "display_name": "Alice", "password": pw},
        )
        assert reg.status_code == 201
        reg_body = reg.json()
        assert reg_body["token_type"] == "bearer"
        assert reg_body["user"]["role"] == "user"
        assert reg_body["user"]["email"] == "alice@example.com"
        assert pw not in reg.text

        set_cookie_headers = reg.headers.get_list("set-cookie")
        refresh_cookie_header = next(
            h for h in set_cookie_headers if h.startswith("nexa_refresh_token=")
        )
        csrf_cookie_header = next(
            h for h in set_cookie_headers if h.startswith("nexa_csrf_token=")
        )
        assert "HttpOnly" in refresh_cookie_header
        assert "Path=/api/v1/auth" in refresh_cookie_header
        assert "samesite=lax" in refresh_cookie_header.lower()
        assert "HttpOnly" not in csrf_cookie_header
        assert "Path=/" in csrf_cookie_header
        assert "Path=/api/v1/auth" not in csrf_cookie_header
        assert "samesite=lax" in csrf_cookie_header.lower()

        token_1 = reg_body["access_token"]
        refresh_1 = client.cookies.get("nexa_refresh_token")
        csrf_1 = client.cookies.get("nexa_csrf_token")
        assert refresh_1 is not None and csrf_1 is not None

        # 4. Access token authenticates /users/me cleanly.
        me = await client.get(
            "/api/v1/users/me",
            headers={"Authorization": f"Bearer {token_1}"},
        )
        assert me.status_code == 200
        assert me.json()["email"] == "alice@example.com"

        # 5. Refresh rotates both refresh cookie and CSRF cookie.
        refreshed = await client.post(
            "/api/v1/auth/refresh",
            headers={CSRF_HEADER_NAME: csrf_1, "Origin": "http://localhost:3000"},
        )
        assert refreshed.status_code == 200
        refresh_2 = client.cookies.get("nexa_refresh_token")
        csrf_2 = client.cookies.get("nexa_csrf_token")
        assert refresh_2 is not None and refresh_2 != refresh_1
        assert csrf_2 is not None and csrf_2 != csrf_1

        # 6. Replaying stale refresh_1 triggers reuse detection and revokes refresh_2 too!
        replay = await client.post(
            "/api/v1/auth/refresh",
            headers={
                CSRF_HEADER_NAME: csrf_1,
                "Cookie": f"nexa_refresh_token={refresh_1}; nexa_csrf_token={csrf_1}",
            },
        )
        assert replay.status_code == 401
        assert replay.headers.get("WWW-Authenticate") == "Bearer"

        after_reuse = await client.post(
            "/api/v1/auth/refresh",
            headers={
                CSRF_HEADER_NAME: csrf_2,
                "Cookie": f"nexa_refresh_token={refresh_2}; nexa_csrf_token={csrf_2}",
            },
        )
        assert after_reuse.status_code == 401

        # 7. Login + logout + logout-all invalidate sessions cleanly.
        login = await client.post(
            "/api/v1/auth/login",
            json={"email": "alice@example.com", "password": pw},
        )
        assert login.status_code == 200
        csrf_login = client.cookies.get("nexa_csrf_token") or ""
        logout_resp = await client.post(
            "/api/v1/auth/logout",
            headers={CSRF_HEADER_NAME: csrf_login},
        )
        assert logout_resp.status_code == 200
        assert logout_resp.json() == {"status": "logged_out", "revoked_sessions": 1}
        logout_cookies = logout_resp.headers.get_list("set-cookie")
        cleared_refresh = next(h for h in logout_cookies if h.startswith("nexa_refresh_token="))
        cleared_csrf = next(h for h in logout_cookies if h.startswith("nexa_csrf_token="))
        assert "Path=/api/v1/auth" in cleared_refresh
        assert "Path=/" in cleared_csrf and "Path=/api/v1/auth" not in cleared_csrf

        # Two logins -> logout-all revokes both.
        l1 = await client.post(
            "/api/v1/auth/login",
            json={"email": "alice@example.com", "password": pw},
        )
        r_l1 = client.cookies.get("nexa_refresh_token") or ""
        c_l1 = client.cookies.get("nexa_csrf_token") or ""
        l2 = await client.post(
            "/api/v1/auth/login",
            json={"email": "alice@example.com", "password": pw},
        )
        assert l1.status_code == 200 and l2.status_code == 200

        logout_all = await client.post(
            "/api/v1/auth/logout-all",
            headers={"Authorization": f"Bearer {l2.json()['access_token']}"},
        )
        assert logout_all.status_code == 200
        assert logout_all.json()["revoked_sessions"] == 2

        revoked_check = await client.post(
            "/api/v1/auth/refresh",
            headers={
                CSRF_HEADER_NAME: c_l1,
                "Cookie": f"nexa_refresh_token={r_l1}; nexa_csrf_token={c_l1}",
            },
        )
        assert revoked_check.status_code == 401


async def test_refresh_and_logout_csrf_protections(tmp_path: Path) -> None:
    async with _open_auth_app(tmp_path) as (_, client):
        reg = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "csrf@example.com",
                "display_name": "CSRF Tester",
                "password": "Strong-CSRF-Password-2026!",
            },
        )
        assert reg.status_code == 201
        csrf = client.cookies.get("nexa_csrf_token") or ""

        # Missing X-CSRF-Token header -> 403.
        assert (await client.post("/api/v1/auth/refresh")).status_code == 403
        assert (await client.post("/api/v1/auth/logout")).status_code == 403

        # Wrong X-CSRF-Token header -> 403.
        assert (
            await client.post(
                "/api/v1/auth/refresh",
                headers={CSRF_HEADER_NAME: "wrong-csrf-token"},
            )
        ).status_code == 403

        # Cross-site Fetch Metadata -> 403.
        assert (
            await client.post(
                "/api/v1/auth/refresh",
                headers={CSRF_HEADER_NAME: csrf, "Sec-Fetch-Site": "cross-site"},
            )
        ).status_code == 403

        # Untrusted Origin or Referer -> 403.
        assert (
            await client.post(
                "/api/v1/auth/refresh",
                headers={CSRF_HEADER_NAME: csrf, "Origin": "https://attacker.example"},
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/auth/refresh",
                headers={CSRF_HEADER_NAME: csrf, "Referer": "https://attacker.example/pwn"},
            )
        ).status_code == 403

        # Valid same-origin + matching CSRF header -> 200.
        ok = await client.post(
            "/api/v1/auth/refresh",
            headers={
                CSRF_HEADER_NAME: csrf,
                "Origin": "http://localhost:3000",
                "Sec-Fetch-Site": "same-site",
            },
        )
        assert ok.status_code == 200


async def test_rbac_admin_enforcement_and_live_role_revocation(tmp_path: Path) -> None:
    async with _open_auth_app(tmp_path) as (app, client):
        pw = "Strong-RBAC-Password-2026!"
        alice = (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "alice@example.com", "display_name": "Alice", "password": pw},
            )
        ).json()
        bob = (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "bob@example.com", "display_name": "Bob", "password": pw},
            )
        ).json()
        alice_token = alice["access_token"]
        bob_token = bob["access_token"]
        alice_id = uuid.UUID(alice["user"]["id"])
        bob_id = uuid.UUID(bob["user"]["id"])

        # Standard user cannot call admin endpoints (403 on both suspend and reactivate).
        assert (
            await client.post(
                f"/api/v1/users/{bob_id}/suspend",
                headers={"Authorization": f"Bearer {alice_token}"},
            )
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/users/{bob_id}/reactivate",
                headers={"Authorization": f"Bearer {alice_token}"},
            )
        ).status_code == 403

        # Promote Alice to admin in DB -> existing JWT immediately reflects live admin role.
        user_service = UserService(db_manager=app.state.db_manager)
        await user_service.set_user_role(alice_id, role="admin")

        # Admin cannot self-suspend (409).
        assert (
            await client.post(
                f"/api/v1/users/{alice_id}/suspend",
                headers={"Authorization": f"Bearer {alice_token}"},
            )
        ).status_code == 409

        # Admin suspends Bob -> Bob's active JWT immediately rejected with 403.
        susp = await client.post(
            f"/api/v1/users/{bob_id}/suspend",
            headers={"Authorization": f"Bearer {alice_token}"},
        )
        assert susp.status_code == 200 and susp.json()["status"] == "suspended"

        assert (
            await client.get(
                "/api/v1/users/me",
                headers={"Authorization": f"Bearer {bob_token}"},
            )
        ).status_code == 403

        # Admin reactivates Bob -> Bob's access works again.
        react = await client.post(
            f"/api/v1/users/{bob_id}/reactivate",
            headers={"Authorization": f"Bearer {alice_token}"},
        )
        assert react.status_code == 200 and react.json()["status"] == "active"
        assert (
            await client.get(
                "/api/v1/users/me",
                headers={"Authorization": f"Bearer {bob_token}"},
            )
        ).status_code == 200

        # Demoting Alice back to 'user' immediately revokes admin privilege even on same JWT.
        await user_service.set_user_role(alice_id, role="user")
        assert (
            await client.post(
                f"/api/v1/users/{bob_id}/suspend",
                headers={"Authorization": f"Bearer {alice_token}"},
            )
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/users/{bob_id}/reactivate",
                headers={"Authorization": f"Bearer {alice_token}"},
            )
        ).status_code == 403


async def test_production_authentication_enforcement_and_secure_cookies(
    tmp_path: Path,
) -> None:
    strong_secret = SecretStr(secrets.token_urlsafe(48))
    async with _open_auth_app(
        tmp_path,
        env="production",
        base_url="https://api.nexa.example",
        allowed_hosts="api.nexa.example",
        cors_origins="https://app.nexa.example",
        secret_key=strong_secret,
    ) as (_, client):
        # Docs remain disabled in production.
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 404

        # Unauthenticated requests and legacy X-Nexa-User-ID header fail with 401 in production.
        unauth = await client.get(
            "/api/v1/users/me",
            headers={"X-Nexa-User-ID": str(uuid.uuid4())},
        )
        assert unauth.status_code == 401
        assert unauth.json()["error"]["code"] == "authentication_failed"

        # Real credential registration works in production and sets Secure + HttpOnly cookies.
        reg = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "prod@nexa.example",
                "display_name": "Prod User",
                "password": "Prod-Secure-Password-2026!",
            },
        )
        assert reg.status_code == 201
        set_cookies = reg.headers.get_list("set-cookie")
        refresh_hdr = next(h for h in set_cookies if h.startswith("nexa_refresh_token="))
        csrf_hdr = next(h for h in set_cookies if h.startswith("nexa_csrf_token="))
        assert "Secure" in refresh_hdr
        assert "HttpOnly" in refresh_hdr
        assert "Path=/api/v1/auth" in refresh_hdr
        assert "Secure" in csrf_hdr
        assert "HttpOnly" not in csrf_hdr
        assert "Path=/" in csrf_hdr and "Path=/api/v1/auth" not in csrf_hdr

        token = reg.json()["access_token"]
        convo = await client.post(
            "/api/v1/conversations",
            json={"title": "Production Authenticated Chat"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert convo.status_code == 201
        assert convo.json()["title"] == "Production Authenticated Chat"
