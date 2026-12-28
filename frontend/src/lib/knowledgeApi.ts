import { apiRequest } from "@/lib/api";
import type { PageResponse } from "@/types/api";
import type {
  AcquisitionResponse,
  AutonomousIngestFileRequest,
  AutonomousIngestTextRequest,
  AutonomousProposal,
  BackwardChainResponse,
  BackwardReasoningRequest,
  CreateKnowledgeEntityRequest,
  CreateKnowledgeFactRequest,
  CreateKnowledgeRelationRequest,
  CreateKnowledgeRuleRequest,
  ForwardChainResponse,
  ForwardReasoningRequest,
  IngestCsvTriplesRequest,
  IngestDocumentRequest,
  IngestJsonBundleRequest,
  KnowledgeDocumentSegment,
  KnowledgeEntity,
  KnowledgeFact,
  KnowledgeRelation,
  KnowledgeRule,
  KnowledgeScope,
  KnowledgeSource,
  ListableKnowledgeStatus,
  ResolveAutonomousProposalRequest,
  SourceType,
  UpdateKnowledgeFactRequest,
  UpdateKnowledgeRuleRequest,
  VerificationStatus,
} from "@/types/knowledge";

export interface ListSourcesParams {
  scope?: KnowledgeScope;
  status?: ListableKnowledgeStatus;
  source_type?: SourceType;
  limit?: number;
  offset?: number;
}

