"""Authoritative live PostgreSQL integration tests for Phase 2.1 auth & concurrency."""

from __future__ import annotations

import asyncio
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text

from nexa_ai.api.dependencies import CSRF_HEADER_NAME
from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.exceptions import AuthenticationError, ConflictError
from nexa_ai.core.orm import utc_now
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.main import create_app
from nexa_ai.security import (
    AuthService,
    AuthSessionRepository,
    PasswordService,
    SecurityAuditEvent,
    TokenService,
    UserService,
)

pytestmark = pytest.mark.integration


def _cleanup_postgres_users(settings: Settings, user_ids: list[uuid.UUID]) -> None:
    if not user_ids:
        return
    mgr = create_database_manager(settings)
    try:
        with mgr.get_engine().begin() as conn:
            for uid in user_ids:
                conn.execute(text("DELETE FROM conversations WHERE owner_id = :uid"), {"uid": uid})
                conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
    finally:
        mgr.dispose()


async def test_postgres_concurrent_refresh_rotation_prevents_double_use_and_revokes_on_reuse(
    live_postgres_settings: Settings,
) -> None:
    """Authoritative PostgreSQL concurrency test verifying FOR UPDATE refresh rotation."""
    manager = create_database_manager(live_postgres_settings)
    token_service = TokenService(
        signing_key=secrets.token_urlsafe(48),
        access_token_ttl_seconds=300,
        refresh_token_ttl_seconds=3600,
    )
    password_service = PasswordService(time_cost=1, memory_cost=8_192, parallelism=1)
    auth_service = AuthService(
        db_manager=manager,
        token_service=token_service,
        password_service=password_service,
    )
    created_user_ids: list[uuid.UUID] = []

    try:
        reg = await auth_service.register(
            email=f"p21-conc-{uuid.uuid4().hex[:10]}@example.com",
            display_name="PG Concurrency User",
            password="PG-Concurrent-Refresh-2026!",
        )
        created_user_ids.append(reg.user.id)

        worker_count = 6
        barrier = threading.Barrier(worker_count)

        def _race_refresh() -> tuple[str, str | None]:
            worker_auth = AuthService(
                db_manager=manager,
                token_service=token_service,
                password_service=password_service,
            )
            barrier.wait(timeout=5.0)
            try:
                rotated = asyncio.run(
                    worker_auth.refresh(raw_refresh_token=reg.refresh_token)
                )
                return ("ok", rotated.refresh_token)
            except AuthenticationError:
                return ("rejected", None)

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = [executor.submit(_race_refresh) for _ in range(worker_count)]
            outcomes = [f.result(timeout=15.0) for f in futures]

        successes = [tok for status, tok in outcomes if status == "ok" and tok is not None]
        rejections = [status for status, _ in outcomes if status == "rejected"]

        # Exactly ONE worker wins initial rotation; all other 5 detect reuse and revoke the family.
        assert len(successes) == 1
        assert len(rejections) == worker_count - 1

        # Because concurrent reuse occurred, the entire session family (including winner's token)
        # MUST now be revoked in PostgreSQL!
        with pytest.raises(AuthenticationError):
            await auth_service.refresh(raw_refresh_token=successes[0])
    finally:
        manager.dispose()
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)


