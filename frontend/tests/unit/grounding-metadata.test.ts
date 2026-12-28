import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  buildAgentMetadataWithKnowledgeGrounding,
  buildGenuineActivitySteps,
  extractCognitivePlan,
  extractExecutionTrace,
  extractIntentRoute,
  extractKnowledgeGrounding,
  extractMemoryProposal,
  extractMemoryUsage,
  extractResearchSummary,
  extractToolExecutions,
  extractVerificationSummary,
  formatFriendlyIntentLabel,
  formatFriendlyToolName,
  formatSemanticAvailability,
  formatTerminationReason,
  getGroundingSummaryBadge,
  parseActivatedRuleRef,
  readAgentKnowledgeGroundingEnabled,
  sanitizeDisplayString,
  summarizeKnowledgeClassification,
} from "../../src/lib/groundingMetadata.ts";
import { isAllowedApiNamespace } from "../../src/lib/proxyHelpers.ts";
import type { Message } from "../../src/types/chat";

function makeAssistantMessage(metadata: Record<string, unknown>): Message {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    conversation_id: "00000000-0000-0000-0000-000000000010",
    sender_user_id: null,
    role: "assistant",
    content: "Assistant reply.",
    sequence_number: 2,
    metadata,
    created_at: "2026-12-14T10:00:00Z",
    updated_at: "2026-12-14T10:00:00Z",
  };
}

