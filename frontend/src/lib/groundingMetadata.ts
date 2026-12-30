import type { Message } from "@/types/chat";
import type {
  ActiveGroundingStatus,
  AutonomousAcquisitionSummary,
  CognitivePlanSummary,
  DerivedConclusionItem,
  EmittedFlagItem,
  EpistemicLayerCounts,
  EpistemicStatus,
  ExecutionTraceStep,
  GroundedFactItem,
  GroundingConflictItem,
  GroundingCounts,
  GroundingSourceItem,
  GroundingSummaryBadge,
  IntentRouteSummary,
  KnowledgeClassificationSummary,
  KnowledgeGroundingMetadata,
  MemoryProposalSummary,
  MemoryUsageSummary,
  ResearchCitationItem,
  ResearchSummary,
  SemanticDegradedReason,
  ToolExecutionSummaryItem,
  TurnIntentKind,
  VerificationSummary,
} from "@/types/grounding";

const MAX_FACT_IDS = 25;
const MAX_SOURCE_IDS = 25;
const MAX_RULE_REFS = 20;
const MAX_FLAG_CODES = 20;
const MAX_RICH_ITEMS = 25;
const MAX_ID_LENGTH = 128;
const MAX_TEXT_LENGTH = 280;

const VALID_ACTIVE_STATUSES: ReadonlySet<string> = new Set([
  "grounded",
  "empty",
  "degraded",
]);

const VALID_EPISTEMIC_STATUSES: ReadonlySet<string> = new Set([
  "verified",
  "conflict_detected",
  "insufficient_knowledge",
  "partially_supported",
]);

const VALID_SEMANTIC_DEGRADED_REASONS: ReadonlySet<string> = new Set([
  "not_configured",
  "unavailable",
]);

const TERMINATION_REASON_LABELS: Readonly<Record<string, string>> = {
  fixpoint: "Completed (fixpoint reached)",
  max_iterations: "Stopped at iteration limit",
  max_rule_evaluations: "Stopped at rule evaluation limit",
  max_derived_facts: "Stopped at derived-fact limit",
  max_emitted_flags: "Stopped at flag limit",
  max_trace_steps: "Stopped at trace limit",
  max_execution_seconds: "Stopped at execution time limit",
  timeout: "Stopped at execution time limit",
  cancelled: "Cancelled before completion",
  skipped: "Rule inference skipped",
  error: "Grounding unavailable due to runtime error",
};

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/**
 * Strip ASCII control characters, collapse whitespace, trim, and cap length.
 * React renders returned strings as text nodes (never HTML).
 */
export function sanitizeDisplayString(
  value: unknown,
  maxLength: number = MAX_TEXT_LENGTH
): string | null {
  if (typeof value !== "string") {
    return null;
  }
  let stripped = "";
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if ((code >= 0 && code <= 31) || code === 127) {
      stripped += " ";
    } else {
      stripped += value[i];
    }
  }
  const collapsed = stripped.replace(/\s+/g, " ").trim();
  if (!collapsed) {
    return null;
  }
  if (collapsed.length > maxLength) {
    return `${collapsed.slice(0, Math.max(1, maxLength - 3)).trimEnd()}...`;
  }
  return collapsed;
}

function parseNonNegativeInt(value: unknown): number {
  if (
    typeof value !== "number" ||
    !Number.isFinite(value) ||
    !Number.isInteger(value) ||
    value < 0
  ) {
    return 0;
  }
  return value;
}

function parseOptionalUnitFloat(value: unknown): number | undefined {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return undefined;
  }
  if (value < 0 || value > 1) {
    return undefined;
  }
  return value;
}

function parseBoundedStringList(
  value: unknown,
  maxItems: number,
  maxItemLength: number = MAX_ID_LENGTH
): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  const result: string[] = [];
  const seen = new Set<string>();
  for (const entry of value) {
    if (result.length >= maxItems) {
      break;
    }
    const clean = sanitizeDisplayString(entry, maxItemLength);
    if (clean && !seen.has(clean)) {
      seen.add(clean);
      result.push(clean);
    }
  }
  return result;
}

const VERIFIED_ONLY_STATUSES: ReadonlySet<string> = new Set(["verified"]);
const UNVERIFIED_OR_DISPUTED_STATUSES: ReadonlySet<string> = new Set([
  "unverified",
  "disputed",
]);

function parseGroundedFactItems(
  value: unknown,
  allowedStatuses: ReadonlySet<string>
): GroundedFactItem[] | undefined {
  if (!Array.isArray(value)) {
    return undefined;
  }
  const items: GroundedFactItem[] = [];
  const seenIds = new Set<string>();
  for (const entry of value) {
    if (items.length >= MAX_RICH_ITEMS) {
      break;
    }
    if (!isPlainRecord(entry)) {
      continue;
    }
    const id = sanitizeDisplayString(entry.id, MAX_ID_LENGTH);
    const statement = sanitizeDisplayString(entry.statement, MAX_TEXT_LENGTH);
    const status = entry.verification_status;
    if (
      !id ||
      seenIds.has(id) ||
      !statement ||
      typeof status !== "string" ||
      !allowedStatuses.has(status)
    ) {
      continue;
    }
    seenIds.add(id);
    const confidence = parseOptionalUnitFloat(entry.confidence);
    const sourceIds = Array.isArray(entry.source_ids)
      ? parseBoundedStringList(entry.source_ids, MAX_SOURCE_IDS, MAX_ID_LENGTH)
      : undefined;
    items.push({
      id,
      statement,
      verification_status: status as "verified" | "unverified" | "disputed",
      ...(confidence !== undefined ? { confidence } : {}),
      ...(sourceIds && sourceIds.length > 0 ? { source_ids: sourceIds } : {}),
    });
  }
  return items.length > 0 ? items : undefined;
}

