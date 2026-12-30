"""Deterministic post-generation verification and bounded self-correction engine."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal

from nexa_ai.inference.contracts import GenerationConfig, InferenceMessage, InferenceRequest

if TYPE_CHECKING:
    from nexa_ai.intelligence.cognitive import CognitiveUnderstanding
    from nexa_ai.intelligence.grounding import KnowledgeGroundingResult
    from nexa_ai.intelligence.tool_integration import TurnToolExecutionSummary
    from nexa_ai.research import ResearchResult

VerificationStatus = Literal["verified", "corrected", "warnings"]
VerificationSeverity = Literal["low", "medium", "high"]

_CONFLICT_ACK_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(conflict|conflicting|disputed|contradict|discrepanc|inconsistent|differ|uncertain|competing)\b",
    re.IGNORECASE,
)
_HALLUCINATED_AUTH_RE: Final[re.Pattern[str]] = re.compile(
    r"\b("
    r"verified database fact proves|"
    r"authoritative rule derived|"
    r"confirmed in stored knowledge|"
    r"according to your stored knowledge|"
    r"verified in the knowledge base"
    r")\b",
    re.IGNORECASE,
)
_PREMATURE_CERTAINTY_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(verified fact|authoritatively confirmed|proven in kb|definitely verified)\b",
    re.IGNORECASE,
)
_TOOL_SUCCESS_CLAIM_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(tool (?:succeeded|completed successfully)|all tools passed)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class VerificationIssue:
    """Single deterministic verification issue discovered during draft inspection."""

    code: str
    severity: VerificationSeverity
    message: str
    retryable_correction: bool = True


@dataclass(frozen=True, slots=True)
class TurnVerificationResult:
    """Outcome of deterministic response verification and optional self-correction."""

    status: VerificationStatus
    passed: bool
    issues: tuple[VerificationIssue, ...] = ()
    corrected: bool = False
    attempts: int = 1

    @property
    def needs_correction(self) -> bool:
        return any(issue.retryable_correction for issue in self.issues)

    def to_metadata(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "passed": self.passed,
            "corrected": self.corrected,
            "attempts": self.attempts,
            "issue_codes": [issue.code for issue in self.issues[:5]],
        }


def verify_turn_response(
    draft_text: str,
    *,
    understanding: CognitiveUnderstanding | None = None,
    grounding_result: KnowledgeGroundingResult | None = None,
    tool_summary: TurnToolExecutionSummary | None = None,
    research_result: ResearchResult | None = None,
    attempts: int = 1,
    corrected: bool = False,
) -> TurnVerificationResult:
    """Verify draft response consistency against math tools, evidence, conflicts, and format."""
    issues: list[VerificationIssue] = []
    text = draft_text.strip()

    # 1. Exact math calculation verification when math.evaluate_expression succeeded.
    # Normalize thousands separators ('$3,150' -> '$3150') so currency formatting passes cleanly.
    normalized_math_text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    if tool_summary is not None and tool_summary.enabled:
        for outcome in tool_summary.outcomes:
            rec = outcome.record
            if rec.tool_name == "math.evaluate_expression" and outcome.result.ok:
                data = outcome.result.data or {}
                formatted = str(data.get("formatted", "")).strip()
                if formatted and not re.search(
                    rf"(?<!\w){re.escape(formatted)}(?!\w)", normalized_math_text
                ):
                    issues.append(
                        VerificationIssue(
                            code="math_result_mismatch",
                            severity="high",
                            message=(
                                f"Exact verified calculation for {data.get('expression', 'math')} "
                                f"is {formatted}, which was missing or differed in the draft."
                            ),
                            retryable_correction=True,
                        )
                    )
            elif (
                rec.tool_name == "code.analyze_snippet"
                and outcome.result.ok
                and outcome.result.data is not None
                and outcome.result.data.get("syntax_valid") is False
            ):
                if "syntax" not in text.lower() and "error" not in text.lower():
                    issues.append(
                        VerificationIssue(
                            code="code_syntax_warning_omitted",
                            severity="medium",
                            message=(
                                "Static code analyzer found syntax errors not cited in draft."
                            ),
                            retryable_correction=True,
                        )
                    )
            elif (
                rec.status in {"failed", "denied", "timed_out", "cancelled"}
                and _TOOL_SUCCESS_CLAIM_RE.search(text)
            ):
                    issues.append(
                        VerificationIssue(
                            code="tool_failure_misstated",
                            severity="high",
                            message=f"Tool '{rec.tool_name}' ended with status '{rec.status}'.",
                            retryable_correction=True,
                        )
                    )

    # 2. Knowledge conflicts or research discrepancies must be disclosed honestly.
    has_kb_conflicts = bool(grounding_result is not None and grounding_result.conflicts)
    has_res_conflicts = bool(
        research_result is not None
        and research_result.comparison is not None
        and research_result.comparison.contradictions
    )
    if (has_kb_conflicts or has_res_conflicts) and not _CONFLICT_ACK_RE.search(text):
        issues.append(
            VerificationIssue(
                code="undisclosed_conflict",
                severity="high",
                message=(
                    "Unresolved knowledge or source discrepancies must be explicitly disclosed."
                ),
                retryable_correction=True,
            )
        )

    # 3. Missing evidence guard for grounded knowledge turns with empty retrieval.
    if (
        grounding_result is not None
        and grounding_result.enabled
        and grounding_result.status in {"empty", "degraded"}
        and not grounding_result.verified_facts
        and not grounding_result.derived_facts
        and not grounding_result.semantic_hits
        and not grounding_result.document_hits
        and _HALLUCINATED_AUTH_RE.search(text)
    ):
        issues.append(
            VerificationIssue(
                code="unsupported_authority_claim",
                severity="high",
                message="Draft claims authoritative knowledge backing despite empty retrieval.",
                retryable_correction=True,
            )
        )

    # 3b. Unverified evidence, provisional derived conclusions, or raw excerpts
    # without verified facts cannot be presented as verified facts.
    if (
        grounding_result is not None
        and grounding_result.enabled
        and not grounding_result.verified_facts
        and (
            grounding_result.unverified_facts
            or grounding_result.derived_facts
            or grounding_result.semantic_hits
            or grounding_result.document_hits
        )
        and (_PREMATURE_CERTAINTY_RE.search(text) or _HALLUCINATED_AUTH_RE.search(text))
        and "unverified" not in text.lower()
        and "provisional" not in text.lower()
        and "disputed" not in text.lower()
    ):
        issues.append(
            VerificationIssue(
                code="unverified_stated_as_verified",
                severity="medium",
                message=(
                    "Draft asserts verified certainty while evidence contains only "
                    "unverified facts, excerpts, or provisional derived conclusions."
                ),
                retryable_correction=True,
            )
        )

    # 3c. Derived conclusion polarity/outcome contradiction guard (e.g. eligible vs ineligible),
    # supporting both literal `object_value="ineligible"` and entity_ref-backed conclusions
    # surfaced in `derived_summaries`.
    if grounding_result is not None and grounding_result.derived_facts:
        has_ineligible_conclusion = any(
            df.polarity == "affirmed"
            and (df.object_value or "").strip().lower() == "ineligible"
            for df in grounding_result.derived_facts
        )
        if not has_ineligible_conclusion and grounding_result.derived_summaries:
            has_ineligible_conclusion = any(
                re.search(r"\bineligible\b", summary, re.IGNORECASE)
                for summary in grounding_result.derived_summaries
            )
        has_ineligible_phrase = bool(
            re.search(
                r"\b(?:ineligible|not\s+eligible|disqualified|barred)\b",
                text,
                re.IGNORECASE,
            )
        )
        if (
            has_ineligible_conclusion
            and re.search(r"\beligible\b", text, re.IGNORECASE)
            and not has_ineligible_phrase
        ):
            issues.append(
                VerificationIssue(
                    code="derived_conclusion_contradiction",
                    severity="high",
                    message=(
                        "Draft says 'eligible' while deterministic rule reasoning "
                        "derived 'ineligible'."
                    ),
                    retryable_correction=True,
                )
            )

    # 3d. Traceable external URL citation verification against retrieved sources.
    if research_result is not None and research_result.enabled:
        from nexa_ai.research.safety import canonicalize_research_url, extract_urls_from_text

        cited_urls = extract_urls_from_text(text, max_urls=30)
        if cited_urls:
            allowed_urls: set[str] = {
                canonicalize_research_url(src.url) for src in research_result.sources
            }
            if grounding_result is not None:
                for hit in grounding_result.semantic_hits:
                    for u in extract_urls_from_text(hit.segment.content, max_urls=5):
                        allowed_urls.add(canonicalize_research_url(u))
                for dhit in grounding_result.document_hits:
                    for u in extract_urls_from_text(dhit.content, max_urls=5):
                        allowed_urls.add(canonicalize_research_url(u))
            blocked_canon: set[str] = {
                canonicalize_research_url(b) for b in research_result.blocked_urls
            }
            refusal_explained = bool(
                re.search(
                    r"\b(blocked|restricted|refus|cannot|unable|ssrf|private|policy)\b",
                    text,
                    re.IGNORECASE,
                )
            )
            unverified_urls = [
                u
                for u in cited_urls
                if canonicalize_research_url(u) not in allowed_urls
                and not (refusal_explained and canonicalize_research_url(u) in blocked_canon)
            ]
            if unverified_urls:
                issues.append(
                    VerificationIssue(
                        code="fabricated_web_citation",
                        severity="high",
                        message=(
                            "Draft includes external URL(s) not present in retrieved research "
                            "evidence: " + ", ".join(unverified_urls[:2])
                        ),
                        retryable_correction=True,
                    )
                )

    # 4. Output-format constraint verification (JSON).
    if understanding is not None and any(
        c.kind == "output_format" and c.value == "json" for c in understanding.constraints
    ):
        candidate_json = text
        if candidate_json.startswith("```"):
            candidate_json = re.sub(
                r"^```(?:json)?\s*|\s*```$", "", candidate_json, flags=re.IGNORECASE
            )
        try:
            json.loads(candidate_json)
        except ValueError:
            issues.append(
                VerificationIssue(
                    code="json_format_violation",
                    severity="low",
                    message="User requested strict JSON output but draft was not valid JSON.",
                    retryable_correction=True,
                )
            )

    passed = len(issues) == 0
    effective_corrected = bool(corrected and passed)
    status: VerificationStatus = (
        "corrected" if effective_corrected else ("verified" if passed else "warnings")
    )
    return TurnVerificationResult(
        status=status,
        passed=passed,
        issues=tuple(issues),
        corrected=effective_corrected,
        attempts=attempts,
    )


def build_self_correction_request(
    original_request: InferenceRequest,
    *,
    draft_text: str,
    issues: Sequence[VerificationIssue],
) -> InferenceRequest:
    """Construct a bounded single-retry self-correction request with explicit critique guidance."""
    critique_lines = [
        "[Verification Critique — Bounded Self-Correction]",
        "Your previous draft failed deterministic verification checks. Revise the answer to fix:",
    ]
    for idx, issue in enumerate(issues[:5], start=1):
        critique_lines.append(f"{idx}. [{issue.code}] {issue.message}")
    critique_lines.append("Fix ONLY the listed issues faithfully without inventing new facts.")
    critique_block = "\n".join(critique_lines)

    base_sys = (original_request.config.system_instruction or "").strip()
    updated_sys = f"{base_sys}\n\n{critique_block}" if base_sys else critique_block
    updated_cfg = GenerationConfig(
        model=original_request.config.model,
        temperature=0.0,
        max_output_tokens=original_request.config.max_output_tokens,
        top_p=original_request.config.top_p,
        system_instruction=updated_sys,
    )
    repair_messages = tuple(original_request.messages) + (
        InferenceMessage(role="assistant", content=draft_text[:4000]),
        InferenceMessage(
            role="user",
            content=(
                "Please revise your previous response so every verification check passes."
            ),
        ),
    )
    return InferenceRequest(
        messages=repair_messages,
        config=updated_cfg,
        request_id=original_request.request_id,
        timeout_seconds=original_request.timeout_seconds,
    )


def qualify_turn_response(
    draft_text: str,
    verification_result: TurnVerificationResult,
    *,
    grounding_result: KnowledgeGroundingResult | None = None,
) -> tuple[str, str | None]:
    """Attach a deterministic safety/epistemic qualification notice when reflection fails.

    Returns ``(updated_text, appended_suffix_or_none)`` so both streaming and
    non-streaming execution can qualify responses synchronously before completion.
    """
    if verification_result.passed or not verification_result.issues:
        return draft_text, None

    notes: list[str] = []
    for issue in verification_result.issues[:3]:
        notes.append(f"{issue.code}: {issue.message}")
    if (
        grounding_result is not None
        and grounding_result.conflicts
        and not any(i.code == "undisclosed_conflict" for i in verification_result.issues)
    ):
        notes.append("conflict_detected: Knowledge base contains unresolved conflicts.")

    suffix = "\n\n[Verification Notice: " + " | ".join(notes) + "]"
    return f"{draft_text}{suffix}", suffix


__all__ = [
    "TurnVerificationResult",
    "VerificationIssue",
    "VerificationSeverity",
    "VerificationStatus",
    "build_self_correction_request",
    "qualify_turn_response",
    "verify_turn_response",
]
