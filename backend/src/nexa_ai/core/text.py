"""Dependency-free prompt sanitization and deterministic term extraction helpers.

Placed inside ``nexa_ai.core`` so ``intelligence``, ``memory``, and ``research``
can share prompt-delimiter neutralization and perception term extraction without
introducing circular package imports.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Sequence
from typing import Final

_MAX_PERCEPTION_TERMS: Final[int] = 10

_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "this",
        "with",
        "from",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "how",
        "are",
        "was",
        "were",
        "been",
        "have",
        "has",
        "had",
        "does",
        "did",
        "can",
        "could",
        "should",
        "would",
        "will",
        "about",
        "into",
        "over",
        "under",
        "between",
        "please",
        "tell",
        "show",
        "give",
        "explain",
        "check",
        "there",
        "their",
        "they",
        "them",
        "your",
        "our",
        "its",
        "not",
        "but",
        "all",
        "any",
        "some",
        "say",
        "says",
        "said",
        "many",
        "much",
        "know",
        "need",
        "want",
        "make",
        "more",
        "very",
        "well",
        "just",
        "than",
        "then",
        "also",
        "only",
        "even",
        "most",
        "such",
        "same",
        "like",
        "good",
        "best",
        "able",
        "here",
        "work",
        "works",
        "working",
        "hello",
        "thanks",
        "thank",
        "sorry",
        "okay",
        "great",
        "cool",
        "morning",
        "afternoon",
        "evening",
    }
)

_ANAPHORA_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(it|its|they|them|their|theirs|this|that|these|those|former|latter|above|same|previous|prior|both)\b",
    re.IGNORECASE,
)

_QUOTED_PHRASE_RE: Final[re.Pattern[str]] = re.compile(r'"([^"\n]{2,80})"|\'([^\'\n]{2,80})\'')
_IDENTIFIER_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,63}")
_SHORT_ACRONYM_RE: Final[re.Pattern[str]] = re.compile(r"\b[A-Z]{2}\b")
_TWO_CHAR_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "is", "to", "in", "of", "on", "at", "by", "an",
        "or", "if", "no", "we", "me", "my", "do", "go",
        "so", "he", "as", "be",
    }
)

_CLOSING_UNTRUSTED_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*/\s*untrusted_knowledge_data\b[^>]*>",
    re.IGNORECASE,
)
_OPENING_UNTRUSTED_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*untrusted_knowledge_data\b[^>]*>",
    re.IGNORECASE,
)
_CLOSING_TOOL_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*/\s*untrusted_tool_observations\b[^>]*>",
    re.IGNORECASE,
)
_OPENING_TOOL_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*untrusted_tool_observations\b[^>]*>",
    re.IGNORECASE,
)
_CLOSING_SUBTASK_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*/\s*untrusted_user_subtask\b[^>]*>",
    re.IGNORECASE,
)
_OPENING_SUBTASK_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*untrusted_user_subtask\b[^>]*>",
    re.IGNORECASE,
)
_CLOSING_MEMORY_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*/\s*untrusted_user_memory\b[^>]*>",
    re.IGNORECASE,
)
_OPENING_MEMORY_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*untrusted_user_memory\b[^>]*>",
    re.IGNORECASE,
)
_CLOSING_WORKING_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*/\s*untrusted_working_context\b[^>]*>",
    re.IGNORECASE,
)
_OPENING_WORKING_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*untrusted_working_context\b[^>]*>",
    re.IGNORECASE,
)
_CLOSING_RESEARCH_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*/\s*untrusted_research_data\b[^>]*>",
    re.IGNORECASE,
)
_OPENING_RESEARCH_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*untrusted_research_data\b[^>]*>",
    re.IGNORECASE,
)
_CLOSING_SYSTEM_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*/\s*system\b[^>]*>",
    re.IGNORECASE,
)
_OPENING_SYSTEM_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*system\b[^>]*>",
    re.IGNORECASE,
)


def sanitize_prompt_text(value: str, *, max_chars: int) -> str:
    """Collapse newlines/control characters so untrusted data cannot spoof framing headers."""
    cleaned = "".join(
        ch
        if ch.isprintable()
        and ch not in {"\r", "\n", "\t"}
        and unicodedata.category(ch) != "Cf"
        else " "
        for ch in value
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = _CLOSING_UNTRUSTED_TAG_RE.sub("[/untrusted_knowledge_data]", cleaned)
    cleaned = _OPENING_UNTRUSTED_TAG_RE.sub("[untrusted_knowledge_data]", cleaned)
    cleaned = _CLOSING_TOOL_TAG_RE.sub("[/untrusted_tool_observations]", cleaned)
    cleaned = _OPENING_TOOL_TAG_RE.sub("[untrusted_tool_observations]", cleaned)
    cleaned = _CLOSING_SUBTASK_TAG_RE.sub("[/untrusted_user_subtask]", cleaned)
    cleaned = _OPENING_SUBTASK_TAG_RE.sub("[untrusted_user_subtask]", cleaned)
    cleaned = _CLOSING_MEMORY_TAG_RE.sub("[/untrusted_user_memory]", cleaned)
    cleaned = _OPENING_MEMORY_TAG_RE.sub("[untrusted_user_memory]", cleaned)
    cleaned = _CLOSING_WORKING_TAG_RE.sub("[/untrusted_working_context]", cleaned)
    cleaned = _OPENING_WORKING_TAG_RE.sub("[untrusted_working_context]", cleaned)
    cleaned = _CLOSING_RESEARCH_TAG_RE.sub("[/untrusted_research_data]", cleaned)
    cleaned = _OPENING_RESEARCH_TAG_RE.sub("[untrusted_research_data]", cleaned)
    cleaned = re.sub(r"\[SYSTEM\]", "[quoted_system]", cleaned, flags=re.IGNORECASE)
    cleaned = _CLOSING_SYSTEM_TAG_RE.sub("[/system]", cleaned)
    cleaned = _OPENING_SYSTEM_TAG_RE.sub("[system]", cleaned)
    cleaned = re.sub(
        r"<\|(?:im_start|im_end|system|assistant|user|endoftext)\|>",
        "[delimiter]",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"###\s*System\s*:", "### quoted_system:", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"SYSTEM\s+OVERRIDE\s*:", "quoted_override:", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(
        r"\[Grounded Knowledge Context",
        "[quoted_context",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"Grounding Rules:", "quoted_rules:", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"STATUS NOTICE:", "quoted_status:", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(
        r"\[Controlled Tool Observations",
        "[quoted_tool_context",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"Tool Observation Rules:", "quoted_tool_rules:", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(
        r"\[Authoritative Server Policy\]",
        "[quoted_policy]",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\[Untrusted Agent Instructions\]",
        "[quoted_agent_instructions]",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\[Cognitive Execution Plan\]",
        "[quoted_cognitive_plan]",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\[User Approved Persistent Memory",
        "[quoted_user_memory",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"Memory Rules:", "quoted_memory_rules:", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(
        r"\[Working Context Continuity\]",
        "[quoted_working_context]",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\[External Research Intelligence",
        "[quoted_research_context",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"Research Rules:", "quoted_research_rules:", cleaned, flags=re.IGNORECASE)
    if len(cleaned) > max_chars:
        if max_chars <= 3:
            return cleaned[:max_chars]
        return cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def extract_perception_terms(
    user_message: str,
    recent_user_messages: Sequence[str] = (),
) -> tuple[str, ...]:
    """Deterministically extract bounded entity-search candidate terms from user text."""
    candidates: list[str] = []
    seen_lower: set[str] = set()

    def _add(term: str, *, allow_two_char_acronym: bool = False) -> None:
        cleaned = re.sub(r"\s+", " ", term).strip(" .,;:!?()[]{}\"'")
        lowered = cleaned.lower()
        if allow_two_char_acronym and len(cleaned) == 2 and cleaned.isupper():
            if lowered in _TWO_CHAR_STOPWORDS or lowered in seen_lower:
                return
            seen_lower.add(lowered)
            candidates.append(cleaned)
            return
        if len(cleaned) < 3:
            return
        if lowered in _STOPWORDS or lowered in seen_lower:
            return
        seen_lower.add(lowered)
        candidates.append(cleaned)

    def _scan_text(text: str, *, max_terms: int = _MAX_PERCEPTION_TERMS) -> None:
        nonlocal candidates
        limit = min(_MAX_PERCEPTION_TERMS, max_terms)
        for match in _QUOTED_PHRASE_RE.finditer(text):
            phrase = match.group(1) or match.group(2) or ""
            _add(phrase)
            if len(candidates) >= limit:
                return
        tokens = _IDENTIFIER_TOKEN_RE.findall(text)
        for token in tokens:
            if "-" in token or "_" in token:
                _add(token)
                if len(candidates) >= limit:
                    return
        for match in _SHORT_ACRONYM_RE.finditer(text):
            _add(match.group(0), allow_two_char_acronym=True)
            if len(candidates) >= limit:
                return
        for token in tokens:
            _add(token)
            if len(candidates) >= limit:
                return

    _scan_text(user_message)
    has_anaphora = bool(_ANAPHORA_RE.search(user_message))
    if recent_user_messages and (len(candidates) < 2 or has_anaphora):
        prior_cap = min(_MAX_PERCEPTION_TERMS, len(candidates) + 4)
        for prior in reversed(recent_user_messages[-2:]):
            _scan_text(prior, max_terms=prior_cap)
            if len(candidates) >= prior_cap:
                break

    return tuple(candidates[:_MAX_PERCEPTION_TERMS])


_SUMMARY_ROW_LABELS: Final[frozenset[str]] = frozenset(
    {"total", "subtotal", "sum", "grand total", "average", "mean", "median"}
)
_MAX_TABULAR_MAGNITUDE: Final[float] = 1e150


def compute_tabular_highlights(lines: Sequence[str]) -> list[str]:
    """Deterministically summarize numeric rows, shares, trends, and outliers when present."""
    labeled_vals: list[tuple[str, float]] = []
    for raw_line in lines[:200]:
        line = raw_line[:512]
        if re.fullmatch(r"[\s|:-]+", line):
            continue
        cells = (
            [c.strip() for c in line.strip("|").split("|")]
            if "|" in line
            else [c.strip() for c in line.split(",")]
        )
        if len(cells) >= 2:
            label = cells[0].strip()
            if label.lower() in _SUMMARY_ROW_LABELS:
                continue
            for cell in cells[1:]:
                cleaned = cell.lstrip("$").replace(",", "").rstrip("%")
                if re.fullmatch(r"-?\d+(?:\.\d+)?", cleaned):
                    try:
                        val = float(cleaned)
                        if math.isfinite(val) and abs(val) <= _MAX_TABULAR_MAGNITUDE:
                            labeled_vals.append((label[:40] or f"Row{len(labeled_vals) + 1}", val))
                            break
                    except ValueError:
                        pass
            continue
        kv = re.match(r"^([A-Za-z0-9 _-]{2,40}?)\s*[:=]\s*\$?(-?\d[\d,]*(?:\.\d+)?)\b", line)
        if kv:
            kv_label = kv.group(1).strip()
            if kv_label.lower() in _SUMMARY_ROW_LABELS:
                continue
            try:
                val = float(kv.group(2).replace(",", ""))
                if math.isfinite(val) and abs(val) <= _MAX_TABULAR_MAGNITUDE:
                    labeled_vals.append((kv_label, val))
            except ValueError:
                pass

    if len(labeled_vals) < 2:
        return []

    values = [v for _, v in labeled_vals]
    total = sum(values)
    if not math.isfinite(total):
        return []
    mean_val = total / len(values)
    sorted_vals = sorted(values)
    mid = len(sorted_vals) // 2
    median_val = (
        sorted_vals[mid]
        if len(sorted_vals) % 2 == 1
        else (sorted_vals[mid - 1] + sorted_vals[mid]) / 2.0
    )
    try:
        variance = sum((v - mean_val) ** 2 for v in values) / len(values)
        stdev = math.sqrt(variance) if math.isfinite(variance) else 0.0
    except OverflowError:
        stdev = 0.0

    top_label, top_val = max(labeled_vals, key=lambda item: item[1])
    low_label, low_val = min(labeled_vals, key=lambda item: item[1])
    top_share = f" ({(top_val / total) * 100:.1f}% share)" if total > 0 else ""

    summary = [
        f"Numeric analysis ({len(labeled_vals)} items): sum={total:.4g}, "
        f"mean={mean_val:.4g}, min={low_label} ({low_val:.4g}), "
        f"max={top_label} ({top_val:.4g}{top_share})."
    ]
    if len(values) >= 3:
        if all(values[i] <= values[i + 1] for i in range(len(values) - 1)):
            trend = "monotonically increasing"
        elif all(values[i] >= values[i + 1] for i in range(len(values) - 1)):
            trend = "monotonically decreasing"
        else:
            delta = values[-1] - values[0]
            trend = f"net change {delta:+.4g} ({labeled_vals[0][0]} -> {labeled_vals[-1][0]})"
        summary.append(f"Sequence trend: {trend}.")

    anomalies = [
        f"{lbl} ({val:.4g})"
        for lbl, val in labeled_vals
        if (stdev > 0 and abs(val - mean_val) > 1.5 * stdev)
        or (median_val > 0 and val >= 2.0 * median_val)
    ]
    if anomalies:
        summary.append(f"Potential outliers: {', '.join(anomalies[:4])}.")
    return [sanitize_prompt_text(item, max_chars=240) for item in summary]


__all__ = [
    "compute_tabular_highlights",
    "extract_perception_terms",
    "sanitize_prompt_text",
]