function parseDerivedConclusionItems(
  value: unknown
): DerivedConclusionItem[] | undefined {
  if (!Array.isArray(value)) {
    return undefined;
  }
  const items: DerivedConclusionItem[] = [];
  for (const entry of value) {
    if (items.length >= MAX_RICH_ITEMS) {
      break;
    }
    if (!isPlainRecord(entry)) {
      continue;
    }
    const statement = sanitizeDisplayString(entry.statement, MAX_TEXT_LENGTH);
    const ruleRef = sanitizeDisplayString(entry.rule_ref, MAX_ID_LENGTH);
    if (!statement || !ruleRef) {
      continue;
    }
    const confidence = parseOptionalUnitFloat(entry.confidence);
    const polarity =
      entry.polarity === "affirmed" || entry.polarity === "negated"
        ? entry.polarity
        : undefined;
    const verificationStatus = sanitizeDisplayString(
      entry.verification_status,
      40
    );
    items.push({
      statement,
      rule_ref: ruleRef,
      ...(confidence !== undefined ? { confidence } : {}),
      ...(polarity ? { polarity } : {}),
      ...(verificationStatus ? { verification_status: verificationStatus } : {}),
    });
  }
  return items.length > 0 ? items : undefined;
}

function parseEmittedFlagItems(value: unknown): EmittedFlagItem[] | undefined {
  if (!Array.isArray(value)) {
    return undefined;
  }
  const items: EmittedFlagItem[] = [];
  for (const entry of value) {
    if (items.length >= MAX_RICH_ITEMS) {
      break;
    }
    if (!isPlainRecord(entry)) {
      continue;
    }
    const flagCode = sanitizeDisplayString(entry.flag_code, MAX_ID_LENGTH);
    if (!flagCode) {
      continue;
    }
    const severity =
      entry.severity === "info" ||
      entry.severity === "warning" ||
      entry.severity === "critical"
        ? entry.severity
        : undefined;
    const message = sanitizeDisplayString(entry.message, MAX_TEXT_LENGTH);
    const ruleRef = sanitizeDisplayString(entry.rule_ref, MAX_ID_LENGTH);
    items.push({
      flag_code: flagCode,
      ...(severity ? { severity } : {}),
      ...(message ? { message } : {}),
      ...(ruleRef ? { rule_ref: ruleRef } : {}),
    });
  }
  return items.length > 0 ? items : undefined;
}

function parseConflictItems(
  value: unknown
): GroundingConflictItem[] | undefined {
  if (!Array.isArray(value)) {
    return undefined;
  }
  const items: GroundingConflictItem[] = [];
  for (const entry of value) {
    if (items.length >= MAX_RICH_ITEMS) {
      break;
    }
    if (!isPlainRecord(entry)) {
      continue;
    }
    const conflictType = sanitizeDisplayString(entry.conflict_type, 80);
    const resolution = sanitizeDisplayString(entry.resolution, 80);
    if (!conflictType || !resolution) {
      continue;
    }
    const summary = sanitizeDisplayString(entry.summary, MAX_TEXT_LENGTH);
    items.push({
      conflict_type: conflictType,
      resolution,
      ...(summary ? { summary } : {}),
    });
  }
  return items.length > 0 ? items : undefined;
}

function parseSourceItems(value: unknown): GroundingSourceItem[] | undefined {
  if (!Array.isArray(value)) {
    return undefined;
  }
  const items: GroundingSourceItem[] = [];
  const seenIds = new Set<string>();
  for (const entry of value) {
    if (items.length >= MAX_RICH_ITEMS) {
      break;
    }
    if (!isPlainRecord(entry)) {
      continue;
    }
    const id = sanitizeDisplayString(entry.id, MAX_ID_LENGTH);
    if (!id || seenIds.has(id)) {
      continue;
    }
    seenIds.add(id);
    const title = sanitizeDisplayString(entry.title, 160);
    const sourceType = sanitizeDisplayString(entry.source_type, 40);
    const score = parseOptionalUnitFloat(entry.score);
    items.push({
      id,
      ...(title ? { title } : {}),
      ...(sourceType ? { source_type: sourceType } : {}),
      ...(score !== undefined ? { score } : {}),
    });
  }
  return items.length > 0 ? items : undefined;
}

/**
 * Safely extract and runtime-validate assistant message grounding metadata.
 *
 * Returns `null` for non-assistant messages, missing/disabled/malformed metadata,
 * and silently ignores unexpected internal fields (e.g. rule ASTs or raw traces).
 */
