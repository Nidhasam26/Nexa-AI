import { apiRequest } from "@/lib/api";
import type { PageResponse } from "@/types/api";
import type {
  CancelTurnResponse,
  Conversation,
  CreateConversationRequest,
  CreateTurnRequest,
  DeleteMessageResponse,
  ListableConversationStatus,
  Message,
  TurnResponse,
  UpdateConversationAgentRequest,
  UpdateConversationTitleRequest,
  UpdateMessageFeedbackRequest,
  UpdateUserMessageRequest,
} from "@/types/chat";

export interface ListConversationsParams {
  status?: ListableConversationStatus;
  limit?: number;
  offset?: number;
}

export function listConversations(
  params: ListConversationsParams = {}
): Promise<PageResponse<Conversation>> {
  const search = new URLSearchParams();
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
  return apiRequest<PageResponse<Conversation>>(
    `/api/v1/conversations${query ? `?${query}` : ""}`,
    {
      method: "GET",
      auth: true,
    }
  );
}

export function createConversation(
  payload: CreateConversationRequest = {}
): Promise<Conversation> {
  return apiRequest<Conversation>("/api/v1/conversations", {
    method: "POST",
    body: payload,
    auth: true,
  });
}

export function getConversation(conversationId: string): Promise<Conversation> {
  return apiRequest<Conversation>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
    {
      method: "GET",
      auth: true,
    }
  );
}

export function updateConversationTitle(
  conversationId: string,
  payload: UpdateConversationTitleRequest
): Promise<Conversation> {
  return apiRequest<Conversation>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
    {
      method: "PATCH",
      body: payload,
      auth: true,
    }
  );
}

export function updateConversationAgent(
  conversationId: string,
  payload: UpdateConversationAgentRequest
): Promise<Conversation> {
  return apiRequest<Conversation>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/agent`,
    {
      method: "PATCH",
      body: payload,
      auth: true,
    }
  );
}

export function archiveConversation(
  conversationId: string
): Promise<Conversation> {
  return apiRequest<Conversation>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/archive`,
    {
      method: "POST",
      auth: true,
    }
  );
}

export function unarchiveConversation(
  conversationId: string
): Promise<Conversation> {
  return apiRequest<Conversation>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/unarchive`,
    {
      method: "POST",
      auth: true,
    }
  );
}

export function deleteConversation(
  conversationId: string
): Promise<Conversation> {
  return apiRequest<Conversation>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
    {
      method: "DELETE",
      auth: true,
    }
  );
}

export interface ListMessagesParams {
  limit?: number;
  offset?: number;
}

export function listConversationMessages(
  conversationId: string,
  params: ListMessagesParams = {},
  signal?: AbortSignal
): Promise<PageResponse<Message>> {
  const search = new URLSearchParams();
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const query = search.toString();
  return apiRequest<PageResponse<Message>>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages${query ? `?${query}` : ""}`,
    {
      method: "GET",
      auth: true,
      signal,
    }
  );
}

export function cancelConversationTurn(
  conversationId: string,
  options: { keepalive?: boolean } = {}
): Promise<CancelTurnResponse> {
  return apiRequest<CancelTurnResponse>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/turns/cancel`,
    {
      method: "POST",
      auth: true,
      timeoutMs: 5000,
      keepalive: options.keepalive ?? false,
    }
  );
}

export function executeConversationTurn(
  conversationId: string,
  payload: CreateTurnRequest
): Promise<TurnResponse> {
  return apiRequest<TurnResponse>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/turns`,
    {
      method: "POST",
      body: payload,
      auth: true,
      timeoutMs: 60000,
    }
  );
}

export function setMessageFeedback(
  conversationId: string,
  messageId: string,
  payload: UpdateMessageFeedbackRequest
): Promise<Message> {
  return apiRequest<Message>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/feedback`,
    {
      method: "PATCH",
      body: payload,
      auth: true,
    }
  );
}

export function updateUserMessage(
  conversationId: string,
  messageId: string,
  payload: UpdateUserMessageRequest
): Promise<Message> {
  return apiRequest<Message>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}`,
    {
      method: "PATCH",
      body: payload,
      auth: true,
    }
  );
}

export function deleteConversationMessage(
  conversationId: string,
  messageId: string,
  options: { truncateFollowing?: boolean } = {}
): Promise<DeleteMessageResponse> {
  const query = options.truncateFollowing ? "?truncate_following=true" : "";
  return apiRequest<DeleteMessageResponse>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}${query}`,
    {
      method: "DELETE",
      auth: true,
    }
  );
}