async def test_postgres_refresh_racing_logout_all_never_leaves_active_session(
    live_postgres_settings: Settings,
) -> None:
    """Verify user-row lock serialization prevents rotated tokens from escaping logout-all."""
    manager = create_database_manager(live_postgres_settings)
    base_secret = secrets.token_urlsafe(48)
    token_service = TokenService(
        signing_key=base_secret,
        access_token_ttl_seconds=300,
        refresh_token_ttl_seconds=3600,
    )
    password_service = PasswordService(time_cost=1, memory_cost=8_192, parallelism=1)
    auth_service = AuthService(
        db_manager=manager,
        token_service=token_service,
        password_service=password_service,
    )
    created_user_ids: list[uuid.UUID] = []

    class _CoordinatedTokenService(TokenService):
        """Pauses refresh mid-transaction (after locks acquired) so logout-all queues behind it."""

        def __init__(
            self,
            *,
            signing_key: str,
            refresh_entered: threading.Event,
            logout_started: threading.Event,
        ) -> None:
            super().__init__(
                signing_key=signing_key,
                access_token_ttl_seconds=300,
                refresh_token_ttl_seconds=3600,
            )
            self._refresh_entered = refresh_entered
            self._logout_started = logout_started

        def issue_refresh_token(self) -> tuple[str, str]:
            self._refresh_entered.set()
            assert self._logout_started.wait(timeout=5.0)
            # Allow logout_all thread to reach PostgreSQL and queue on `users FOR UPDATE`.
            time.sleep(0.15)
            return super().issue_refresh_token()

    try:
        pw = "PG-LogoutAll-Race-2026!"
        email = f"p21-race-{uuid.uuid4().hex[:10]}@example.com"
        reg = await auth_service.register(
            email=email,
            display_name="PG LogoutAll Race User",
            password=pw,
        )
        created_user_ids.append(reg.user.id)

        # Part 1: Deterministic interleaving — refresh acquires locks first, logout_all queues
        # while refresh is mid-transaction before inserting the replacement session.
        refresh_entered = threading.Event()
        logout_started = threading.Event()
        coordinated_tokens = _CoordinatedTokenService(
            signing_key=base_secret,
            refresh_entered=refresh_entered,
            logout_started=logout_started,
        )

        def _run_coordinated_refresh() -> str:
            svc = AuthService(
                db_manager=manager,
                token_service=coordinated_tokens,
                password_service=password_service,
            )
            rotated = asyncio.run(svc.refresh(raw_refresh_token=reg.refresh_token))
            return rotated.refresh_token

        def _run_queued_logout_all() -> int:
            assert refresh_entered.wait(timeout=5.0)
            svc = AuthService(
                db_manager=manager,
                token_service=token_service,
                password_service=password_service,
            )
            logout_started.set()
            return asyncio.run(svc.logout_all(user_id=reg.user.id))

        with ThreadPoolExecutor(max_workers=2) as executor:
            refresh_future = executor.submit(_run_coordinated_refresh)
            logout_future = executor.submit(_run_queued_logout_all)
            rotated_token = refresh_future.result(timeout=15.0)
            revoked_count = logout_future.result(timeout=15.0)

        # logout_all must have waited for refresh to commit and then revoked the new session.
        assert revoked_count >= 1
        with create_unit_of_work(manager) as uow:
            assert (
                AuthSessionRepository(uow.session).count_active_for_user(
                    reg.user.id,
                    now=utc_now(),
                )
                == 0
            )
        with pytest.raises(AuthenticationError):
            await auth_service.refresh(raw_refresh_token=rotated_token)

        # Part 2: Repeated head-to-head barrier races (both execution orders, zero deadlocks).
        for _ in range(8):
            login_res = await auth_service.login(email=email, password=pw)
            barrier = threading.Barrier(2)

            def _race_refresh(
                raw_tok: str = login_res.refresh_token,
                b: Any = barrier,
            ) -> str | None:
                svc = AuthService(
                    db_manager=manager,
                    token_service=token_service,
                    password_service=password_service,
                )
                b.wait(timeout=5.0)
                try:
                    return asyncio.run(svc.refresh(raw_refresh_token=raw_tok)).refresh_token
                except AuthenticationError:
                    return None

            def _race_logout_all(b: Any = barrier) -> int:
                svc = AuthService(
                    db_manager=manager,
                    token_service=token_service,
                    password_service=password_service,
                )
                b.wait(timeout=5.0)
                return asyncio.run(svc.logout_all(user_id=reg.user.id))

            with ThreadPoolExecutor(max_workers=2) as executor:
                f_refresh = executor.submit(_race_refresh)
                f_logout = executor.submit(_race_logout_all)
                maybe_new_token = f_refresh.result(timeout=15.0)
                f_logout.result(timeout=15.0)

            with create_unit_of_work(manager) as uow:
                assert (
                    AuthSessionRepository(uow.session).count_active_for_user(
                        reg.user.id,
                        now=utc_now(),
                    )
                    == 0
                )
            if maybe_new_token is not None:
                with pytest.raises(AuthenticationError):
                    await auth_service.refresh(raw_refresh_token=maybe_new_token)
    finally:
        manager.dispose()
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)