export function extractKnowledgeGrounding(
  message: Pick<Message, "role" | "metadata">
): KnowledgeGroundingMetadata | null {
  if (message.role !== "assistant") {
    return null;
  }
  if (!isPlainRecord(message.metadata)) {
    return null;
  }
  const raw = message.metadata.knowledge_grounding;
  if (!isPlainRecord(raw)) {
    return null;
  }
  if (raw.enabled !== true) {
    return null;
  }
  if (typeof raw.status !== "string" || !VALID_ACTIVE_STATUSES.has(raw.status)) {
    return null;
  }
  if (!isPlainRecord(raw.counts)) {
    return null;
  }

  const counts: GroundingCounts = {
    verified_facts: parseNonNegativeInt(raw.counts.verified_facts),
    unverified_facts: parseNonNegativeInt(raw.counts.unverified_facts),
    derived_facts: parseNonNegativeInt(raw.counts.derived_facts),
    emitted_flags: parseNonNegativeInt(raw.counts.emitted_flags),
    conflicts: parseNonNegativeInt(raw.counts.conflicts),
    semantic_hits: parseNonNegativeInt(raw.counts.semantic_hits),
  };

  const reasoningComplete =
    typeof raw.reasoning_complete === "boolean" ? raw.reasoning_complete : false;
  const reasoningTruncated =
    typeof raw.reasoning_truncated === "boolean"
      ? raw.reasoning_truncated
      : false;
  const graphTruncated =
    typeof raw.graph_truncated === "boolean" ? raw.graph_truncated : false;
  const semanticAvailable =
    typeof raw.semantic_available === "boolean" ? raw.semantic_available : false;

  const terminationReason =
    sanitizeDisplayString(raw.termination_reason, 80) ?? "unknown";

  const semanticDegradedReason: SemanticDegradedReason | undefined =
    typeof raw.semantic_degraded_reason === "string" &&
    VALID_SEMANTIC_DEGRADED_REASONS.has(raw.semantic_degraded_reason)
      ? (raw.semantic_degraded_reason as SemanticDegradedReason)
      : undefined;

  const verifiedFacts = parseGroundedFactItems(
    raw.verified_facts,
    VERIFIED_ONLY_STATUSES
  );
  const unverifiedFacts = parseGroundedFactItems(
    raw.unverified_facts,
    UNVERIFIED_OR_DISPUTED_STATUSES
  );
  const derivedFacts = parseDerivedConclusionItems(raw.derived_facts);
  const emittedFlags = parseEmittedFlagItems(raw.emitted_flags);
  const conflicts = parseConflictItems(raw.conflicts);
  const sources = parseSourceItems(raw.sources);
  const derivedSummaries = parseBoundedStringList(
    raw.derived_summaries,
    MAX_RICH_ITEMS,
    MAX_TEXT_LENGTH
  );
  const flagSummaries = parseBoundedStringList(
    raw.flag_summaries,
    MAX_RICH_ITEMS,
    MAX_TEXT_LENGTH
  );
  const conflictSummaries = parseBoundedStringList(
    raw.conflict_summaries,
    MAX_RICH_ITEMS,
    MAX_TEXT_LENGTH
  );

  const epistemicStatus: EpistemicStatus | undefined =
    typeof raw.epistemic_status === "string" &&
    VALID_EPISTEMIC_STATUSES.has(raw.epistemic_status)
      ? (raw.epistemic_status as EpistemicStatus)
      : undefined;

  const epistemicLayers: EpistemicLayerCounts | undefined = isPlainRecord(
    raw.epistemic_layers
  )
    ? {
        stored_fact: parseNonNegativeInt(raw.epistemic_layers.stored_fact),
        inferred_conclusion: parseNonNegativeInt(
          raw.epistemic_layers.inferred_conclusion
        ),
        general_llm_context: raw.epistemic_layers.general_llm_context === true,
      }
    : undefined;

  const hybridReranked = raw.hybrid_reranked === true;

  return {
    enabled: true,
    status: raw.status as ActiveGroundingStatus,
    ...(epistemicStatus ? { epistemic_status: epistemicStatus } : {}),
    ...(hybridReranked ? { hybrid_reranked: true } : {}),
    ...(epistemicLayers ? { epistemic_layers: epistemicLayers } : {}),
    reasoning_complete: reasoningComplete,
    reasoning_truncated: reasoningTruncated,
    termination_reason: terminationReason,
    graph_truncated: graphTruncated,
    semantic_available: semanticAvailable,
    ...(semanticDegradedReason
      ? { semantic_degraded_reason: semanticDegradedReason }
      : {}),
    counts,
    fact_ids: parseBoundedStringList(raw.fact_ids, MAX_FACT_IDS, MAX_ID_LENGTH),
    source_ids: parseBoundedStringList(
      raw.source_ids,
      MAX_SOURCE_IDS,
      MAX_ID_LENGTH
    ),
    rule_refs: parseBoundedStringList(
      raw.rule_refs,
      MAX_RULE_REFS,
      MAX_ID_LENGTH
    ),
    flag_codes: parseBoundedStringList(
      raw.flag_codes,
      MAX_FLAG_CODES,
      MAX_ID_LENGTH
    ),
    ...(derivedSummaries.length > 0
      ? { derived_summaries: derivedSummaries }
      : {}),
    ...(flagSummaries.length > 0 ? { flag_summaries: flagSummaries } : {}),
    ...(conflictSummaries.length > 0
      ? { conflict_summaries: conflictSummaries }
      : {}),
    ...(verifiedFacts ? { verified_facts: verifiedFacts } : {}),
    ...(unverifiedFacts ? { unverified_facts: unverifiedFacts } : {}),
    ...(derivedFacts ? { derived_facts: derivedFacts } : {}),
    ...(emittedFlags ? { emitted_flags: emittedFlags } : {}),
    ...(conflicts ? { conflicts } : {}),
    ...(sources ? { sources } : {}),
  };
}

export function extractToolExecutions(
  message: Pick<Message, "role" | "metadata">
): ToolExecutionSummaryItem[] {
  if (message.role !== "assistant" || !isPlainRecord(message.metadata)) {
    return [];
  }
  const raw = message.metadata.tool_executions;
  if (!Array.isArray(raw)) {
    return [];
  }
  const items: ToolExecutionSummaryItem[] = [];
  for (const entry of raw) {
    if (items.length >= 5) {
      break;
    }
    if (!isPlainRecord(entry)) {
      continue;
    }
    const tool = sanitizeDisplayString(entry.tool, 100);
    const status = sanitizeDisplayString(entry.status, 40);
    if (!tool || !status) {
      continue;
    }
    const version = sanitizeDisplayString(entry.version, 32) ?? undefined;
    const error = sanitizeDisplayString(entry.error, 80) ?? undefined;
    const durationMs =
      typeof entry.duration_ms === "number" &&
      Number.isFinite(entry.duration_ms) &&
      entry.duration_ms >= 0
        ? entry.duration_ms
        : undefined;
    items.push({
      tool,
      status,
      ...(version ? { version } : {}),
      ...(durationMs !== undefined ? { duration_ms: durationMs } : {}),
      ...(error ? { error } : {}),
    });
  }
  return items;
}

