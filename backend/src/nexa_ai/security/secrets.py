"""Secret strength validation and safe secret handling policies."""

import logging
import math
from collections import Counter

from pydantic import SecretStr

from nexa_ai.core.exceptions import ConfigurationError

logger = logging.getLogger("nexa_ai.security.secrets")

MIN_SECRET_KEY_LENGTH = 32
MIN_SECRET_UNIQUE_CHARS = 10
MIN_SECRET_SHANNON_ENTROPY = 3.0
MAX_SEQUENTIAL_RUN_LENGTH = 8

_WEAK_SECRET_MARKERS: tuple[str, ...] = (
    "change_me",
    "changeme",
    "replace_me",
    "replaceme",
    "your_secret",
    "your-secret",
    "secret_key",
    "secret-key",
    "default_secret",
    "dev_secret",
    "dev-secret",
    "test_secret",
    "test-secret",
    "local_secret",
    "local-secret",
    "my_secret",
    "my-secret",
    "supersecret",
    "super_secret",
    "super-secret",
    "insecure",
    "password",
    "example",
    "placeholder",
    "dummy",
    "00000000",
    "qwertyui",
    "asdfghjk",
)


def _shannon_entropy(value: str) -> float:
    """Compute per-character Shannon entropy in bits."""
    length = len(value)
    if length == 0:
        return 0.0
    counts = Counter(value)
    return -sum((count / length) * math.log2(count / length) for count in counts.values())


def _is_repetitive_pattern(value: str) -> bool:
    """Detect exact or truncated periodic repetitions (e.g., ``'0123456789' * 4``)."""
    length = len(value)
    if length < 2:
        return True
    # Exact periodic string check in O(n).
    if value in (value + value)[1:-1]:
        return True
    # Catch truncated periodic strings (e.g., 10-char block repeated into 32 chars).
    for period in range(1, (length // 2) + 1):
        prefix = value[:period]
        repeated = (prefix * ((length // period) + 1))[:length]
        matches = sum(a == b for a, b in zip(value, repeated, strict=True))
        if matches / length >= 0.85:
            return True
    return False


def _has_long_sequential_run(value: str, *, max_run: int = MAX_SEQUENTIAL_RUN_LENGTH) -> bool:
    """Detect ascending or descending ASCII runs of length >= ``max_run``."""
    lowered = value.lower()
    asc_run = 1
    desc_run = 1
    for prev_ch, curr_ch in zip(lowered, lowered[1:], strict=False):
        diff = ord(curr_ch) - ord(prev_ch)
        if diff == 1:
            asc_run += 1
            desc_run = 1
        elif diff == -1:
            desc_run += 1
            asc_run = 1
        else:
            asc_run = 1
            desc_run = 1
        if asc_run >= max_run or desc_run >= max_run:
            return True
    return False


def evaluate_secret_strength(raw_secret: str) -> str | None:
    """Return a non-sensitive failure reason if ``raw_secret`` is weak, else None."""
    cleaned = raw_secret.strip()
    if not cleaned:
        return "Application secret key must not be empty."

    if len(cleaned) < MIN_SECRET_KEY_LENGTH:
        return (
            f"Application secret key must be at least {MIN_SECRET_KEY_LENGTH} characters long."
        )

    lowered = cleaned.lower()
    for marker in _WEAK_SECRET_MARKERS:
        if marker in lowered:
            return "Application secret key appears to be a default or placeholder value."

    if len(set(cleaned)) < MIN_SECRET_UNIQUE_CHARS:
        return "Application secret key has insufficient character diversity."

    if _is_repetitive_pattern(cleaned):
        return "Application secret key uses a predictable repetitive pattern."

    if _has_long_sequential_run(cleaned):
        return "Application secret key contains a predictable sequential pattern."

    if _shannon_entropy(cleaned) < MIN_SECRET_SHANNON_ENTROPY:
        return "Application secret key has insufficient entropy."

    return None


def validate_secret_key(secret_key: SecretStr | None, *, env: str) -> None:
    """Enforce strong secret keys in production/staging while keeping dev convenient.

    Never includes the secret value itself in exceptions or log records.
    """
    is_strict_env = env in {"production", "staging"}

    if secret_key is None or not secret_key.get_secret_value().strip():
        if is_strict_env:
            raise ConfigurationError(
                f"NEXA_SECRET_KEY must be configured with a strong secret in '{env}'."
            )
        return

    weakness_reason = evaluate_secret_strength(secret_key.get_secret_value())
    if weakness_reason is None:
        return

    if is_strict_env:
        raise ConfigurationError(
            f"Invalid NEXA_SECRET_KEY for '{env}': {weakness_reason}"
        )

    logger.warning(
        "Weak NEXA_SECRET_KEY detected in non-production environment",
        extra={"environment": env, "reason": weakness_reason},
    )
