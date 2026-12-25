"""Deterministic validation, sensitive-data blocking, and short-term working context helpers."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from nexa_ai.core.exceptions import ValidationError
from nexa_ai.core.text import extract_perception_terms
from nexa_ai.core.text import sanitize_prompt_text as _sanitize_text
from nexa_ai.memory.models import (
    MEMORY_CATEGORY_VALUES,
    MEMORY_PROVENANCE_VALUES,
    MemoryCategory,
    MemoryProvenance,
)

if TYPE_CHECKING:
    from nexa_ai.communication.models import Message
    from nexa_ai.intelligence.cognitive import CognitiveUnderstanding

MAX_MEMORY_KEY_LENGTH: Final[int] = 80
MAX_MEMORY_CONTENT_LENGTH: Final[int] = 1000
MAX_SHORT_TERM_TOPICS: Final[int] = 6

_MEMORY_KEY_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,79}$")

# Reject secrets, credentials, private keys, and high-risk PII before persisting memory.
_SENSITIVE_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(r"-----BEGIN\s+[A-Z0-9 ]*PRIVATE KEY-----", re.IGNORECASE), "private_key"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "api_key"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "api_key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b"), "api_key"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/=]{16,}", re.IGNORECASE), "bearer_token"),
    (
        re.compile(
            r"\b(?:password|passwd|passphrase|secret(?:[_ ]?key|[_ ]?token)?|"
            r"api[_ ]?key|access[_ ]?token|refresh[_ ]?token|auth[_ ]?token|private[_ ]?key)"
            r"\s*(?:is|=|:)\s*[^\s,;]{4,}",
            re.IGNORECASE,
        ),
        "credential_assignment",
    ),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "ssn_like_identifier"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "payment_card_number"),
)


def _strip_control_chars(value: str) -> str:
    cleaned = "".join(
        ch
        if ch.isprintable()
        and ch not in {"\r", "\n", "\t"}
        and unicodedata.category(ch) != "Cf"
        else " "
        for ch in value
    )
    return re.sub(r"\s+", " ", cleaned).strip()


def validate_memory_category(category: str) -> MemoryCategory:
    """Validate and return a canonical memory category."""
    normalized = category.strip().lower()
    if normalized not in MEMORY_CATEGORY_VALUES:
        raise ValidationError(
            "Memory category must be one of: preference, fact, project_context, goal, constraint.",
            error_code="invalid_memory_category",
            details={"category": category},
        )
    return normalized


def validate_memory_provenance(provenance: str) -> MemoryProvenance:
    """Validate and return a canonical memory provenance literal."""
    normalized = provenance.strip().lower()
    if normalized not in MEMORY_PROVENANCE_VALUES:
        raise ValidationError(
            "Invalid memory provenance value.",
            error_code="invalid_memory_provenance",
        )
    return normalized


def normalize_memory_key(raw_key: str) -> str:
    """Normalize and validate an explicit persistent memory key."""
    if not isinstance(raw_key, str):
        raise ValidationError("memory_key must be a string.", error_code="invalid_memory_key")
    cleaned = _strip_control_chars(raw_key).lower().replace(" ", "_")
    for candidate in (raw_key, cleaned):
        for pattern, kind in _SENSITIVE_PATTERNS:
            if pattern.search(candidate):
                raise ValidationError(
                    "Sensitive credentials, API keys, private keys, or regulated identifiers "
                    "cannot be used as a memory key.",
                    error_code="sensitive_memory_forbidden",
                    details={"detected_type": kind},
                )
    cleaned = re.sub(r"[^a-z0-9_.-]+", "_", cleaned).strip("_.-")
    if not cleaned or len(cleaned) > MAX_MEMORY_KEY_LENGTH or not _MEMORY_KEY_RE.match(cleaned):
        raise ValidationError(
            "memory_key must be 1-80 lowercase alphanumeric, dot, dash, or underscore characters.",
            error_code="invalid_memory_key",
        )
    return cleaned


def validate_safe_memory_content(raw_content: str) -> str:
    """Sanitize persistent memory text and block credentials, secrets, and raw payment/SSN PII."""
    if not isinstance(raw_content, str):
        raise ValidationError(
            "Memory content must be a string.",
            error_code="invalid_memory_content",
        )
    cleaned = _strip_control_chars(raw_content)
    if not cleaned:
        raise ValidationError(
            "Memory content must not be empty.",
            error_code="invalid_memory_content",
        )
    if len(cleaned) > MAX_MEMORY_CONTENT_LENGTH:
        raise ValidationError(
            f"Memory content must not exceed {MAX_MEMORY_CONTENT_LENGTH} characters.",
            error_code="invalid_memory_content",
        )
    for pattern, kind in _SENSITIVE_PATTERNS:
        if pattern.search(cleaned):
            raise ValidationError(
                "Sensitive credentials, API keys, private keys, or regulated identifiers "
                "cannot be stored in persistent memory.",
                error_code="sensitive_memory_forbidden",
                details={"detected_type": kind},
            )
    return cleaned


@dataclass(frozen=True, slots=True)
class ShortTermContextSummary:
    """Bounded deterministic working-memory summary derived from active conversation turns."""

    turn_count: int
    recent_topics: tuple[str, ...]
    active_continuity_note: str | None

    def to_metadata(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "turn_count": self.turn_count,
            "recent_topics": list(self.recent_topics),
        }
        if self.active_continuity_note:
            payload["continuity"] = self.active_continuity_note
        return payload


def build_short_term_context(
    history: Sequence[Message],
    *,
    understanding: CognitiveUnderstanding | None = None,
) -> ShortTermContextSummary:
    """Extract a bounded, ordered working-context summary across recent user/assistant turns."""
    user_messages = [msg.content for msg in history if msg.role == "user" and msg.content.strip()]
    ordered_topics: list[str] = []
    seen_lower: set[str] = set()

    if understanding is not None:
        for term in understanding.extracted_entities:
            clean_term = _sanitize_text(term, max_chars=80)
            lowered = clean_term.lower()
            if clean_term and lowered not in seen_lower:
                seen_lower.add(lowered)
                ordered_topics.append(clean_term)

    for text_item in reversed(user_messages[-6:]):
        for term in extract_perception_terms(text_item):
            clean_term = _sanitize_text(term, max_chars=80)
            lowered = clean_term.lower()
            if clean_term and lowered not in seen_lower:
                seen_lower.add(lowered)
                ordered_topics.append(clean_term)
            if len(ordered_topics) >= MAX_SHORT_TERM_TOPICS:
                break
        if len(ordered_topics) >= MAX_SHORT_TERM_TOPICS:
            break

    topics_tuple = tuple(ordered_topics[:MAX_SHORT_TERM_TOPICS])
    continuity_note: str | None = None
    if understanding is not None and understanding.follow_up_resolved and topics_tuple:
        continuity_note = _sanitize_text(
            f"Resolved follow-up continuity for topics: {', '.join(topics_tuple[:4])}",
            max_chars=240,
        )
    elif len(user_messages) > 1 and topics_tuple:
        continuity_note = _sanitize_text(
            f"Conversation thread focuses on: {', '.join(topics_tuple[:4])}",
            max_chars=240,
        )

    return ShortTermContextSummary(
        turn_count=len(history),
        recent_topics=topics_tuple,
        active_continuity_note=continuity_note,
    )


__all__ = [
    "MAX_MEMORY_CONTENT_LENGTH",
    "MAX_MEMORY_KEY_LENGTH",
    "MAX_SHORT_TERM_TOPICS",
    "ShortTermContextSummary",
    "build_short_term_context",
    "normalize_memory_key",
    "validate_memory_category",
    "validate_memory_provenance",
    "validate_safe_memory_content",
]