export function formatTerminationReason(reason: string): string {
  const clean = sanitizeDisplayString(reason, 80);
  if (!clean) {
    return "Status unknown";
  }
  const mapped = TERMINATION_REASON_LABELS[clean.toLowerCase()];
  if (mapped) {
    return mapped;
  }
  return clean.replace(/[_-]+/g, " ");
}

export function formatSemanticAvailability(
  grounding: Pick<
    KnowledgeGroundingMetadata,
    "semantic_available" | "semantic_degraded_reason"
  >
): string {
  if (grounding.semantic_available) {
    return "Available";
  }
  if (grounding.semantic_degraded_reason === "not_configured") {
    return "Not configured";
  }
  if (grounding.semantic_degraded_reason === "unavailable") {
    return "Unavailable (degraded)";
  }
  return "Unavailable";
}

export function getGroundingSummaryBadge(
  grounding: KnowledgeGroundingMetadata
): GroundingSummaryBadge {
  const isIncomplete =
    !grounding.reasoning_complete ||
    grounding.reasoning_truncated ||
    grounding.graph_truncated;

  if (grounding.status === "degraded") {
    return {
      variant: "degraded",
      label: "Grounding degraded",
      isIncomplete,
    };
  }
  if (isIncomplete) {
    return {
      variant: "incomplete",
      label: "Partial grounding",
      isIncomplete: true,
    };
  }
  if (grounding.status === "empty") {
    return {
      variant: "empty",
      label: "No KB match",
      isIncomplete: false,
    };
  }
  return {
    variant: "grounded",
    label: "Knowledge grounded",
    isIncomplete: false,
  };
}

/**
 * Derive truthful epistemic classification indicators solely from backend
 * grounding metadata. Never fabricates facts, rules, conflicts, or proofs.
 */
export function summarizeKnowledgeClassification(
  grounding: KnowledgeGroundingMetadata
): KnowledgeClassificationSummary {
  const verifiedFactCount = Math.max(
    grounding.counts.verified_facts,
    grounding.verified_facts?.length ?? 0
  );
  const unverifiedFactCount = Math.max(
    grounding.counts.unverified_facts,
    grounding.unverified_facts?.length ?? 0
  );
  const storedFactCount = Math.max(
    verifiedFactCount + unverifiedFactCount,
    grounding.fact_ids.length
  );
  const hasStoredFacts = storedFactCount > 0;

  const inferredCount = Math.max(
    grounding.counts.derived_facts,
    grounding.derived_facts?.length ?? 0,
    grounding.derived_summaries?.length ?? 0
  );
  const hasInferredConclusions = inferredCount > 0;

  // Only include rules that genuinely fired (present in rule_refs or attached to
  // derived conclusions / emitted flags — never candidate/unfired rules).
  const activatedRules: string[] = [];
  const seenRules = new Set<string>();
  const addRule = (raw: string | undefined) => {
    const clean = sanitizeDisplayString(raw, MAX_ID_LENGTH);
    if (clean && !seenRules.has(clean)) {
      seenRules.add(clean);
      activatedRules.push(clean);
    }
  };
  for (const ref of grounding.rule_refs) {
    addRule(ref);
  }
  for (const df of grounding.derived_facts ?? []) {
    addRule(df.rule_ref);
  }
  for (const flag of grounding.emitted_flags ?? []) {
    addRule(flag.rule_ref);
  }

  const conflictCount = Math.max(
    grounding.counts.conflicts,
    grounding.conflicts?.length ?? 0,
    grounding.conflict_summaries?.length ?? 0
  );
  const hasConflicts = conflictCount > 0;

  const sourceCount = Math.max(
    grounding.sources?.length ?? 0,
    grounding.source_ids.length
  );

  const isIncomplete =
    !grounding.reasoning_complete ||
    grounding.reasoning_truncated ||
    grounding.graph_truncated;
  const hasNoVerifiedOrDerivedBacking =
    verifiedFactCount === 0 &&
    inferredCount === 0 &&
    sourceCount === 0 &&
    grounding.counts.semantic_hits === 0;

  const hasInsufficientEvidence =
    grounding.status === "empty" ||
    grounding.status === "degraded" ||
    isIncomplete ||
    hasNoVerifiedOrDerivedBacking;

  return {
    hasStoredFacts,
    storedFactCount,
    verifiedFactCount,
    unverifiedFactCount,
    hasInferredConclusions,
    inferredCount,
    activatedRules,
    hasActivatedRules: activatedRules.length > 0,
    hasConflicts,
    conflictCount,
    hasInsufficientEvidence,
    sourceCount,
  };
}

/**
 * Format an activated rule reference cleanly (`slug@v2` -> `{ slug: "slug", versionLabel: "v2" }`).
 */
export function parseActivatedRuleRef(ruleRef: string): {
  raw: string;
  slug: string;
  versionLabel: string | null;
} {
  const clean = sanitizeDisplayString(ruleRef, MAX_ID_LENGTH) ?? ruleRef;
  const match = clean.match(/^(.+?)@(v?\d+)$/i);
  if (!match) {
    return { raw: clean, slug: clean, versionLabel: null };
  }
  const versionToken = match[2].toLowerCase().startsWith("v")
    ? match[2]
    : `v${match[2]}`;
  return { raw: clean, slug: match[1], versionLabel: versionToken };
}

/**
 * Read whether knowledge grounding is explicitly enabled on an agent's metadata.
 * Defaults strictly to `false` unless `metadata.knowledge.enabled === true`.
 */
