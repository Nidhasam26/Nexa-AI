import type {
  CancelReason,
  Message,
  TokenUsage,
  TurnStreamEvent,
} from "../types/chat";

export function parseSseFrame(rawFrame: string): TurnStreamEvent | null {
  const lines = rawFrame.split("\n");
  let eventName = "";
  const dataLines: string[] = [];
  let sawComment = false;

  for (const rawLine of lines) {
    const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
    if (!line) {
      continue;
    }
    if (line.startsWith(":")) {
      sawComment = true;
      continue;
    }
    if (line.startsWith("event:")) {
      eventName = line.slice(6).trim();
      continue;
    }
    if (line.startsWith("data:")) {
      const value = line.slice(5);
      dataLines.push(value.startsWith(" ") ? value.slice(1) : value);
    }
  }

  if (dataLines.length === 0) {
    return sawComment ? { event: "heartbeat" } : null;
  }

  const rawJson = dataLines.join("\n").trim();
  if (!rawJson) {
    return null;
  }

  let payload: Record<string, unknown>;
  try {
    const parsed: unknown = JSON.parse(rawJson);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return null;
    }
    payload = parsed as Record<string, unknown>;
  } catch {
    return null;
  }

  switch (eventName) {
    case "turn.started":
      return {
        event: "turn.started",
        turn_id: String(payload.turn_id ?? ""),
        conversation_id: String(payload.conversation_id ?? ""),
        user_message: payload.user_message as Message,
        provider: String(payload.provider ?? ""),
        model: String(payload.model ?? ""),
        request_id:
          typeof payload.request_id === "string" ? payload.request_id : null,
      };

    case "message.delta":
      return {
        event: "message.delta",
        turn_id: String(payload.turn_id ?? ""),
        conversation_id: String(payload.conversation_id ?? ""),
        index: typeof payload.index === "number" ? payload.index : 0,
        delta: typeof payload.delta === "string" ? payload.delta : "",
      };

    case "turn.completed":
      return {
        event: "turn.completed",
        turn_id: String(payload.turn_id ?? ""),
        conversation_id: String(payload.conversation_id ?? ""),
        user_message: payload.user_message as Message,
        assistant_message: payload.assistant_message as Message,
        provider: String(payload.provider ?? ""),
        model: String(payload.model ?? ""),
        finish_reason:
          typeof payload.finish_reason === "string"
            ? payload.finish_reason
            : null,
        usage:
          payload.usage && typeof payload.usage === "object"
            ? (payload.usage as TokenUsage)
            : null,
        latency_ms:
          typeof payload.latency_ms === "number" ? payload.latency_ms : null,
        request_id:
          typeof payload.request_id === "string" ? payload.request_id : null,
      };

    case "turn.cancelled":
      return {
        event: "turn.cancelled",
        turn_id: String(payload.turn_id ?? ""),
        conversation_id: String(payload.conversation_id ?? ""),
        user_message_id: String(payload.user_message_id ?? ""),
        reason: (typeof payload.reason === "string"
          ? payload.reason
          : "user_cancelled") as CancelReason,
        request_id:
          typeof payload.request_id === "string" ? payload.request_id : null,
      };

    case "turn.error":
      return {
        event: "turn.error",
        turn_id: String(payload.turn_id ?? ""),
        conversation_id: String(payload.conversation_id ?? ""),
        code: String(payload.code ?? "inference_error"),
        message: String(
          payload.message ?? "An error occurred during AI generation."
        ),
        retryable: Boolean(payload.retryable),
        user_message_id: String(payload.user_message_id ?? ""),
        details:
          payload.details &&
          typeof payload.details === "object" &&
          !Array.isArray(payload.details)
            ? (payload.details as Record<string, unknown>)
            : {},
        request_id:
          typeof payload.request_id === "string" ? payload.request_id : null,
      };

    default:
      return null;
  }
}

export interface SseBufferParser {
  push(chunkText: string): void;
  flush(): void;
}

export function createSseBufferParser(
  onEvent: (event: TurnStreamEvent) => void
): SseBufferParser {
  let buffer = "";

  const drain = (isFinal = false): void => {
    if (buffer.includes("\r")) {
      const preserveTrailingCr = !isFinal && buffer.endsWith("\r");
      const head = preserveTrailingCr ? buffer.slice(0, -1) : buffer;
      buffer =
        head.replace(/\r\n/g, "\n").replace(/\r/g, "\n") +
        (preserveTrailingCr ? "\r" : "");
    }

    let separatorIndex = buffer.indexOf("\n\n");
    while (separatorIndex !== -1) {
      const rawFrame = buffer.slice(0, separatorIndex);
      buffer = buffer.slice(separatorIndex + 2);
      if (rawFrame.trim().length > 0) {
        const parsed = parseSseFrame(rawFrame);
        if (parsed) {
          onEvent(parsed);
        }
      }
      separatorIndex = buffer.indexOf("\n\n");
    }
  };

  return {
    push(chunkText: string) {
      if (!chunkText) {
        return;
      }
      buffer += chunkText;
      drain(false);
    },
    flush() {
      drain(true);
      if (buffer.trim().length > 0) {
        const parsed = parseSseFrame(buffer);
        buffer = "";
        if (parsed) {
          onEvent(parsed);
        }
      }
    },
  };
}

export interface StreamTurnResult {
  terminalEvent: "completed" | "cancelled" | "error" | null;
}

export async function consumeSseReader(
  reader: ReadableStreamDefaultReader<Uint8Array>,
  onEvent: (event: TurnStreamEvent) => void
): Promise<StreamTurnResult> {
  const decoder = new TextDecoder("utf-8");
  let terminalEvent: StreamTurnResult["terminalEvent"] = null;

  const parser = createSseBufferParser((event) => {
    if (event.event === "turn.completed") {
      terminalEvent = "completed";
    } else if (event.event === "turn.cancelled") {
      terminalEvent = "cancelled";
    } else if (event.event === "turn.error") {
      terminalEvent = "error";
    }
    onEvent(event);
  });

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) {
        break;
      }
      if (value && value.byteLength > 0) {
        parser.push(decoder.decode(value, { stream: true }));
      }
    }
    parser.push(decoder.decode());
    parser.flush();
  } finally {
    reader.releaseLock();
  }

  return { terminalEvent };
}
