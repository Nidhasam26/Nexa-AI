import type { ConversationAgentSummary } from "@/types/agent";

export type ConversationStatus = "active" | "archived" | "deleted";
export type ListableConversationStatus = "active" | "archived";
export type MessageRole = "user" | "assistant" | "system" | "tool";
export type CancelReason =
  | "user_cancelled"
  | "client_disconnected"
  | "server_shutdown";

export interface TokenUsage {
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
}

export interface Conversation {
  id: string;
  owner_id: string;
  agent_id?: string | null;
  agent?: ConversationAgentSummary | null;
  title: string;
  status: ConversationStatus;
  last_message_at: string | null;
  metadata: Record<string, unknown>;
  archived_at: string | null;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface Message {
  id: string;
  conversation_id: string;
  sender_user_id: string | null;
  role: MessageRole;
  content: string;
  sequence_number: number;
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface CreateConversationRequest {
  title?: string;
  metadata?: Record<string, unknown>;
  agent_id?: string | null;
}

export interface UpdateConversationTitleRequest {
  title: string;
}

export interface UpdateConversationAgentRequest {
  agent_id: string | null;
}

export interface CreateTurnRequest {
  content: string;
  metadata?: Record<string, unknown>;
  temperature?: number;
  max_output_tokens?: number;
  top_p?: number;
}

export interface TurnResponse {
  conversation_id: string;
  user_message: Message;
  assistant_message: Message;
  provider: string;
  model: string;
  finish_reason: string | null;
  usage: TokenUsage | null;
  latency_ms: number | null;
}

export interface CancelTurnResponse {
  status: "cancellation_requested";
  conversation_id: string;
  turn_id: string;
}

export interface TurnStartedEvent {
  event: "turn.started";
  turn_id: string;
  conversation_id: string;
  user_message: Message;
  provider: string;
  model: string;
  request_id: string | null;
}

export interface MessageDeltaEvent {
  event: "message.delta";
  turn_id: string;
  conversation_id: string;
  index: number;
  delta: string;
}

export interface TurnCompletedEvent {
  event: "turn.completed";
  turn_id: string;
  conversation_id: string;
  user_message: Message;
  assistant_message: Message;
  provider: string;
  model: string;
  finish_reason: string | null;
  usage: TokenUsage | null;
  latency_ms: number | null;
  request_id: string | null;
}

export interface TurnCancelledEvent {
  event: "turn.cancelled";
  turn_id: string;
  conversation_id: string;
  user_message_id: string;
  reason: CancelReason;
  request_id: string | null;
}

export interface TurnErrorEvent {
  event: "turn.error";
  turn_id: string;
  conversation_id: string;
  code: string;
  message: string;
  retryable: boolean;
  user_message_id: string;
  details: Record<string, unknown>;
  request_id: string | null;
}

export interface TurnHeartbeatEvent {
  event: "heartbeat";
}

export type TurnStreamEvent =
  | TurnStartedEvent
  | MessageDeltaEvent
  | TurnCompletedEvent
  | TurnCancelledEvent
  | TurnErrorEvent
  | TurnHeartbeatEvent;

export interface ProviderModelMeta {
  provider: string;
  model: string;
}

export type MessageFeedbackRating = "like" | "dislike";

export interface MessageFeedback {
  rating: MessageFeedbackRating;
  reason?: string;
  updated_at?: string;
}

export interface MessageReplyReference {
  message_id: string;
  role: MessageRole;
  excerpt: string;
}

export interface UpdateMessageFeedbackRequest {
  rating: MessageFeedbackRating | null;
  reason?: string | null;
}

export interface UpdateUserMessageRequest {
  content: string;
}

export interface DeleteMessageResponse {
  conversation_id: string;
  deleted_message_id: string;
  deleted_count: number;
}
