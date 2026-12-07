"""API tests for Phase 2.1 authentication, refresh rotation, CSRF, RBAC, and production auth."""

from __future__ import annotations

import io
import json
import logging
import secrets
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import event

from nexa_ai.api.dependencies import CSRF_HEADER_NAME
from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ConfigurationError
from nexa_ai.core.logging import JsonLogFormatter
from nexa_ai.core.orm import Base
from nexa_ai.main import create_app
from nexa_ai.security import SecretRedactionFilter, UserService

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
    **settings_overrides: Any,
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
        **settings_overrides,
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

    # Production strictly refuses SQLite at startup (full production auth is verified on live PG).
    db_file = tmp_path / "rejected_prod.db"
    with pytest.raises(ConfigurationError, match="sqlite"):
        create_app(
            settings=Settings(
                _env_file=None,
                env="production",
                debug=False,
                db_echo=False,
                secret_key=strong_secret,
                database_url=SecretStr(f"sqlite+pysqlite:///{db_file.as_posix()}"),
                cors_origins="https://app.nexa.example",
                allowed_hosts="api.nexa.example",
                security_hsts_enabled=True,
            )
        )

    async with _open_auth_app(
        tmp_path,
        env="testing",
        base_url="https://api.nexa.example",
        allowed_hosts="api.nexa.example",
        cors_origins="https://app.nexa.example",
        secret_key=strong_secret,
        docs_enabled=False,
        auth_refresh_cookie_secure=True,
        security_hsts_enabled=True,
    ) as (_, client):
        # Docs remain disabled when configured off.
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 404

        # Unauthenticated requests and legacy X-Nexa-User-ID header fail with 401.
        unauth = await client.get(
            "/api/v1/users/me",
            headers={"X-Nexa-User-ID": str(uuid.uuid4())},
        )
        assert unauth.status_code == 401
        assert unauth.json()["error"]["code"] == "authentication_failed"

        # Real credential registration sets Secure + HttpOnly cookies and HSTS over HTTPS.
        reg = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "prod@nexa.example",
                "display_name": "Prod User",
                "password": "Prod-Secure-Password-2026!",
            },
        )
        assert reg.status_code == 201
        assert "max-age=31536000" in reg.headers["Strict-Transport-Security"]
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


async def test_auth_rate_limiting_login_register_and_shared_bff_mode(tmp_path: Path) -> None:
    # 1. Dual-key login rate limit: account cap blocks repeated attempts without burning IP quota.
    async with _open_auth_app(
        tmp_path,
        rate_limit_login_ip_requests=3,
        rate_limit_login_account_requests=2,
        rate_limit_register_ip_requests=10,
    ) as (_, client):
        pw = "RateLimit-Login-Pass-2026!"
        for email in ("rl-a@example.com", "rl-b@example.com"):
            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": email, "display_name": "RL", "password": pw},
            )
            assert reg.status_code == 201

        # 2 login attempts on account A succeed (2/2 account, 2/3 IP).
        for _ in range(2):
            resp = await client.post(
                "/api/v1/auth/login",
                json={"email": "rl-a@example.com", "password": "Wrong-Password-2026!"},
            )
            assert resp.status_code == 401

        # 3rd login attempt on account A fails with 429 + Retry-After (atomic: IP stays at 2/3!).
        blocked_a = await client.post(
            "/api/v1/auth/login",
            json={"email": "rl-a@example.com", "password": pw},
        )
        assert blocked_a.status_code == 429
        assert int(blocked_a.headers["Retry-After"]) >= 1
        assert blocked_a.json()["error"]["code"] == "rate_limited"

        # Account B can still log in using the 3rd IP slot because blocked_a was atomic!
        ok_b = await client.post(
            "/api/v1/auth/login",
            json={"email": "rl-b@example.com", "password": pw},
        )
        assert ok_b.status_code == 200

        # Next attempt from same IP hits IP limit (3/3).
        blocked_ip = await client.post(
            "/api/v1/auth/login",
            json={"email": "rl-b@example.com", "password": pw},
        )
        assert blocked_ip.status_code == 429

    # 2. Shared-BFF mode: single-browser register IP limit (2) does NOT lock out distinct users
    # behind the shared BFF, while aggregate shared-BFF ceiling (4) and per-account cap (2) apply.
    async with _open_auth_app(
        tmp_path,
        security_shared_bff_proxies="127.0.0.1",
        rate_limit_register_ip_requests=2,
        rate_limit_register_account_requests=2,
        rate_limit_shared_bff_register_requests=4,
    ) as (_, client):
        pw = "SharedBFF-Register-2026!"
        for i in range(4):
            resp = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": f"bff-user-{i}@example.com",
                    "display_name": f"U{i}",
                    "password": pw,
                },
            )
            assert resp.status_code == 201

        # 5th registration hits aggregate shared-BFF ceiling (4).
        capped = await client.post(
            "/api/v1/auth/register",
            json={"email": "bff-user-4@example.com", "display_name": "U4", "password": pw},
        )
        assert capped.status_code == 429
        assert int(capped.headers["Retry-After"]) >= 1


