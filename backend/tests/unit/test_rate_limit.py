"""Unit tests for InMemoryRateLimiter and strict trusted-proxy client IP resolution."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from starlette.requests import Request

from nexa_ai.core.exceptions import ConfigurationError, RateLimitError
from nexa_ai.security.rate_limit import (
    InMemoryRateLimiter,
    RateLimitPolicy,
    hash_rate_limit_identifier,
    parse_ip_networks,
    resolve_client_ip,
)

pytestmark = pytest.mark.unit


class _FakeClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _make_request(
    *,
    client_host: str | None,
    headers: dict[str, str] | list[tuple[str, str]] | None = None,
) -> Request:
    header_items = headers.items() if isinstance(headers, dict) else (headers or [])
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in header_items
    ]
    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/auth/login",
        "headers": raw_headers,
        "client": (client_host, 54321) if client_host is not None else None,
        "scheme": "http",
        "server": ("testserver", 80),
        "query_string": b"",
    }
    return Request(scope)


def test_sliding_window_enforces_limit_and_recovers_after_window_expiry() -> None:
    clock = _FakeClock()
    limiter = InMemoryRateLimiter(clock=clock)
    policy = RateLimitPolicy(max_requests=2, window_seconds=10.0)

    limiter.check("login:ip:1.2.3.4", policy)
    clock.advance(2.0)
    limiter.check("login:ip:1.2.3.4", policy)
    assert limiter.tracked_keys == 1
    assert limiter.total_entries == 2

    with pytest.raises(RateLimitError) as exc_info:
        limiter.check("login:ip:1.2.3.4", policy)
    assert exc_info.value.status_code == 429
    assert exc_info.value.error_code == "rate_limited"
    assert exc_info.value.retry_after_seconds == 8

    # Advance past first entry (t=1000 + 10 = 1010 -> t=1010.1): one slot opens.
    clock.advance(8.1)
    limiter.check("login:ip:1.2.3.4", policy)
    assert limiter.total_entries == 2

    # Advance past all entries: bucket is pruned cleanly on check.
    clock.advance(20.0)
    limiter.check("login:ip:1.2.3.4", policy)
    assert limiter.total_entries == 1


def test_expired_only_eviction_never_evicts_active_buckets_and_fails_closed_on_key_cap() -> None:
    clock = _FakeClock()
    limiter = InMemoryRateLimiter(max_keys=2, max_total_entries=100, clock=clock)
    short_policy = RateLimitPolicy(max_requests=1, window_seconds=5.0)
    long_policy = RateLimitPolicy(max_requests=1, window_seconds=60.0)

    limiter.check("attacker-a", long_policy)
    limiter.check("attacker-b", long_policy)
    assert limiter.tracked_keys == 2

    # Capacity saturated with active buckets -> fail closed with 429; active buckets preserved!
    with pytest.raises(RateLimitError) as exc_info:
        limiter.check("legitimate-c", short_policy)
    assert exc_info.value.status_code == 429
    assert exc_info.value.retry_after_seconds >= 1
    assert limiter.tracked_keys == 2

    # Attacker-a must STILL be rate-limited (was NOT evicted by LRU!).
    with pytest.raises(RateLimitError):
        limiter.check("attacker-a", long_policy)

    # Once active buckets expire, expired-only sweep reclaims capacity automatically.
    clock.advance(61.0)
    limiter.check("legitimate-c", short_policy)
    assert limiter.tracked_keys == 1
    assert limiter.total_entries == 1


def test_total_entries_cap_fails_closed_and_recovers_after_expiry() -> None:
    clock = _FakeClock()
    limiter = InMemoryRateLimiter(max_keys=100, max_total_entries=3, clock=clock)
    policy = RateLimitPolicy(max_requests=10, window_seconds=30.0)

    limiter.check("k1", policy)
    limiter.check("k1", policy)
    limiter.check("k2", policy)
    assert limiter.total_entries == 3

    # 4th entry hits max_total_entries -> fail closed without mutating existing buckets.
    with pytest.raises(RateLimitError) as exc_info:
        limiter.check("k3", policy)
    assert exc_info.value.status_code == 429
    assert limiter.tracked_keys == 2
    assert limiter.total_entries == 3

    # After expiry, sweep clears old entries and new request succeeds.
    clock.advance(31.0)
    limiter.check("k3", policy)
    assert limiter.tracked_keys == 1
    assert limiter.total_entries == 1


def test_check_many_is_atomic_and_failing_account_never_consumes_ip_quota() -> None:
    clock = _FakeClock()
    limiter = InMemoryRateLimiter(clock=clock)
    ip_policy = RateLimitPolicy(max_requests=2, window_seconds=60.0)
    acct_policy = RateLimitPolicy(max_requests=1, window_seconds=60.0)

    # First check consumes 1 slot in both buckets.
    limiter.check_many((("login:ip:10.0.0.1", ip_policy), ("login:acct:alice", acct_policy)))
    assert limiter.total_entries == 2

    # Second check fails on account bucket -> IP bucket MUST NOT be incremented!
    with pytest.raises(RateLimitError):
        limiter.check_many((("login:ip:10.0.0.1", ip_policy), ("login:acct:alice", acct_policy)))
    assert limiter.total_entries == 2

    # Different account from the same IP still has its remaining IP slot available.
    limiter.check_many((("login:ip:10.0.0.1", ip_policy), ("login:acct:bob", acct_policy)))
    assert limiter.total_entries == 4


def test_disabled_limiter_allows_unlimited_requests() -> None:
    limiter = InMemoryRateLimiter(enabled=False, max_keys=1, max_total_entries=1)
    policy = RateLimitPolicy(max_requests=1, window_seconds=60.0)
    for _ in range(5):
        limiter.check("key", policy)
    assert limiter.tracked_keys == 0
    assert limiter.total_entries == 0


def test_parse_ip_networks_validates_entries_strictly() -> None:
    nets = parse_ip_networks(["127.0.0.1", "10.0.0.0/8", "::1"], setting_name="TEST_PROXIES")
    assert len(nets) == 3

    with pytest.raises(ConfigurationError, match="TEST_PROXIES"):
        parse_ip_networks(["127.0.0.1", "not-an-ip"], setting_name="TEST_PROXIES")


def test_resolve_client_ip_untrusted_peer_ignores_xff() -> None:
    trusted = parse_ip_networks(["10.0.0.1"], setting_name="TRUSTED")
    req = _make_request(
        client_host="203.0.113.55",
        headers={"X-Forwarded-For": "198.51.100.1"},
    )
    resolved = resolve_client_ip(req, trusted_proxies=trusted)
    assert resolved.ip == "203.0.113.55"
    assert resolved.is_shared_proxy is False
    assert resolved.malformed_forwarded_for is False


def test_resolve_client_ip_walks_trusted_proxies_right_to_left() -> None:
    trusted = parse_ip_networks(["10.0.0.0/24", "127.0.0.1"], setting_name="TRUSTED")
    # Spoofed leftmost IP + real browser IP + trusted outer proxy hop, arriving via trusted BFF.
    req = _make_request(
        client_host="127.0.0.1",
        headers={"X-Forwarded-For": "1.1.1.1, 198.51.100.42, 10.0.0.5"},
    )
    resolved = resolve_client_ip(req, trusted_proxies=trusted)
    assert resolved.ip == "198.51.100.42"
    assert resolved.is_shared_proxy is False
    assert resolved.malformed_forwarded_for is False


def test_resolve_client_ip_rejects_malformed_xff_wholly_and_falls_back_to_direct_peer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    trusted = parse_ip_networks(["127.0.0.1"], setting_name="TRUSTED")
    shared = parse_ip_networks(["127.0.0.1"], setting_name="SHARED")
    req = _make_request(
        client_host="127.0.0.1",
        headers={"X-Forwarded-For": "garbage-hop, 198.51.100.42"},
    )
    with caplog.at_level(logging.WARNING, logger="nexa_ai.security.rate_limit"):
        resolved = resolve_client_ip(
            req,
            trusted_proxies=trusted,
            shared_bff_proxies=shared,
        )
    # Must NOT skip malformed hop and must NOT upgrade to shared-proxy ceiling.
    assert resolved.ip == "127.0.0.1"
    assert resolved.is_shared_proxy is False
    assert resolved.malformed_forwarded_for is True
    assert any("Malformed X-Forwarded-For" in rec.message for rec in caplog.records)


def test_resolve_client_ip_missing_client_falls_back_to_unknown() -> None:
    req = _make_request(client_host=None)
    resolved = resolve_client_ip(req)
    assert resolved.ip == "unknown"
    assert resolved.is_shared_proxy is False


def test_resolve_client_ip_detects_shared_bff_without_outer_proxy() -> None:
    shared = parse_ip_networks(["127.0.0.1"], setting_name="SHARED")
    req = _make_request(client_host="127.0.0.1")
    resolved = resolve_client_ip(req, trusted_proxies=(), shared_bff_proxies=shared)
    assert resolved.ip == "127.0.0.1"
    assert resolved.is_shared_proxy is True


def test_hash_rate_limit_identifier_is_deterministic_and_non_reversible() -> None:
    digest = hash_rate_limit_identifier("alice@example.com")
    assert len(digest) == 16
    assert digest == hash_rate_limit_identifier("alice@example.com")
    assert "alice" not in digest


def test_resolve_client_ip_combines_multiple_xff_headers_and_blocks_spoofing() -> None:
    trusted = parse_ip_networks(["10.0.0.0/24", "127.0.0.1"], setting_name="TRUSTED")
    # Attacker sends spoofed first X-Forwarded-For header; outer trusted proxy appends a
    # separate second X-Forwarded-For header containing the real browser IP + proxy hop.
    req = _make_request(
        client_host="127.0.0.1",
        headers=[
            ("X-Forwarded-For", "1.1.1.1"),
            ("X-Forwarded-For", "198.51.100.77, 10.0.0.5"),
        ],
    )
    resolved = resolve_client_ip(req, trusted_proxies=trusted)
    assert resolved.ip == "198.51.100.77"
    assert resolved.is_shared_proxy is False
    assert resolved.malformed_forwarded_for is False

    # Malformed hop in any separate X-Forwarded-For header fails closed to direct peer.
    shared = parse_ip_networks(["127.0.0.1"], setting_name="SHARED")
    bad_req = _make_request(
        client_host="127.0.0.1",
        headers=[
            ("X-Forwarded-For", "spoofed-garbage"),
            ("X-Forwarded-For", "198.51.100.77"),
        ],
    )
    bad_resolved = resolve_client_ip(
        bad_req,
        trusted_proxies=trusted,
        shared_bff_proxies=shared,
    )
    assert bad_resolved.ip == "127.0.0.1"
    assert bad_resolved.is_shared_proxy is False
    assert bad_resolved.malformed_forwarded_for is True


def test_saturation_sweep_cooldown_avoids_repeated_full_sweeps_and_reclaims_later() -> None:
    clock = _FakeClock()
    limiter = InMemoryRateLimiter(
        max_keys=2,
        max_total_entries=100,
        sweep_cooldown_seconds=5.0,
        clock=clock,
    )
    policy = RateLimitPolicy(max_requests=1, window_seconds=10.0)

    limiter.check("active-1", policy)
    limiter.check("active-2", policy)
    assert limiter.full_sweep_count == 0

    # First saturated rejection runs 1 full sweep; subsequent rejections within cooldown skip it.
    for i in range(10):
        clock.advance(0.2)
        with pytest.raises(RateLimitError) as exc_info:
            limiter.check(f"flood-{i}", policy)
        assert exc_info.value.status_code == 429
    assert limiter.full_sweep_count == 1
    assert limiter.tracked_keys == 2

    # Advance past cooldown (total elapsed 6.0s), buckets still active (< 10s) -> 2nd sweep, 429.
    clock.advance(4.0)
    with pytest.raises(RateLimitError):
        limiter.check("still-saturated", policy)
    assert limiter.full_sweep_count == 2

    # Advance past bucket expiry (10s) AND cooldown (5s) -> 3rd sweep reclaims expired entries.
    clock.advance(6.0)
    limiter.check("recovered-key", policy)
    assert limiter.full_sweep_count == 3
    assert limiter.tracked_keys == 1
    assert limiter.total_entries == 1
