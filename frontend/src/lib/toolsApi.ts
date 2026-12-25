import { apiRequest } from "@/lib/api";

export interface ToolDescriptorItem {
  name: string;
  version: string;
  title: string;
  description: string;
  category: string;
  classification: string;
  availability: string;
  supports_execution: boolean;
}

export interface ToolListResponse {
  tools: ToolDescriptorItem[];
  total: number;
}

export interface ToolExecuteResponse {
  tool_name: string;
  status: string;
  ok: boolean;
  duration_ms: number;
  data?: Record<string, unknown> | null;
  error_category?: string | null;
}

export async function listAvailableTools(
  signal?: AbortSignal
): Promise<ToolListResponse> {
  return apiRequest<ToolListResponse>("/api/v1/tools", {
    method: "GET",
    auth: true,
    signal,
  });
}

export async function executeControlledTool(
  input: {
    tool_name: string;
    arguments: Record<string, unknown>;
    approved?: boolean;
  },
  signal?: AbortSignal
): Promise<ToolExecuteResponse> {
  return apiRequest<ToolExecuteResponse>("/api/v1/tools/execute", {
    method: "POST",
    auth: true,
    signal,
    body: {
      tool_name: input.tool_name,
      arguments: input.arguments,
      approved: input.approved === true,
    },
  });
}