export function readAgentKnowledgeGroundingEnabled(
  metadata: Record<string, unknown> | null | undefined
): boolean {
  if (!isPlainRecord(metadata)) {
    return false;
  }
  const rawKnowledge = metadata.knowledge;
  if (!isPlainRecord(rawKnowledge)) {
    return false;
  }
  return rawKnowledge.enabled === true;
}

/**
 * Return a new agent metadata object with `knowledge.enabled` updated while
 * preserving all unrelated top-level metadata keys and sibling `knowledge` keys.
 */
export function buildAgentMetadataWithKnowledgeGrounding(
  existingMetadata: Record<string, unknown> | null | undefined,
  enabled: boolean
): Record<string, unknown> {
  const baseMetadata: Record<string, unknown> = isPlainRecord(existingMetadata)
    ? { ...existingMetadata }
    : {};
  const existingKnowledge: Record<string, unknown> = isPlainRecord(
    baseMetadata.knowledge
  )
    ? { ...baseMetadata.knowledge }
    : {};

  return {
    ...baseMetadata,
    knowledge: {
      ...existingKnowledge,
      enabled,
    },
  };
}

/**
 * Read whether read-only auto knowledge tools are explicitly enabled on an agent.
 * Requires both `metadata.tools.enabled === true` and `metadata.tools.auto_knowledge_tools === true`.
 */
export function readAgentAutoKnowledgeToolsEnabled(
  metadata: Record<string, unknown> | null | undefined
): boolean {
  if (!isPlainRecord(metadata)) {
    return false;
  }
  const rawTools = metadata.tools;
  if (!isPlainRecord(rawTools)) {
    return false;
  }
  return rawTools.enabled === true && rawTools.auto_knowledge_tools === true;
}

/**
 * Return a new agent metadata object updating `tools.enabled` and
 * `tools.auto_knowledge_tools` while preserving unrelated metadata keys.
 */
export function buildAgentMetadataWithAutoKnowledgeTools(
  existingMetadata: Record<string, unknown> | null | undefined,
  enabled: boolean
): Record<string, unknown> {
  const baseMetadata: Record<string, unknown> = isPlainRecord(existingMetadata)
    ? { ...existingMetadata }
    : {};
  const existingTools: Record<string, unknown> = isPlainRecord(baseMetadata.tools)
    ? { ...baseMetadata.tools }
    : {};

  return {
    ...baseMetadata,
    tools: {
      ...existingTools,
      enabled,
      auto_knowledge_tools: enabled,
    },
  };
}

export interface GenuineActivityStep {
  id: string;
  title: string;
  detail: string;
  outcome: "done" | "empty" | "warning";
}

const FRIENDLY_TOOL_LABELS: Readonly<Record<string, string>> = {
  "knowledge.search_entities": "Searched Knowledge Entities",
  "knowledge.list_facts": "Checked Stored Facts",
  "knowledge.query_graph": "Explored Entity Relationships",
  "knowledge.list_rules": "Reviewed Knowledge Rules",
  "knowledge.run_inference": "Ran Deterministic Reasoning",
  "knowledge.retrieve_documents": "Searched Documents",
  "knowledge.lookup_record": "Looked Up Knowledge Record",
  "math.evaluate_expression": "Calculation",
  "code.analyze_snippet": "Analyzed Code Snippet",
  "document.analyze_text": "Analyzed Document Text",
  "research.inspect_url": "Inspected Web Source",
  "web.search": "Searched Web",
  "memory.lookup": "Checked Memory",
};

/**
 * Convert an internal tool identifier into an approachable plain-English label.
 */
export function formatFriendlyToolName(toolName: string): string {
  return FRIENDLY_TOOL_LABELS[toolName] ?? toolName;
}

const VALID_INTENTS: ReadonlySet<string> = new Set([
  "clarification",
  "general_chat",
  "rule_reasoning",
  "relationship_query",
  "document_query",
  "tool_task",
  "fact_lookup",
  "knowledge_acquisition",
  "knowledge_query",
]);

const INTENT_LABELS: Readonly<Record<TurnIntentKind, string>> = {
  clarification: "Clarification Check",
  general_chat: "Direct Conversation",
  rule_reasoning: "Rule Reasoning",
  relationship_query: "Relationship & Graph Query",
  document_query: "Document & Source Lookup",
  tool_task: "Tool-Assisted Lookup",
  fact_lookup: "Fact Lookup",
  knowledge_acquisition: "Knowledge Acquisition",
  knowledge_query: "Knowledge Synthesis",
};

/**
 * Return a concise non-technical label for a routed assistant intent.
 */
export function formatFriendlyIntentLabel(intent: TurnIntentKind): string {
  return INTENT_LABELS[intent] ?? "Knowledge Synthesis";
}

/**
 * Safely extract compact unified intent-routing metadata attached by the server.
 */
export function extractIntentRoute(message: Message): IntentRouteSummary | null {
  if (message.role !== "assistant" || !isPlainRecord(message.metadata)) {
    return null;
  }
  const raw = message.metadata.intent_route;
  if (!isPlainRecord(raw)) {
    return null;
  }
  if (typeof raw.intent !== "string" || !VALID_INTENTS.has(raw.intent)) {
    return null;
  }
  return {
    intent: raw.intent as TurnIntentKind,
    confidence: raw.confidence === "medium" ? "medium" : "high",
    knowledge_enabled: raw.knowledge_enabled === true,
    reasoning_enabled: raw.reasoning_enabled === true,
    tools_enabled: raw.tools_enabled === true,
  };
}

/**
 * Build a strictly factual step-by-step activity log from completed backend
 * grounding and tool execution metadata. Never fabricates steps that did not occur.
 */