async def test_postgres_auth_http_lifecycle_suspend_delete_and_logout_all(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    created_user_ids: list[uuid.UUID] = []
    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Auth-PG-IT",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
    )
    email = f"p21-http-{uuid.uuid4().hex[:10]}@example.com"
    pw = "PG-Auth-HTTP-Password-2026!"

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            # 1. Register + verify Bearer JWT works against live PostgreSQL.
            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": email, "display_name": "PG Auth User", "password": pw},
            )
            assert reg.status_code == 201
            uid = uuid.UUID(reg.json()["user"]["id"])
            created_user_ids.append(uid)
            token_1 = reg.json()["access_token"]
            ref_1 = client.cookies.get("nexa_refresh_token") or ""
            csrf_1 = client.cookies.get("nexa_csrf_token") or ""

            # 2. Second device login creates second independent session.
            login_2 = await client.post(
                "/api/v1/auth/login",
                json={"email": email, "password": pw},
            )
            assert login_2.status_code == 200
            ref_2 = client.cookies.get("nexa_refresh_token") or ""
            csrf_2 = client.cookies.get("nexa_csrf_token") or ""

            # 3. Single logout revokes session 1 only; session 2 still rotates cleanly.
            lo1 = await client.post(
                "/api/v1/auth/logout",
                headers={
                    CSRF_HEADER_NAME: csrf_1,
                    "Cookie": f"nexa_refresh_token={ref_1}; nexa_csrf_token={csrf_1}",
                },
            )
            assert lo1.status_code == 200 and lo1.json()["revoked_sessions"] == 1

            rot_2 = await client.post(
                "/api/v1/auth/refresh",
                headers={
                    CSRF_HEADER_NAME: csrf_2,
                    "Cookie": f"nexa_refresh_token={ref_2}; nexa_csrf_token={csrf_2}",
                },
            )
            assert rot_2.status_code == 200

            # 4. Logout-all revokes all active sessions for this user.
            la = await client.post(
                "/api/v1/auth/logout-all",
                headers={"Authorization": f"Bearer {token_1}"},
            )
            assert la.status_code == 200 and la.json()["revoked_sessions"] >= 1

            # 5. Soft-deleting user blocks existing JWT (401) and allows clean re-registration.
            user_service = UserService(db_manager=app.state.db_manager)
            await user_service.soft_delete_user(uid)

            assert (
                await client.get(
                    "/api/v1/users/me",
                    headers={"Authorization": f"Bearer {token_1}"},
                )
            ).status_code == 401

            re_reg = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": email,
                    "display_name": "PG Auth User Reborn",
                    "password": "PG-Reborn-Password-2026!",
                },
            )
            assert re_reg.status_code == 201
            new_uid = uuid.UUID(re_reg.json()["user"]["id"])
            created_user_ids.append(new_uid)
            assert new_uid != uid
    finally:
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)