async def test_auth_session_cap_revokes_oldest_active_session(tmp_path: Path) -> None:
    async with _open_auth_app(
        tmp_path,
        auth_max_active_sessions_per_user=3,
        rate_limit_login_ip_requests=50,
        rate_limit_login_account_requests=50,
    ) as (_, client):
        pw = "SessionCap-Strong-Pass-2026!"
        reg = await client.post(
            "/api/v1/auth/register",
            json={"email": "cap-sessions@example.com", "display_name": "Cap", "password": pw},
        )
        assert reg.status_code == 201

        sessions: list[tuple[str, str]] = [
            (
                client.cookies.get("nexa_refresh_token") or "",
                client.cookies.get("nexa_csrf_token") or "",
            )
        ]
        # 3 more logins -> 4 total created; oldest session (#0) must be revoked to stay at cap=3.
        for _ in range(3):
            login = await client.post(
                "/api/v1/auth/login",
                json={"email": "cap-sessions@example.com", "password": pw},
            )
            assert login.status_code == 200
            sessions.append(
                (
                    client.cookies.get("nexa_refresh_token") or "",
                    client.cookies.get("nexa_csrf_token") or "",
                )
            )

        # Oldest session (#0) was revoked by the cap.
        oldest_refresh, oldest_csrf = sessions[0]
        stale = await client.post(
            "/api/v1/auth/refresh",
            headers={
                CSRF_HEADER_NAME: oldest_csrf,
                "Cookie": f"nexa_refresh_token={oldest_refresh}; nexa_csrf_token={oldest_csrf}",
            },
        )
        assert stale.status_code == 401

        # Newest 3 sessions (#1, #2, #3) remain valid.
        for tok, csrf in sessions[1:]:
            ok = await client.post(
                "/api/v1/auth/refresh",
                headers={
                    CSRF_HEADER_NAME: csrf,
                    "Cookie": f"nexa_refresh_token={tok}; nexa_csrf_token={csrf}",
                },
            )
            assert ok.status_code == 200


async def test_auth_refresh_family_rate_limit_and_reuse_precedence(tmp_path: Path) -> None:
    async with _open_auth_app(
        tmp_path,
        rate_limit_refresh_ip_requests=50,
        rate_limit_refresh_family_requests=3,
    ) as (app, client):
        reg = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "family-rl@example.com",
                "display_name": "Family RL",
                "password": "Family-Refresh-RL-2026!",
            },
        )
        assert reg.status_code == 201
        first_refresh = client.cookies.get("nexa_refresh_token") or ""
        first_csrf = client.cookies.get("nexa_csrf_token") or ""

        # 3 consecutive rotations succeed (consuming all 3 family slots even though tokens rotate).
        current_refresh = first_refresh
        current_csrf = first_csrf
        for _ in range(3):
            resp = await client.post(
                "/api/v1/auth/refresh",
                headers={
                    CSRF_HEADER_NAME: current_csrf,
                    "Cookie": (
                        f"nexa_refresh_token={current_refresh}; nexa_csrf_token={current_csrf}"
                    ),
                },
            )
            assert resp.status_code == 200
            current_refresh = client.cookies.get("nexa_refresh_token") or ""
            current_csrf = client.cookies.get("nexa_csrf_token") or ""

        # 4th refresh with valid current token hits family limit -> 429 (token NOT rotated).
        limited = await client.post(
            "/api/v1/auth/refresh",
            headers={
                CSRF_HEADER_NAME: current_csrf,
                "Cookie": f"nexa_refresh_token={current_refresh}; nexa_csrf_token={current_csrf}",
            },
        )
        assert limited.status_code == 429
        assert int(limited.headers["Retry-After"]) >= 1
        assert limited.json()["error"]["code"] == "rate_limited"

        # Replaying rotated token #1 MUST still trigger reuse detection (401, NOT 429)
        # and revoke the active current_refresh token!
        reuse = await client.post(
            "/api/v1/auth/refresh",
            headers={
                CSRF_HEADER_NAME: first_csrf,
                "Cookie": f"nexa_refresh_token={first_refresh}; nexa_csrf_token={first_csrf}",
            },
        )
        assert reuse.status_code == 401
        assert reuse.json()["error"]["code"] == "authentication_failed"

        # Even after resetting rate limits, current_refresh remains permanently revoked.
        app.state.rate_limiter.reset()
        after_reuse = await client.post(
            "/api/v1/auth/refresh",
            headers={
                CSRF_HEADER_NAME: current_csrf,
                "Cookie": f"nexa_refresh_token={current_refresh}; nexa_csrf_token={current_csrf}",
            },
        )
        assert after_reuse.status_code == 401


