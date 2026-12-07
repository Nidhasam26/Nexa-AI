"""In-memory bounded sliding-window rate limiter and strict trusted-proxy IP resolver.

Important multi-worker limitation:
    This rate limiter stores buckets strictly in process memory. In multi-worker
    or multi-replica deployments, each worker enforces limits independently rather
    than globally. A shared store (such as Redis) is intentionally deferred until
    horizontal scaling is separately approved.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import math
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from fastapi import Request

from nexa_ai.core.exceptions import ConfigurationError, RateLimitError

logger = logging.getLogger("nexa_ai.security.rate_limit")

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

_SATURATION_RETRY_AFTER_SECONDS = 5


@dataclass(frozen=True, slots=True)
class RateLimitPolicy:
    """Sliding-window request allowance for a single rate-limit dimension."""

    max_requests: int
    window_seconds: float

    def __post_init__(self) -> None:
        if self.max_requests < 1:
            raise ValueError("RateLimitPolicy.max_requests must be >= 1.")
        if self.window_seconds <= 0.0:
            raise ValueError("RateLimitPolicy.window_seconds must be > 0.")


@dataclass(frozen=True, slots=True)
class ClientIpResolution:
    """Resolved client IP address and whether the request arrived via a shared BFF."""

    ip: str
    is_shared_proxy: bool = False
    malformed_forwarded_for: bool = False


@dataclass(frozen=True, slots=True)
class RateLimiterSnapshot:
    """Atomic, strictly aggregate snapshot of in-memory rate-limiter capacity."""

    enabled: bool
    tracked_keys: int
    max_keys: int
    total_entries: int
    max_total_entries: int
    full_sweep_count: int


class _Bucket:
    __slots__ = ("timestamps", "window_seconds")

    def __init__(self, window_seconds: float) -> None:
        self.timestamps: deque[float] = deque()
        self.window_seconds: float = window_seconds


def parse_ip_networks(entries: Sequence[str], *, setting_name: str) -> tuple[IPNetwork, ...]:
    """Parse IP addresses or CIDRs strictly, raising ``ConfigurationError`` on invalid values."""
    networks: list[IPNetwork] = []
    for raw in entries:
        cleaned = raw.strip()
        if not cleaned:
            continue
        try:
            networks.append(ipaddress.ip_network(cleaned, strict=False))
        except ValueError as exc:
            raise ConfigurationError(
                f"Invalid IP or CIDR entry in {setting_name}."
            ) from exc
    return tuple(networks)


def _ip_in_networks(address: IPAddress, networks: Sequence[IPNetwork]) -> bool:
    return any(address in net for net in networks)


def _parse_ip(raw: str | None) -> IPAddress | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        return None


def resolve_client_ip(
    request: Request,
    *,
    trusted_proxies: Sequence[IPNetwork] = (),
    shared_bff_proxies: Sequence[IPNetwork] = (),
) -> ClientIpResolution:
    """Resolve client IP without trusting arbitrary ``X-Forwarded-For`` headers.

    Rules:
      1. Validate ``request.client.host`` as an IP address. If absent/invalid,
         fall back safely to ``"unknown"`` (non-shared, strictly throttled).
      2. Ignore ``X-Forwarded-For`` completely unless ``trusted_proxies`` is
         non-empty AND the direct TCP peer belongs to ``trusted_proxies``.
      3. When the peer is trusted, validate **every** entry in ``X-Forwarded-For``.
         If any hop is empty or invalid, reject the entire chain (never skip
         malformed hops) and fall back to the direct peer with
         ``is_shared_proxy=False``.
      4. Walk valid hops right-to-left, skipping only trusted proxies, and return
         the first untrusted client IP.
    """
    raw_peer = request.client.host if request.client is not None else None
    peer_ip = _parse_ip(raw_peer)
    if peer_ip is None:
        return ClientIpResolution(ip="unknown", is_shared_proxy=False)

    peer_str = str(peer_ip)
    peer_is_shared_bff = _ip_in_networks(peer_ip, shared_bff_proxies)

    if not trusted_proxies or not _ip_in_networks(peer_ip, trusted_proxies):
        return ClientIpResolution(ip=peer_str, is_shared_proxy=peer_is_shared_bff)

    xff_values = request.headers.getlist("x-forwarded-for")
    if not xff_values or all(not val.strip() for val in xff_values):
        return ClientIpResolution(ip=peer_str, is_shared_proxy=peer_is_shared_bff)

    raw_xff = ",".join(xff_values)
    raw_hops = [part.strip() for part in raw_xff.split(",")]
    parsed_hops: list[IPAddress] = []
    for hop in raw_hops:
        parsed_hop = _parse_ip(hop)
        if parsed_hop is None:
            logger.warning(
                "Malformed X-Forwarded-For header from trusted proxy; falling back to direct peer",
                extra={"peer_ip": peer_str, "hop_count": len(raw_hops)},
            )
            return ClientIpResolution(
                ip=peer_str,
                is_shared_proxy=False,
                malformed_forwarded_for=True,
            )
        parsed_hops.append(parsed_hop)

    for hop_ip in reversed(parsed_hops):
        if not _ip_in_networks(hop_ip, trusted_proxies):
            return ClientIpResolution(ip=str(hop_ip), is_shared_proxy=False)

    return ClientIpResolution(ip=peer_str, is_shared_proxy=peer_is_shared_bff)


def hash_rate_limit_identifier(value: str) -> str:
    """Hash a sensitive identifier (e.g. normalized email) into a short non-PII key."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