export function listKnowledgeSources(
  params: ListSourcesParams = {},
  signal?: AbortSignal
): Promise<PageResponse<KnowledgeSource>> {
  const search = new URLSearchParams();
  if (params.scope) {
    search.set("scope", params.scope);
  }
  if (params.status) {
    search.set("status", params.status);
  }
  if (params.source_type) {
    search.set("source_type", params.source_type);
  }
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const query = search.toString();
  return apiRequest<PageResponse<KnowledgeSource>>(
    `/api/v1/knowledge/sources${query ? `?${query}` : ""}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function getKnowledgeSource(
  sourceId: string,
  signal?: AbortSignal
): Promise<KnowledgeSource> {
  return apiRequest<KnowledgeSource>(
    `/api/v1/knowledge/sources/${encodeURIComponent(sourceId)}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function listKnowledgeSourceSegments(
  sourceId: string,
  signal?: AbortSignal
): Promise<KnowledgeDocumentSegment[]> {
  return apiRequest<KnowledgeDocumentSegment[]>(
    `/api/v1/knowledge/sources/${encodeURIComponent(sourceId)}/segments`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function archiveKnowledgeSource(
  sourceId: string
): Promise<KnowledgeSource> {
  return apiRequest<KnowledgeSource>(
    `/api/v1/knowledge/sources/${encodeURIComponent(sourceId)}/archive`,
    {
      method: "POST",
      auth: true,
    }
  );
}

export function deleteKnowledgeSource(sourceId: string): Promise<void> {
  return apiRequest<void>(
    `/api/v1/knowledge/sources/${encodeURIComponent(sourceId)}`,
    {
      method: "DELETE",
      auth: true,
    }
  );
}

export function acquireKnowledgeJsonBundle(
  payload: IngestJsonBundleRequest
): Promise<AcquisitionResponse> {
  return apiRequest<AcquisitionResponse>(
    "/api/v1/knowledge/acquire/json-bundle",
    {
      method: "POST",
      body: payload,
      auth: true,
    }
  );
}

export function acquireKnowledgeCsvTriples(
  payload: IngestCsvTriplesRequest
): Promise<AcquisitionResponse> {
  return apiRequest<AcquisitionResponse>(
    "/api/v1/knowledge/acquire/csv-triples",
    {
      method: "POST",
      body: payload,
      auth: true,
    }
  );
}

export function acquireKnowledgeDocument(
  payload: IngestDocumentRequest
): Promise<AcquisitionResponse> {
  return apiRequest<AcquisitionResponse>(
    "/api/v1/knowledge/acquire/document",
    {
      method: "POST",
      body: payload,
      auth: true,
    }
  );
}

export interface ListEntitiesParams {
  scope?: KnowledgeScope;
  status?: ListableKnowledgeStatus;
  entity_type?: string;
  q?: string;
  limit?: number;
  offset?: number;
}

export function listKnowledgeEntities(
  params: ListEntitiesParams = {},
  signal?: AbortSignal
): Promise<PageResponse<KnowledgeEntity>> {
  const search = new URLSearchParams();
  if (params.scope) {
    search.set("scope", params.scope);
  }
  if (params.status) {
    search.set("status", params.status);
  }
  if (params.entity_type) {
    search.set("entity_type", params.entity_type);
  }
  if (params.q) {
    search.set("query", params.q);
  }
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const query = search.toString();
  return apiRequest<PageResponse<KnowledgeEntity>>(
    `/api/v1/knowledge/entities${query ? `?${query}` : ""}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function createKnowledgeEntity(
  payload: CreateKnowledgeEntityRequest
): Promise<KnowledgeEntity> {
  return apiRequest<KnowledgeEntity>("/api/v1/knowledge/entities", {
    method: "POST",
    body: payload,
    auth: true,
  });
}

export function deleteKnowledgeEntity(
  entityId: string,
  expectedVersion: number
): Promise<void> {
  return apiRequest<void>(
    `/api/v1/knowledge/entities/${encodeURIComponent(entityId)}?expected_version=${encodeURIComponent(String(expectedVersion))}`,
    {
      method: "DELETE",
      auth: true,
    }
  );
}

export interface ListRelationsParams {
  scope?: KnowledgeScope;
  status?: ListableKnowledgeStatus;
  limit?: number;
  offset?: number;
}

export function listKnowledgeRelations(
  params: ListRelationsParams = {},
  signal?: AbortSignal
): Promise<PageResponse<KnowledgeRelation>> {
  const search = new URLSearchParams();
  if (params.scope) {
    search.set("scope", params.scope);
  }
  if (params.status) {
    search.set("status", params.status);
  }
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const query = search.toString();
  return apiRequest<PageResponse<KnowledgeRelation>>(
    `/api/v1/knowledge/relations${query ? `?${query}` : ""}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function createKnowledgeRelation(
  payload: CreateKnowledgeRelationRequest
): Promise<KnowledgeRelation> {
  return apiRequest<KnowledgeRelation>("/api/v1/knowledge/relations", {
    method: "POST",
    body: payload,
    auth: true,
  });
}

export function deleteKnowledgeRelation(
  relationId: string,
  expectedVersion: number
): Promise<void> {
  return apiRequest<void>(
    `/api/v1/knowledge/relations/${encodeURIComponent(relationId)}?expected_version=${encodeURIComponent(String(expectedVersion))}`,
    {
      method: "DELETE",
      auth: true,
    }
  );
}

export interface ListFactsParams {
  subject_entity_id?: string;
  object_entity_id?: string;
  relation_id?: string;
  scope?: KnowledgeScope;
  verification_status?: VerificationStatus;
  limit?: number;
  offset?: number;
}

export function listKnowledgeFacts(
  params: ListFactsParams = {},
  signal?: AbortSignal
): Promise<PageResponse<KnowledgeFact>> {
  const search = new URLSearchParams();
  if (params.subject_entity_id) {
    search.set("subject_entity_id", params.subject_entity_id);
  }
  if (params.object_entity_id) {
    search.set("object_entity_id", params.object_entity_id);
  }
  if (params.relation_id) {
    search.set("relation_id", params.relation_id);
  }
  if (params.scope) {
    search.set("scope", params.scope);
  }
  if (params.verification_status) {
    search.set("verification_status", params.verification_status);
  }
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const query = search.toString();
  return apiRequest<PageResponse<KnowledgeFact>>(
    `/api/v1/knowledge/facts${query ? `?${query}` : ""}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function getKnowledgeFact(
  factId: string,
  signal?: AbortSignal
): Promise<KnowledgeFact> {
  return apiRequest<KnowledgeFact>(
    `/api/v1/knowledge/facts/${encodeURIComponent(factId)}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function createKnowledgeFact(
  payload: CreateKnowledgeFactRequest
): Promise<KnowledgeFact> {
  return apiRequest<KnowledgeFact>("/api/v1/knowledge/facts", {
    method: "POST",
    body: payload,
    auth: true,
  });
}

export function updateKnowledgeFact(
  factId: string,
  payload: UpdateKnowledgeFactRequest
): Promise<KnowledgeFact> {
  return apiRequest<KnowledgeFact>(
    `/api/v1/knowledge/facts/${encodeURIComponent(factId)}`,
    {
      method: "PATCH",
      body: payload,
      auth: true,
    }
  );
}

export function deleteKnowledgeFact(
  factId: string,
  expectedVersion: number
): Promise<void> {
  return apiRequest<void>(
    `/api/v1/knowledge/facts/${encodeURIComponent(factId)}?expected_version=${encodeURIComponent(String(expectedVersion))}`,
    {
      method: "DELETE",
      auth: true,
    }
  );
}

export interface ListRulesParams {
  scope?: KnowledgeScope;
  status?: ListableKnowledgeStatus;
  is_enabled?: boolean;
  q?: string;
  limit?: number;
  offset?: number;
}

export function listKnowledgeRules(
  params: ListRulesParams = {},
  signal?: AbortSignal
): Promise<PageResponse<KnowledgeRule>> {
  const search = new URLSearchParams();
  if (params.scope) {
    search.set("scope", params.scope);
  }
  if (params.status) {
    search.set("status", params.status);
  }
  if (params.is_enabled !== undefined) {
    search.set("is_enabled", String(params.is_enabled));
  }
  if (params.q) {
    search.set("q", params.q);
  }
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const query = search.toString();
  return apiRequest<PageResponse<KnowledgeRule>>(
    `/api/v1/knowledge/rules${query ? `?${query}` : ""}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function getKnowledgeRule(
  ruleId: string,
  signal?: AbortSignal
): Promise<KnowledgeRule> {
  return apiRequest<KnowledgeRule>(
    `/api/v1/knowledge/rules/${encodeURIComponent(ruleId)}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function createKnowledgeRule(
  payload: CreateKnowledgeRuleRequest
): Promise<KnowledgeRule> {
  return apiRequest<KnowledgeRule>("/api/v1/knowledge/rules", {
    method: "POST",
    body: payload,
    auth: true,
  });
}

export function updateKnowledgeRule(
  ruleId: string,
  payload: UpdateKnowledgeRuleRequest
): Promise<KnowledgeRule> {
  return apiRequest<KnowledgeRule>(
    `/api/v1/knowledge/rules/${encodeURIComponent(ruleId)}`,
    {
      method: "PATCH",
      body: payload,
      auth: true,
    }
  );
}

export function archiveKnowledgeRule(
  ruleId: string,
  expectedVersion: number
): Promise<KnowledgeRule> {
  return apiRequest<KnowledgeRule>(
    `/api/v1/knowledge/rules/${encodeURIComponent(ruleId)}/archive`,
    {
      method: "POST",
      body: { expected_version: expectedVersion },
      auth: true,
    }
  );
}

export function deleteKnowledgeRule(
  ruleId: string,
  expectedVersion: number
): Promise<void> {
  return apiRequest<void>(
    `/api/v1/knowledge/rules/${encodeURIComponent(ruleId)}?expected_version=${encodeURIComponent(String(expectedVersion))}`,
    {
      method: "DELETE",
      auth: true,
    }
  );
}

export function runForwardReasoning(
  payload: ForwardReasoningRequest = {}
): Promise<ForwardChainResponse> {
  return apiRequest<ForwardChainResponse>(
    "/api/v1/knowledge/reasoning/forward",
    {
      method: "POST",
      body: {
        include_system: payload.include_system ?? true,
        conflict_policy: payload.conflict_policy ?? "mark_disputed",
        persist_derived: payload.persist_derived ?? false,
      },
      auth: true,
    }
  );
}

export function runBackwardReasoning(
  payload: BackwardReasoningRequest
): Promise<BackwardChainResponse> {
  return apiRequest<BackwardChainResponse>(
    "/api/v1/knowledge/reasoning/backward",
    {
      method: "POST",
      body: {
        subject_entity_id: payload.subject_entity_id,
        relation_id: payload.relation_id,
        ...(payload.object_entity_id
          ? { object_entity_id: payload.object_entity_id }
          : {
              object_value: payload.object_value ?? "",
              object_datatype: payload.object_datatype ?? "string",
            }),
        polarity: payload.polarity ?? "affirmed",
        include_system: payload.include_system ?? true,
      },
      auth: true,
    }
  );
}

export function ingestAutonomousFile(
  payload: AutonomousIngestFileRequest
): Promise<AutonomousProposal> {
  return apiRequest<AutonomousProposal>(
    "/api/v1/knowledge/autonomous/ingest-file",
    {
      method: "POST",
      body: payload,
      auth: true,
    }
  );
}

export function ingestAutonomousText(
  payload: AutonomousIngestTextRequest
): Promise<AutonomousProposal> {
  return apiRequest<AutonomousProposal>(
    "/api/v1/knowledge/autonomous/ingest-text",
    {
      method: "POST",
      body: payload,
      auth: true,
    }
  );
}

export function listAutonomousProposals(
  params: { conversation_id?: string; limit?: number; offset?: number } = {},
  signal?: AbortSignal
): Promise<PageResponse<AutonomousProposal>> {
  const search = new URLSearchParams();
  if (params.conversation_id) {
    search.set("conversation_id", params.conversation_id);
  }
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const q = search.toString();
  return apiRequest<PageResponse<AutonomousProposal>>(
    `/api/v1/knowledge/autonomous/proposals${q ? `?${q}` : ""}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function getAutonomousProposal(
  proposalId: string,
  signal?: AbortSignal
): Promise<AutonomousProposal> {
  return apiRequest<AutonomousProposal>(
    `/api/v1/knowledge/autonomous/proposals/${encodeURIComponent(proposalId)}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function resolveAutonomousProposal(
  proposalId: string,
  payload: ResolveAutonomousProposalRequest
): Promise<AutonomousProposal> {
  return apiRequest<AutonomousProposal>(
    `/api/v1/knowledge/autonomous/proposals/${encodeURIComponent(proposalId)}/resolve`,
    {
      method: "POST",
      body: payload,
      auth: true,
    }
  );
}

export function cancelAutonomousProposal(
  proposalId: string
): Promise<AutonomousProposal> {
  return apiRequest<AutonomousProposal>(
    `/api/v1/knowledge/autonomous/proposals/${encodeURIComponent(proposalId)}/cancel`,
    {
      method: "POST",
      auth: true,
    }
  );
}

export function retryAutonomousProposal(
  proposalId: string
): Promise<AutonomousProposal> {
  return apiRequest<AutonomousProposal>(
    `/api/v1/knowledge/autonomous/proposals/${encodeURIComponent(proposalId)}/retry`,
    {
      method: "POST",
      auth: true,
    }
  );
}
