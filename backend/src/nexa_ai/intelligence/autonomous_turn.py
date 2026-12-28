"""Conversational autonomous knowledge-acquisition turn controller."""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from nexa_ai.core.text import sanitize_prompt_text as _sanitize_text
from nexa_ai.inference.contracts import (
    GenerationConfig,
    InferenceMessage,
    InferenceProvider,
    InferenceRequest,
)
from nexa_ai.intelligence.routing import match_explicit_knowledge_instruction
from nexa_ai.knowledge.autonomous_extractor import LlmTextAssistFn, contains_sensitive_personal_data
from nexa_ai.knowledge.autonomous_service import (
    AutonomousKnowledgeService,
    AutonomousProposalSpec,
)
from nexa_ai.knowledge.contracts import thaw_json_value

logger = logging.getLogger("nexa_ai.intelligence.autonomous_turn")

AutonomousTurnIntent = Literal[
    "none",
    "attached_document_review",
    "learn_statement",
    "update_fact",
    "forget_rule",
    "compare_policy",
]

_FORGET_RULE_RE = re.compile(
    r"^\s*(?:please\s+)?forget\s+(?:the\s+)?(?:outdated\s+|stored\s+|fact\s+about\s+)?"
    r"(.+?)(?:\s+rule|\s+policy|\s+fact)?[.!?]*$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class AutonomousTurnOutcome:
    """Compact outcome attached to assistant turn synthesis & metadata."""

    intent: AutonomousTurnIntent
    handled: bool
    proposal: AutonomousProposalSpec | None = None
    archived_rules: tuple[dict[str, str], ...] = ()
    archived_facts: tuple[dict[str, str], ...] = ()
    sensitive_blocked: bool = False
    summary_text: str = ""
    errors: tuple[str, ...] = field(default_factory=tuple)

    def to_message_metadata(self) -> dict[str, Any] | None:
        if (
            not self.handled
            and self.proposal is None
            and not self.archived_rules
            and not self.archived_facts
            and not self.sensitive_blocked
        ):
            return None
        if self.sensitive_blocked:
            return {
                "intent": self.intent,
                "lifecycle_stage": "rejected",
                "summary_text": self.summary_text,
                "action_required": False,
                "sensitive_blocked": True,
            }
        if self.archived_rules or self.archived_facts:
            return {
                "intent": self.intent,
                "lifecycle_stage": "persisted",
                "archived_rules": [
                    f"{r['name']} ({r['slug']}) [{r['id']}]"
                    for r in self.archived_rules[:5]
                ],
                "archived_facts": [
                    f"{af['summary']} [{af['id']}]"
                    for af in self.archived_facts[:5]
                ],
                "summary_text": self.summary_text,
                "action_required": False,
            }
        if self.proposal is None:
            return {
                "intent": self.intent,
                "lifecycle_stage": "awaiting_confirmation",
                "summary_text": self.summary_text,
                "action_required": False,
            }

        cands = dict(thaw_json_value(self.proposal.candidates))
        facts = cands.get("facts", []) or []
        rules = cands.get("rules", []) or []
        conflicts = cands.get("conflicts", []) or []
        ambiguities = cands.get("ambiguities", []) or []
        epistemic_summary = dict(thaw_json_value(self.proposal.epistemic_summary))
        consistency = dict(thaw_json_value(self.proposal.consistency_summary))

        fact_summaries = [
            f"{f.get('subject_slug')} --[{f.get('relation_slug')}]--> "
            f"{f.get('object_slug') or f.get('object_value')} ({f.get('epistemic_status')})"
            for f in facts[:5]
        ]
        rule_summaries = [f"{r.get('name')} ({r.get('epistemic_status')})" for r in rules[:4]]
        conflict_summaries = [
            str(c.get("message") or "")[:200] for c in conflicts[:4] if c.get("message")
        ]
        ambiguity_messages = [
            str(a.get("message") or "")[:200] for a in ambiguities[:3] if a.get("message")
        ]
        injection_warnings = [
            str(w)[:160] for w in (cands.get("prompt_injection_warnings") or [])[:2]
        ]
        action_required = self.proposal.lifecycle_stage in {
            "awaiting_confirmation",
            "conflict_detected",
        }
        return {
            "intent": self.intent,
            "proposal_id": str(self.proposal.id),
            "version": self.proposal.version,
            "source_id": str(self.proposal.source_id) if self.proposal.source_id else None,
            "title": self.proposal.title,
            "original_format": self.proposal.original_format,
            "lifecycle_stage": self.proposal.lifecycle_stage,
            "deduplicated": self.proposal.deduplicated,
            "action_required": action_required,
            "counts": {
                "facts_extracted": len(facts),
                "facts_persisted": len(self.proposal.persisted_fact_ids),
                "rules_identified": len(rules),
                "rules_activated": len(self.proposal.persisted_rule_ids),
                "conflicts": len(conflicts),
                "ambiguities": len(ambiguities),
                "segments": int(cands.get("segments_created") or 0),
            },
            "epistemic_summary": epistemic_summary,
            "fact_summaries": fact_summaries,
            "rule_summaries": rule_summaries,
            "conflict_summaries": conflict_summaries,
            "ambiguity_messages": ambiguity_messages,
            "injection_warnings": injection_warnings,
            "derived_previews": list(consistency.get("derived_previews") or [])[:3],
            "summary_text": self.summary_text[:300],
        }


def classify_autonomous_chat_command(
    user_message: str,
    *,
    has_attached_proposals: bool = False,
    has_attached_sources: bool = False,
) -> AutonomousTurnIntent:
    """Deterministically detect whether a chat turn invokes autonomous knowledge building."""
    return match_explicit_knowledge_instruction(
        user_message,
        has_attached_proposals=has_attached_proposals,
        has_attached_sources=has_attached_sources,
    )


def build_llm_text_assist(inference_provider: InferenceProvider | None) -> LlmTextAssistFn | None:
    """Wrap an active non-mock InferenceProvider into a callback for knowledge extraction."""
    if inference_provider is None or inference_provider.provider_name == "mock":
        return None

    async def _assist(prompt_body: str) -> str | None:
        req = InferenceRequest(
            messages=(InferenceMessage(role="user", content=prompt_body),),
            config=GenerationConfig(
                model=inference_provider.default_model,
                temperature=0.0,
                max_output_tokens=768,
            ),
            timeout_seconds=8.0,
        )
        resp = await inference_provider.generate(req)
        return resp.content

    return _assist


def _build_proposal_summary_text(
    spec: AutonomousProposalSpec,
    *,
    compare_only: bool = False,
) -> str:
    cands = thaw_json_value(spec.candidates)
    facts = cands.get("facts", []) or []
    rules = cands.get("rules", []) or []
    conflicts = cands.get("conflicts", []) or []
    ambiguities = cands.get("ambiguities", []) or []

    if compare_only:
        if conflicts:
            return (
                f"Comparison found {len(conflicts)} conflict(s) with existing knowledge: "
                + "; ".join(str(c.get("message", "")) for c in conflicts[:2])
            )
        return (
            f"Comparison complete for '{spec.title}': {len(facts)} fact candidate(s) and "
            f"{len(rules)} rule candidate(s) checked with zero conflicts."
        )

    if spec.lifecycle_stage == "conflict_detected":
        return (
            f"Detected {len(conflicts)} conflict(s) in '{spec.title}' while preserving existing "
            "knowledge. Choose Keep Existing, Replace Existing, or Keep Both Disputed."
        )
    if spec.lifecycle_stage == "awaiting_confirmation":
        if ambiguities:
            return (
                f"Extracted {len(facts)} fact(s) and {len(rules)} rule(s) from '{spec.title}'; "
                "clarification or confirmation is requested before activation."
            )
        return (
            f"Processed '{spec.title}' ({len(facts)} fact(s), {len(rules)} rule(s)). "
            "Confirm to finalize."
        )
    if spec.deduplicated:
        return f"'{spec.title}' is already indexed cleanly (duplicate upload prevented)."
    return (
        f"Saved knowledge from '{spec.title}': {len(spec.persisted_fact_ids)} structured fact(s) "
        f"and {len(spec.persisted_rule_ids)} active rule(s)."
    )


async def execute_autonomous_chat_step(
    *,
    service: AutonomousKnowledgeService,
    owner_id: uuid.UUID,
    conversation_id: uuid.UUID,
    user_message_id: uuid.UUID,
    user_message: str,
    attached_proposal_ids: Sequence[uuid.UUID] = (),
    inference_provider: InferenceProvider | None = None,
) -> AutonomousTurnOutcome:
    """Execute autonomous acquisition, update, compare, or forget actions cleanly for one turn."""
    intent = classify_autonomous_chat_command(
        user_message,
        has_attached_proposals=bool(attached_proposal_ids),
    )
    if intent == "none":
        return AutonomousTurnOutcome(intent="none", handled=False)

    if intent == "forget_rule":
        m = _FORGET_RULE_RE.match(user_message)
        topic_raw = m.group(1) if m else user_message
        prefer_rules_only = bool(
            re.search(r"\b(?:rule|rules|policy|policies)\b", user_message, re.IGNORECASE)
        )
        terms = [
            t
            for t in re.findall(r"[A-Za-z0-9_-]{3,}", topic_raw)
            if t.lower() not in {"the", "outdated", "stored", "old", "my", "our", "fact", "about"}
        ]
        result = service.archive_knowledge_by_topic(
            actor_user_id=owner_id,
            topic_terms=terms,
            prefer_rules_only=prefer_rules_only,
        )
        archived_rules = result["archived_rules"]
        archived_facts = result["archived_facts"]
        if archived_rules or archived_facts:
            parts: list[str] = []
            if archived_facts:
                fact_names = ", ".join(af["summary"] for af in archived_facts[:5])
                parts.append(f"{len(archived_facts)} matching fact(s): {fact_names}")
            if archived_rules:
                rule_names = ", ".join(r["name"] for r in archived_rules[:5])
                parts.append(f"{len(archived_rules)} matching rule(s): {rule_names}")
            return AutonomousTurnOutcome(
                intent="forget_rule",
                handled=True,
                archived_rules=tuple(archived_rules),
                archived_facts=tuple(archived_facts),
                summary_text=f"Archived {'; '.join(parts)}.",
            )
        return AutonomousTurnOutcome(
            intent="forget_rule",
            handled=True,
            summary_text=(
                "No matching active user facts or rules were found to archive "
                "(system knowledge cannot be removed by users)."
            ),
        )

    if intent == "attached_document_review" and attached_proposal_ids:
        latest_spec = service.get_proposal(
            proposal_id=attached_proposal_ids[0],
            actor_user_id=owner_id,
        )
        return AutonomousTurnOutcome(
            intent="attached_document_review",
            handled=True,
            proposal=latest_spec,
            summary_text=_build_proposal_summary_text(latest_spec),
        )

    if intent == "compare_policy":
        if attached_proposal_ids:
            attached_spec = service.get_proposal(
                proposal_id=attached_proposal_ids[0],
                actor_user_id=owner_id,
            )
            compare_text = attached_spec.raw_excerpt
            compare_spec = await service.ingest_natural_text_async(
                actor_user_id=owner_id,
                content=compare_text or user_message,
                title=f"Comparison: {attached_spec.title}"[:180],
                conversation_id=conversation_id,
                source_message_id=user_message_id,
                compare_only=True,
                auto_persist=False,
                llm_assist=build_llm_text_assist(inference_provider),
            )
        else:
            compare_spec = await service.ingest_natural_text_async(
                actor_user_id=owner_id,
                content=user_message,
                title="Policy Comparison",
                conversation_id=conversation_id,
                source_message_id=user_message_id,
                compare_only=True,
                auto_persist=False,
                llm_assist=build_llm_text_assist(inference_provider),
            )
        return AutonomousTurnOutcome(
            intent="compare_policy",
            handled=True,
            proposal=compare_spec,
            summary_text=_build_proposal_summary_text(compare_spec, compare_only=True),
        )

    if contains_sensitive_personal_data(user_message):
        return AutonomousTurnOutcome(
            intent=intent,
            handled=True,
            sensitive_blocked=True,
            summary_text=(
                "Blocked saving sensitive personal credentials/identifiers automatically. "
                "Please remove secrets, keys, or personal numbers before saving knowledge."
            ),
        )

    explicit_update = intent == "update_fact"
    spec = await service.ingest_natural_text_async(
        actor_user_id=owner_id,
        content=user_message,
        title="Conversational Knowledge Update" if explicit_update else "User-Provided Knowledge",
        input_mode="conversational",
        conversation_id=conversation_id,
        source_message_id=user_message_id,
        compare_only=False,
        auto_persist=True,
        explicit_update_mode=explicit_update,
        epistemic_default="user_confirmed",
        llm_assist=build_llm_text_assist(inference_provider),
    )
    return AutonomousTurnOutcome(
        intent=intent,
        handled=True,
        proposal=spec,
        summary_text=_build_proposal_summary_text(spec),
    )


def apply_autonomous_outcome_to_generation_config(
    config: GenerationConfig,
    outcome: AutonomousTurnOutcome | None,
) -> GenerationConfig:
    """Append compact autonomous-acquisition telemetry into generation instructions."""
    if outcome is None or (not outcome.handled and outcome.proposal is None):
        return config
    meta = outcome.to_message_metadata() or {}
    action_required = bool(meta.get("action_required", False))
    lines = [
        "[Autonomous Knowledge Acquisition Status]",
        f"- Intent: {outcome.intent}",
        f"- LifecycleStage: {meta.get('lifecycle_stage', 'completed')}",
        f"- ActionRequired: {action_required}",
        f"- SensitiveBlocked: {outcome.sensitive_blocked}",
        f"- Summary: {_sanitize_text(outcome.summary_text, max_chars=280)}",
    ]
    for fs in meta.get("fact_summaries", ())[:5]:
        lines.append(f"- PersistedFact: {_sanitize_text(str(fs), max_chars=180)}")
    for rs in meta.get("rule_summaries", ())[:4]:
        lines.append(f"- RuleCandidate: {_sanitize_text(str(rs), max_chars=180)}")
    for af in meta.get("archived_facts", ())[:4]:
        lines.append(f"- ArchivedFact: {_sanitize_text(str(af), max_chars=180)}")
    for ar in meta.get("archived_rules", ())[:4]:
        lines.append(f"- ArchivedRule: {_sanitize_text(str(ar), max_chars=180)}")
    if not action_required and not outcome.sensitive_blocked:
        lines.append(
            "- Instruction: Confirm clearly and concisely to the user that the explicit "
            "knowledge operation succeeded (naming the specific facts/rules saved, updated, "
            "or archived), and explicitly note that user-provided facts are stored as "
            "unverified (user-confirmed) knowledge rather than verified policy. Do NOT say "
            "you cannot save or verify the statement."
        )
    else:
        lines.append(
            "- Instruction: Explain clearly to the user why conflict confirmation, clarification, "
            "or sensitive-data blocking occurred, and never claim conflicting or unconfirmed "
            "rules were activated."
        )
    block = "\n".join(lines)
    existing = (config.system_instruction or "").strip()
    combined = f"{existing}\n\n{block}" if existing else block
    return GenerationConfig(
        model=config.model,
        temperature=config.temperature,
        max_output_tokens=config.max_output_tokens,
        top_p=config.top_p,
        system_instruction=combined,
    )


__all__ = [
    "AutonomousTurnIntent",
    "AutonomousTurnOutcome",
    "apply_autonomous_outcome_to_generation_config",
    "classify_autonomous_chat_command",
    "execute_autonomous_chat_step",
]