class InMemoryRateLimiter:
    """Bounded in-memory sliding-window rate limiter with fail-closed saturation.

    Guarantees:
      - Evicts **only** expired entries/buckets (never evicts active buckets by LRU).
      - Enforces hard caps on both tracked keys (``max_keys``) and total stored
        timestamps (``max_total_entries``), bounding memory strictly.
      - Fails closed with HTTP 429 when capacity remains saturated after sweeping
        expired entries.
      - Supports atomic multi-key validation (``check_many``) so a failing bucket
        never consumes quota in sibling buckets.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        max_keys: int = 10_000,
        max_total_entries: int = 200_000,
        sweep_cooldown_seconds: float = 1.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if max_keys < 1:
            raise ValueError("max_keys must be >= 1.")
        if max_total_entries < 1:
            raise ValueError("max_total_entries must be >= 1.")
        if sweep_cooldown_seconds < 0.0:
            raise ValueError("sweep_cooldown_seconds must be >= 0.")
        self._enabled = enabled
        self._max_keys = max_keys
        self._max_total_entries = max_total_entries
        self._sweep_cooldown_seconds = sweep_cooldown_seconds
        self._clock: Callable[[], float] = clock or time.monotonic
        self._lock = threading.Lock()
        self._buckets: dict[str, _Bucket] = {}
        self._total_entries = 0
        self._last_full_sweep_at: float | None = None
        self._full_sweep_count = 0

    @property
    def enabled(self) -> bool:
        """Return True when rate limiting is enabled."""
        return self._enabled

    @property
    def tracked_keys(self) -> int:
        """Return the number of currently tracked buckets."""
        with self._lock:
            return len(self._buckets)

    @property
    def total_entries(self) -> int:
        """Return the total number of stored timestamps across all buckets."""
        with self._lock:
            return self._total_entries

    @property
    def max_keys(self) -> int:
        """Return the configured maximum number of tracked rate-limit keys."""
        return self._max_keys

    @property
    def max_total_entries(self) -> int:
        """Return the configured maximum total stored timestamps across all buckets."""
        return self._max_total_entries

    @property
    def full_sweep_count(self) -> int:
        """Return how many full-table expired sweeps have been executed."""
        with self._lock:
            return self._full_sweep_count

    def snapshot(self) -> RateLimiterSnapshot:
        """Return an atomic, aggregate-only snapshot under the internal lock."""
        with self._lock:
            return RateLimiterSnapshot(
                enabled=self._enabled,
                tracked_keys=len(self._buckets),
                max_keys=self._max_keys,
                total_entries=self._total_entries,
                max_total_entries=self._max_total_entries,
                full_sweep_count=self._full_sweep_count,
            )

    def _prune_bucket_locked(self, key: str, bucket: _Bucket, now: float) -> int:
        cutoff = now - bucket.window_seconds
        timestamps = bucket.timestamps
        removed = 0
        while timestamps and timestamps[0] <= cutoff:
            timestamps.popleft()
            removed += 1
        if removed:
            self._total_entries -= removed
        if not timestamps:
            self._buckets.pop(key, None)
        return removed

    def _sweep_expired_locked(self, now: float) -> None:
        for key in list(self._buckets.keys()):
            bucket = self._buckets.get(key)
            if bucket is not None:
                self._prune_bucket_locked(key, bucket, now)

    def check(self, key: str, policy: RateLimitPolicy) -> None:
        """Atomically validate and record a single rate-limit key."""
        self.check_many(((key, policy),))

    def check_many(self, checks: Sequence[tuple[str, RateLimitPolicy]]) -> None:
        """Atomically validate all ``checks`` before recording any consumption.

        If any key exceeds its policy or capacity is saturated after sweeping
        expired entries, raises ``RateLimitError`` without mutating any bucket's
        active request count.
        """
        if not self._enabled or not checks:
            return

        # Deduplicate identical keys in a single call while preserving order.
        deduped: list[tuple[str, RateLimitPolicy]] = []
        seen_keys: set[str] = set()
        for key, policy in checks:
            if key not in seen_keys:
                seen_keys.add(key)
                deduped.append((key, policy))

        with self._lock:
            now = self._clock()

            # Phase 1a: Prune expired entries for the requested keys first.
            for key, policy in deduped:
                existing = self._buckets.get(key)
                if existing is not None:
                    existing.window_seconds = max(existing.window_seconds, policy.window_seconds)
                    self._prune_bucket_locked(key, existing, now)

            # Phase 1b: Validate per-key quotas without consuming any slots.
            retry_after_candidates: list[int] = []
            new_keys_needed = 0
            for key, policy in deduped:
                bucket = self._buckets.get(key)
                if bucket is None:
                    new_keys_needed += 1
                    continue
                if len(bucket.timestamps) >= policy.max_requests:
                    oldest = bucket.timestamps[0]
                    wait = max(1, math.ceil((oldest + policy.window_seconds) - now))
                    retry_after_candidates.append(wait)

            if retry_after_candidates:
                retry_after = max(retry_after_candidates)
                raise RateLimitError(
                    "Too many requests. Please try again later.",
                    retry_after_seconds=retry_after,
                )

            # Phase 1c: Enforce hard memory bounds (expired-only sweep with cooldown, fail-closed).
            slots_needed = len(deduped)
            if (
                len(self._buckets) + new_keys_needed > self._max_keys
                or self._total_entries + slots_needed > self._max_total_entries
            ):
                can_sweep = (
                    self._last_full_sweep_at is None
                    or (now - self._last_full_sweep_at) >= self._sweep_cooldown_seconds
                )
                if can_sweep:
                    self._sweep_expired_locked(now)
                    self._last_full_sweep_at = now
                    self._full_sweep_count += 1
                    # Recompute new_keys_needed in case sweeping emptied anything.
                    new_keys_needed = sum(1 for key, _ in deduped if key not in self._buckets)
                if (
                    len(self._buckets) + new_keys_needed > self._max_keys
                    or self._total_entries + slots_needed > self._max_total_entries
                ):
                    logger.warning(
                        "In-memory rate limiter capacity saturated; failing closed",
                        extra={
                            "tracked_keys": len(self._buckets),
                            "max_keys": self._max_keys,
                            "total_entries": self._total_entries,
                            "max_total_entries": self._max_total_entries,
                        },
                    )
                    raise RateLimitError(
                        "Rate limiter capacity is temporarily saturated. Please retry shortly.",
                        retry_after_seconds=_SATURATION_RETRY_AFTER_SECONDS,
                        details={"saturated": True},
                    )

            # Phase 2: All checks passed — commit all timestamps atomically.
            for key, policy in deduped:
                bucket = self._buckets.get(key)
                if bucket is None:
                    bucket = _Bucket(policy.window_seconds)
                    self._buckets[key] = bucket
                else:
                    bucket.window_seconds = policy.window_seconds
                bucket.timestamps.append(now)
                self._total_entries += 1

    def reset(self) -> None:
        """Clear all tracked buckets (intended for isolated tests)."""
        with self._lock:
            self._buckets.clear()
            self._total_entries = 0
            self._last_full_sweep_at = None
            self._full_sweep_count = 0


__all__ = [
    "ClientIpResolution",
    "IPAddress",
    "IPNetwork",
    "InMemoryRateLimiter",
    "RateLimitPolicy",
    "RateLimiterSnapshot",
    "hash_rate_limit_identifier",
    "parse_ip_networks",
    "resolve_client_ip",
]
