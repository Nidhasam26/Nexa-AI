"""Unit tests for Argon2id passwords, JWT signing/verification, and AuthService."""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from sqlalchemy import event

from nexa_ai.communication.events import EventDispatcher
from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ValidationError,
)
from nexa_ai.core.orm import Base
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.monitoring import OperationalMetrics, SecurityAuditSubscriber
from nexa_ai.security.auth import AuthService
from nexa_ai.security.events import SecurityAuditEvent, UserCreatedEvent
from nexa_ai.security.passwords import PasswordService
from nexa_ai.security.rate_limit import InMemoryRateLimiter, RateLimitPolicy
from nexa_ai.security.repositories import AuthCredentialRepository, AuthSessionRepository
from nexa_ai.security.services import UserService
from nexa_ai.security.tokens import TokenService, hash_opaque_token

pytestmark = pytest.mark.unit


def _make_sqlite_db_manager(tmp_path: Path) -> DatabaseManager:
    db_file = tmp_path / "phase21_auth_unit.db"
    manager = DatabaseManager(f"sqlite+pysqlite:///{db_file.as_posix()}")
    engine = manager.get_engine()

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return manager


def test_argon2id_password_hashing_verification_and_policy() -> None:
    svc = PasswordService(time_cost=1, memory_cost=8_192, parallelism=1)

    for bad_pw in ("", "   ", "short12345", "a" * 129):
        with pytest.raises(ValidationError):
            svc.hash_password(bad_pw)

    raw = "Correct-Horse-Battery-Staple-99!"
    h1 = svc.hash_password(raw)
    h2 = svc.hash_password(raw)

    assert h1.startswith("$argon2id$")
    assert h1 != h2  # unique random salts
    assert raw not in h1
    assert svc.verify_password(raw, h1) is True
    assert svc.verify_password("Wrong-Password-12345!", h1) is False
    assert svc.verify_password(raw, "not-a-valid-hash") is False
    svc.verify_dummy("any-input")


def test_jwt_signing_validation_expiration_tampering_and_claims() -> None:
    secret = secrets.token_urlsafe(48)
    tokens = TokenService(
        signing_key=secret,
        issuer="nexa-test-iss",
        audience="nexa-test-aud",
        access_token_ttl_seconds=300,
    )
    uid = uuid.uuid4()

    raw_jwt, issued_claims = tokens.create_access_token(user_id=uid, role="user")
    verified = tokens.verify_access_token(raw_jwt)
    assert verified.user_id == uid
    assert verified.role == "user"
    assert verified.jti == issued_claims.jti

    # Expired token rejected.
    expired_jwt, _ = tokens.create_access_token(
        user_id=uid,
        role="user",
        now=datetime.now(tz=UTC) - timedelta(minutes=10),
        ttl_seconds=60,
    )
    with pytest.raises(AuthenticationError):
        tokens.verify_access_token(expired_jwt)

    # Tampered signature rejected.
    header_part, payload_part, sig_part = raw_jwt.split(".")
    tampered_sig = ("A" if sig_part[0] != "A" else "B") + sig_part[1:]
    with pytest.raises(AuthenticationError):
        tokens.verify_access_token(f"{header_part}.{payload_part}.{tampered_sig}")

    # Wrong signing key rejected.
    other_tokens = TokenService(
        signing_key=secrets.token_urlsafe(48),
        issuer="nexa-test-iss",
        audience="nexa-test-aud",
    )
    with pytest.raises(AuthenticationError):
        other_tokens.verify_access_token(raw_jwt)

    # Wrong issuer or audience rejected.
    wrong_iss = TokenService(
        signing_key=secret,
        issuer="different-issuer",
        audience="nexa-test-aud",
    )
    with pytest.raises(AuthenticationError):
        wrong_iss.verify_access_token(raw_jwt)

    wrong_aud = TokenService(
        signing_key=secret,
        issuer="nexa-test-iss",
        audience="different-audience",
    )
    with pytest.raises(AuthenticationError):
        wrong_aud.verify_access_token(raw_jwt)

    # Unsigned 'none' algorithm or non-access token type rejected.
    bad_type = jwt.encode(
        {
            "sub": str(uid),
            "role": "user",
            "type": "refresh",
            "jti": str(uuid.uuid4()),
            "iss": "nexa-test-iss",
            "aud": "nexa-test-aud",
            "iat": int(datetime.now(tz=UTC).timestamp()),
            "exp": int((datetime.now(tz=UTC) + timedelta(minutes=5)).timestamp()),
        },
        secret,
        algorithm="HS256",
    )
    with pytest.raises(AuthenticationError):
        tokens.verify_access_token(bad_type)

    # Refresh token hashes are deterministic 64-char hex and never equal plaintext.
    raw_ref, ref_hash = tokens.issue_refresh_token()
    assert len(ref_hash) == 64
    assert ref_hash != raw_ref
    assert ref_hash == hash_opaque_token(raw_ref, signing_key=secret)
    assert ref_hash != hash_opaque_token(raw_ref, signing_key="different-key")