describe("Knowledge grounding metadata extraction & formatting", () => {
  it("extracts valid compact grounding metadata accurately", () => {
    const msg = makeAssistantMessage({
      provider: "mock",
      model: "nexa-mock-v1",
      knowledge_grounding: {
        enabled: true,
        status: "grounded",
        reasoning_complete: true,
        reasoning_truncated: false,
        termination_reason: "fixpoint",
        graph_truncated: false,
        semantic_available: true,
        counts: {
          verified_facts: 2,
          unverified_facts: 1,
          derived_facts: 3,
          emitted_flags: 1,
          conflicts: 0,
          semantic_hits: 2,
        },
        fact_ids: ["fact-1", "fact-2", "fact-1"],
        source_ids: ["src-1", "src-2"],
        rule_refs: ["risk-policy@v1", "escalation@v2"],
        flag_codes: ["audit-required"],
      },
    });

    const parsed = extractKnowledgeGrounding(msg);
    assert.ok(parsed);
    assert.equal(parsed.enabled, true);
    assert.equal(parsed.status, "grounded");
    assert.equal(parsed.reasoning_complete, true);
    assert.equal(parsed.reasoning_truncated, false);
    assert.equal(parsed.graph_truncated, false);
    assert.equal(parsed.semantic_available, true);
    assert.equal(parsed.semantic_degraded_reason, undefined);
    assert.deepEqual(parsed.counts, {
      verified_facts: 2,
      unverified_facts: 1,
      derived_facts: 3,
      emitted_flags: 1,
      conflicts: 0,
      semantic_hits: 2,
    });
    assert.deepEqual(parsed.fact_ids, ["fact-1", "fact-2"]);
    assert.deepEqual(parsed.source_ids, ["src-1", "src-2"]);
    assert.deepEqual(parsed.rule_refs, ["risk-policy@v1", "escalation@v2"]);
    assert.deepEqual(parsed.flag_codes, ["audit-required"]);

    const badge = getGroundingSummaryBadge(parsed);
    assert.deepEqual(badge, {
      variant: "grounded",
      label: "Knowledge grounded",
      isIncomplete: false,
    });
    assert.equal(
      formatTerminationReason(parsed.termination_reason),
      "Completed (fixpoint reached)"
    );
    assert.equal(formatSemanticAvailability(parsed), "Available");
  });

  it("returns null for user messages, missing metadata, disabled grounding, or malformed shapes", () => {
    const validRaw = {
      enabled: true,
      status: "grounded",
      reasoning_complete: true,
      reasoning_truncated: false,
      termination_reason: "fixpoint",
      graph_truncated: false,
      semantic_available: false,
      counts: {
        verified_facts: 1,
        unverified_facts: 0,
        derived_facts: 0,
        emitted_flags: 0,
        conflicts: 0,
        semantic_hits: 0,
      },
    };

    // Non-assistant role must always return null.
    assert.equal(
      extractKnowledgeGrounding({
        role: "user",
        metadata: { knowledge_grounding: validRaw },
      }),
      null
    );

    // Missing or non-object knowledge_grounding.
    assert.equal(extractKnowledgeGrounding(makeAssistantMessage({})), null);
    assert.equal(
      extractKnowledgeGrounding(
        makeAssistantMessage({ knowledge_grounding: null })
      ),
      null
    );
    assert.equal(
      extractKnowledgeGrounding(
        makeAssistantMessage({ knowledge_grounding: [] })
      ),
      null
    );

    // Disabled or non-boolean enabled.
    assert.equal(
      extractKnowledgeGrounding(
        makeAssistantMessage({
          knowledge_grounding: { ...validRaw, enabled: false },
        })
      ),
      null
    );
    assert.equal(
      extractKnowledgeGrounding(
        makeAssistantMessage({
          knowledge_grounding: { ...validRaw, enabled: "true" },
        })
      ),
      null
    );

    // Invalid status or missing counts.
    assert.equal(
      extractKnowledgeGrounding(
        makeAssistantMessage({
          knowledge_grounding: { ...validRaw, status: "disabled" },
        })
      ),
      null
    );
    assert.equal(
      extractKnowledgeGrounding(
        makeAssistantMessage({
          knowledge_grounding: { ...validRaw, status: "invented_status" },
        })
      ),
      null
    );
    assert.equal(
      extractKnowledgeGrounding(
        makeAssistantMessage({
          knowledge_grounding: { ...validRaw, counts: "bad" },
        })
      ),
      null
    );
  });

  it("handles empty, degraded, incomplete/truncated states and semantic degradation reasons", () => {
    const emptyMsg = makeAssistantMessage({
      knowledge_grounding: {
        enabled: true,
        status: "empty",
        reasoning_complete: true,
        reasoning_truncated: false,
        termination_reason: "fixpoint",
        graph_truncated: false,
        semantic_available: false,
        semantic_degraded_reason: "not_configured",
        counts: {},
      },
    });
    const emptyParsed = extractKnowledgeGrounding(emptyMsg);
    assert.ok(emptyParsed);
    assert.deepEqual(getGroundingSummaryBadge(emptyParsed), {
      variant: "empty",
      label: "No KB match",
      isIncomplete: false,
    });
    assert.equal(formatSemanticAvailability(emptyParsed), "Not configured");

    const truncatedMsg = makeAssistantMessage({
      knowledge_grounding: {
        enabled: true,
        status: "grounded",
        reasoning_complete: false,
        reasoning_truncated: true,
        termination_reason: "max_rule_evaluations",
        graph_truncated: true,
        semantic_available: false,
        semantic_degraded_reason: "unavailable",
        counts: { verified_facts: 1 },
      },
    });
    const truncParsed = extractKnowledgeGrounding(truncatedMsg);
    assert.ok(truncParsed);
    assert.deepEqual(getGroundingSummaryBadge(truncParsed), {
      variant: "incomplete",
      label: "Partial grounding",
      isIncomplete: true,
    });
    assert.equal(
      formatTerminationReason(truncParsed.termination_reason),
      "Stopped at rule evaluation limit"
    );
    assert.equal(
      formatSemanticAvailability(truncParsed),
      "Unavailable (degraded)"
    );

    const degradedMsg = makeAssistantMessage({
      knowledge_grounding: {
        enabled: true,
        status: "degraded",
        reasoning_complete: false,
        reasoning_truncated: true,
        termination_reason: "error",
        graph_truncated: false,
        semantic_available: false,
        counts: {},
      },
    });
    const degradedParsed = extractKnowledgeGrounding(degradedMsg);
    assert.ok(degradedParsed);
    assert.deepEqual(getGroundingSummaryBadge(degradedParsed), {
      variant: "degraded",
      label: "Grounding degraded",
      isIncomplete: true,
    });
  });

  it("coerces invalid counts, bounds arrays, ignores internal AST/trace fields, and sanitizes strings", () => {
    const oversizedFactIds = Array.from({ length: 40 }, (_, i) => `fact-${i}`);
    const msg = makeAssistantMessage({
      knowledge_grounding: {
        enabled: true,
        status: "grounded",
        reasoning_complete: "yes", // non-bool -> safely defaults to false
        reasoning_truncated: false,
        termination_reason: "  max_iterations\n\t\x00 ",
        graph_truncated: false,
        semantic_available: false,
        semantic_degraded_reason: "secret_internal_reason",
        counts: {
          verified_facts: -5,
          unverified_facts: Number.NaN,
          derived_facts: 2.7,
          emitted_flags: true,
          conflicts: Number.POSITIVE_INFINITY,
          semantic_hits: 3,
        },
        fact_ids: oversizedFactIds,
        source_ids: ["src-a", 123, null, "   ", "src-b\x00\n"],
        rule_refs: "not-an-array",
        flag_codes: ["flag\x07-one"],
        // Unexpected internal fields that must never appear in extracted output:
        condition_ast: { node_type: "fact_pattern" },
        trace: { steps: [{ rule: "secret" }] },
        internal_debug: "do-not-expose",
      },
    });

    const parsed = extractKnowledgeGrounding(msg);
    assert.ok(parsed);
    assert.equal(parsed.reasoning_complete, false);
    assert.equal(parsed.termination_reason, "max_iterations");
    assert.equal(parsed.semantic_degraded_reason, undefined);
    assert.deepEqual(parsed.counts, {
      verified_facts: 0,
      unverified_facts: 0,
      derived_facts: 0,
      emitted_flags: 0,
      conflicts: 0,
      semantic_hits: 3,
    });
    assert.equal(parsed.fact_ids.length, 25);
    assert.deepEqual(parsed.source_ids, ["src-a", "src-b"]);
    assert.deepEqual(parsed.rule_refs, []);
    assert.deepEqual(parsed.flag_codes, ["flag -one"]);

    const keys = Object.keys(parsed);
    assert.equal(keys.includes("condition_ast"), false);
    assert.equal(keys.includes("trace"), false);
    assert.equal(keys.includes("internal_debug"), false);

    // String sanitizer strips control characters and caps length cleanly.
    assert.equal(sanitizeDisplayString("\x00\x1f  hello\n\tworld  "), "hello world");
    assert.equal(sanitizeDisplayString("   \n\t  "), null);
    const longStr = sanitizeDisplayString("a".repeat(300), 20);
    assert.ok(longStr && longStr.length <= 20 && longStr.endsWith("..."));
  });

  it("validates optional rich display items, enforces verified status separation, deduplicates IDs, and handles boundary cases", () => {
    // Non-assistant roles (system/tool) and missing/null/array counts return null.
    const baseRaw = {
      enabled: true,
      status: "grounded",
      reasoning_complete: true,
      reasoning_truncated: false,
      termination_reason: "fixpoint",
      graph_truncated: false,
      semantic_available: true,
      counts: {},
    };
    assert.equal(
      extractKnowledgeGrounding({
        role: "system",
        metadata: { knowledge_grounding: baseRaw },
      }),
      null
    );
    assert.equal(
      extractKnowledgeGrounding({
        role: "tool",
        metadata: { knowledge_grounding: baseRaw },
      }),
      null
    );
    assert.equal(
      extractKnowledgeGrounding(
        makeAssistantMessage({
          knowledge_grounding: { ...baseRaw, counts: null },
        })
      ),
      null
    );
    assert.equal(
      extractKnowledgeGrounding(
        makeAssistantMessage({
          knowledge_grounding: { ...baseRaw, counts: [] },
        })
      ),
      null
    );

    // Rich optional items: verified_facts strictly filters out unverified/disputed items
    // and deduplicates by id; unit floats outside [0, 1] are omitted.
    const richMsg = makeAssistantMessage({
      knowledge_grounding: {
        ...baseRaw,
        verified_facts: [
          {
            id: "f-1",
            statement: "Service A has high risk",
            verification_status: "verified",
            confidence: 0.95,
            source_ids: ["s-1"],
          },
          {
            id: "f-1",
            statement: "Duplicate ID must be dropped",
            verification_status: "verified",
          },
          {
            id: "f-sneaky",
            statement: "Unverified item in verified_facts must be dropped",
            verification_status: "unverified",
          },
        ],
        unverified_facts: [
          {
            id: "f-2",
            statement: "Service A owner is payments",
            verification_status: "disputed",
            confidence: 1.5, // out of [0, 1] -> dropped
          },
          {
            id: "f-ver-wrong",
            statement: "Verified item in unverified_facts must be dropped",
            verification_status: "verified",
          },
        ],
        derived_facts: [
          {
            statement: "Service A requires audit",
            rule_ref: "audit-rule@v1",
            confidence: -0.2, // out of [0, 1] -> dropped
            polarity: "affirmed",
          },
          { bad: true },
        ],
        emitted_flags: [
          {
            flag_code: "audit-hold",
            severity: "warning",
            message: "Audit hold active",
            rule_ref: "audit-rule@v1",
          },
        ],
        conflicts: [
          {
            conflict_type: "polarity_conflict",
            resolution: "marked_disputed",
            summary: "Opposite polarity derived",
          },
        ],
        sources: [
          { id: "s-1", title: "Runbook", source_type: "manual", score: 0.88 },
          { id: "s-1", title: "Duplicate Source" },
        ],
      },
    });

    const parsed = extractKnowledgeGrounding(richMsg);
    assert.ok(parsed);
    assert.equal(parsed.verified_facts?.length, 1);
    assert.equal(parsed.verified_facts?.[0].id, "f-1");
    assert.equal(parsed.verified_facts?.[0].confidence, 0.95);
    assert.equal(parsed.unverified_facts?.length, 1);
    assert.equal(parsed.unverified_facts?.[0].id, "f-2");
    assert.equal(parsed.unverified_facts?.[0].confidence, undefined);
    assert.equal(parsed.derived_facts?.length, 1);
    assert.equal(parsed.derived_facts?.[0].confidence, undefined);
    assert.equal(parsed.emitted_flags?.length, 1);
    assert.equal(parsed.conflicts?.length, 1);
    assert.equal(parsed.sources?.length, 1);

    // Fallback formatting & badge precedence (empty + graph_truncated -> incomplete).
    assert.equal(formatTerminationReason(""), "Status unknown");
    assert.equal(formatTerminationReason("custom_stop_code"), "custom stop code");
    const emptyTrunc = extractKnowledgeGrounding(
      makeAssistantMessage({
        knowledge_grounding: {
          ...baseRaw,
          status: "empty",
          graph_truncated: true,
        },
      })
    );
    assert.ok(emptyTrunc);
    assert.deepEqual(getGroundingSummaryBadge(emptyTrunc), {
      variant: "incomplete",
      label: "Partial grounding",
      isIncomplete: true,
    });
  });

  it("reads and updates agent.metadata.knowledge.enabled while preserving unrelated metadata", () => {
    assert.equal(isAllowedApiNamespace("knowledge"), true);
    assert.equal(readAgentKnowledgeGroundingEnabled(undefined), false);
    assert.equal(readAgentKnowledgeGroundingEnabled(null), false);
    assert.equal(readAgentKnowledgeGroundingEnabled({}), false);
    assert.equal(
      readAgentKnowledgeGroundingEnabled({ knowledge: { enabled: "true" } }),
      false
    );
    assert.equal(
      readAgentKnowledgeGroundingEnabled({ knowledge: { enabled: false } }),
      false
    );
    assert.equal(
      readAgentKnowledgeGroundingEnabled({ knowledge: { enabled: true } }),
      true
    );

    const original = {
      team: "platform",
      tags: ["ops", "prod"],
      knowledge: {
        include_system: false,
        conflict_policy: "priority_wins_record_conflict",
      },
    };
    const enabledMeta = buildAgentMetadataWithKnowledgeGrounding(
      original,
      true
    );
    assert.deepEqual(enabledMeta, {
      team: "platform",
      tags: ["ops", "prod"],
      knowledge: {
        include_system: false,
        conflict_policy: "priority_wins_record_conflict",
        enabled: true,
      },
    });
    // Original object is not mutated.
    assert.equal(
      (original.knowledge as Record<string, unknown>).enabled,
      undefined
    );

    const disabledMeta = buildAgentMetadataWithKnowledgeGrounding(
      enabledMeta,
      false
    );
    assert.deepEqual(disabledMeta, {
      team: "platform",
      tags: ["ops", "prod"],
      knowledge: {
        include_system: false,
        conflict_policy: "priority_wins_record_conflict",
        enabled: false,
      },
    });
  });

  it("extracts compact derived/flag/conflict summaries and bounded tool execution records", () => {
    const msg = makeAssistantMessage({
      provider: "mock",
      model: "nexa-mock-v1",
      knowledge_grounding: {
        enabled: true,
        status: "grounded",
        reasoning_complete: true,
        reasoning_truncated: false,
        termination_reason: "fixpoint",
        graph_truncated: false,
        semantic_available: false,
        semantic_degraded_reason: "not_configured",
        counts: {
          verified_facts: 1,
          unverified_facts: 0,
          derived_facts: 1,
          emitted_flags: 1,
          conflicts: 1,
          semantic_hits: 0,
        },
        fact_ids: [],
        source_ids: [],
        rule_refs: ["large-department@v1"],
        flag_codes: ["large-department"],
        derived_summaries: [
          "Engineering (engineering) --[classified-as]--> Large (large)\n\t(large-department@v1)",
        ],
        flag_summaries: ["[info] large-department on Engineering: >20 employees"],
        conflict_summaries: ["polarity_conflict on Finance --[classified-as]--> (mark_disputed)"],
      },
      tool_executions: [
        {
          tool: "knowledge.search_entities",
          version: "1.0.0",
          status: "succeeded",
          duration_ms: 4.5,
        },
        {
          tool: "knowledge.run_inference",
          status: "denied",
          error: "tool_permission_denied",
        },
        { tool: "", status: "succeeded" }, // invalid entry skipped
      ],
    });

    const grounding = extractKnowledgeGrounding(msg);
    assert.ok(grounding);
    assert.deepEqual(grounding.derived_summaries, [
      "Engineering (engineering) --[classified-as]--> Large (large) (large-department@v1)",
    ]);
    assert.deepEqual(grounding.flag_summaries, [
      "[info] large-department on Engineering: >20 employees",
    ]);
    assert.deepEqual(grounding.conflict_summaries, [
      "polarity_conflict on Finance --[classified-as]--> (mark_disputed)",
    ]);

    const tools = extractToolExecutions(msg);
    assert.equal(tools.length, 2);
    assert.equal(tools[0]?.tool, "knowledge.search_entities");
    assert.equal(tools[0]?.status, "succeeded");
    assert.equal(tools[1]?.error, "tool_permission_denied");
  });

  it("builds honest post-turn activity steps strictly from genuine grounding and tool evidence", () => {
    assert.equal(
      formatFriendlyToolName("knowledge.run_inference"),
      "Ran Deterministic Reasoning"
    );
    assert.equal(
      formatFriendlyToolName("custom.tool"),
      "custom.tool"
    );

    const groundedMsg = makeAssistantMessage({
      knowledge_grounding: {
        enabled: true,
        status: "grounded",
        reasoning_complete: true,
        reasoning_truncated: false,
        termination_reason: "fixpoint",
        graph_truncated: false,
        semantic_available: true,
        counts: {
          verified_facts: 2,
          unverified_facts: 1,
          derived_facts: 1,
          emitted_flags: 1,
          conflicts: 0,
          semantic_hits: 3,
        },
        fact_ids: ["f1", "f2", "f3"],
        source_ids: ["s1"],
        rule_refs: ["large-department@v1"],
        flag_codes: ["large-department"],
      },
      tool_executions: [
        { tool: "knowledge.search_entities", status: "succeeded" },
        { tool: "knowledge.run_inference", status: "succeeded" },
      ],
    });
    const parsedGrounded = extractKnowledgeGrounding(groundedMsg);
    assert.ok(parsedGrounded);
    const fullSteps = buildGenuineActivitySteps(
      parsedGrounded,
      extractToolExecutions(groundedMsg)
    );
    assert.deepEqual(
      fullSteps.map((s) => s.id),
      ["understand", "search", "facts", "reasoning", "tools", "answer"]
    );
    assert.match(fullSteps[1]!.detail, /3 semantic matches across 1 knowledge source/);
    assert.match(fullSteps[2]!.detail, /2 verified facts and 1 unverified fact/);
    assert.match(fullSteps[3]!.detail, /Evaluated 1 rule, derived 1 conclusion, raised 1 insight flag/);
    assert.match(fullSteps[4]!.detail, /Searched Knowledge Entities \(succeeded\)/);

    const emptyMsg = makeAssistantMessage({
      knowledge_grounding: {
        enabled: true,
        status: "empty",
        reasoning_complete: true,
        reasoning_truncated: false,
        termination_reason: "fixpoint",
        graph_truncated: false,
        semantic_available: false,
        counts: {
          verified_facts: 0,
          unverified_facts: 0,
          derived_facts: 0,
          emitted_flags: 0,
          conflicts: 0,
          semantic_hits: 0,
        },
        fact_ids: [],
        source_ids: [],
        rule_refs: [],
        flag_codes: [],
      },
    });
    const parsedEmpty = extractKnowledgeGrounding(emptyMsg);
    assert.ok(parsedEmpty);
    const emptySteps = buildGenuineActivitySteps(parsedEmpty, []);
    assert.deepEqual(
      emptySteps.map((s) => s.id),
      ["understand", "search", "answer"]
    );
    assert.equal(emptySteps[1]!.outcome, "empty");
    assert.match(emptySteps[1]!.detail, /no stored facts matched/i);
    assert.equal(emptySteps[2]!.title, "Prepared response");
  });

  it("extracts unified assistant intent_route metadata and formats labels", () => {
    const msg = makeAssistantMessage({
      intent_route: {
        intent: "rule_reasoning",
        confidence: "high",
        knowledge_enabled: true,
        reasoning_enabled: true,
        tools_enabled: true,
      },
    });
    const route = extractIntentRoute(msg);
    assert.ok(route);
    assert.equal(route.intent, "rule_reasoning");
    assert.equal(route.confidence, "high");
    assert.equal(route.knowledge_enabled, true);
    assert.equal(route.reasoning_enabled, true);
    assert.equal(route.tools_enabled, true);
    assert.equal(formatFriendlyIntentLabel(route.intent), "Rule Reasoning");
    assert.equal(formatFriendlyIntentLabel("general_chat"), "Direct Conversation");
    assert.equal(
      formatFriendlyIntentLabel("knowledge_acquisition"),
      "Knowledge Acquisition"
    );

    const acqRoute = extractIntentRoute(
      makeAssistantMessage({
        intent_route: {
          intent: "knowledge_acquisition",
          confidence: "high",
          knowledge_enabled: false,
          reasoning_enabled: false,
          tools_enabled: false,
        },
      })
    );
    assert.ok(acqRoute);
    assert.equal(acqRoute.intent, "knowledge_acquisition");

    assert.equal(
      extractIntentRoute(makeAssistantMessage({ intent_route: { intent: "invalid_kind" } })),
      null
    );

    const routedSteps = buildGenuineActivitySteps(
      {
        enabled: true,
        status: "empty",
        reasoning_complete: true,
        reasoning_truncated: false,
        termination_reason: "fixpoint",
        graph_truncated: false,
        semantic_available: false,
        counts: {
          verified_facts: 0,
          unverified_facts: 0,
          derived_facts: 0,
          emitted_flags: 0,
          conflicts: 0,
          semantic_hits: 0,
        },
        fact_ids: [],
        source_ids: [],
        rule_refs: [],
        flag_codes: [],
      },
      [],
      route
    );
    assert.equal(
      routedSteps[0]!.detail,
      "Routed as Rule Reasoning within your conversation context."
    );
  });

  it("summarizes Milestone 5 epistemic classification strictly from backend grounding metadata", () => {
    const groundedMsg = makeAssistantMessage({
      knowledge_grounding: {
        enabled: true,
        status: "grounded",
        reasoning_complete: true,
        reasoning_truncated: false,
        termination_reason: "fixpoint",
        graph_truncated: false,
        semantic_available: true,
        counts: {
          verified_facts: 2,
          unverified_facts: 1,
          derived_facts: 1,
          emitted_flags: 1,
          conflicts: 1,
          semantic_hits: 1,
        },
        fact_ids: ["f-1", "f-2", "f-3"],
        source_ids: ["s-1"],
        rule_refs: ["compliance-check@v2"],
        flag_codes: ["audit-required"],
      },
    });
    const parsedGrounded = extractKnowledgeGrounding(groundedMsg);
    assert.ok(parsedGrounded);
    const fullSummary = summarizeKnowledgeClassification(parsedGrounded);
    assert.equal(fullSummary.hasStoredFacts, true);
    assert.equal(fullSummary.storedFactCount, 3);
    assert.equal(fullSummary.hasInferredConclusions, true);
    assert.equal(fullSummary.inferredCount, 1);
    assert.equal(fullSummary.hasActivatedRules, true);
    assert.deepEqual(fullSummary.activatedRules, ["compliance-check@v2"]);
    assert.equal(fullSummary.hasConflicts, true);
    assert.equal(fullSummary.conflictCount, 1);
    assert.equal(fullSummary.hasInsufficientEvidence, false);

    assert.deepEqual(parseActivatedRuleRef("compliance-check@v2"), {
      raw: "compliance-check@v2",
      slug: "compliance-check",
      versionLabel: "v2",
    });

    // Empty / degraded grounding must surface insufficient evidence without inventing facts or rules.
    const emptyMsg = makeAssistantMessage({
      knowledge_grounding: {
        enabled: true,
        status: "empty",
        reasoning_complete: true,
        reasoning_truncated: false,
        termination_reason: "fixpoint",
        graph_truncated: false,
        semantic_available: false,
        counts: {
          verified_facts: 0,
          unverified_facts: 0,
          derived_facts: 0,
          emitted_flags: 0,
          conflicts: 0,
          semantic_hits: 0,
        },
        fact_ids: [],
        source_ids: [],
        rule_refs: [],
        flag_codes: [],
      },
    });
    const parsedEmpty = extractKnowledgeGrounding(emptyMsg);
    assert.ok(parsedEmpty);
    const emptySummary = summarizeKnowledgeClassification(parsedEmpty);
    assert.equal(emptySummary.hasStoredFacts, false);
    assert.equal(emptySummary.hasInferredConclusions, false);
    assert.equal(emptySummary.hasActivatedRules, false);
    assert.deepEqual(emptySummary.activatedRules, []);
    assert.equal(emptySummary.hasConflicts, false);
    assert.equal(emptySummary.hasInsufficientEvidence, true);
  });

  it("safely extracts Milestone 7 cognitive plan metadata when present", () => {
    const msg = makeAssistantMessage({
      cognitive_plan: {
        domain: "math_calculation",
        capabilities: ["math_compute", "math_compute", "knowledge_retrieval", "verification"],
        subtask_count: 2,
        subtasks: ["s1:math_calculation", "s2:rule_inference"],
        phases_completed: ["UNDERSTAND", "PLAN", "SELECT_CAPABILITIES", "EXECUTE", "OBSERVE", "VERIFY", "RESPOND"],
        constraints: ["output_format=table"],
        verified: true,
      },
    });
    const plan = extractCognitivePlan(msg);
    assert.ok(plan);
    assert.equal(plan.domain, "math_calculation");
    assert.equal(plan.subtaskCount, 2);
    assert.equal(plan.verified, true);
    assert.deepEqual(plan.capabilities, ["math_compute", "knowledge_retrieval", "verification"]);
    assert.equal(extractCognitivePlan(makeAssistantMessage({})), null);
  });

  it("extracts Milestone 8 memory usage and approval proposals and allows memory proxy", () => {
    assert.equal(isAllowedApiNamespace("memory"), true);
    const msg = makeAssistantMessage({
      memory: {
        used: true,
        count: 2,
        keys: ["response_style", "stack"],
        truncated: false,
      },
      memory_proposal: {
        category: "preference",
        memory_key: "output_format",
        content: "Prefer Markdown tables",
        reason: "user_explicit_remember_request",
      },
    });
    const mem = extractMemoryUsage(msg);
    assert.ok(mem);
    assert.equal(mem.count, 2);
    assert.deepEqual(mem.keys, ["response_style", "stack"]);

    const prop = extractMemoryProposal(msg);
    assert.ok(prop);
    assert.equal(prop.category, "preference");
    assert.equal(prop.memoryKey, "output_format");
    assert.equal(prop.content, "Prefer Markdown tables");
  });

  it("extracts Milestone 9 research citations and strips unsafe URL schemes", () => {
    assert.equal(isAllowedApiNamespace("tools"), true);
    const msg = makeAssistantMessage({
      research: {
        status: "researched",
        source_count: 2,
        has_contradictions: true,
      },
      research_citations: [
        {
          title: "Safe Docs",
          url: "https://docs.example.org/aurora",
          domain: "docs.example.org",
        },
        {
          title: "Blocked XSS",
          url: "javascript:alert(1)",
          domain: "bad.local",
        },
      ],
    });
    const res = extractResearchSummary(msg);
    assert.ok(res);
    assert.equal(res.sourceCount, 2);
    assert.equal(res.hasContradictions, true);
    assert.equal(res.citations.length, 1);
    assert.equal(res.citations[0].url, "https://docs.example.org/aurora");
  });

  it("extracts Milestone 12 verification status metadata safely", () => {
    const msg = makeAssistantMessage({
      verification: {
        status: "corrected",
        passed: true,
        corrected: true,
        attempts: 2,
        issue_codes: [],
      },
    });
    const ver = extractVerificationSummary(msg);
    assert.ok(ver);
    assert.equal(ver.status, "corrected");
    assert.equal(ver.passed, true);
    assert.equal(ver.corrected, true);
    assert.equal(ver.attempts, 2);
  });

  it("extracts epistemic_status, epistemic_layers, and ordered execution_trace safely", () => {
    const msg = makeAssistantMessage({
      knowledge_grounding: {
        enabled: true,
        status: "grounded",
        epistemic_status: "conflict_detected",
        hybrid_reranked: true,
        epistemic_layers: {
          stored_fact: 2,
          inferred_conclusion: 1,
          general_llm_context: false,
        },
        reasoning_complete: true,
        reasoning_truncated: false,
        termination_reason: "fixpoint",
        graph_truncated: false,
        semantic_available: true,
        counts: {
          verified_facts: 2,
          unverified_facts: 0,
          derived_facts: 1,
          emitted_flags: 0,
          conflicts: 1,
          semantic_hits: 1,
        },
        fact_ids: [],
        source_ids: [],
        rule_refs: [],
        flag_codes: [],
      },
      execution_trace: [
        { stage: "intent_router", status: "completed" },
        { stage: "kb_retriever", status: "completed" },
        { stage: "graph_retriever", status: "completed" },
        { stage: "rule_engine", status: "completed" },
        { stage: "evidence_builder", status: "completed" },
        { stage: "reflection_verifier", status: "verified" },
        { stage: "llm_synthesizer", status: "offline_deterministic" },
      ],
    });
    const grounding = extractKnowledgeGrounding(msg);
    assert.ok(grounding);
    assert.equal(grounding.epistemic_status, "conflict_detected");
    assert.equal(grounding.hybrid_reranked, true);
    assert.deepEqual(grounding.epistemic_layers, {
      stored_fact: 2,
      inferred_conclusion: 1,
      general_llm_context: false,
    });

    const trace = extractExecutionTrace(msg);
    assert.equal(trace.length, 7);
    assert.equal(trace[0]?.stage, "intent_router");
    assert.equal(trace[6]?.status, "offline_deterministic");
  });
});
