"""Unit tests for deterministic unified intent understanding and query routing."""

from __future__ import annotations

from nexa_ai.inference.contracts import GenerationConfig
from nexa_ai.intelligence.routing import (
    build_unified_assistant_snapshot,
    classify_turn_intent,
)


def test_classify_turn_intent_routes_all_categories() -> None:
    assert classify_turn_intent("hello!").intent == "general_chat"
    assert classify_turn_intent("thanks").use_knowledge is False

    clarification = classify_turn_intent("help")
    assert clarification.intent == "clarification"
    assert clarification.use_knowledge is False
    assert clarification.clarification_hint is not None

    rule = classify_turn_intent("Which departments exceed 20 employees under our policy rules?")
    assert rule.intent == "rule_reasoning"
    assert rule.use_knowledge is True
    assert rule.use_reasoning is True
    assert "knowledge.run_inference" in rule.planned_tool_names

    req_rule = classify_turn_intent("Does Zorvan meet the 75% attendance requirement?")
    assert req_rule.intent == "rule_reasoning"
    assert req_rule.use_reasoning is True

    rel = classify_turn_intent("How is Engineering connected or related to Finance?")
    assert rel.intent == "relationship_query"
    assert "knowledge.query_graph" in rel.planned_tool_names

    doc = classify_turn_intent("Check the uploaded Company Handbook document excerpt.")
    assert doc.intent == "document_query"
    assert "knowledge.retrieve_documents" in doc.planned_tool_names

    tool = classify_turn_intent("Inspect and search Engineering")
    assert tool.intent == "tool_task"
    assert tool.use_tools is True

    fact = classify_turn_intent("How many staff work in Engineering?")
    assert fact.intent == "fact_lookup"
    assert fact.use_knowledge is True

    general_kb = classify_turn_intent("Architecture overview of clean modular monolith services")
    assert general_kb.intent == "knowledge_query"
    assert general_kb.use_knowledge is True

    # Explicit conversational acquisition / update / forget must route to knowledge_acquisition
    for explicit_cmd in (
        "Remember that Zorvan has 68% attendance.",
        "Remember: Zorvan belongs to Section Q.",
        "Save that Room 101 capacity is 60.",
        "Update Zorvan's attendance to 80%.",
        "Forget Zorvan's attendance.",
    ):
        acq_route = classify_turn_intent(explicit_cmd)
        assert acq_route.intent == "knowledge_acquisition", explicit_cmd
        assert acq_route.use_knowledge is False

    # Casual factual statement must NOT auto-route to knowledge_acquisition
    casual_route = classify_turn_intent("Zorvan has 68% attendance.")
    assert casual_route.intent != "knowledge_acquisition"

    # Explicit conditional policy rule definitions (with or without 'Remember') route to acquisition
    for rule_def in (
        (
            "If attendance is below 75%, the student is not eligible for the examination. "
            "If attendance is 75% or above, the student is eligible."
        ),
        (
            "If a student's attendance is below 75%, they are ineligible for the examination. "
            "If attendance is 75% or above, they are eligible."
        ),
        "If attendance is low, they are ineligible.",
    ):
        r_route = classify_turn_intent(rule_def)
        assert r_route.intent == "knowledge_acquisition", rule_def

    # Conditional questions or specific scenario evaluations stay in rule_reasoning
    for non_acq_if in (
        "If attendance is below 75%, is the student eligible?",
        "If Zorvan has 68% attendance, check his eligibility.",
        "If attendance is below 75% then check whether the student is eligible.",
        "If attendance is below 75%, what makes them eligible",
        "If Zorvan's attendance is below 75%, he would be ineligible.",
        "Remember that if attendance is below 75%, check eligibility.",
    ):
        q_route = classify_turn_intent(non_acq_if)
        assert q_route.intent != "knowledge_acquisition", non_acq_if

    # Personal preferences/context and questions must stay outside domain knowledge_acquisition
    for non_kb in (
        "Remember that I prefer bullet summaries.",
        "Remember that my timezone is UTC.",
        "Remember that my project is Alpha.",
        "Remember when Zorvan was absent?",
        "Help me understand this policy.",
        "Read this document.",
        "Update me on how to deploy.",
        "Set the tone to formal.",
        "Change the return type to int.",
        "Update the button label to Submit.",
        "Set the timeout to 30 seconds.",
        "Update my preference to dark mode.",
    ):
        assert classify_turn_intent(non_kb, has_attached_sources=True).intent != (
            "knowledge_acquisition"
        ), non_kb


def test_build_unified_assistant_snapshot_respects_route_and_budget() -> None:
    route = classify_turn_intent("Evaluate department threshold rules for Engineering")
    snapshot = build_unified_assistant_snapshot(
        route,
        base_config=GenerationConfig(model="nexa-mock-v1"),
    )
    assert snapshot.agent_slug == "nexa-unified"
    assert snapshot.metadata["knowledge"]["enabled"] is True
    assert snapshot.metadata["tools"]["enabled"] is True
    assert "knowledge.run_inference" in snapshot.metadata["tools"]["allowed_tools"]

    meta = route.to_metadata()
    assert meta["intent"] == "rule_reasoning"
    assert meta["knowledge_enabled"] is True
    assert meta["tools_enabled"] is True


def test_planned_tool_calls_respect_allowed_tools_for_all_unified_intents() -> None:
    from nexa_ai.intelligence.tool_integration import (
        _build_planned_calls,
        resolve_agent_tool_policy,
    )

    prompts = [
        "How many engineers are in Engineering?",
        "Show the uploaded onboarding document section",
        "How is Engineering connected to Finance?",
        "Evaluate department threshold rules",
        "Search and verify Engineering",
    ]
    for prompt in prompts:
        route = classify_turn_intent(prompt)
        snapshot = build_unified_assistant_snapshot(
            route,
            base_config=GenerationConfig(model="nexa-mock-v1"),
        )
        policy = resolve_agent_tool_policy(snapshot)
        assert policy.enabled is True
        assert policy.allowed_tools is not None
        planned = _build_planned_calls(
            policy,
            user_message=prompt,
            recent_user_messages=(),
            include_system=True,
        )
        assert planned, f"Expected planned calls for {route.intent}"
        for call in planned:
            assert call.tool_name in policy.allowed_tools, (
                f"Disallowed tool {call.tool_name!r} scheduled for intent {route.intent!r}"
            )
