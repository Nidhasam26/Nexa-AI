"""Deterministic intent understanding and query routing for unified NEXA-AI turns.

Routes each user turn cleanly without external classifier dependencies:
  - ``clarification``: vague / underspecified queries asking for help without a topic
  - ``general_chat``: greetings, thanks, or conversational pleasantries
  - ``rule_reasoning``: classification, threshold, policy, or deterministic inference queries
  - ``relationship_query``: graph, connection, dependency, or entity-relation queries
  - ``document_query``: document, source, section, excerpt, or uploaded-file queries
  - ``tool_task``: explicit inspect/list/search/audit/verify requests
  - ``fact_lookup``: targeted attribute or numeric lookup questions
  - ``knowledge_query``: general domain questions grounded against stored knowledge
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal

from nexa_ai.agents.contracts import AgentExecutionSnapshot
from nexa_ai.inference.contracts import GenerationConfig
from nexa_ai.intelligence.cognitive import (
    CognitiveTaskDomain,
    CognitiveUnderstanding,
    analyze_turn_cognition,
    has_computational_signal,
)
from nexa_ai.intelligence.grounding import extract_perception_terms

TurnIntentKind = Literal[
    "clarification",
    "general_chat",
    "rule_reasoning",
    "relationship_query",
    "document_query",
    "tool_task",
    "fact_lookup",
    "knowledge_query",
]

UNIFIED_NEXA_ASSISTANT_ID: Final[uuid.UUID] = uuid.uuid5(
    uuid.NAMESPACE_DNS,
    "unified-assistant.nexa-ai.internal",
)
UNIFIED_NEXA_ASSISTANT_SLUG: Final[str] = "nexa-unified"
UNIFIED_NEXA_ASSISTANT_NAME: Final[str] = "Nexa-AI Assistant"

_GREETING_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^\s*(hi|hello|hey|good\s+(morning|afternoon|evening)|thanks|thank\s+you|thx|bye|goodbye|ok|okay|cool|great|how\s+are\s+you)[!.,?\s]*$",
    re.IGNORECASE,
)

_VAGUE_CLARIFICATION_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^\s*(help|help\s+me|what\??|why\??|explain|more|continue|it\s+failed|fix\s+it|check\s+it|test|anything)[!.,?\s]*$",
    re.IGNORECASE,
)

_RULE_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "rule",
        "rules",
        "policy",
        "policies",
        "classify",
        "classification",
        "classified",
        "derive",
        "derived",
        "inference",
        "infer",
        "flag",
        "flags",
        "flagged",
        "exceed",
        "exceeds",
        "threshold",
        "eligible",
        "compliant",
        "compliance",
        "evaluate",
    }
)

_RELATION_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "relation",
        "relations",
        "relationship",
        "relationships",
        "connected",
        "connection",
        "link",
        "links",
        "linked",
        "between",
        "depends",
        "dependency",
        "reports",
        "belongs",
        "graph",
        "path",
        "related",
    }
)

_DOCUMENT_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "document",
        "documents",
        "doc",
        "docs",
        "source",
        "sources",
        "handbook",
        "manual",
        "report",
        "section",
        "excerpt",
        "markdown",
        "csv",
        "uploaded",
        "file",
    }
)

_TOOL_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "search",
        "find",
        "list",
        "lookup",
        "inspect",
        "audit",
        "verify",
        "run",
        "check",
    }
)

_FACT_QUERY_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\b(how\s+many|how\s+much|count|number\s+of|what\s+is|who\s+is|which|when\s+did|where\s+is)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class TurnIntentRoute:
    """Deterministic routing decision for a single unified NEXA-AI turn."""

    intent: TurnIntentKind
    confidence: Literal["high", "medium"]
    use_knowledge: bool
    use_reasoning: bool
    use_tools: bool
    planned_tool_names: tuple[str, ...] = ()
    clarification_hint: str | None = None
    cognitive: CognitiveUnderstanding | None = None

    def to_metadata(self) -> dict[str, Any]:
        """Serialize into a compact scalar dict stored on assistant message metadata."""
        return {
            "intent": self.intent,
            "confidence": self.confidence,
            "knowledge_enabled": self.use_knowledge,
            "reasoning_enabled": self.use_reasoning,
            "tools_enabled": self.use_tools,
        }


def classify_turn_intent(
    user_message: str,
    recent_user_messages: Sequence[str] = (),
    *,
    has_attached_sources: bool = False,
) -> TurnIntentRoute:
    """Deterministically classify the turn intent and select required intelligence layers."""
    stripped = user_message.strip()
    if not stripped:
        clarification_text = (
            "The user prompt is empty. Politely ask what topic, document, "
            "or question they would like help with."
        )
        return TurnIntentRoute(
            intent="clarification",
            confidence="high",
            use_knowledge=False,
            use_reasoning=False,
            use_tools=False,
            clarification_hint=clarification_text,
            cognitive=analyze_turn_cognition(
                stripped,
                recent_user_messages=recent_user_messages,
                base_domain="clarification_needed",
                confidence="high",
                ambiguous=True,
                ambiguity_reason="empty_prompt",
                clarification_hint=clarification_text,
            ),
        )

    if _GREETING_PATTERN.match(stripped):
        return TurnIntentRoute(
            intent="general_chat",
            confidence="high",
            use_knowledge=False,
            use_reasoning=False,
            use_tools=False,
            cognitive=analyze_turn_cognition(
                stripped,
                recent_user_messages=recent_user_messages,
                base_domain="general_conversation",
                confidence="high",
            ),
        )

    tokens = {tok.lower() for tok in re.findall(r"[A-Za-z0-9_-]+", stripped)}
    current_terms = extract_perception_terms(stripped)
    prior_terms = (
        extract_perception_terms(" ".join(recent_user_messages[-2:]))
        if recent_user_messages
        else ()
    )
    has_substantive_context = bool(prior_terms) or has_attached_sources
    terms = extract_perception_terms(stripped, recent_user_messages=recent_user_messages)

    if _VAGUE_CLARIFICATION_PATTERN.match(stripped) and not has_substantive_context:
        clarification_text = (
            "The user's request is too brief or ambiguous to retrieve specific "
            "knowledge reliably. Ask a clear, helpful clarifying question inviting "
            "them to specify the entity, rule, or topic."
        )
        return TurnIntentRoute(
            intent="clarification",
            confidence="high",
            use_knowledge=False,
            use_reasoning=False,
            use_tools=False,
            clarification_hint=clarification_text,
            cognitive=analyze_turn_cognition(
                stripped,
                recent_user_messages=recent_user_messages,
                base_domain="clarification_needed",
                confidence="high",
                ambiguous=True,
                ambiguity_reason="underspecified_prompt",
                clarification_hint=clarification_text,
            ),
        )

    has_rule = bool(tokens & _RULE_KEYWORDS)
    has_relation = bool(tokens & _RELATION_KEYWORDS)
    has_document = bool(tokens & _DOCUMENT_KEYWORDS) or has_attached_sources
    has_tool = bool(tokens & _TOOL_KEYWORDS)
    has_fact = bool(
        _FACT_QUERY_PATTERN.search(stripped) and (current_terms or has_substantive_context)
    )
    has_math_expr = bool(re.search(r"\d+(?:\.\d+)?\s*[+\-*/^%]\s*\d+", stripped))
    has_code_block = "```" in stripped
    has_inline_doc = "[Attached Document:" in stripped

    all_signal_keywords = _RULE_KEYWORDS | _RELATION_KEYWORDS | _DOCUMENT_KEYWORDS | _TOOL_KEYWORDS
    if (
        not current_terms
        and not has_substantive_context
        and not (tokens & all_signal_keywords)
        and not has_computational_signal(stripped)
        and not has_code_block
        and not has_inline_doc
    ):
        clarification_text = (
            "The user's request lacks concrete entities, documents, or rule topics "
            "to query reliably. Ask a polite clarifying question asking which entity, "
            "document, or rule they want to check."
        )
        return TurnIntentRoute(
            intent="clarification",
            confidence="medium",
            use_knowledge=False,
            use_reasoning=False,
            use_tools=False,
            clarification_hint=clarification_text,
            cognitive=analyze_turn_cognition(
                stripped,
                recent_user_messages=recent_user_messages,
                base_domain="clarification_needed",
                confidence="medium",
                ambiguous=True,
                ambiguity_reason="no_concrete_topic",
                clarification_hint=clarification_text,
            ),
        )

    def _finish_route(
        *,
        intent: TurnIntentKind,
        confidence: Literal["high", "medium"],
        use_knowledge: bool,
        use_reasoning: bool,
        use_tools: bool,
        planned_tool_names: tuple[str, ...] = (),
        base_domain: CognitiveTaskDomain = "hybrid_knowledge",
    ) -> TurnIntentRoute:
        cognitive = analyze_turn_cognition(
            stripped,
            recent_user_messages=recent_user_messages,
            base_domain=base_domain,
            confidence=confidence,
        )
        return TurnIntentRoute(
            intent=intent,
            confidence=confidence,
            use_knowledge=use_knowledge,
            use_reasoning=use_reasoning,
            use_tools=use_tools,
            planned_tool_names=planned_tool_names,
            cognitive=cognitive,
        )

    def _compose_tools(
        *primary_order: str,
        include_fallback_lookup: bool = False,
    ) -> tuple[str, ...]:
        ordered: list[str] = []
        if has_math_expr:
            ordered.append("math.evaluate_expression")
        if has_code_block and "code.analyze_snippet" not in ordered:
            ordered.append("code.analyze_snippet")
        if has_inline_doc and "document.analyze_text" not in ordered:
            ordered.append("document.analyze_text")
        if "knowledge.search_entities" not in ordered:
            ordered.append("knowledge.search_entities")
        for tool in primary_order:
            if tool not in ordered:
                ordered.append(tool)
        if has_rule and "knowledge.run_inference" not in ordered:
            ordered.append("knowledge.run_inference")
        if has_relation and "knowledge.query_graph" not in ordered:
            ordered.append("knowledge.query_graph")
        if has_document and "knowledge.retrieve_documents" not in ordered:
            ordered.append("knowledge.retrieve_documents")
        if (has_fact or include_fallback_lookup) and "knowledge.lookup_record" not in ordered:
            ordered.append("knowledge.lookup_record")
        return tuple(ordered[:3])

    if has_rule:
        return _finish_route(
            intent="rule_reasoning",
            confidence="high",
            use_knowledge=True,
            use_reasoning=True,
            use_tools=True,
            planned_tool_names=_compose_tools("knowledge.run_inference"),
            base_domain="rule_inference",
        )

    if has_relation:
        return _finish_route(
            intent="relationship_query",
            confidence="high",
            use_knowledge=True,
            use_reasoning=True,
            use_tools=True,
            planned_tool_names=_compose_tools(
                "knowledge.query_graph",
                include_fallback_lookup=True,
            ),
            base_domain="graph_exploration",
        )

    if has_document:
        return _finish_route(
            intent="document_query",
            confidence="high",
            use_knowledge=True,
            use_reasoning=True,
            use_tools=True,
            planned_tool_names=_compose_tools(
                "knowledge.retrieve_documents",
                include_fallback_lookup=True,
            ),
            base_domain="document_analysis",
        )

    if has_tool:
        return _finish_route(
            intent="tool_task",
            confidence="high" if terms else "medium",
            use_knowledge=True,
            use_reasoning=True,
            use_tools=True,
            planned_tool_names=_compose_tools("knowledge.run_inference"),
            base_domain="hybrid_knowledge",
        )

    if has_fact:
        return _finish_route(
            intent="fact_lookup",
            confidence="high",
            use_knowledge=True,
            use_reasoning=True,
            use_tools=True,
            planned_tool_names=_compose_tools("knowledge.lookup_record"),
            base_domain="factual_lookup",
        )

    if "[Attached Document:" in stripped:
        return _finish_route(
            intent="document_query",
            confidence="high",
            use_knowledge=bool(terms),
            use_reasoning=bool(terms),
            use_tools=True,
            planned_tool_names=(
                ("document.analyze_text",) + _compose_tools("knowledge.retrieve_documents")[:2]
                if terms
                else ("document.analyze_text",)
            ),
            base_domain="document_analysis",
        )

    if "```" in stripped:
        return _finish_route(
            intent="knowledge_query",
            confidence="high",
            use_knowledge=bool(terms),
            use_reasoning=bool(terms),
            use_tools=True,
            planned_tool_names=(
                ("code.analyze_snippet", "knowledge.search_entities")
                if terms
                else ("code.analyze_snippet",)
            ),
            base_domain="coding_assistance",
        )

    if has_computational_signal(stripped):
        has_inline_math = bool(re.search(r"\d+(?:\.\d+)?\s*[+\-*/^%]\s*\d+", stripped))
        math_tools_list: list[str] = ["math.evaluate_expression"] if has_inline_math else []
        if terms or has_substantive_context:
            for candidate_tool in _compose_tools("knowledge.lookup_record"):
                if candidate_tool not in math_tools_list:
                    math_tools_list.append(candidate_tool)
        math_tools = tuple(math_tools_list[:3])
        return _finish_route(
            intent="knowledge_query",
            confidence="high",
            use_knowledge=bool(terms or has_substantive_context),
            use_reasoning=bool(terms or has_substantive_context),
            use_tools=bool(math_tools),
            planned_tool_names=math_tools,
            base_domain="math_calculation",
        )

    if terms or len(stripped) >= 12:
        return _finish_route(
            intent="knowledge_query",
            confidence="medium",
            use_knowledge=True,
            use_reasoning=True,
            use_tools=False,
            base_domain="hybrid_knowledge",
        )

    return _finish_route(
        intent="general_chat",
        confidence="medium",
        use_knowledge=False,
        use_reasoning=False,
        use_tools=False,
        base_domain="general_conversation",
    )


def build_unified_assistant_snapshot(
    route: TurnIntentRoute,
    *,
    base_config: GenerationConfig,
) -> AgentExecutionSnapshot:
    """Synthesize an internal execution snapshot for the unified NEXA-AI assistant."""
    instruction_lines = [
        "You are NEXA-AI, a unified, knowledge-based intelligent assistant.",
        (
            "Always distinguish verified stored facts, deterministically derived rule "
            "conclusions (citing the rule slug and supporting facts), retrieved document "
            "excerpts, conflicting or disputed facts, and general explanations."
        ),
        (
            "Never fabricate facts, citations, rule derivations, or tool executions; "
            "when stored knowledge does not cover the question or contains conflicts, "
            "state that honestly and clearly."
        ),
    ]
    if route.clarification_hint:
        instruction_lines.append(route.clarification_hint)

    merged_instruction = "\n".join(instruction_lines)
    if base_config.system_instruction:
        merged_instruction = f"{base_config.system_instruction}\n\n{merged_instruction}"

    config = GenerationConfig(
        model=base_config.model,
        system_instruction=merged_instruction,
        temperature=base_config.temperature,
        max_output_tokens=base_config.max_output_tokens,
        top_p=base_config.top_p,
    )

    tools_meta: dict[str, Any] = {
        "enabled": route.use_tools,
        "auto_knowledge_tools": route.use_tools,
    }
    if route.planned_tool_names:
        tools_meta["allowed_tools"] = list(route.planned_tool_names)

    include_system = route.cognitive.include_system_scope if route.cognitive is not None else True
    deep_graph = route.intent == "relationship_query" or (
        route.cognitive is not None
        and route.cognitive.primary_domain in {"comparative_analysis", "multi_step_planning"}
    )

    return AgentExecutionSnapshot(
        agent_id=UNIFIED_NEXA_ASSISTANT_ID,
        agent_slug=UNIFIED_NEXA_ASSISTANT_SLUG,
        agent_name=UNIFIED_NEXA_ASSISTANT_NAME,
        agent_scope="system",
        agent_version=1,
        generation_config=config,
        metadata={
            "unified_assistant": True,
            "intent": route.intent,
            "knowledge": {
                "enabled": route.use_knowledge,
                "include_system": include_system,
                "enable_rule_inference": route.use_reasoning,
                "enable_semantic_search": True,
                "max_graph_depth": 2 if deep_graph else 1,
            },
            "tools": tools_meta,
        },
        resolved_at=datetime.now(tz=UTC),
    )