export function buildGenuineActivitySteps(
  grounding: KnowledgeGroundingMetadata,
  toolExecutions: readonly ToolExecutionSummaryItem[] = [],
  intentRoute: IntentRouteSummary | null = null
): GenuineActivityStep[] {
  const steps: GenuineActivityStep[] = [
    {
      id: "understand",
      title: "Understood your question",
      detail: intentRoute
        ? `Routed as ${formatFriendlyIntentLabel(intentRoute.intent)} within your conversation context.`
        : "Analyzed your prompt within the conversation context.",
      outcome: "done",
    },
  ];

  const factTotal =
    grounding.counts.verified_facts + grounding.counts.unverified_facts;
  const sourceTotal = grounding.source_ids.length;

  if (grounding.semantic_available && grounding.counts.semantic_hits > 0) {
    steps.push({
      id: "search",
      title: "Searched relevant knowledge",
      detail: `Found ${grounding.counts.semantic_hits} semantic match${
        grounding.counts.semantic_hits === 1 ? "" : "es"
      }${sourceTotal > 0 ? ` across ${sourceTotal} knowledge source${sourceTotal === 1 ? "" : "s"}` : ""}.`,
      outcome: "done",
    });
  } else if (sourceTotal > 0 || factTotal > 0) {
    steps.push({
      id: "search",
      title: "Searched relevant knowledge",
      detail: `Matched structured knowledge${
        sourceTotal > 0
          ? ` from ${sourceTotal} source${sourceTotal === 1 ? "" : "s"}`
          : ""
      }${
        !grounding.semantic_available
          ? " using keyword & graph lookup"
          : ""
      }.`,
      outcome: "done",
    });
  } else {
    steps.push({
      id: "search",
      title: "Searched relevant knowledge",
      detail:
        grounding.status === "degraded"
          ? "Knowledge lookup encountered a temporary limitation on the server."
          : "Checked your active knowledge base — no stored facts matched this question.",
      outcome: grounding.status === "degraded" ? "warning" : "empty",
    });
  }

  if (factTotal > 0) {
    const parts: string[] = [];
    if (grounding.counts.verified_facts > 0) {
      parts.push(
        `${grounding.counts.verified_facts} verified fact${
          grounding.counts.verified_facts === 1 ? "" : "s"
        }`
      );
    }
    if (grounding.counts.unverified_facts > 0) {
      parts.push(
        `${grounding.counts.unverified_facts} unverified fact${
          grounding.counts.unverified_facts === 1 ? "" : "s"
        }`
      );
    }
    steps.push({
      id: "facts",
      title: "Checked related facts & relationships",
      detail: `Reviewed ${parts.join(" and ")}.`,
      outcome: "done",
    });
  }

  const ruleCount = grounding.rule_refs.length;
  const hasInferenceActivity =
    ruleCount > 0 ||
    grounding.counts.derived_facts > 0 ||
    grounding.counts.emitted_flags > 0 ||
    grounding.counts.conflicts > 0;

  if (hasInferenceActivity) {
    const outcomes: string[] = [];
    if (ruleCount > 0) {
      outcomes.push(`evaluated ${ruleCount} rule${ruleCount === 1 ? "" : "s"}`);
    }
    if (grounding.counts.derived_facts > 0) {
      outcomes.push(
        `derived ${grounding.counts.derived_facts} conclusion${
          grounding.counts.derived_facts === 1 ? "" : "s"
        }`
      );
    }
    if (grounding.counts.emitted_flags > 0) {
      outcomes.push(
        `raised ${grounding.counts.emitted_flags} insight flag${
          grounding.counts.emitted_flags === 1 ? "" : "s"
        }`
      );
    }
    if (grounding.counts.conflicts > 0) {
      outcomes.push(
        `detected ${grounding.counts.conflicts} conflict${
          grounding.counts.conflicts === 1 ? "" : "s"
        }`
      );
    }

    steps.push({
      id: "reasoning",
      title: "Applied rules & deterministic inference",
      detail:
        outcomes.length > 0
          ? `${outcomes[0].charAt(0).toUpperCase()}${outcomes[0].slice(1)}${
              outcomes.length > 1 ? `, ${outcomes.slice(1).join(", ")}` : ""
            }.`
          : "Evaluated applicable reasoning rules.",
      outcome:
        grounding.counts.conflicts > 0 ||
        grounding.reasoning_truncated ||
        !grounding.reasoning_complete
          ? "warning"
          : "done",
    });
  }

  if (toolExecutions.length > 0) {
    const anyFailed = toolExecutions.some((t) => t.status !== "succeeded");
    const toolText = toolExecutions
      .map(
        (t) =>
          `${formatFriendlyToolName(t.tool)} (${t.status})`
      )
      .join(", ");
    steps.push({
      id: "tools",
      title: "Used authorized read-only tools",
      detail: toolText,
      outcome: anyFailed ? "warning" : "done",
    });
  }

  const hasDirectOrRuleEvidence =
    grounding.counts.verified_facts > 0 ||
    grounding.counts.derived_facts > 0 ||
    ruleCount > 0;

  steps.push({
    id: "answer",
    title:
      grounding.status === "degraded"
        ? "Prepared fallback response"
        : grounding.status === "empty"
          ? "Prepared response"
          : "Prepared evidence-grounded answer",
    detail:
      grounding.status === "degraded"
        ? "Prepared a fallback response while full grounding was unavailable."
        : grounding.status === "empty"
          ? "Answered honestly while noting no matching stored facts were found."
          : hasDirectOrRuleEvidence
            ? "Synthesized an explanation backed by retrieved facts and rule outcomes."
            : "Synthesized an answer using available grounding context.",
    outcome:
      grounding.status === "degraded"
        ? "warning"
        : grounding.status === "empty"
          ? "empty"
          : "done",
  });

  return steps;
}

