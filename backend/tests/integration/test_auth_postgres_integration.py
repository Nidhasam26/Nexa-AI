"""Authoritative live PostgreSQL integration tests for Phase 2.1 auth & concurrency."""

from __future__ import annotations

import asyncio
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import text

from nexa_ai.api.dependencies import CSRF_HEADER_NAME
from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.exceptions import AuthenticationError
from nexa_ai.core.orm import utc_now
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.security import (
    AuthService,
    AuthSessionRepository,
    PasswordService,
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
