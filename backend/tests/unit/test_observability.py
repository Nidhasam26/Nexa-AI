"""Unit tests for Phase 2.5b observability, metrics, audit isolation, and probes."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import threading
import uuid
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError

import nexa_ai.monitoring.audit as audit_module
from nexa_ai.api.middleware import normalize_logged_path
from nexa_ai.communication import (
    ApplicationLifecycle,
    BackgroundTaskManager,
    ConversationService,
    EventDispatcher,
)
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseHealth, DatabaseManager
from nexa_ai.core.logging import JsonLogFormatter, request_id_var
from nexa_ai.core.orm import Base
from nexa_ai.inference import (
    InferenceRequest,
    InferenceResponse,
    InferenceStreamDelta,
    InferenceUnavailableError,
)
from nexa_ai.intelligence import (
    ActiveTurnGuard,
    TurnCompletedEvent,
    TurnErrorEvent,
    TurnOrchestrator,
    TurnStartedEvent,
)
from nexa_ai.monitoring import (
    AdminDiagnosticsService,
    HealthService,
    OperationalMetrics,
    SecurityAuditSubscriber,
    publish_audit_event,
)
from nexa_ai.security import (
    REDACTED,
    InMemoryRateLimiter,
    SecretRedactionFilter,
    SecurityAuditEvent,
    UserService,
)

pytestmark = pytest.mark.unit


def test_operational_metrics_bounds_route_cardinality_and_is_thread_safe() -> None:
    metrics = OperationalMetrics(max_route_groups=4)

    # Unmatched 404 scanner paths collapse to a single "unmatched" bucket.
    for i in range(50):
        metrics.record_http_request(method="GET", route_template="unmatched", status_code=404)
        metrics.record_http_request(method="GET", route_template=None, status_code=404)
        metrics.record_http_request(method="POST", route_template=f"/api/v1/r{i}", status_code=200)

    snap = metrics.snapshot()
    assert snap.http_requests_total == 150
    route_labels = {entry.route for entry in snap.http_routes}
    assert "unmatched" in route_labels
    assert "other" in route_labels
    # Distinct matched routes never exceed max_route_groups (4) + "unmatched" + "other".
    assert len(route_labels) <= 6

    # Concurrent increments across threads never lose updates.
    metrics.reset()

    def _worker() -> None:
        for _ in range(250):
            metrics.record_http_request(
                method="GET",
                route_template="/api/v1/health",
                status_code=200,
            )
            metrics.record_audit_event(
                action="security.rate_limit",
                outcome="throttled",
                reason="login_rate_limited",
            )
            metrics.record_turn_outcome(kind="turn", outcome="completed")

    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(_worker) for _ in range(4)]
        for f in futures:
            f.result(timeout=10.0)

    conc_snap = metrics.snapshot()
    assert conc_snap.http_requests_total == 1000
    assert conc_snap.audit_events["security.rate_limit:throttled"] == 1000
    assert conc_snap.throttle_events["login_rate_limited"] == 1000
    assert conc_snap.turns_completed == 1000

    # Latency p50/p95 tracking and reset behavior.
    metrics.reset()
    empty_snap = metrics.snapshot()
    assert empty_snap.http_latency_p50_ms is None
    assert empty_snap.http_latency_p95_ms is None

    for ms in range(1, 21):
        metrics.record_http_request(
            method="GET",
            route_template="/api/v1/health",
            status_code=200,
            duration_ms=float(ms * 10),
        )
    latency_snap = metrics.snapshot()
    assert latency_snap.http_latency_p50_ms == 100.0
    assert latency_snap.http_latency_p95_ms == 190.0
    metrics.reset()
    assert metrics.snapshot().http_latency_p95_ms is None


def test_security_audit_event_rejects_disallowed_metadata_keys() -> None:
    for disallowed_key in ("email", "acct_hash", "client_ip", "password", "token"):
        with pytest.raises(ValueError, match="Disallowed SecurityAuditEvent metadata key"):
            SecurityAuditEvent(
                action="auth.login",
                outcome="failure",
                reason="invalid_credentials",
                metadata=((disallowed_key, "sensitive-value"),),
            )


async def test_audit_subscriber_logs_canonical_json_redacts_secrets_and_isolates_failures() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter())
    handler.addFilter(SecretRedactionFilter())

    test_logger = logging.getLogger("nexa_ai.security.audit.unit_test")
    test_logger.handlers.clear()
    test_logger.propagate = False
    test_logger.setLevel(logging.INFO)
    test_logger.addHandler(handler)

    metrics = OperationalMetrics()
    dispatcher = EventDispatcher()
    subscriber = SecurityAuditSubscriber(metrics=metrics, logger=test_logger)
    dispatcher.subscribe(SecurityAuditEvent, subscriber.handle)

    actor_id = uuid.uuid4()
    target_id = uuid.uuid4()
    req_token = request_id_var.set("req-audit-unit-001")
    try:
        event = SecurityAuditEvent(
            action="admin.user_suspended",
            outcome="success",
            actor_user_id=actor_id,
            target_user_id=target_id,
            metadata=(
                ("previous_status", "active"),
                ("new_status", "suspended"),
                ("revoked_count", 2),
            ),
            source="security",
        )
        await publish_audit_event(dispatcher, event)
    finally:
        request_id_var.reset(req_token)
        test_logger.handlers.clear()

    lines = [json.loads(line) for line in stream.getvalue().strip().splitlines()]
    assert len(lines) == 1
    entry = lines[0]
    assert entry["request_id"] == "req-audit-unit-001"
    ctx = entry["context"]
    assert ctx["audit_action"] == "admin.user_suspended"
    assert ctx["audit_outcome"] == "success"
    assert ctx["actor_user_id"] == str(actor_id)
    assert ctx["target_user_id"] == str(target_id)
    assert ctx["audit_metadata"] == {
        "previous_status": "active",
        "new_status": "suspended",
        "revoked_count": 2,
    }
    assert "client_ip" not in ctx
    assert "acct_hash" not in ctx
    assert metrics.snapshot().audit_events["admin.user_suspended:success"] == 1

    # Failure isolation: raising logger, raising metrics, and raising sibling subscriber
    # must never propagate out of publish_audit_event.
    class _BrokenLogger(logging.Logger):
        def log(self, level: int, msg: object, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("disk full")

    class _BrokenMetrics(OperationalMetrics):
        def record_audit_event(self, **kwargs: Any) -> None:
            raise RuntimeError("metrics failure")

    async def _raising_subscriber(_ev: SecurityAuditEvent) -> None:
        raise RuntimeError("subscriber crashed")

    isolated_dispatcher = EventDispatcher()
    broken_sub = SecurityAuditSubscriber(
        metrics=_BrokenMetrics(),
        logger=_BrokenLogger("broken"),
    )
    isolated_dispatcher.subscribe(SecurityAuditEvent, broken_sub.handle)
    isolated_dispatcher.subscribe(SecurityAuditEvent, _raising_subscriber)

    # Must complete silently without raising.
    await publish_audit_event(
        isolated_dispatcher,
        SecurityAuditEvent(action="auth.logout", outcome="success", source="security"),
    )

    # Defense-in-depth redaction if a JWT-shaped string ever appeared in a metadata value.
    redact_stream = io.StringIO()
    redact_handler = logging.StreamHandler(redact_stream)
    redact_handler.setFormatter(JsonLogFormatter())
    redact_handler.addFilter(SecretRedactionFilter())
    redact_logger = logging.getLogger("nexa_ai.security.audit.redact_test")
    redact_logger.handlers.clear()
    redact_logger.propagate = False
    redact_logger.setLevel(logging.INFO)
    redact_logger.addHandler(redact_handler)
    try:
        fake_jwt = (
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
            "eyJzdWIiOiJ1c2VyLTQyIn0."
            "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        )
        redact_sub = SecurityAuditSubscriber(logger=redact_logger)
        await redact_sub.handle(
            SecurityAuditEvent(
                action="auth.refresh",
                outcome="success",
                metadata=(("family_id", fake_jwt),),
            )
        )
    finally:
        redact_logger.handlers.clear()

    raw = redact_stream.getvalue()
    assert "eyJzdWIiOiJ1c2VyLTQyIn0" not in raw
    assert REDACTED in raw


def test_database_manager_get_pool_status_is_read_only_and_safe() -> None:
    unconfigured = DatabaseManager(database_url=None)
    unconf_pool = unconfigured.get_pool_status()
    assert unconf_pool.is_configured is False
    assert unconf_pool.is_initialized is False
    assert unconf_pool.pool_class is None

    sqlite_mgr = DatabaseManager(database_url="sqlite+pysqlite:///:memory:")
    # Must NOT lazily initialize engine.
    before_pool = sqlite_mgr.get_pool_status()
    assert before_pool.is_configured is True
    assert before_pool.is_initialized is False
    assert sqlite_mgr.is_initialized is False

    sqlite_mgr.get_engine()
    after_pool = sqlite_mgr.get_pool_status()
    assert after_pool.is_initialized is True
    assert after_pool.pool_class is not None

    sqlite_mgr.dispose()
    disposed_pool = sqlite_mgr.get_pool_status()
    assert disposed_pool.is_initialized is False


async def test_health_readiness_and_diagnostics_probes_run_off_event_loop(
    tmp_path: Path,
) -> None:
    event_loop_thread_id = threading.get_ident()
    observed_probe_threads: list[int] = []
    observed_stats_threads: list[int] = []

    db_file = tmp_path / "nonblocking_diag.db"
    db_manager = DatabaseManager(f"sqlite+pysqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(db_manager.get_engine())

    orig_check = db_manager.check_connection

    def _tracked_check() -> DatabaseHealth:
        observed_probe_threads.append(threading.get_ident())
        return orig_check()

    db_manager.check_connection = _tracked_check  # type: ignore[method-assign]

    settings = Settings(_env_file=None, env="testing")
    health_service = HealthService(settings=settings, db_manager=db_manager)
    dispatcher = EventDispatcher()
    task_manager = BackgroundTaskManager()
    lifecycle = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager,
        event_dispatcher=dispatcher,
        task_manager=task_manager,
    )
    diagnostics_service = AdminDiagnosticsService(
        settings=settings,
        db_manager=db_manager,
        lifecycle=lifecycle,
        task_manager=task_manager,
        active_turn_guard=ActiveTurnGuard(),
        rate_limiter=InMemoryRateLimiter(),
        metrics=OperationalMetrics(),
    )

    orig_stats_sync = diagnostics_service._query_session_stats_sync

    def _tracked_stats() -> Any:
        observed_stats_threads.append(threading.get_ident())
        return orig_stats_sync()

    diagnostics_service._query_session_stats_sync = _tracked_stats  # type: ignore[method-assign]

    try:
        health_report = await health_service.get_health_async()
        assert health_report.status == "ok"

        ready_report = await health_service.get_readiness_async()
        assert ready_report.status == "ready"

        diag_report = await diagnostics_service.get_diagnostics_async()
        assert diag_report.status == "ok"
        assert diag_report.sessions.available is True
        assert diag_report.sessions.total_sessions == 0

        # Prove all three DB connectivity probes and the session stats query ran on worker threads.
        assert len(observed_probe_threads) == 3
        assert all(tid != event_loop_thread_id for tid in observed_probe_threads)
        assert len(observed_stats_threads) == 1
        assert observed_stats_threads[0] != event_loop_thread_id
    finally:
        db_manager.dispose()


def test_normalize_logged_path_scrubs_raw_uuids() -> None:
    uid = uuid.uuid4()
    cid = uuid.uuid4()
    assert (
        normalize_logged_path(f"/api/v1/conversations/{cid}/turns/stream")
        == "/api/v1/conversations/:uuid/turns/stream"
    )
    assert normalize_logged_path(f"/api/v1/users/{uid}/suspend") == "/api/v1/users/:uuid/suspend"
    assert normalize_logged_path("/api/v1/health") == "/api/v1/health"


def test_runtime_validation_rejects_invalid_audit_action_outcome_and_reason() -> None:
    with pytest.raises(ValueError, match="Invalid SecurityAuditEvent action"):
        SecurityAuditEvent(
            action="unbounded.custom_action",  # type: ignore[arg-type]
            outcome="success",
        )

    with pytest.raises(ValueError, match="Invalid SecurityAuditEvent outcome"):
        SecurityAuditEvent(
            action="auth.login",
            outcome="maybe",  # type: ignore[arg-type]
        )

    with pytest.raises(ValueError, match="Invalid SecurityAuditEvent reason"):
        SecurityAuditEvent(
            action="auth.login",
            outcome="failure",
            reason="unknown_reason",  # type: ignore[arg-type]
        )

    metrics = OperationalMetrics()
    with pytest.raises(ValueError, match="Invalid audit action"):
        metrics.record_audit_event(
            action="unbounded.custom_action",  # type: ignore[arg-type]
            outcome="success",
        )
    with pytest.raises(ValueError, match="Invalid audit outcome"):
        metrics.record_audit_event(
            action="auth.login",
            outcome="maybe",  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="Invalid audit reason"):
        metrics.record_audit_event(
            action="auth.login",
            outcome="failure",
            reason="unknown_reason",  # type: ignore[arg-type]
        )
    assert metrics.snapshot().audit_events == {}
    assert metrics.snapshot().throttle_events == {}


async def test_audit_isolation_handles_primary_and_fallback_logger_failures_and_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metrics = OperationalMetrics()

    class _ExplodingLogger:
        def log(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("primary audit sink down")

    class _ExplodingFallbackLogger:
        def warning(self, *_args: Any, **_kwargs: Any) -> None:
            raise OSError("fallback stderr pipe broken")

    monkeypatch.setattr(audit_module, "internal_logger", _ExplodingFallbackLogger())

    subscriber = SecurityAuditSubscriber(
        metrics=metrics,
        logger=_ExplodingLogger(),  # type: ignore[arg-type]
    )
    event = SecurityAuditEvent(action="auth.login", outcome="failure", reason="invalid_credentials")

    # Both primary and fallback loggers fail: handle() must not escape AND metrics still update.
    await subscriber.handle(event)
    assert metrics.snapshot().audit_events["auth.login:failure"] == 1

    # publish_audit_event with exploding publisher AND exploding fallback logger must not raise.
    class _ExplodingPublisher:
        async def publish(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("dispatcher offline")

    await publish_audit_event(_ExplodingPublisher(), event)  # type: ignore[arg-type]

    # asyncio.CancelledError MUST propagate from both subscriber and publish_audit_event.
    class _CancellingLogger:
        def log(self, *_args: Any, **_kwargs: Any) -> None:
            raise asyncio.CancelledError

    cancel_sub = SecurityAuditSubscriber(
        metrics=metrics,
        logger=_CancellingLogger(),  # type: ignore[arg-type]
    )
    with pytest.raises(asyncio.CancelledError):
        await cancel_sub.handle(event)

    class _CancellingPublisher:
        async def publish(self, *_args: Any, **_kwargs: Any) -> Any:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await publish_audit_event(_CancellingPublisher(), event)  # type: ignore[arg-type]


async def test_admin_diagnostics_reports_degraded_when_sessions_unavailable_or_stopping(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "phase25b_degraded_diag.db"
    db_url = f"sqlite+pysqlite:///{db_file.as_posix()}"
    db_manager = DatabaseManager(db_url)
    Base.metadata.create_all(db_manager.get_engine())

    settings = Settings(_env_file=None, env="testing", database_url=db_url)
    dispatcher = EventDispatcher()
    task_manager = BackgroundTaskManager(max_concurrent_tasks=2)
    lifecycle = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager,
        event_dispatcher=dispatcher,
        task_manager=task_manager,
    )
    diagnostics_service = AdminDiagnosticsService(
        settings=settings,
        db_manager=db_manager,
        lifecycle=lifecycle,
        task_manager=task_manager,
        active_turn_guard=ActiveTurnGuard(),
        rate_limiter=InMemoryRateLimiter(),
        metrics=OperationalMetrics(),
    )

    try:
        # 1. Healthy DB probe + failing session stats query -> degraded.
        orig_stats = diagnostics_service._query_session_stats_sync

        def _failing_stats() -> Any:
            raise OperationalError("SELECT COUNT(*)", {}, Exception("table locked"))

        diagnostics_service._query_session_stats_sync = _failing_stats  # type: ignore[method-assign]
        report_stats_fail = await diagnostics_service.get_diagnostics_async()
        assert report_stats_fail.database.state == "healthy"
        assert report_stats_fail.sessions.available is False
        assert report_stats_fail.status == "degraded"

        # 2. Restore session stats, put lifecycle in "stopping" state -> degraded.
        diagnostics_service._query_session_stats_sync = orig_stats  # type: ignore[method-assign]
        lifecycle._state = "stopping"
        report_stopping = await diagnostics_service.get_diagnostics_async()
        assert report_stopping.database.state == "healthy"
        assert report_stopping.sessions.available is True
        assert report_stopping.lifecycle_state == "stopping"
        assert report_stopping.status == "degraded"
    finally:
        db_manager.dispose()


async def test_turn_orchestrator_non_streaming_outcome_accounting(tmp_path: Path) -> None:
    db_file = tmp_path / "phase25b_turn_outcomes.db"
    db_manager = DatabaseManager(f"sqlite+pysqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(db_manager.get_engine())
    user_service = UserService(db_manager=db_manager)
    conv_service = ConversationService(db_manager=db_manager)

    class _ConfigurableProvider:
        provider_name = "test-provider"
        default_model = "test-model"

        def __init__(self) -> None:
            self.mode: str = "ok"

        async def generate(self, request: InferenceRequest) -> InferenceResponse:
            _ = request
            if self.mode == "inference_error":
                raise InferenceUnavailableError(provider=self.provider_name)
            if self.mode == "unexpected_error":
                raise RuntimeError("boom during generation")
            if self.mode == "cancel":
                raise asyncio.CancelledError
            return InferenceResponse(
                content="Assistant reply",
                provider=self.provider_name,
                model=self.default_model,
                finish_reason="stop",
            )

    provider = _ConfigurableProvider()
    metrics = OperationalMetrics()
    orchestrator = TurnOrchestrator(
        conversation_service=conv_service,
        inference_provider=provider,  # type: ignore[arg-type]
        on_turn_outcome=lambda kind, outcome: metrics.record_turn_outcome(
            kind=kind, outcome=outcome
        ),
    )

    try:
        user = await user_service.create_user(
            email="turn-metrics@example.com",
            display_name="Turn Metrics",
        )
        conv = await conv_service.create_conversation(owner_id=user.id, title="Metrics Test")

        # 1. Completed turn.
        provider.mode = "ok"
        await orchestrator.execute_turn(
            conversation_id=conv.id,
            owner_id=user.id,
            content="hello",
        )

        # 2. InferenceError failure.
        provider.mode = "inference_error"
        with pytest.raises(InferenceUnavailableError):
            await orchestrator.execute_turn(
                conversation_id=conv.id,
                owner_id=user.id,
                content="trigger inference error",
            )

        # 3. Unexpected exception during generation.
        provider.mode = "unexpected_error"
        with pytest.raises(RuntimeError, match="boom during generation"):
            await orchestrator.execute_turn(
                conversation_id=conv.id,
                owner_id=user.id,
                content="trigger unexpected error",
            )

        # 4. CancelledError during generation.
        provider.mode = "cancel"
        with pytest.raises(asyncio.CancelledError):
            await orchestrator.execute_turn(
                conversation_id=conv.id,
                owner_id=user.id,
                content="trigger cancellation",
            )

        # 5. Unexpected failure during Phase 3 persistence.
        provider.mode = "ok"
        orig_append = conv_service.append_generated_message

        async def _failing_append(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("phase3 persistence failure")

        conv_service.append_generated_message = _failing_append  # type: ignore[method-assign]
        try:
            with pytest.raises(RuntimeError, match="phase3 persistence failure"):
                await orchestrator.execute_turn(
                    conversation_id=conv.id,
                    owner_id=user.id,
                    content="trigger phase3 failure",
                )
        finally:
            conv_service.append_generated_message = orig_append  # type: ignore[method-assign]

        snap = metrics.snapshot()
        assert snap.turns_completed == 1
        assert snap.turns_failed == 3
        assert snap.turns_cancelled == 1
    finally:
        db_manager.dispose()


async def test_turn_orchestrator_streaming_single_outcome_and_terminal_yield_cancellation(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "phase25b_stream_outcomes.db"
    db_manager = DatabaseManager(f"sqlite+pysqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(db_manager.get_engine())
    user_service = UserService(db_manager=db_manager)
    conv_service = ConversationService(db_manager=db_manager)

    class _ConfigurableStreamProvider:
        provider_name = "test-stream"
        default_model = "test-stream-model"

        def __init__(self) -> None:
            self.mode: str = "ok"

        async def generate(self, request: InferenceRequest) -> InferenceResponse:
            _ = request
            return InferenceResponse(
                content="unused",
                provider=self.provider_name,
                model=self.default_model,
            )

        async def aclose(self) -> None:
            return None

        async def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamDelta]:
            _ = request
            if self.mode == "inference_error":
                raise InferenceUnavailableError(provider=self.provider_name)
            if self.mode == "unexpected_error":
                raise RuntimeError("stream boom")
            if self.mode == "hang":
                await asyncio.sleep(5.0)
            yield InferenceStreamDelta(text="Hello ", finish_reason=None)
            yield InferenceStreamDelta(text="world", finish_reason="stop")

    provider = _ConfigurableStreamProvider()
    metrics = OperationalMetrics()
    orchestrator = TurnOrchestrator(
        conversation_service=conv_service,
        inference_provider=provider,  # type: ignore[arg-type]
        on_turn_outcome=lambda kind, outcome: metrics.record_turn_outcome(
            kind=kind, outcome=outcome
        ),
    )

    try:
        user = await user_service.create_user(
            email="stream-metrics@example.com",
            display_name="Stream Metrics",
        )
        conv = await conv_service.create_conversation(owner_id=user.id, title="Stream Test")

        # 1. Completed stream cancelled while suspended at terminal TurnCompletedEvent yield:
        #    must record ONLY completed (never double-counted as cancelled).
        provider.mode = "ok"
        prepared_ok = await orchestrator.prepare_streaming_turn(
            conversation_id=conv.id,
            owner_id=user.id,
            content="complete then cancel at terminal yield",
        )
        gen_ok = orchestrator.stream_prepared_turn(prepared_ok)
        saw_completed = False
        async for ev in gen_ok:
            if isinstance(ev, TurnCompletedEvent):
                saw_completed = True
                with pytest.raises(asyncio.CancelledError):
                    await gen_ok.athrow(asyncio.CancelledError())
                break
        assert saw_completed is True

        snap1 = metrics.snapshot()
        assert snap1.streams_completed == 1
        assert snap1.streams_failed == 0
        assert snap1.streams_cancelled == 0

        # 2. Failed stream (InferenceError) cancelled while suspended at terminal TurnErrorEvent:
        #    must record ONLY failed (never double-counted as cancelled).
        provider.mode = "inference_error"
        prepared_err = await orchestrator.prepare_streaming_turn(
            conversation_id=conv.id,
            owner_id=user.id,
            content="fail then cancel at terminal yield",
        )
        gen_err = orchestrator.stream_prepared_turn(prepared_err)
        saw_error = False
        async for ev in gen_err:
            if isinstance(ev, TurnErrorEvent):
                saw_error = True
                with pytest.raises(asyncio.CancelledError):
                    await gen_err.athrow(asyncio.CancelledError())
                break
        assert saw_error is True

        snap2 = metrics.snapshot()
        assert snap2.streams_completed == 1
        assert snap2.streams_failed == 1
        assert snap2.streams_cancelled == 0

        # 3. Unexpected exception during streaming -> streams_failed increments once.
        provider.mode = "unexpected_error"
        prepared_unexp = await orchestrator.prepare_streaming_turn(
            conversation_id=conv.id,
            owner_id=user.id,
            content="unexpected stream error",
        )
        events_unexp = [ev async for ev in orchestrator.stream_prepared_turn(prepared_unexp)]
        assert any(isinstance(ev, TurnErrorEvent) for ev in events_unexp)

        snap3 = metrics.snapshot()
        assert snap3.streams_failed == 2
        assert snap3.streams_cancelled == 0

        # 4. Cancellation mid-stream (right at TurnStartedEvent) -> streams_cancelled == 1.
        provider.mode = "hang"
        prepared_cancel = await orchestrator.prepare_streaming_turn(
            conversation_id=conv.id,
            owner_id=user.id,
            content="cancel mid-stream",
        )
        gen_cancel = orchestrator.stream_prepared_turn(prepared_cancel)
        first_ev = await anext(gen_cancel)
        assert isinstance(first_ev, TurnStartedEvent)
        with pytest.raises(asyncio.CancelledError):
            await gen_cancel.athrow(asyncio.CancelledError())

        snap4 = metrics.snapshot()
        assert snap4.streams_completed == 1
        assert snap4.streams_failed == 2
        assert snap4.streams_cancelled == 1

        # 5. Generator closure (aclose / GeneratorExit) at a non-terminal yield:
        #    records exactly one cancelled outcome and cleans up ActiveTurnGuard cleanly.
        provider.mode = "hang"
        prepared_aclose = await orchestrator.prepare_streaming_turn(
            conversation_id=conv.id,
            owner_id=user.id,
            content="aclose at non-terminal yield",
        )
        gen_aclose = orchestrator.stream_prepared_turn(prepared_aclose)
        first_aclose_ev = await anext(gen_aclose)
        assert isinstance(first_aclose_ev, TurnStartedEvent)
        await gen_aclose.aclose()
        assert orchestrator._active_turn_guard.active_count == 0

        snap5 = metrics.snapshot()
        assert snap5.streams_completed == 1
        assert snap5.streams_failed == 2
        assert snap5.streams_cancelled == 2

        # 6. Generator closure (aclose / GeneratorExit) at terminal TurnCompletedEvent:
        #    must NOT double-count as cancelled after already recording completed.
        provider.mode = "ok"
        prepared_aclose_done = await orchestrator.prepare_streaming_turn(
            conversation_id=conv.id,
            owner_id=user.id,
            content="aclose at terminal yield",
        )
        gen_aclose_done = orchestrator.stream_prepared_turn(prepared_aclose_done)
        async for ev in gen_aclose_done:
            if isinstance(ev, TurnCompletedEvent):
                await gen_aclose_done.aclose()
                break
        assert orchestrator._active_turn_guard.active_count == 0

        snap6 = metrics.snapshot()
        assert snap6.streams_completed == 2
        assert snap6.streams_failed == 2
        assert snap6.streams_cancelled == 2
    finally:
        db_manager.dispose()


async def test_health_readiness_and_diagnostics_enforce_probe_timeout_and_preserve_cancelled() -> (
    None
):
    release_probe = threading.Event()

    class _HangingProbeDatabaseManager(DatabaseManager):
        def check_connection(self) -> DatabaseHealth:
            release_probe.wait(timeout=3.0)
            return DatabaseHealth(state="healthy", detail="late", latency_ms=1.0)

    settings = Settings(
        _env_file=None,
        env="testing",
        database_url="sqlite+pysqlite:///:memory:",  # type: ignore[arg-type]
        db_health_check_timeout_seconds=0.5,
    )
    db_manager = _HangingProbeDatabaseManager("sqlite+pysqlite:///:memory:")
    health_service = HealthService(settings=settings, db_manager=db_manager)
    dispatcher = EventDispatcher()
    task_manager = BackgroundTaskManager(max_concurrent_tasks=2)
    lifecycle = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager,
        event_dispatcher=dispatcher,
        task_manager=task_manager,
    )
    diagnostics_service = AdminDiagnosticsService(
        settings=settings,
        db_manager=db_manager,
        lifecycle=lifecycle,
        task_manager=task_manager,
        active_turn_guard=ActiveTurnGuard(),
        rate_limiter=InMemoryRateLimiter(),
        metrics=OperationalMetrics(),
    )

    try:
        health = await health_service.get_health_async()
        assert health.status == "degraded"
        pg = next(c for c in health.components if c.name == "postgresql")
        assert pg.state == "unhealthy"
        assert "timed out" in pg.detail.lower()

        ready = await health_service.get_readiness_async()
        assert ready.status == "not_ready"
        assert ready.database.state == "unhealthy"
        assert "timed out" in ready.database.detail.lower()

        diag = await diagnostics_service.get_diagnostics_async()
        assert diag.status == "degraded"
        assert diag.database.state == "unhealthy"
        assert diag.sessions.available is False

        # External asyncio.CancelledError must propagate untouched (never swallowed).
        health_task = asyncio.create_task(health_service.get_health_async())
        await asyncio.sleep(0.05)
        health_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await health_task
    finally:
        release_probe.set()
        db_manager.dispose()


async def test_health_probes_optional_qdrant_without_failing_readiness() -> None:
    class _StubQdrantIndex:
        def __init__(self, *, ready_value: bool | Exception) -> None:
            self._ready_value = ready_value

        async def ready(self) -> bool:
            if isinstance(self._ready_value, Exception):
                raise self._ready_value
            return self._ready_value

        async def aclose(self) -> None:
            return None

    settings = Settings(
        _env_file=None,
        env="testing",
        database_url="sqlite+pysqlite:///:memory:",  # type: ignore[arg-type]
        qdrant_url="http://127.0.0.1:6333",  # type: ignore[arg-type]
    )
    db_manager = DatabaseManager("sqlite+pysqlite:///:memory:")
    try:
        healthy_svc = HealthService(
            settings=settings,
            db_manager=db_manager,
            qdrant_index=_StubQdrantIndex(ready_value=True),  # type: ignore[arg-type]
        )
        health_ok = await healthy_svc.get_health_async()
        assert health_ok.status == "ok"
        qdrant_ok = next(c for c in health_ok.components if c.name == "qdrant")
        assert qdrant_ok.state == "healthy"
        assert qdrant_ok.latency_ms is not None

        failing_svc = HealthService(
            settings=settings,
            db_manager=db_manager,
            qdrant_index=_StubQdrantIndex(ready_value=RuntimeError("qdrant down")),  # type: ignore[arg-type]
        )
        health_deg = await failing_svc.get_health_async()
        assert health_deg.status == "degraded"
        qdrant_bad = next(c for c in health_deg.components if c.name == "qdrant")
        assert qdrant_bad.state == "unhealthy"
        assert "RuntimeError" in qdrant_bad.detail

        # Readiness stays strictly PostgreSQL-only even when Qdrant is unhealthy.
        ready = await failing_svc.get_readiness_async()
        assert ready.status == "ready"
        assert ready.database.state == "healthy"
    finally:
        db_manager.dispose()


async def test_admin_diagnostics_reports_semantic_outbox_counts(tmp_path: Path) -> None:
    from nexa_ai.core.unit_of_work import UnitOfWork
    from nexa_ai.knowledge.embeddings import DeterministicMockEmbeddingProvider
    from nexa_ai.knowledge.models import KnowledgeSemanticOutbox, KnowledgeSource
    from nexa_ai.knowledge.qdrant import (
        SemanticSearchFilter,
        VectorDistance,
        VectorSearchHit,
    )
    from nexa_ai.knowledge.semantic import SemanticIndexWorker
    from nexa_ai.security.models import User  # noqa: F401

    class _NoopQdrant:
        async def ready(self) -> bool:
            return True

        async def ensure_collection(
            self,
            collection_name: str,
            *,
            vector_size: int,
            distance: VectorDistance = "Cosine",
        ) -> None:
            del collection_name, vector_size, distance

        async def upsert_points(
            self,
            collection_name: str,
            points: Any,
            *,
            expected_dimensions: int,
        ) -> None:
            del collection_name, points, expected_dimensions

        async def delete_points(self, collection_name: str, point_ids: Any) -> None:
            del collection_name, point_ids

        async def search(
            self,
            collection_name: str,
            *,
            query_vector: Any,
            search_filter: SemanticSearchFilter,
            limit: int = 10,
            score_threshold: float | None = None,
        ) -> tuple[VectorSearchHit, ...]:
            del collection_name, query_vector, search_filter, limit, score_threshold
            return ()

        async def aclose(self) -> None:
            return None

    db_url = f"sqlite+pysqlite:///{tmp_path / 'diag_outbox.db'}"
    settings = Settings(
        _env_file=None,
        env="testing",
        database_url=db_url,  # type: ignore[arg-type]
        qdrant_url="http://127.0.0.1:6333",  # type: ignore[arg-type]
        embedding_provider="mock",
    )
    db_manager = DatabaseManager(db_url)
    Base.metadata.create_all(db_manager.get_engine())
    dispatcher = EventDispatcher()
    task_manager = BackgroundTaskManager(max_concurrent_tasks=2)
    lifecycle = ApplicationLifecycle(
        settings=settings,
        db_manager=db_manager,
        event_dispatcher=dispatcher,
        task_manager=task_manager,
    )
    embedder = DeterministicMockEmbeddingProvider(dimensions=16)
    worker = SemanticIndexWorker(
        uow_factory=lambda: UnitOfWork(session_factory=db_manager.get_session_factory()),
        embedding_provider=embedder,
        qdrant_index=_NoopQdrant(),
    )
    diagnostics_service = AdminDiagnosticsService(
        settings=settings,
        db_manager=db_manager,
        lifecycle=lifecycle,
        task_manager=task_manager,
        active_turn_guard=ActiveTurnGuard(),
        rate_limiter=InMemoryRateLimiter(),
        metrics=OperationalMetrics(),
        embedding_provider=embedder,
        semantic_worker=worker,
    )

    try:
        src_id = uuid.uuid4()
        with db_manager.get_session_factory()() as session:
            session.add(
                KnowledgeSource(
                    id=src_id,
                    scope="system",
                    owner_id=None,
                    title="Sys Doc",
                    source_type="document",
                    content_hash="a" * 64,
                    status="active",
                )
            )
            session.add(
                KnowledgeSemanticOutbox(
                    id=uuid.uuid4(),
                    operation="upsert",
                    source_id=src_id,
                    scope="system",
                    owner_id=None,
                    embedding_model=embedder.model_id,
                    embedding_dimensions=16,
                    collection_name="nexa_segments_nexa_mock_embed_v1_16d",
                    status="pending",
                    attempt_count=0,
                    max_attempts=3,
                )
            )
            session.commit()

        diag = await diagnostics_service.get_diagnostics_async()
        assert diag.semantic_outbox.configured is True
        assert diag.semantic_outbox.available is True
        assert diag.semantic_outbox.worker_enabled is True
        assert diag.semantic_outbox.worker_running is False
        assert diag.semantic_outbox.embedding_provider == "mock"
        assert diag.semantic_outbox.embedding_model == embedder.model_id
        assert diag.semantic_outbox.pending == 1
        assert diag.semantic_outbox.completed == 0
        assert diag.alerts == []

        # High p95 latency triggers structured http_latency_p95_high alert cleanly.
        high_lat_metrics = OperationalMetrics()
        high_lat_metrics.record_http_request(
            method="GET",
            route_template="/api/v1/health",
            status_code=200,
            duration_ms=2500.0,
        )
        alert_diag_svc = AdminDiagnosticsService(
            settings=settings,
            db_manager=db_manager,
            lifecycle=lifecycle,
            task_manager=task_manager,
            active_turn_guard=ActiveTurnGuard(),
            rate_limiter=InMemoryRateLimiter(),
            metrics=high_lat_metrics,
        )
        alert_diag = await alert_diag_svc.get_diagnostics_async()
        assert [a.code for a in alert_diag.alerts] == ["http_latency_p95_high"]
    finally:
        db_manager.dispose()


async def test_create_app_wires_semantic_worker_and_shuts_down_cleanly(tmp_path: Path) -> None:
    from nexa_ai.main import create_app

    db_url = f"sqlite+pysqlite:///{tmp_path / 'lifecycle.db'}"
    settings = Settings(
        _env_file=None,
        env="testing",
        database_url=db_url,  # type: ignore[arg-type]
        secret_key="test-secret-key-with-sufficient-entropy-32ch",  # type: ignore[arg-type]
        embedding_provider="mock",
        qdrant_url="http://127.0.0.1:6333",  # type: ignore[arg-type]
        semantic_worker_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(app.state.db_manager.get_engine())
    assert app.state.embedding_provider is not None
    assert app.state.qdrant_index is not None
    assert app.state.semantic_worker is not None

    await app.state.lifecycle.startup()
    try:
        await asyncio.sleep(0.05)
        assert app.state.task_manager.active_count >= 1
        assert app.state.semantic_worker.is_running is True
    finally:
        await app.state.lifecycle.shutdown()
        assert app.state.task_manager.active_count == 0
        assert app.state.semantic_worker.is_running is False

    # Re-starting lifecycle on the same app must reset stop signal cleanly.
    await app.state.lifecycle.startup()
    try:
        await asyncio.sleep(0.05)
        assert app.state.semantic_worker.is_running is True
    finally:
        await app.state.lifecycle.shutdown()
        assert app.state.task_manager.active_count == 0
        assert app.state.semantic_worker.is_running is False