async def test_auth_service_register_login_refresh_reuse_detection_and_logout_sqlite(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db_manager(tmp_path)
    dispatcher = EventDispatcher()
    created_events: list[UserCreatedEvent] = []

    async def _on_created(evt: UserCreatedEvent) -> None:
        created_events.append(evt)

    dispatcher.subscribe(UserCreatedEvent, _on_created)

    token_service = TokenService(
        signing_key=secrets.token_urlsafe(48),
        access_token_ttl_seconds=300,
        refresh_token_ttl_seconds=3600,
    )
    password_service = PasswordService(time_cost=1, memory_cost=8_192, parallelism=1)
    auth_service = AuthService(
        db_manager=db_manager,
        token_service=token_service,
        password_service=password_service,
        event_publisher=dispatcher,
    )
    user_service = UserService(db_manager=db_manager, event_publisher=dispatcher)

    try:
        pw = "Super-Strong-Password-2026!"
        reg = await auth_service.register(
            email="  Alice@Example.COM ",
            display_name="Alice",
            password=pw,
            user_agent="pytest-agent",
            ip_address="127.0.0.1",
        )
        assert reg.user.email == "alice@example.com"
        assert reg.user.role == "user"
        assert reg.user.status == "active"
        assert len(created_events) == 1 and created_events[0].user_id == reg.user.id

        # Verify DB stores only Argon2id hash and SHA-256 token hash (no plaintext secrets).
        with create_unit_of_work(db_manager) as uow:
            cred = AuthCredentialRepository(uow.session).get_by_user_id(reg.user.id)
            assert cred is not None
            assert cred.password_hash.startswith("$argon2id$")
            assert pw not in cred.password_hash

            sess = AuthSessionRepository(uow.session).get_by_id(reg.session_id)
            assert sess is not None
            assert sess.token_hash == token_service.hash_refresh_token(reg.refresh_token)
            assert reg.refresh_token not in sess.token_hash

        # Duplicate registration fails with ConflictError (generic message).
        with pytest.raises(ConflictError):
            await auth_service.register(
                email="alice@example.com",
                display_name="Dup",
                password=pw,
            )

        # Unknown email and wrong password return the exact same generic error message.
        with pytest.raises(AuthenticationError) as bad_email_err:
            await auth_service.login(email="nobody@example.com", password=pw)
        with pytest.raises(AuthenticationError) as bad_pw_err:
            await auth_service.login(email="alice@example.com", password="Wrong-Password-999!")
        assert bad_email_err.value.message == bad_pw_err.value.message

        # Valid login creates an independent session family.
        login_res = await auth_service.login(email="alice@example.com", password=pw)
        assert login_res.user.id == reg.user.id
        assert login_res.refresh_token != reg.refresh_token

        # Refresh rotates token atomically.
        rotated = await auth_service.refresh(raw_refresh_token=reg.refresh_token)
        assert rotated.refresh_token != reg.refresh_token
        assert rotated.user.id == reg.user.id

        # Replaying old rotated token triggers reuse detection and revokes the ENTIRE family!
        with pytest.raises(AuthenticationError):
            await auth_service.refresh(raw_refresh_token=reg.refresh_token)

        # Even the previously valid rotated replacement token is now revoked!
        with pytest.raises(AuthenticationError):
            await auth_service.refresh(raw_refresh_token=rotated.refresh_token)

        # Login's separate family is still valid until logged out.
        login_rotated = await auth_service.refresh(raw_refresh_token=login_res.refresh_token)
        assert await auth_service.logout(raw_refresh_token=login_rotated.refresh_token) is True
        with pytest.raises(AuthenticationError):
            await auth_service.refresh(raw_refresh_token=login_rotated.refresh_token)

        # Logout-all revokes multiple concurrent sessions cleanly.
        s1 = await auth_service.login(email="alice@example.com", password=pw)
        s2 = await auth_service.login(email="alice@example.com", password=pw)
        revoked_total = await auth_service.logout_all(user_id=reg.user.id)
        assert revoked_total == 2
        with pytest.raises(AuthenticationError):
            await auth_service.refresh(raw_refresh_token=s1.refresh_token)
        with pytest.raises(AuthenticationError):
            await auth_service.refresh(raw_refresh_token=s2.refresh_token)

        # Suspending user revokes active sessions and blocks login/refresh with 403.
        s3 = await auth_service.login(email="alice@example.com", password=pw)
        await user_service.suspend_user(reg.user.id)
        with pytest.raises(PermissionDeniedError):
            await auth_service.login(email="alice@example.com", password=pw)
        with pytest.raises(AuthenticationError):
            await auth_service.refresh(raw_refresh_token=s3.refresh_token)

        # Soft-deleting user blocks login (generic 401) and allows re-registration with new UUID.
        await user_service.soft_delete_user(reg.user.id)
        with pytest.raises(AuthenticationError):
            await auth_service.login(email="alice@example.com", password=pw)

        reborn = await auth_service.register(
            email="alice@example.com",
            display_name="Alice Reborn",
            password="Brand-New-Password-2026!",
        )
        assert reborn.user.id != reg.user.id
        assert reborn.user.status == "active"
    finally:
        db_manager.dispose()


async def test_refresh_rejects_expired_session_and_marks_revoked(tmp_path: Path) -> None:
    db_manager = _make_sqlite_db_manager(tmp_path)
    token_service = TokenService(
        signing_key=secrets.token_urlsafe(48),
        access_token_ttl_seconds=300,
        refresh_token_ttl_seconds=3600,
    )
    password_service = PasswordService(time_cost=1, memory_cost=8_192, parallelism=1)
    auth_service = AuthService(
        db_manager=db_manager,
        token_service=token_service,
        password_service=password_service,
    )

    try:
        reg = await auth_service.register(
            email="expired@example.com",
            display_name="Expired Session User",
            password="Strong-Expired-Pass-2026!",
        )
        now = datetime.now(tz=UTC)
        with create_unit_of_work(db_manager) as uow:
            session_row = AuthSessionRepository(uow.session).get_by_id(reg.session_id)
            assert session_row is not None
            session_row.created_at = now - timedelta(hours=2)
            session_row.expires_at = now - timedelta(hours=1)
            uow.commit()

        with pytest.raises(AuthenticationError):
            await auth_service.refresh(raw_refresh_token=reg.refresh_token)

        with create_unit_of_work(db_manager) as uow:
            repo = AuthSessionRepository(uow.session)
            after = repo.get_by_id(reg.session_id)
            assert after is not None
            assert after.revoked_at is not None
            assert after.replaced_by_session_id is None
            assert repo.count_active_for_user(reg.user.id, now=datetime.now(tz=UTC)) == 0
    finally:
        db_manager.dispose()


async def test_refresh_rejects_session_after_user_soft_deletion(tmp_path: Path) -> None:
    db_manager = _make_sqlite_db_manager(tmp_path)
    token_service = TokenService(
        signing_key=secrets.token_urlsafe(48),
        access_token_ttl_seconds=300,
        refresh_token_ttl_seconds=3600,
    )
    password_service = PasswordService(time_cost=1, memory_cost=8_192, parallelism=1)
    auth_service = AuthService(
        db_manager=db_manager,
        token_service=token_service,
        password_service=password_service,
    )
    user_service = UserService(db_manager=db_manager)

    try:
        reg = await auth_service.register(
            email="softdel@example.com",
            display_name="Soft Delete User",
            password="Strong-SoftDel-Pass-2026!",
        )
        await user_service.soft_delete_user(reg.user.id)

        with create_unit_of_work(db_manager) as uow:
            repo = AuthSessionRepository(uow.session)
            sess = repo.get_by_id(reg.session_id)
            assert sess is not None
            assert sess.revoked_at is not None
            assert repo.count_active_for_user(reg.user.id, now=datetime.now(tz=UTC)) == 0

        with pytest.raises(AuthenticationError):
            await auth_service.refresh(raw_refresh_token=reg.refresh_token)
    finally:
        db_manager.dispose()


def _security_payload(event: SecurityAuditEvent) -> dict[str, Any]:
    """Extract security-relevant audit fields, excluding BaseEvent envelope fields."""
    return {
        "action": event.action,
        "outcome": event.outcome,
        "reason": event.reason,
        "actor_user_id": event.actor_user_id,
        "target_user_id": event.target_user_id,
        "metadata": event.metadata,
    }


async def test_auth_and_admin_post_commit_audit_events_equivalence_and_isolation(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db_manager(tmp_path)
    dispatcher = EventDispatcher()
    recorded: list[SecurityAuditEvent] = []

    async def _collect(ev: SecurityAuditEvent) -> None:
        recorded.append(ev)

    async def _always_fail(_ev: SecurityAuditEvent) -> None:
        raise RuntimeError("Simulated broken audit subscriber")

    # Register a deliberately raising subscriber alongside the collector to prove failure isolation.
    dispatcher.subscribe(SecurityAuditEvent, _always_fail)
    dispatcher.subscribe(SecurityAuditEvent, _collect)

    token_service = TokenService(
        signing_key=secrets.token_urlsafe(48),
        access_token_ttl_seconds=300,
        refresh_token_ttl_seconds=3600,
    )
    weak_pw_service = PasswordService(time_cost=1, memory_cost=8_192, parallelism=1)
    strong_pw_service = PasswordService(time_cost=2, memory_cost=8_192, parallelism=1)
    auth_service = AuthService(
        db_manager=db_manager,
        token_service=token_service,
        password_service=weak_pw_service,
        event_publisher=dispatcher,
        max_active_sessions_per_user=2,
    )
    user_service = UserService(db_manager=db_manager, event_publisher=dispatcher)

    try:
        pw = "Audit-Isolation-Pass-2026!"
        admin_reg = await auth_service.register(
            email="audit-admin@example.com",
            display_name="Audit Admin",
            password=pw,
        )
        target_reg = await auth_service.register(
            email="audit-target@example.com",
            display_name="Audit Target",
            password=pw,
        )
        # Verify post-commit register audit succeeded despite raising subscriber.
        assert any(
            e.action == "auth.register"
            and e.outcome == "success"
            and e.actor_user_id == target_reg.user.id
            for e in recorded
        )

        # Duplicate registration emits failure (duplicate_email), never success.
        recorded.clear()
        with pytest.raises(ConflictError):
            await auth_service.register(
                email="audit-target@example.com",
                display_name="Dup",
                password=pw,
            )
        assert len(recorded) == 1
        assert _security_payload(recorded[0]) == {
            "action": "auth.register",
            "outcome": "failure",
            "reason": "duplicate_email",
            "actor_user_id": None,
            "target_user_id": None,
            "metadata": (),
        }

        # Login failure equivalence: unknown email vs. wrong password emit identical
        # security-relevant payload (excluding BaseEvent envelope fields).
        recorded.clear()
        with pytest.raises(AuthenticationError):
            await auth_service.login(email="does-not-exist@example.com", password=pw)
        unknown_email_event = recorded[-1]

        with pytest.raises(AuthenticationError):
            await auth_service.login(email="audit-target@example.com", password="Wrong-Pass-2026!")
        wrong_pw_event = recorded[-1]

        assert unknown_email_event.event_id != wrong_pw_event.event_id
        assert _security_payload(unknown_email_event) == _security_payload(wrong_pw_event)
        assert _security_payload(unknown_email_event) == {
            "action": "auth.login",
            "outcome": "failure",
            "reason": "invalid_credentials",
            "actor_user_id": None,
            "target_user_id": None,
            "metadata": (),
        }

        # Password rehash + session-cap eviction emit post-commit audit events.
        rehash_auth = AuthService(
            db_manager=db_manager,
            token_service=token_service,
            password_service=strong_pw_service,
            event_publisher=dispatcher,
            max_active_sessions_per_user=1,
        )
        recorded.clear()
        await rehash_auth.login(email="audit-target@example.com", password=pw)
        actions = {(e.action, e.outcome) for e in recorded}
        assert ("auth.login", "success") in actions
        assert ("auth.password_rehash", "success") in actions
        assert ("auth.session_evicted", "success") in actions

        # Admin role change emits post-commit admin.user_role_changed with actor & target IDs.
        recorded.clear()
        await user_service.set_user_role(
            target_reg.user.id,
            role="admin",
            actor_user_id=admin_reg.user.id,
        )
        assert len(recorded) == 1
        assert _security_payload(recorded[0]) == {
            "action": "admin.user_role_changed",
            "outcome": "success",
            "reason": None,
            "actor_user_id": admin_reg.user.id,
            "target_user_id": target_reg.user.id,
            "metadata": (("previous_role", "user"), ("new_role", "admin")),
        }

        # Failed role change (missing user) emits zero success audit events.
        recorded.clear()
        with pytest.raises(NotFoundError):
            await user_service.set_user_role(
                uuid.uuid4(),
                role="admin",
                actor_user_id=admin_reg.user.id,
            )
        assert recorded == []

        # Admin soft-delete emits post-commit admin.user_deleted with actor & target IDs.
        recorded.clear()
        await user_service.soft_delete_user(
            target_reg.user.id,
            actor_user_id=admin_reg.user.id,
        )
        assert len(recorded) == 1
        assert recorded[0].action == "admin.user_deleted"
        assert recorded[0].outcome == "success"
        assert recorded[0].actor_user_id == admin_reg.user.id
        assert recorded[0].target_user_id == target_reg.user.id
        meta = dict(recorded[0].metadata)
        assert meta["previous_status"] == "active"
        assert meta["new_status"] == "deleted"
        assert int(meta["revoked_count"]) >= 1

        # Re-deleting an already deleted user fails and emits zero audit events.
        recorded.clear()
        with pytest.raises(ConflictError):
            await user_service.soft_delete_user(
                target_reg.user.id,
                actor_user_id=admin_reg.user.id,
            )
        assert recorded == []
    finally:
        db_manager.dispose()


async def test_refresh_rate_limit_distinguishes_family_limit_and_saturation_with_metrics(
    tmp_path: Path,
) -> None:
    db_manager = _make_sqlite_db_manager(tmp_path)
    token_service = TokenService(signing_key=f"M1TestSecret_{secrets.token_urlsafe(32)}")
    password_service = PasswordService(time_cost=1, memory_cost=8192, parallelism=1)
    dispatcher = EventDispatcher()
    metrics = OperationalMetrics()
    subscriber = SecurityAuditSubscriber(metrics=metrics)
    dispatcher.subscribe(SecurityAuditEvent, subscriber.handle)

    recorded: list[SecurityAuditEvent] = []

    async def _capture(event: SecurityAuditEvent) -> None:
        recorded.append(event)

    dispatcher.subscribe(SecurityAuditEvent, _capture)

    try:
        # 1. Normal per-family refresh rate limit -> refresh_family_rate_limited.
        normal_limiter = InMemoryRateLimiter(max_keys=10, max_total_entries=50)
        auth_normal = AuthService(
            db_manager=db_manager,
            token_service=token_service,
            password_service=password_service,
            event_publisher=dispatcher,
            rate_limiter=normal_limiter,
            refresh_family_rate_limit=RateLimitPolicy(max_requests=1, window_seconds=60.0),
        )
        reg = await auth_normal.register(
            email="m1-refresh-normal@example.com",
            display_name="M1 Normal",
            password="M1-Valid-Password-2026!",
        )
        rotated = await auth_normal.refresh(raw_refresh_token=reg.refresh_token)

        recorded.clear()
        with pytest.raises(RateLimitError) as normal_exc:
            await auth_normal.refresh(raw_refresh_token=rotated.refresh_token)
        assert normal_exc.value.details.get("saturated") is not True
        assert len(recorded) == 1
        assert recorded[0].action == "security.rate_limit"
        assert recorded[0].outcome == "throttled"
        assert recorded[0].reason == "refresh_family_rate_limited"
        assert recorded[0].actor_user_id == reg.user.id

        snap_after_normal = metrics.snapshot()
        assert snap_after_normal.throttle_events["refresh_family_rate_limited"] == 1
        assert snap_after_normal.throttle_events.get("rate_limiter_saturated", 0) == 0

        # 2. Saturated rate limiter (max_keys=1 pre-occupied) -> rate_limiter_saturated.
        saturated_limiter = InMemoryRateLimiter(max_keys=1, max_total_entries=10)
        saturated_limiter.check("occupied:key", RateLimitPolicy(max_requests=5, window_seconds=60))
        auth_saturated = AuthService(
            db_manager=db_manager,
            token_service=token_service,
            password_service=password_service,
            event_publisher=dispatcher,
            rate_limiter=saturated_limiter,
            refresh_family_rate_limit=RateLimitPolicy(max_requests=5, window_seconds=60.0),
        )
        reg2 = await auth_saturated.register(
            email="m1-refresh-sat@example.com",
            display_name="M1 Saturated",
            password="M1-Valid-Password-2026!",
        )
        recorded.clear()
        with pytest.raises(RateLimitError) as sat_exc:
            await auth_saturated.refresh(raw_refresh_token=reg2.refresh_token)
        assert sat_exc.value.details.get("saturated") is True
        assert len(recorded) == 1
        assert recorded[0].action == "security.rate_limit"
        assert recorded[0].outcome == "throttled"
        assert recorded[0].reason == "rate_limiter_saturated"
        assert recorded[0].actor_user_id == reg2.user.id

        snap_after_sat = metrics.snapshot()
        assert snap_after_sat.throttle_events["refresh_family_rate_limited"] == 1
        assert snap_after_sat.throttle_events["rate_limiter_saturated"] == 1
    finally:
        db_manager.dispose()