async def test_auth_audit_logs_cover_jwt_csrf_rbac_admin_and_privacy_invariants(
    tmp_path: Path,
) -> None:
    async with _open_auth_app(
        tmp_path,
        rate_limit_login_ip_requests=50,
        rate_limit_login_account_requests=50,
    ) as (app, client):
        audit_stream = io.StringIO()
        handler = logging.StreamHandler(audit_stream)
        handler.setFormatter(JsonLogFormatter())
        handler.addFilter(SecretRedactionFilter())
        audit_log = logging.getLogger("nexa_ai.security.audit")
        audit_log.addHandler(handler)

        pw = "Audit-API-Strong-Pass-2026!"
        alice_email = "audit-api-alice@example.com"
        bob_email = "audit-api-bob@example.com"
        try:
            alice_reg = (
                await client.post(
                    "/api/v1/auth/register",
                    json={"email": alice_email, "display_name": "Alice", "password": pw},
                )
            ).json()
            bob_reg = (
                await client.post(
                    "/api/v1/auth/register",
                    json={"email": bob_email, "display_name": "Bob", "password": pw},
                )
            ).json()
            alice_id = uuid.UUID(alice_reg["user"]["id"])
            bob_id = uuid.UUID(bob_reg["user"]["id"])
            alice_token = alice_reg["access_token"]
            bob_token = bob_reg["access_token"]

            # 1. Unknown-email vs wrong-password login failures produce identical audit payload.
            assert (
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": "ghost-user@example.com", "password": pw},
                    headers={"X-Request-ID": "req-login-unknown"},
                )
            ).status_code == 401
            assert (
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": bob_email, "password": "Wrong-Password-2026!"},
                    headers={"X-Request-ID": "req-login-wrongpw"},
                )
            ).status_code == 401

            # 2. JWT/Bearer authentication failure reasons: missing, invalid, expired.
            assert (
                await client.get(
                    "/api/v1/users/me",
                    headers={"X-Request-ID": "req-jwt-missing"},
                )
            ).status_code == 401
            assert (
                await client.get(
                    "/api/v1/users/me",
                    headers={
                        "Authorization": "Bearer not.a.valid.jwt.token",
                        "X-Request-ID": "req-jwt-invalid",
                    },
                )
            ).status_code == 401

            expired_token, _ = app.state.token_service.create_access_token(
                user_id=bob_id,
                role="user",
                now=datetime.now(tz=UTC) - timedelta(hours=2),
                ttl_seconds=60,
            )
            assert (
                await client.get(
                    "/api/v1/users/me",
                    headers={
                        "Authorization": f"Bearer {expired_token}",
                        "X-Request-ID": "req-jwt-expired",
                    },
                )
            ).status_code == 401

            # 3. CSRF rejection (cross-site) emits security.csrf denied.
            assert (
                await client.post(
                    "/api/v1/auth/refresh",
                    headers={
                        "Sec-Fetch-Site": "cross-site",
                        "X-Request-ID": "req-csrf-cross",
                    },
                )
            ).status_code == 403

            # 4. RBAC denial + admin suspend & reactivate with actor attribution.
            assert (
                await client.post(
                    f"/api/v1/users/{bob_id}/suspend",
                    headers={
                        "Authorization": f"Bearer {alice_token}",
                        "X-Request-ID": "req-rbac-deny",
                    },
                )
            ).status_code == 403

            user_service = UserService(
                db_manager=app.state.db_manager,
                event_publisher=app.state.event_dispatcher,
            )
            await user_service.set_user_role(alice_id, role="admin", actor_user_id=alice_id)

            # Admin self-suspend denied -> 409 + self_suspend_forbidden audit event.
            assert (
                await client.post(
                    f"/api/v1/users/{alice_id}/suspend",
                    headers={
                        "Authorization": f"Bearer {alice_token}",
                        "X-Request-ID": "req-self-susp",
                    },
                )
            ).status_code == 409

            # Admin suspends Bob -> Bob's JWT triggers account_suspended auth denial.
            assert (
                await client.post(
                    f"/api/v1/users/{bob_id}/suspend",
                    headers={
                        "Authorization": f"Bearer {alice_token}",
                        "X-Request-ID": "req-admin-susp",
                    },
                )
            ).status_code == 200
            assert (
                await client.get(
                    "/api/v1/users/me",
                    headers={
                        "Authorization": f"Bearer {bob_token}",
                        "X-Request-ID": "req-jwt-suspended",
                    },
                )
            ).status_code == 403

            # Admin reactivates Bob -> actor_user_id == alice_id, target_user_id == bob_id.
            assert (
                await client.post(
                    f"/api/v1/users/{bob_id}/reactivate",
                    headers={
                        "Authorization": f"Bearer {alice_token}",
                        "X-Request-ID": "req-admin-react",
                    },
                )
            ).status_code == 200
        finally:
            audit_log.removeHandler(handler)

        raw_output = audit_stream.getvalue()
        entries = [json.loads(line) for line in raw_output.strip().splitlines() if line.strip()]
        by_req = {e.get("request_id"): e["context"] for e in entries if e.get("request_id")}

        # Unknown email vs wrong password have identical security-relevant audit fields.
        def _sec_fields(ctx: dict[str, Any]) -> dict[str, Any]:
            return {
                k: ctx.get(k)
                for k in (
                    "audit_action",
                    "audit_outcome",
                    "audit_reason",
                    "actor_user_id",
                    "target_user_id",
                    "audit_metadata",
                )
            }

        assert _sec_fields(by_req["req-login-unknown"]) == _sec_fields(
            by_req["req-login-wrongpw"]
        )
        assert by_req["req-login-unknown"]["audit_reason"] == "invalid_credentials"

        # JWT/Bearer auth failure reasons verified.
        assert by_req["req-jwt-missing"]["audit_reason"] == "missing_credentials"
        assert by_req["req-jwt-invalid"]["audit_reason"] == "invalid_token"
        assert by_req["req-jwt-expired"]["audit_reason"] == "expired_token"
        assert by_req["req-jwt-suspended"]["audit_reason"] == "account_suspended"
        assert by_req["req-jwt-suspended"]["actor_user_id"] == str(bob_id)

        # CSRF, RBAC, self-suspend, and admin suspend/reactivate actor attribution verified.
        assert by_req["req-csrf-cross"]["audit_action"] == "security.csrf"
        assert by_req["req-csrf-cross"]["audit_reason"] == "cross_site_fetch"
        assert by_req["req-rbac-deny"]["audit_action"] == "security.rbac"
        assert by_req["req-rbac-deny"]["audit_reason"] == "admin_required"
        assert by_req["req-self-susp"]["audit_reason"] == "self_suspend_forbidden"

        assert by_req["req-admin-susp"]["audit_action"] == "admin.user_suspended"
        assert by_req["req-admin-susp"]["actor_user_id"] == str(alice_id)
        assert by_req["req-admin-susp"]["target_user_id"] == str(bob_id)

        assert by_req["req-admin-react"]["audit_action"] == "admin.user_reactivated"
        assert by_req["req-admin-react"]["actor_user_id"] == str(alice_id)
        assert by_req["req-admin-react"]["target_user_id"] == str(bob_id)

        # Strict privacy check: zero raw emails, acct_hash, IPs, passwords, or raw JWTs.
        for forbidden in (
            alice_email,
            bob_email,
            "ghost-user@example.com",
            pw,
            alice_token,
            bob_token,
            expired_token,
            "acct_hash",
            "client_ip",
            "127.0.0.1",
        ):
            assert forbidden not in raw_output