async def test_postgres_family_safe_session_pruning_preserves_active_family_history(
    live_postgres_settings: Settings,
) -> None:
    """Prove rotated historical tokens are never pruned while their family has an active session."""
    manager = create_database_manager(live_postgres_settings)
    token_service = TokenService(
        signing_key=secrets.token_urlsafe(48),
        access_token_ttl_seconds=300,
        refresh_token_ttl_seconds=3600,
    )
    password_service = PasswordService(time_cost=1, memory_cost=8_192, parallelism=1)
    auth_service = AuthService(
        db_manager=manager,
        token_service=token_service,
        password_service=password_service,
        session_prune_retention_seconds=3600,
    )
    created_user_ids: list[uuid.UUID] = []

    try:
        email = f"p25a-prune-{uuid.uuid4().hex[:10]}@example.com"
        pw = "PG-Prune-Family-Integrity-2026!"
        reg = await auth_service.register(
            email=email,
            display_name="Prune Integrity",
            password=pw,
        )
        created_user_ids.append(reg.user.id)

        # Active family F1: rotate S1 -> S2 so S1 is revoked and S2 is active.
        s1_token = reg.refresh_token
        s1_hash = token_service.hash_refresh_token(s1_token)
        rot = await auth_service.refresh(raw_refresh_token=s1_token)
        s2_token = rot.refresh_token
        s2_hash = token_service.hash_refresh_token(s2_token)

        # Separate dead family F2: login -> logout so no active sessions remain in F2.
        dead_login = await auth_service.login(email=email, password=pw)
        dead_hash = token_service.hash_refresh_token(dead_login.refresh_token)
        await auth_service.logout(raw_refresh_token=dead_login.refresh_token)

        # Backdate BOTH S1 (active family F1) and dead_login (dead family F2) 30 days into the past.
        old_created = utc_now() - timedelta(days=31)
        old_ts = utc_now() - timedelta(days=30)
        with manager.get_engine().begin() as conn:
            conn.execute(
                text(
                    "UPDATE auth_sessions "
                    "SET created_at = :old_created, expires_at = :old_ts, revoked_at = :old_ts "
                    "WHERE token_hash IN (:h1, :h2)"
                ),
                {
                    "old_created": old_created,
                    "old_ts": old_ts,
                    "h1": s1_hash,
                    "h2": dead_hash,
                },
            )

        # Pruning MUST delete dead family F2 and RETAIN S1 in active family F1!
        pruned_first = await auth_service.prune_expired_sessions()
        assert pruned_first >= 1

        with create_unit_of_work(manager) as uow:
            repo = AuthSessionRepository(uow.session)
            assert repo.get_by_token_hash(dead_hash) is None
            assert repo.get_by_token_hash(s1_hash) is not None
            assert repo.get_by_token_hash(s2_hash) is not None

        # Replaying S1 MUST STILL detect reuse and revoke active session S2!
        with pytest.raises(AuthenticationError):
            await auth_service.refresh(raw_refresh_token=s1_token)
        with pytest.raises(AuthenticationError):
            await auth_service.refresh(raw_refresh_token=s2_token)

        # Once F1 has zero active sessions and S2 is past retention, pruning removes both S1 and S2.
        with manager.get_engine().begin() as conn:
            conn.execute(
                text(
                    "UPDATE auth_sessions "
                    "SET created_at = :old_created, expires_at = :old_ts, revoked_at = :old_ts "
                    "WHERE token_hash = :h2"
                ),
                {"old_created": old_created, "old_ts": old_ts, "h2": s2_hash},
            )
        pruned_second = await auth_service.prune_expired_sessions()
        assert pruned_second >= 2

        with create_unit_of_work(manager) as uow:
            repo = AuthSessionRepository(uow.session)
            assert repo.get_by_token_hash(s1_hash) is None
            assert repo.get_by_token_hash(s2_hash) is None
    finally:
        manager.dispose()
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)


async def test_postgres_concurrent_logins_enforce_active_session_cap_without_deadlock(
    live_postgres_settings: Settings,
) -> None:
    """Verify canonical users -> auth_sessions locking enforces session cap under concurrency."""
    manager = create_database_manager(live_postgres_settings)
    token_service = TokenService(
        signing_key=secrets.token_urlsafe(48),
        access_token_ttl_seconds=300,
        refresh_token_ttl_seconds=3600,
    )
    password_service = PasswordService(time_cost=1, memory_cost=8_192, parallelism=1)
    max_sessions = 3
    auth_service = AuthService(
        db_manager=manager,
        token_service=token_service,
        password_service=password_service,
        max_active_sessions_per_user=max_sessions,
    )
    created_user_ids: list[uuid.UUID] = []

    try:
        email = f"p25a-cap-{uuid.uuid4().hex[:10]}@example.com"
        pw = "PG-Concurrent-Session-Cap-2026!"
        reg = await auth_service.register(
            email=email,
            display_name="PG Session Cap",
            password=pw,
        )
        created_user_ids.append(reg.user.id)

        worker_count = 6
        barrier = threading.Barrier(worker_count)

        def _concurrent_login() -> str:
            worker_auth = AuthService(
                db_manager=manager,
                token_service=token_service,
                password_service=password_service,
                max_active_sessions_per_user=max_sessions,
            )
            barrier.wait(timeout=5.0)
            result = asyncio.run(worker_auth.login(email=email, password=pw))
            return result.refresh_token

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = [executor.submit(_concurrent_login) for _ in range(worker_count)]
            tokens = [f.result(timeout=20.0) for f in futures]

        assert len(tokens) == worker_count
        with create_unit_of_work(manager) as uow:
            active_count = AuthSessionRepository(uow.session).count_active_for_user(
                reg.user.id,
                now=utc_now(),
            )
        assert active_count == max_sessions
    finally:
        manager.dispose()
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)


