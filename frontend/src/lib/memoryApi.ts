import { apiRequest } from "@/lib/api";

export type MemoryCategory =
  | "preference"
  | "fact"
  | "project_context"
  | "goal"
  | "constraint";

export interface MemoryItem {
  id: string;
  category: MemoryCategory;
  memory_key: string;
  content: string;
  status: "active" | "superseded" | "deleted";
  provenance: "user_explicit" | "assistant_proposed_approved";
  confidence: number;
  source_conversation_id: string | null;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface MemoryListResponse {
  items: MemoryItem[];
  total: number;
}

export interface MemoryWriteResponse {
  item: MemoryItem;
  deduplicated: boolean;
  superseded_id?: string | null;
}

export interface CreateMemoryInput {
  category: MemoryCategory;
  memory_key: string;
  content: string;
  provenance?: "user_explicit" | "assistant_proposed_approved";
  confidence?: number;
  source_conversation_id?: string | null;
  overwrite_existing?: boolean;
}

export interface UpdateMemoryInput {
  expected_version: number;
  category?: MemoryCategory;
  content?: string;
}

export async function listMemories(params?: {
  category?: MemoryCategory;
  q?: string;
  limit?: number;
}): Promise<MemoryListResponse> {
  const qs = new URLSearchParams();
  if (params?.category) qs.set("category", params.category);
  if (params?.q) qs.set("q", params.q);
  if (params?.limit) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiRequest<MemoryListResponse>(`/api/v1/memory${suffix}`, {
    method: "GET",
    auth: true,
  });
}

export async function createMemory(
  input: CreateMemoryInput
): Promise<MemoryWriteResponse> {
  return apiRequest<MemoryWriteResponse>("/api/v1/memory", {
    method: "POST",
    auth: true,
    body: input,
  });
}

export async function updateMemory(
  memoryId: string,
  input: UpdateMemoryInput
): Promise<MemoryItem> {
  return apiRequest<MemoryItem>(`/api/v1/memory/${encodeURIComponent(memoryId)}`, {
    method: "PATCH",
    auth: true,
    body: input,
  });
}

export async function deleteMemory(memoryId: string): Promise<void> {
  await apiRequest<null>(`/api/v1/memory/${encodeURIComponent(memoryId)}`, {
    method: "DELETE",
    auth: true,
  });
}

export async function clearAllMemories(): Promise<{ cleared_count: number }> {
  return apiRequest<{ cleared_count: number }>("/api/v1/memory", {
    method: "DELETE",
    auth: true,
  });
}
