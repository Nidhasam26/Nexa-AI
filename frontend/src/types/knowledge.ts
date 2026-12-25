export type KnowledgeScope = "system" | "user";
export type KnowledgeStatus = "active" | "archived" | "deleted";
export type ListableKnowledgeStatus = "active" | "archived";

export type SourceType =
  | "manual"
  | "document"
  | "system_seed"
  | "import"
  | "rule_derived";

export type ObjectDatatype =
  | "string"
  | "number"
  | "boolean"
  | "datetime"
  | "json";

export type FactPolarity = "affirmed" | "negated";

export type VerificationStatus =
  | "unverified"
  | "verified"
  | "disputed"
  | "deprecated";

export interface KnowledgeEntity {
  id: string;
  scope: KnowledgeScope;
  owner_id: string | null;
  slug: string;
  name: string;
  entity_type: string;
  description: string;
  aliases: string[];
  metadata: Record<string, unknown>;
  status: KnowledgeStatus;
  version: number;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CreateKnowledgeEntityRequest {
  slug: string;
  name: string;
  entity_type: string;
  description?: string | null;
  aliases?: string[] | null;
  metadata?: Record<string, unknown> | null;
}

export interface KnowledgeRelation {
  id: string;
  scope: KnowledgeScope;
  owner_id: string | null;
  slug: string;
  name: string;
  description: string;
  is_symmetric: boolean;
  is_transitive: boolean;
  is_functional: boolean;
  allows_cycles: boolean;
  allows_self_loop: boolean;
  metadata: Record<string, unknown>;
  status: KnowledgeStatus;
  version: number;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CreateKnowledgeRelationRequest {
  slug: string;
  name: string;
  description?: string | null;
  is_symmetric?: boolean;
  is_transitive?: boolean;
  is_functional?: boolean;
  allows_cycles?: boolean;
  allows_self_loop?: boolean;
  metadata?: Record<string, unknown> | null;
}

export interface KnowledgeSource {
  id: string;
  scope: KnowledgeScope;
  owner_id: string | null;
  source_type: SourceType;
  title: string;
  uri: string | null;
  content_hash: string | null;
  metadata: Record<string, unknown>;
  status: KnowledgeStatus;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeDocumentSegment {
  id: string;
  source_id: string;
  scope: KnowledgeScope;
  owner_id: string | null;
  segment_index: number;
  locator: string;
  heading_path: string[];
  content: string;
  content_hash: string;
  char_count: number;
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeFactEvidence {
  id: string;
  fact_id: string;
  source_id: string;
  excerpt: string;
  locator: string;
  source_confidence: number;
  observed_at: string;
  created_at: string;
}

export interface KnowledgeFact {
  id: string;
  scope: KnowledgeScope;
  owner_id: string | null;
  subject_entity_id: string;
  relation_id: string;
  object_entity_id: string | null;
  object_value: string | null;
  object_datatype: ObjectDatatype | null;
  polarity: FactPolarity;
  confidence: number;
  verification_status: VerificationStatus;
  valid_from: string | null;
  valid_until: string | null;
  superseded_by_fact_id: string | null;
  verified_by_user_id: string | null;
  verified_at: string | null;
  metadata: Record<string, unknown>;
  status: KnowledgeStatus;
  version: number;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
  evidence: KnowledgeFactEvidence[];
}

export interface EvidenceCreateRequest {
  source_id: string;
  excerpt?: string;
  locator?: string;
  source_confidence?: number;
}

export interface CreateKnowledgeFactRequest {
  subject_entity_id: string;
  relation_id: string;
  object_entity_id?: string | null;
  object_value?: string | null;
  object_datatype?: ObjectDatatype | null;
  polarity?: FactPolarity;
  confidence?: number;
  verification_status?: VerificationStatus;
  evidence: EvidenceCreateRequest[];
}

export interface UpdateKnowledgeFactRequest {
  expected_version: number;
  confidence?: number | null;
  verification_status?: VerificationStatus | null;
}

export interface IngestJsonBundleRequest {
  title: string;
  raw_json: string;
  uri?: string | null;
  metadata?: Record<string, unknown> | null;
}

export interface IngestCsvTriplesRequest {
  title: string;
  raw_csv: string;
  uri?: string | null;
  metadata?: Record<string, unknown> | null;
}

export interface IngestDocumentRequest {
  title: string;
  format: "plain_text" | "markdown";
  content: string;
  uri?: string | null;
  source_type?: SourceType;
  max_segment_chars?: number;
}

export interface AcquisitionResponse {
  source: KnowledgeSource;
  deduplicated: boolean;
  entities_created: number;
  entities_reused: number;
  relations_created: number;
  relations_reused: number;
  facts_created: number;
  facts_deduplicated: number;
  segments_created: number;
  segments: KnowledgeDocumentSegment[];
  facts: KnowledgeFact[];
}

export type ComparisonOperator =
  | "eq"
  | "ne"
  | "gt"
  | "gte"
  | "lt"
  | "lte"
  | "in"
  | "not_in"
  | "contains"
  | "starts_with";

export type ListLiteralDatatype = "string" | "number" | "boolean" | "datetime";

export type RuleTerm =
  | { kind: "var"; name: string }
  | { kind: "entity_ref"; entity_slug: string; scope?: KnowledgeScope | null }
  | {
      kind: "literal";
      value: string;
      datatype: "string" | "number" | "boolean" | "datetime";
    }
  | {
      kind: "literal_list";
      datatype: ListLiteralDatatype;
      values: string[];
    };

export type RuleCondition =
  | { node_type: "and"; children: RuleCondition[] }
  | { node_type: "or"; children: RuleCondition[] }
  | { node_type: "not"; child: RuleCondition }
  | {
      node_type: "fact_pattern";
      subject: RuleTerm;
      relation_slug: string;
      relation_scope?: KnowledgeScope | null;
      object: RuleTerm;
      polarity?: FactPolarity;
      min_confidence?: number | null;
      verification_statuses?: VerificationStatus[];
    }
  | {
      node_type: "entity_type";
      entity: RuleTerm;
      entity_type: string;
    }
  | {
      node_type: "comparison";
      left: RuleTerm;
      operator: ComparisonOperator;
      right: RuleTerm;
    };

export type RuleFlagSeverity = "info" | "warning" | "critical";
export type RuleConfidenceMode = "fixed" | "min_premise" | "product_premise";

export type RuleConclusion =
  | {
      conclusion_type: "assert_fact";
      subject: RuleTerm;
      relation_slug: string;
      relation_scope?: KnowledgeScope | null;
      object: RuleTerm;
      polarity?: FactPolarity;
      confidence_mode?: RuleConfidenceMode;
      confidence_value?: number | null;
    }
  | {
      conclusion_type: "emit_flag";
      flag_code: string;
      target: RuleTerm;
      severity: RuleFlagSeverity;
      message_template: string;
    };

export interface KnowledgeRule {
  id: string;
  scope: KnowledgeScope;
  owner_id: string | null;
  slug: string;
  name: string;
  description: string;
  status: KnowledgeStatus;
  is_enabled: boolean;
  priority: number;
  specificity: number;
  ast_schema_version: number;
  condition: RuleCondition;
  conclusions: RuleConclusion[];
  source_id: string | null;
  source_locator: string;
  version: number;
  metadata: Record<string, unknown>;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CreateKnowledgeRuleRequest {
  slug: string;
  name: string;
  description?: string | null;
  condition: RuleCondition | Record<string, unknown>;
  conclusions: Array<RuleConclusion | Record<string, unknown>>;
  is_enabled?: boolean;
  priority?: number;
  source_id?: string | null;
  source_locator?: string;
}

export interface UpdateKnowledgeRuleRequest {
  expected_version: number;
  name?: string | null;
  description?: string | null;
  condition?: RuleCondition | Record<string, unknown> | null;
  conclusions?: Array<RuleConclusion | Record<string, unknown>> | null;
  is_enabled?: boolean | null;
  priority?: number | null;
  source_id?: string | null;
  source_locator?: string | null;
}

export interface ForwardReasoningRequest {
  include_system?: boolean;
  conflict_policy?: "mark_disputed" | "prefer_higher_priority" | "fail_on_conflict";
  persist_derived?: boolean;
}

export interface DerivedFactPreview {
  canonical_key: string;
  subject_entity_id: string;
  relation_id: string;
  object_entity_id: string | null;
  object_value: string | null;
  object_datatype: ObjectDatatype | null;
  polarity: FactPolarity;
  confidence: number;
  verification_status: VerificationStatus;
  derived_by_rule_id: string;
  derived_by_rule_slug: string;
  derived_by_rule_version: number;
  derived_by_rule_scope: KnowledgeScope;
}

export interface EmittedFlagPreview {
  rule_id: string;
  rule_slug: string;
  rule_version: number;
  flag_code: string;
  target_entity_id: string;
  severity: RuleFlagSeverity;
  message: string;
}

export interface InferenceConflictPreview {
  conflict_type: string;
  resolution: string;
  subject_entity_id: string;
  relation_id: string;
  candidate_key: string;
  existing_key: string;
}

export interface InferenceStatsPreview {
  iterations: number;
  strata_evaluated: number;
  rules_loaded: number;
  rule_evaluations: number;
  facts_loaded: number;
  facts_derived: number;
  flags_emitted: number;
  conflicts_detected: number;
  snapshot_truncated: boolean;
  trace_truncated: boolean;
}

export interface ProofNodeResponse {
  kind: "fact" | "rule";
  fact_key: string;
  fact_id: string | null;
  rule_id: string | null;
  rule_slug: string | null;
  rule_version: number | null;
  confidence: number;
  bindings: Record<string, string>;
  children: ProofNodeResponse[];
}

export interface BackwardReasoningRequest {
  subject_entity_id: string;
  relation_id: string;
  object_entity_id?: string | null;
  object_value?: string | null;
  object_datatype?: ObjectDatatype | null;
  polarity?: FactPolarity;
  include_system?: boolean;
}

export interface BackwardChainResponse {
  proved: boolean;
  status: "proved" | "not_proved" | "indeterminate";
  confidence: number | null;
  proof_tree: ProofNodeResponse | null;
  supporting_fact_ids: string[];
  conflicts: InferenceConflictPreview[];
  termination_reason: string;
  complete: boolean;
  truncated: boolean;
}

export interface TraceStepPreview {
  iteration: number;
  stratum: number;
  rule_id: string;
  rule_slug: string;
  rule_version: number;
  rule_scope: KnowledgeScope;
  matched: boolean;
  match_count: number;
  derived_keys: string[];
  emitted_flags: string[];
  skipped_reasons: string[];
}

export interface ForwardChainResponse {
  derived_facts: DerivedFactPreview[];
  emitted_flags: EmittedFlagPreview[];
  conflicts: InferenceConflictPreview[];
  termination_reason: string;
  complete: boolean;
  truncated: boolean;
  trace: {
    stats: InferenceStatsPreview;
    steps?: TraceStepPreview[];
  };
}