async def test_postgres_production_startup_auth_hsts_and_refresh_family_limit(
    live_postgres_settings: Settings,
) -> None:
    """Verify full env='production' startup on live PostgreSQL with HSTS, cookies, and family RL."""
    created_user_ids: list[uuid.UUID] = []
    prod_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Prod-PG-IT",
        env="production",
        debug=False,
        db_echo=False,
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        cors_origins="https://app.nexa.example",
        allowed_hosts="api.nexa.example",
        security_hsts_enabled=True,
        rate_limit_refresh_ip_requests=50,
        rate_limit_refresh_family_requests=2,
    )
    app = create_app(settings=prod_settings)
    email = f"p25a-prod-{uuid.uuid4().hex[:10]}@example.com"
    pw = "PG-Production-Hardened-2026!"

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="https://api.nexa.example",
            ) as client,
        ):
            assert (await client.get("/docs")).status_code == 404
            assert (await client.get("/openapi.json")).status_code == 404

            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": email, "display_name": "Prod PG User", "password": pw},
            )
            assert reg.status_code == 201
            assert "max-age=31536000" in reg.headers["Strict-Transport-Security"]
            created_user_ids.append(uuid.UUID(reg.json()["user"]["id"]))

            set_cookies = reg.headers.get_list("set-cookie")
            refresh_hdr = next(h for h in set_cookies if h.startswith("nexa_refresh_token="))
            assert "Secure" in refresh_hdr and "HttpOnly" in refresh_hdr

            tok_0 = client.cookies.get("nexa_refresh_token") or ""
            csrf_0 = client.cookies.get("nexa_csrf_token") or ""

            # 2 rotations succeed; 3rd hits family rate limit (429).
            cur_tok, cur_csrf = tok_0, csrf_0
            for _ in range(2):
                rot = await client.post(
                    "/api/v1/auth/refresh",
                    headers={
                        CSRF_HEADER_NAME: cur_csrf,
                        "Origin": "https://app.nexa.example",
                        "Cookie": f"nexa_refresh_token={cur_tok}; nexa_csrf_token={cur_csrf}",
                    },
                )
                assert rot.status_code == 200
                cur_tok = client.cookies.get("nexa_refresh_token") or ""
                cur_csrf = client.cookies.get("nexa_csrf_token") or ""

            throttled = await client.post(
                "/api/v1/auth/refresh",
                headers={
                    CSRF_HEADER_NAME: cur_csrf,
                    "Origin": "https://app.nexa.example",
                    "Cookie": f"nexa_refresh_token={cur_tok}; nexa_csrf_token={cur_csrf}",
                },
            )
            assert throttled.status_code == 429
            assert int(throttled.headers["Retry-After"]) >= 1

            # Replaying tok_0 still triggers reuse detection (401) ahead of family rate limit!
            reuse = await client.post(
                "/api/v1/auth/refresh",
                headers={
                    CSRF_HEADER_NAME: csrf_0,
                    "Origin": "https://app.nexa.example",
                    "Cookie": f"nexa_refresh_token={tok_0}; nexa_csrf_token={csrf_0}",
                },
            )
            assert reuse.status_code == 401
    finally:
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)