function sanitizeStringArray(raw: unknown, maxItems: number, maxLen: number): string[] {
  if (!Array.isArray(raw)) {
    return [];
  }
  const out: string[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (out.length >= maxItems) {
      break;
    }
    const clean = sanitizeDisplayString(item, maxLen);
    if (clean && !seen.has(clean)) {
      seen.add(clean);
      out.push(clean);
    }
  }
  return out;
}

/**
 * Safely extract compact Milestone 7 cognitive plan & lifecycle metadata when
 * emitted by the backend. Returns null when absent or invalid.
 */
export function extractCognitivePlan(message: Message): CognitivePlanSummary | null {
  if (message.role !== "assistant" || !isPlainRecord(message.metadata)) {
    return null;
  }
  const raw = message.metadata.cognitive_plan;
  if (!isPlainRecord(raw)) {
    return null;
  }
  const domain = sanitizeDisplayString(raw.domain, 64);
  if (!domain) {
    return null;
  }
  const capabilities = sanitizeStringArray(raw.capabilities, 8, 64);
  const subtasks = sanitizeStringArray(raw.subtasks, 6, 96);
  const phasesCompleted = sanitizeStringArray(raw.phases_completed, 10, 40);
  const phasesIncomplete = sanitizeStringArray(raw.phases_incomplete, 10, 40);
  const constraints = sanitizeStringArray(raw.constraints, 6, 80);
  const rawSubCount = raw.subtask_count;
  const subtaskCount =
    typeof rawSubCount === "number" && Number.isFinite(rawSubCount) && rawSubCount >= 0
      ? Math.min(20, Math.floor(rawSubCount))
      : subtasks.length;

  return {
    domain,
    capabilities,
    subtaskCount,
    subtasks,
    phasesCompleted,
    phasesIncomplete,
    constraints,
    verified: raw.verified === true,
    ambiguous: raw.ambiguous === true,
  };
}

export function extractMemoryUsage(message: Message): MemoryUsageSummary | null {
  if (message.role !== "assistant" || !isPlainRecord(message.metadata)) {
    return null;
  }
  const raw = message.metadata.memory;
  if (!isPlainRecord(raw)) {
    return null;
  }
  const rawCount = raw.count;
  const count =
    typeof rawCount === "number" && Number.isFinite(rawCount) && rawCount >= 0
      ? Math.min(50, Math.floor(rawCount))
      : 0;
  const keys = sanitizeStringArray(raw.keys, 8, 80);
  const used = raw.used === true && (count > 0 || keys.length > 0);
  if (!used) {
    return null;
  }
  return {
    used,
    count: Math.max(count, keys.length),
    keys,
    truncated: raw.truncated === true,
  };
}

const VALID_MEMORY_CATEGORIES: ReadonlySet<MemoryProposalSummary["category"]> = new Set([
  "preference",
  "fact",
  "project_context",
  "goal",
  "constraint",
]);

export function extractMemoryProposal(message: Message): MemoryProposalSummary | null {
  if (message.role !== "assistant" || !isPlainRecord(message.metadata)) {
    return null;
  }
  const raw = message.metadata.memory_proposal;
  if (!isPlainRecord(raw)) {
    return null;
  }
  const catRaw = typeof raw.category === "string" ? raw.category.trim().toLowerCase() : "";
  if (!VALID_MEMORY_CATEGORIES.has(catRaw as MemoryProposalSummary["category"])) {
    return null;
  }
  const memoryKey = sanitizeDisplayString(raw.memory_key, 80);
  const content = sanitizeDisplayString(raw.content, 280);
  if (!memoryKey || !content) {
    return null;
  }
  const reason = sanitizeDisplayString(raw.reason, 80) || "user_explicit_remember_request";
  return {
    category: catRaw as MemoryProposalSummary["category"],
    memoryKey,
    content,
    reason,
  };
}

function sanitizeHttpUrl(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > 1024) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
      return null;
    }
    if (parsed.username || parsed.password) {
      return null;
    }
    return parsed.toString();
  } catch {
    return null;
  }
}

export function extractResearchSummary(message: Message): ResearchSummary | null {
  if (message.role !== "assistant" || !isPlainRecord(message.metadata)) {
    return null;
  }
  const raw = message.metadata.research;
  if (!isPlainRecord(raw)) {
    return null;
  }
  const status = sanitizeDisplayString(raw.status, 32) || "researched";
  const rawCount = raw.source_count;
  const sourceCount =
    typeof rawCount === "number" && Number.isFinite(rawCount) && rawCount >= 0
      ? Math.min(20, Math.floor(rawCount))
      : 0;
  const rawCitations = Array.isArray(message.metadata.research_citations)
    ? message.metadata.research_citations
    : Array.isArray(raw.citations)
      ? raw.citations
      : [];
  const citations: ResearchCitationItem[] = [];
  const seenUrls = new Set<string>();
  for (const entry of rawCitations) {
    if (citations.length >= 6 || !isPlainRecord(entry)) continue;
    const safeUrl = sanitizeHttpUrl(entry.url);
    if (!safeUrl || seenUrls.has(safeUrl)) continue;
    seenUrls.add(safeUrl);
    const title = sanitizeDisplayString(entry.title, 96) || safeUrl;
    const domain = sanitizeDisplayString(entry.domain, 64) || "";
    citations.push({ title, url: safeUrl, domain });
  }
  const errorReason = sanitizeDisplayString(raw.error_reason, 64) || null;
  if (sourceCount === 0 && citations.length === 0 && !errorReason) {
    return null;
  }
  return {
    status,
    sourceCount: Math.max(sourceCount, citations.length),
    hasContradictions: raw.has_contradictions === true,
    citations,
    errorReason,
  };
}

