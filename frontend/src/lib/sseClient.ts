import {
  ApiHttpError,
  getApiBaseUrl,
  getInMemoryAccessToken,
  parseApiErrorResponse,
  refreshSessionSingleFlight,
} from "@/lib/api";
import {
  consumeSseReader,
  createSseBufferParser,
  parseSseFrame,
  type SseBufferParser,
  type StreamTurnResult,
} from "@/lib/sseParser";
import type { CreateTurnRequest, TurnStreamEvent } from "@/types/chat";

export {
  consumeSseReader,
  createSseBufferParser,
  parseSseFrame,
  type SseBufferParser,
  type StreamTurnResult,
};

export interface StreamTurnOptions {
  conversationId: string;
  payload: CreateTurnRequest;
  signal?: AbortSignal;
  onEvent: (event: TurnStreamEvent) => void;
}

export async function streamConversationTurn(
  options: StreamTurnOptions
): Promise<StreamTurnResult> {
  const { conversationId, payload, signal, onEvent } = options;
  const url = `${getApiBaseUrl()}/api/v1/conversations/${encodeURIComponent(conversationId)}/turns/stream`;

  const openStream = async (allowRetry: boolean): Promise<Response> => {
    const headers = new Headers({
      Accept: "text/event-stream",
      "Content-Type": "application/json",
    });
    const token = getInMemoryAccessToken();
    if (token) {
      headers.set("Authorization", `Bearer ${token}`);
    }

    const response = await fetch(url, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
      credentials: "same-origin",
      cache: "no-store",
      signal,
    });

    if (response.status === 401 && allowRetry) {
      const refreshed = await refreshSessionSingleFlight();
      if (refreshed) {
        return openStream(false);
      }
    }

    if (!response.ok) {
      throw await parseApiErrorResponse(response);
    }

    return response;
  };

  const response = await openStream(true);
  if (!response.body) {
    throw new ApiHttpError(
      "Streaming response body is unavailable.",
      502,
      "invalid_stream"
    );
  }

  return consumeSseReader(response.body.getReader(), onEvent);
}
