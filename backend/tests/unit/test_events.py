"""Unit tests for typed events and the asynchronous in-process EventDispatcher."""

import asyncio
import logging
from dataclasses import dataclass
from typing import ClassVar

import pytest

from nexa_ai.communication.events import BaseEvent, EventDispatcher
from nexa_ai.core.logging import request_id_var

pytestmark = pytest.mark.unit


@dataclass(frozen=True, slots=True, kw_only=True)
class _PingEvent(BaseEvent):
    event_type: ClassVar[str] = "test.ping"
    value: str


@dataclass(frozen=True, slots=True, kw_only=True)
class _OtherEvent(BaseEvent):
    event_type: ClassVar[str] = "test.other"
    code: int


def test_event_contract_defaults_and_correlation_id_propagation() -> None:
    token = request_id_var.set("req-evt-001")
    try:
        event = _PingEvent(value="hello", source="unit-test")
    finally:
        request_id_var.reset(token)

    assert event.name == "test.ping"
    assert event.value == "hello"
    assert event.source == "unit-test"
    assert event.correlation_id == "req-evt-001"
    assert event.occurred_at.tzinfo is not None


async def test_subscribe_unsubscribe_deduplication_and_dispatcher_isolation() -> None:
    dispatcher_a = EventDispatcher()
    dispatcher_b = EventDispatcher()
    received_a: list[str] = []
    received_b: list[str] = []

    async def handler_a(event: _PingEvent) -> None:
        received_a.append(event.value)

    async def handler_b(event: _PingEvent) -> None:
        received_b.append(event.value)

    sub_a = dispatcher_a.subscribe(_PingEvent, handler_a)
    # Duplicate registration of identical handler must not duplicate execution.
    dispatcher_a.subscribe(_PingEvent, handler_a)
    dispatcher_b.subscribe(_PingEvent, handler_b)

    assert dispatcher_a.handler_count(_PingEvent) == 1
    assert dispatcher_a.handler_count() == 1

    res = await dispatcher_a.publish(_PingEvent(value="only-a"))
    assert res.handlers_invoked == 1
    assert res.succeeded == 1
    assert res.has_failures is False
    assert received_a == ["only-a"]
    assert received_b == []

    # Unsubscribe via Subscription handle works once and returns False on repeat.
    assert sub_a.unsubscribe() is True
    assert sub_a.unsubscribe() is False
    assert dispatcher_a.handler_count(_PingEvent) == 0

    empty_res = await dispatcher_a.publish(_PingEvent(value="nobody-listening"))
    assert empty_res.handlers_invoked == 0

    with pytest.raises(TypeError, match="BaseEvent"):
        dispatcher_a.subscribe(object, handler_a)  # type: ignore[type-var]


async def test_sequential_dispatch_order_and_mid_dispatch_unsubscribe() -> None:
    dispatcher = EventDispatcher()
    order: list[str] = []

    async def second(event: _PingEvent) -> None:
        order.append(f"second:{event.value}")

    async def first(event: _PingEvent) -> None:
        order.append(f"first:{event.value}")
        # Unsubscribing mid-dispatch must not corrupt snapshot iteration.
        dispatcher.unsubscribe(_PingEvent, second)

    dispatcher.subscribe(_PingEvent, first)
    dispatcher.subscribe(_PingEvent, second)

    result = await dispatcher.publish(_PingEvent(value="v1"))
    assert result.handlers_invoked == 2
    assert order == ["first:v1", "second:v1"]

    # Second dispatch reflects removal of `second`.
    order.clear()
    result_2 = await dispatcher.publish(_PingEvent(value="v2"))
    assert result_2.handlers_invoked == 1
    assert order == ["first:v2"]


async def test_handler_failure_logged_and_reported_without_hiding_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    dispatcher = EventDispatcher()
    ran: list[str] = []

    async def failing_handler(event: _PingEvent) -> None:
        ran.append(f"fail:{event.value}")
        raise RuntimeError("handler boom")

    async def healthy_handler(event: _PingEvent) -> None:
        ran.append(f"ok:{event.value}")

    dispatcher.subscribe(_PingEvent, failing_handler)
    dispatcher.subscribe(_PingEvent, healthy_handler)

    with caplog.at_level(logging.ERROR, logger="nexa_ai.communication.events"):
        result = await dispatcher.publish(_PingEvent(value="x"))

    assert ran == ["fail:x", "ok:x"]
    assert result.handlers_invoked == 2
    assert result.succeeded == 1
    assert result.has_failures is True
    assert len(result.failures) == 1
    assert result.failures[0].error_type == "RuntimeError"
    assert "Event handler failed" in caplog.text

    # fail_fast=True propagates immediately and skips remaining handlers.
    ran.clear()
    with pytest.raises(RuntimeError, match="handler boom"):
        await dispatcher.publish(_PingEvent(value="y"), fail_fast=True)
    assert ran == ["fail:y"]


