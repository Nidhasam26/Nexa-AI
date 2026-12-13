import { apiRequest } from "@/lib/api";
import type { PageResponse } from "@/types/api";
import type {
  AgentResponse,
  AgentScope,
  CreatePrivateAgentRequest,
  CreateSystemAgentRequest,
  ListableAgentStatus,
  SetDefaultAgentRequest,
  SystemAgentOptionsResponse,
  UpdatePrivateAgentRequest,
  UpdateSystemAgentRequest,
} from "@/types/agent";

export interface ListAgentsParams {
  scope?: AgentScope;
  status?: ListableAgentStatus;
  limit?: number;
  offset?: number;
}

export function listAgents(
  params: ListAgentsParams = {},
  signal?: AbortSignal
): Promise<PageResponse<AgentResponse>> {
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
  return apiRequest<PageResponse<AgentResponse>>(
    `/api/v1/agents${query ? `?${query}` : ""}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function getAgent(
  agentId: string,
  signal?: AbortSignal
): Promise<AgentResponse> {
  return apiRequest<AgentResponse>(
    `/api/v1/agents/${encodeURIComponent(agentId)}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function createPrivateAgent(
  payload: CreatePrivateAgentRequest
): Promise<AgentResponse> {
  return apiRequest<AgentResponse>("/api/v1/agents", {
    method: "POST",
    body: payload,
    auth: true,
  });
}

export function updatePrivateAgent(
  agentId: string,
  payload: UpdatePrivateAgentRequest
): Promise<AgentResponse> {
  return apiRequest<AgentResponse>(
    `/api/v1/agents/${encodeURIComponent(agentId)}`,
    {
      method: "PATCH",
      body: payload,
      auth: true,
    }
  );
}

export function deletePrivateAgent(agentId: string): Promise<void> {
  return apiRequest<void>(`/api/v1/agents/${encodeURIComponent(agentId)}`, {
    method: "DELETE",
    auth: true,
  });
}

export function getSystemAgentOptions(
  signal?: AbortSignal
): Promise<SystemAgentOptionsResponse> {
  return apiRequest<SystemAgentOptionsResponse>("/api/v1/agents/system/options", {
    method: "GET",
    auth: true,
    signal,
  });
}

export function createSystemAgent(
  payload: CreateSystemAgentRequest
): Promise<AgentResponse> {
  return apiRequest<AgentResponse>("/api/v1/agents/system", {
    method: "POST",
    body: payload,
    auth: true,
  });
}

export function updateSystemAgent(
  agentId: string,
  payload: UpdateSystemAgentRequest
): Promise<AgentResponse> {
  return apiRequest<AgentResponse>(
    `/api/v1/agents/system/${encodeURIComponent(agentId)}`,
    {
      method: "PATCH",
      body: payload,
      auth: true,
    }
  );
}

export function setDefaultSystemAgent(
  agentId: string,
  payload: SetDefaultAgentRequest
): Promise<AgentResponse> {
  return apiRequest<AgentResponse>(
    `/api/v1/agents/system/${encodeURIComponent(agentId)}/set-default`,
    {
      method: "POST",
      body: payload,
      auth: true,
    }
  );
}

export function deleteSystemAgent(agentId: string): Promise<void> {
  return apiRequest<void>(
    `/api/v1/agents/system/${encodeURIComponent(agentId)}`,
    {
      method: "DELETE",
      auth: true,
    }
  );
}