async def test_postgres_admin_diagnostics_pool_session_stats_and_post_commit_audit(
    live_postgres_settings: Settings,
    open_integration_app: Callable[..., Any],
) -> None:
    """Verify live PostgreSQL pool metrics, aggregate session stats, diagnostics, and audit."""
    created_user_ids: list[uuid.UUID] = []
    app_settings = Settings(
        _env_file=None,
        app_name="Nexa-AI-Obs-PG-IT",
        env="testing",
        secret_key=SecretStr(secrets.token_urlsafe(48)),
        database_url=live_postgres_settings.database_url,
        cors_origins="http://localhost:3000",
        allowed_hosts="testserver",
    )
    admin_email = f"p25b-admin-{uuid.uuid4().hex[:10]}@example.com"
    target_email = f"p25b-target-{uuid.uuid4().hex[:10]}@example.com"
    pw = "PG-Observability-Test-2026!"

    try:
        async with open_integration_app(settings=app_settings) as (app, client):
            captured_events: list[SecurityAuditEvent] = []

            async def _capture(ev: SecurityAuditEvent) -> None:
                captured_events.append(ev)

            app.state.event_dispatcher.subscribe(SecurityAuditEvent, _capture)

            # Register admin candidate + target user on live PostgreSQL.
            admin_reg = (
                await client.post(
                    "/api/v1/auth/register",
                    json={"email": admin_email, "display_name": "PG Admin", "password": pw},
                )
            ).json()
            target_reg = (
                await client.post(
                    "/api/v1/auth/register",
                    json={"email": target_email, "display_name": "PG Target", "password": pw},
                )
            ).json()
            admin_id = uuid.UUID(admin_reg["user"]["id"])
            target_id = uuid.UUID(target_reg["user"]["id"])
            created_user_ids.extend([admin_id, target_id])

            # 1. Standard user cannot access GET /api/v1/system/diagnostics (403).
            assert (
                await client.get(
                    "/api/v1/system/diagnostics",
                    headers={"Authorization": f"Bearer {admin_reg['access_token']}"},
                )
            ).status_code == 403

            # 2. Promote admin via UserService (verifies post-commit admin.user_role_changed).
            user_service = UserService(
                db_manager=app.state.db_manager,
                event_publisher=app.state.event_dispatcher,
            )
            captured_events.clear()
            await user_service.set_user_role(admin_id, role="admin", actor_user_id=admin_id)
            assert any(
                e.action == "admin.user_role_changed"
                and e.outcome == "success"
                and e.actor_user_id == admin_id
                and e.target_user_id == admin_id
                and dict(e.metadata) == {"previous_role": "user", "new_role": "admin"}
                for e in captured_events
            )

            # 3. Live PostgreSQL GET /api/v1/system/diagnostics returns 200 with real pool & stats.
            diag = await client.get(
                "/api/v1/system/diagnostics",
                headers={"Authorization": f"Bearer {admin_reg['access_token']}"},
            )
            assert diag.status_code == 200
            body = diag.json()
            assert body["status"] == "ok"
            assert body["database"]["state"] == "healthy"
            assert body["database"]["pool"]["pool_class"] == "QueuePool"
            assert body["database"]["pool"]["pool_size"] >= 1
            assert body["database"]["pool"]["checked_in"] >= 0
            assert body["sessions"]["available"] is True
            assert body["sessions"]["active_sessions"] >= 2
            assert body["sessions"]["total_sessions"] >= 2

            # Zero direct secrets, emails, user IDs, or IPs in diagnostics response.
            for forbidden in (admin_email, target_email, str(admin_id), str(target_id), pw):
                assert forbidden not in diag.text

            # 4. Soft-delete target user on live PG -> post-commit admin.user_deleted audit event.
            captured_events.clear()
            await user_service.soft_delete_user(target_id, actor_user_id=admin_id)
            assert any(
                e.action == "admin.user_deleted"
                and e.outcome == "success"
                and e.actor_user_id == admin_id
                and e.target_user_id == target_id
                and dict(e.metadata)["previous_status"] == "active"
                and dict(e.metadata)["new_status"] == "deleted"
                for e in captured_events
            )

            # 5. Re-deleting fails and emits ZERO success audit events (rollback integrity).
            captured_events.clear()
            with pytest.raises(ConflictError):
                await user_service.soft_delete_user(target_id, actor_user_id=admin_id)
            assert captured_events == []

            # 6. Verify aggregate session stats reflect revoked session cleanly on live PG.
            with create_unit_of_work(app.state.db_manager) as uow:
                stats = AuthSessionRepository(uow.session).get_session_stats(now=utc_now())
            assert stats.active_sessions >= 1
            assert stats.expired_or_revoked_sessions >= 1
            assert stats.total_sessions == stats.active_sessions + stats.expired_or_revoked_sessions
    finally:
        _cleanup_postgres_users(live_postgres_settings, created_user_ids)