async def test_concurrent_dispatch_runs_in_parallel_and_handles_failures() -> None:
    dispatcher = EventDispatcher()
    started = asyncio.Event()
    both_running = False

    async def handler_one(event: _PingEvent) -> None:
        del event
        started.set()
        await asyncio.sleep(0.03)

    async def handler_two(event: _PingEvent) -> None:
        nonlocal both_running
        del event
        await asyncio.wait_for(started.wait(), timeout=1.0)
        both_running = True

    async def failing_three(event: _PingEvent) -> None:
        del event
        raise ValueError("concurrent failure")

    dispatcher.subscribe(_PingEvent, handler_one)
    dispatcher.subscribe(_PingEvent, handler_two)
    dispatcher.subscribe(_PingEvent, failing_three)

    result = await dispatcher.publish(_PingEvent(value="par"), concurrent=True)
    assert both_running is True
    assert result.handlers_invoked == 3
    assert result.succeeded == 2
    assert len(result.failures) == 1
    assert result.failures[0].error_type == "ValueError"

    with pytest.raises(ExceptionGroup) as exc_info:
        await dispatcher.publish(_PingEvent(value="par-ff"), concurrent=True, fail_fast=True)
    assert len(exc_info.value.exceptions) == 1
    assert isinstance(exc_info.value.exceptions[0], ValueError)


async def test_cancelled_error_propagates_out_of_dispatch() -> None:
    dispatcher = EventDispatcher()

    async def cancelling_handler(event: _PingEvent) -> None:
        del event
        raise asyncio.CancelledError

    dispatcher.subscribe(_PingEvent, cancelling_handler)
    with pytest.raises(asyncio.CancelledError):
        await dispatcher.publish(_PingEvent(value="cancel"))


async def test_concurrent_dispatch_cancels_siblings_preserves_failure_logs_and_subscriptions(
    caplog: pytest.LogCaptureFixture,
) -> None:
    dispatcher = EventDispatcher()
    slow_started = asyncio.Event()
    fail_done = asyncio.Event()
    slow_cancelled = False
    slow_finished_normally = False

    async def slow_handler(event: _PingEvent) -> None:
        nonlocal slow_cancelled, slow_finished_normally
        del event
        slow_started.set()
        try:
            await asyncio.sleep(10.0)
            slow_finished_normally = True
        except asyncio.CancelledError:
            slow_cancelled = True
            raise

    async def failing_handler(event: _PingEvent) -> None:
        del event
        await slow_started.wait()
        try:
            raise ValueError("sibling failed before cancel")
        finally:
            fail_done.set()

    async def cancelling_handler(event: _PingEvent) -> None:
        del event
        await fail_done.wait()
        raise asyncio.CancelledError

    sub_slow = dispatcher.subscribe(_PingEvent, slow_handler)
    sub_fail = dispatcher.subscribe(_PingEvent, failing_handler)
    sub_cancel = dispatcher.subscribe(_PingEvent, cancelling_handler)
    assert dispatcher.handler_count(_PingEvent) == 3

    with (
        caplog.at_level(logging.ERROR, logger="nexa_ai.communication.events"),
        pytest.raises(asyncio.CancelledError),
    ):
        await dispatcher.publish(_PingEvent(value="concurrent-cancel"), concurrent=True)

    # Sibling handler must have been cancelled and settled before publish exited.
    assert slow_cancelled is True
    assert slow_finished_normally is False
    # Failure from sibling handler prior to cancellation must still be observable in logs.
    assert "Event handler failed" in caplog.text
    assert "sibling failed before cancel" in caplog.text
    # Subscriptions remain intact and consistent after interrupted dispatch.
    assert dispatcher.handler_count(_PingEvent) == 3

    # Removing the cancelling handler allows normal concurrent dispatch to succeed cleanly.
    assert sub_cancel.unsubscribe() is True
    assert sub_fail.unsubscribe() is True
    assert sub_slow.unsubscribe() is True
    assert dispatcher.handler_count(_PingEvent) == 0


async def test_external_cancellation_of_concurrent_publish_settles_handlers() -> None:
    dispatcher = EventDispatcher()
    started = asyncio.Event()
    cleaned_up = False

    async def long_handler(event: _PingEvent) -> None:
        nonlocal cleaned_up
        del event
        started.set()
        try:
            await asyncio.sleep(10.0)
        finally:
            cleaned_up = True

    dispatcher.subscribe(_PingEvent, long_handler)
    publish_task = asyncio.create_task(
        dispatcher.publish(_PingEvent(value="outer-cancel"), concurrent=True)
    )
    await started.wait()
    publish_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await publish_task

    assert cleaned_up is True
    assert dispatcher.handler_count(_PingEvent) == 1


def test_core_event_contracts_backward_compatibility_and_publisher_protocol() -> None:
    from nexa_ai import communication, core
    from nexa_ai.communication import events as comm_events
    from nexa_ai.core import events as core_events

    assert comm_events.BaseEvent is core_events.BaseEvent
    assert comm_events.DispatchResult is core_events.DispatchResult
    assert comm_events.HandlerFailure is core_events.HandlerFailure
    assert comm_events.Subscription is core_events.Subscription
    assert comm_events.EventPublisher is core_events.EventPublisher
    assert communication.BaseEvent is core.BaseEvent
    assert communication.EventPublisher is core.EventPublisher

    dispatcher = EventDispatcher()
    assert isinstance(dispatcher, core_events.EventPublisher)
