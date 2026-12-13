export type AgentScope = "system" | "user";
export type AgentStatus = "active" | "disabled" | "deleted";
export type ListableAgentStatus = "active" | "disabled";

export interface ConversationAgentSummary {
  id: string;
  slug: string;
  name: string;
  scope: AgentScope;
  status: AgentStatus;
  version: number;
  is_default: boolean;
  is_builtin: boolean;
}

export interface AgentResponse {
  id: string;
  slug: string;
  name: string;
  description: string;
  scope: AgentScope;
  owner_id: string | null;
  is_default: boolean;
  is_builtin: boolean;
  status: AgentStatus;
  version: number;
  system_instructions: string;
  model_override: string | null;
  temperature: number | null;
  max_output_tokens: number | null;
  top_p: number | null;
  metadata: Record<string, unknown>;
  disabled_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CreatePrivateAgentRequest {
  slug: string;
  name: string;
  description?: string;
  system_instructions?: string;
  temperature?: number | null;
  max_output_tokens?: number | null;
  top_p?: number | null;
  metadata?: Record<string, unknown> | null;
}

export interface UpdatePrivateAgentRequest {
  expected_version: number;
  name?: string;
  description?: string;
  system_instructions?: string;
  temperature?: number | null;
  max_output_tokens?: number | null;
  top_p?: number | null;
  metadata?: Record<string, unknown> | null;
  status?: ListableAgentStatus;
}

export interface CreateSystemAgentRequest {
  slug: string;
  name: string;
  description?: string;
  system_instructions?: string;
  model_override?: string | null;
  temperature?: number | null;
  max_output_tokens?: number | null;
  top_p?: number | null;
  metadata?: Record<string, unknown> | null;
  is_default?: boolean;
}

export interface UpdateSystemAgentRequest {
  expected_version: number;
  slug?: string;
  name?: string;
  description?: string;
  system_instructions?: string;
  model_override?: string | null;
  temperature?: number | null;
  max_output_tokens?: number | null;
  top_p?: number | null;
  metadata?: Record<string, unknown> | null;
  status?: ListableAgentStatus;
}

export interface SetDefaultAgentRequest {
  expected_version: number;
}

export interface SystemAgentOptionsResponse {
  default_model: string;
  allowed_models: string[];
  max_output_tokens: number;
  max_instructions_length: number;
  max_agents_per_user: number;
}

/**
 * Assistant execution provenance persisted in `Message.metadata`.
 * Keeps agent and future Knowledge Engine provenance fields (sources, facts,
 * rule traces, inference results, evidence) cleanly typed and optional for
 * backward compatibility with legacy conversations.
 */
export interface AgentExecutionProvenance {
  agent_id?: string;
  agent_slug?: string;
  agent_version?: number;
  agent_scope?: AgentScope;
  knowledge_sources?: readonly Record<string, unknown>[];
  rule_traces?: readonly Record<string, unknown>[];
  evidence?: readonly Record<string, unknown>[];
}