export function extractVerificationSummary(
  message: Message
): VerificationSummary | null {
  if (message.role !== "assistant" || !isPlainRecord(message.metadata)) {
    return null;
  }
  const raw = message.metadata.verification;
  if (!isPlainRecord(raw)) {
    return null;
  }
  const statusRaw = typeof raw.status === "string" ? raw.status.trim() : "";
  const status: VerificationSummary["status"] =
    statusRaw === "corrected"
      ? "corrected"
      : statusRaw === "warnings"
        ? "warnings"
        : "verified";
  const attempts =
    typeof raw.attempts === "number" && Number.isFinite(raw.attempts) && raw.attempts >= 1
      ? Math.min(5, Math.floor(raw.attempts))
      : 1;
  return {
    status,
    passed: raw.passed === true,
    corrected: raw.corrected === true,
    attempts,
    issueCodes: sanitizeStringArray(raw.issue_codes, 5, 64),
  };
}

export function extractExecutionTrace(
  message: Pick<Message, "role" | "metadata">
): ExecutionTraceStep[] {
  if (message.role !== "assistant" || !isPlainRecord(message.metadata)) {
    return [];
  }
  const raw = message.metadata.execution_trace;
  if (!Array.isArray(raw)) {
    return [];
  }
  const steps: ExecutionTraceStep[] = [];
  for (const entry of raw) {
    if (steps.length >= 12) {
      break;
    }
    if (!isPlainRecord(entry)) {
      continue;
    }
    const stage = sanitizeDisplayString(entry.stage, 48);
    const status = sanitizeDisplayString(entry.status, 48);
    if (stage && status) {
      steps.push({ stage, status });
    }
  }
  return steps;
}

export function extractAutonomousAcquisition(
  message: Message
): AutonomousAcquisitionSummary | null {
  if (message.role !== "assistant" || !isPlainRecord(message.metadata)) {
    return null;
  }
  const raw = message.metadata.autonomous_acquisition;
  if (!isPlainRecord(raw)) {
    return null;
  }
  const rawCounts = isPlainRecord(raw.counts) ? raw.counts : {};
  const toCount = (v: unknown): number =>
    typeof v === "number" && Number.isFinite(v) && v >= 0
      ? Math.min(500, Math.floor(v))
      : 0;

  const epistemicSummary: Record<string, number> = {};
  if (isPlainRecord(raw.epistemic_summary)) {
    for (const [k, v] of Object.entries(raw.epistemic_summary)) {
      if (typeof v === "number" && Number.isFinite(v) && v >= 0) {
        epistemicSummary[k] = Math.floor(v);
      }
    }
  }

  const archivedRules: Array<{ id: string; slug: string; name: string }> = [];
  if (Array.isArray(raw.archived_rules)) {
    for (const entry of raw.archived_rules.slice(0, 5)) {
      if (typeof entry === "string") {
        const clean = sanitizeDisplayString(entry, 240);
        if (clean) {
          const m = clean.match(/^(.+?)\s+\(([^)]+)\)\s+\[([^\]]+)\]$/);
          if (m) {
            archivedRules.push({
              id: m[3].slice(0, 64),
              slug: m[2].slice(0, 80),
              name: m[1].slice(0, 120),
            });
          } else {
            archivedRules.push({
              id: clean.slice(0, 64),
              slug: clean.slice(0, 80),
              name: clean.slice(0, 120),
            });
          }
        }
      } else if (isPlainRecord(entry)) {
        const id = sanitizeDisplayString(entry.id, 64);
        const slug = sanitizeDisplayString(entry.slug, 80);
        const name = sanitizeDisplayString(entry.name, 120);
        if (id && name) {
          archivedRules.push({ id, slug: slug || id, name });
        }
      }
    }
  }

  const intent = sanitizeDisplayString(raw.intent, 48) || "autonomous_acquisition";
  const proposalId = sanitizeDisplayString(raw.proposal_id, 64) || null;
  const sourceId = sanitizeDisplayString(raw.source_id, 64) || null;
  const title = sanitizeDisplayString(raw.title, 180) || "Autonomous Knowledge";
  const originalFormat = sanitizeDisplayString(raw.original_format, 32) || "plain_text";
  const lifecycleStage =
    sanitizeDisplayString(raw.lifecycle_stage, 32) || "persisted";
  const summaryText = sanitizeDisplayString(raw.summary_text, 280) || "";
  const version =
    typeof raw.version === "number" && Number.isFinite(raw.version)
      ? Math.floor(raw.version)
      : null;

  return {
    intent,
    proposalId,
    version,
    sourceId,
    title,
    originalFormat,
    lifecycleStage,
    deduplicated: raw.deduplicated === true,
    actionRequired: raw.action_required === true,
    sensitiveBlocked: raw.sensitive_blocked === true,
    counts: {
      factsExtracted: toCount(rawCounts.facts_extracted),
      factsPersisted: toCount(rawCounts.facts_persisted),
      rulesIdentified: toCount(rawCounts.rules_identified),
      rulesActivated: toCount(rawCounts.rules_activated),
      conflicts: toCount(rawCounts.conflicts),
      ambiguities: toCount(rawCounts.ambiguities),
      segments: toCount(rawCounts.segments),
    },
    epistemicSummary,
    factSummaries: sanitizeStringArray(raw.fact_summaries, 6, 220),
    ruleSummaries: sanitizeStringArray(raw.rule_summaries, 5, 180),
    conflictSummaries: sanitizeStringArray(raw.conflict_summaries, 5, 220),
    ambiguityMessages: sanitizeStringArray(raw.ambiguity_messages, 4, 220),
    injectionWarnings: sanitizeStringArray(raw.injection_warnings, 3, 180),
    derivedPreviews: sanitizeStringArray(raw.derived_previews, 4, 220),
    archivedRules,
    archivedFacts: sanitizeStringArray(raw.archived_facts, 5, 220),
    summaryText,
  };
}
