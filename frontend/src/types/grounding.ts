export type GroundingStatus = "disabled" | "grounded" | "empty" | "degraded";
export type ActiveGroundingStatus = Exclude<GroundingStatus, "disabled">;
export type EpistemicStatus =
  | "verified"
  | "conflict_detected"
  | "insufficient_knowledge"
  | "partially_supported";
export type SemanticDegradedReason = "not_configured" | "unavailable";
export type GroundingBadgeVariant = "grounded" | "incomplete" | "degraded" | "empty";

export interface EpistemicLayerCounts {
  stored_fact: number;
  inferred_conclusion: number;
  general_llm_context: boolean;
}

export interface ExecutionTraceStep {
  stage: string;
  status: string;
}

export interface GroundingCounts {
  verified_facts: number;
  unverified_facts: number;
  derived_facts: number;
  emitted_flags: number;
  conflicts: number;
  semantic_hits: number;
}

/** Optional rich display item types for future backend enrichment (never fabricated). */
export interface GroundedFactItem {
  id: string;
  statement: string;
  verification_status: "verified" | "unverified" | "disputed";
  confidence?: number;
  source_ids?: string[];
}

export interface DerivedConclusionItem {
  statement: string;
  rule_ref: string;
  confidence?: number;
  polarity?: "affirmed" | "negated";
  verification_status?: string;
}

export interface EmittedFlagItem {
  flag_code: string;
  severity?: "info" | "warning" | "critical";
  message?: string;
  rule_ref?: string;
}

export interface GroundingConflictItem {
  conflict_type: string;
  resolution: string;
  summary?: string;
}

export interface GroundingSourceItem {
  id: string;
  title?: string;
  source_type?: string;
  score?: number;
}

export interface KnowledgeGroundingMetadata {
  enabled: true;
  status: ActiveGroundingStatus;
  epistemic_status?: EpistemicStatus;
  hybrid_reranked?: boolean;
  epistemic_layers?: EpistemicLayerCounts;
  reasoning_complete: boolean;
  reasoning_truncated: boolean;
  termination_reason: string;
  graph_truncated: boolean;
  semantic_available: boolean;
  semantic_degraded_reason?: SemanticDegradedReason;
  counts: GroundingCounts;
  fact_ids: string[];
  source_ids: string[];
  rule_refs: string[];
  flag_codes: string[];
  derived_summaries?: string[];
  flag_summaries?: string[];
  conflict_summaries?: string[];
  // Optional forward-compatible rich display lists
  verified_facts?: GroundedFactItem[];
  unverified_facts?: GroundedFactItem[];
  derived_facts?: DerivedConclusionItem[];
  emitted_flags?: EmittedFlagItem[];
  conflicts?: GroundingConflictItem[];
  sources?: GroundingSourceItem[];
}

export interface ToolExecutionSummaryItem {
  tool: string;
  version?: string;
  status: string;
  duration_ms?: number;
  error?: string;
}

export type TurnIntentKind =
  | "clarification"
  | "general_chat"
  | "rule_reasoning"
  | "relationship_query"
  | "document_query"
  | "tool_task"
  | "fact_lookup"
  | "knowledge_acquisition"
  | "knowledge_query";

export interface IntentRouteSummary {
  intent: TurnIntentKind;
  confidence: "high" | "medium";
  knowledge_enabled: boolean;
  reasoning_enabled: boolean;
  tools_enabled: boolean;
}

export interface GroundingSummaryBadge {
  variant: GroundingBadgeVariant;
  label: string;
  isIncomplete: boolean;
}

export type EvidenceSectionKey =
  | "knowledge_used"
  | "reasoning_process"
  | "supporting_evidence"
  | "unverified_information"
  | "conflicts_limitations"
  | "knowledge_retrieved"
  | "evidence_provenance";

export interface KnowledgeClassificationSummary {
  hasStoredFacts: boolean;
  storedFactCount: number;
  verifiedFactCount: number;
  unverifiedFactCount: number;
  hasInferredConclusions: boolean;
  inferredCount: number;
  activatedRules: string[];
  hasActivatedRules: boolean;
  hasConflicts: boolean;
  conflictCount: number;
  hasInsufficientEvidence: boolean;
  sourceCount: number;
}

export interface CognitivePlanSummary {
  domain: string;
  capabilities: string[];
  subtaskCount: number;
  subtasks: string[];
  phasesCompleted: string[];
  phasesIncomplete: string[];
  constraints: string[];
  verified: boolean;
  ambiguous: boolean;
}

export interface MemoryUsageSummary {
  used: boolean;
  count: number;
  keys: string[];
  truncated: boolean;
}

export interface MemoryProposalSummary {
  category: "preference" | "fact" | "project_context" | "goal" | "constraint";
  memoryKey: string;
  content: string;
  reason: string;
}

export interface ResearchCitationItem {
  title: string;
  url: string;
  domain: string;
}

export interface ResearchSummary {
  status: string;
  sourceCount: number;
  hasContradictions: boolean;
  citations: ResearchCitationItem[];
  errorReason: string | null;
}

export interface VerificationSummary {
  status: "verified" | "corrected" | "warnings";
  passed: boolean;
  corrected: boolean;
  attempts: number;
  issueCodes: string[];
}

export interface AutonomousAcquisitionSummary {
  intent: string;
  proposalId: string | null;
  version: number | null;
  sourceId: string | null;
  title: string;
  originalFormat: string;
  lifecycleStage: string;
  deduplicated: boolean;
  actionRequired: boolean;
  sensitiveBlocked: boolean;
  counts: {
    factsExtracted: number;
    factsPersisted: number;
    rulesIdentified: number;
    rulesActivated: number;
    conflicts: number;
    ambiguities: number;
    segments: number;
  };
  epistemicSummary: Record<string, number>;
  factSummaries: string[];
  ruleSummaries: string[];
  conflictSummaries: string[];
  ambiguityMessages: string[];
  injectionWarnings: string[];
  derivedPreviews: string[];
  archivedRules: Array<{ id: string; slug: string; name: string }>;
  archivedFacts?: string[];
  summaryText: string;
}
