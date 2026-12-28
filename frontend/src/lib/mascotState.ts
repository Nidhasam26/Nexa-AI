import type { MascotMood } from "@/components/brand/NexaMascot";

export type StreamingTurnPhase =
  | "connecting"
  | "orchestrating"
  | "generating"
  | "stopping";

export type MascotStatusTone = "cyan" | "emerald" | "amber" | "indigo" | "slate";

export const WELCOME_GREETING_MS = 2_600;
export const TYPING_IDLE_DELAY_MS = 1_200;
export const SUCCESS_DISPLAY_MS = 2_200;
export const CANCELLED_SETTLE_MS = 1_400;

const RETRIEVAL_TOOLS: ReadonlySet<string> = new Set([
  "knowledge.retrieve_documents",
  "knowledge.search_entities",
  "knowledge.lookup_record",
]);

const REASONING_TOOLS: ReadonlySet<string> = new Set([
  "knowledge.run_inference",
]);

export interface ChatMascotDerivationInput {
  isEmptyConversation: boolean;
  welcomeActive: boolean;
  isTyping: boolean;
  typingCursorRatio?: number;
  streamingPhase: StreamingTurnPhase | null;
  hasAttachedSourcesDuringTurn?: boolean;
  activeToolName?: string | null;
  attachingKnowledgeFile?: boolean;
  hasTurnError: boolean;
  transientOutcome: "success" | "cancelled" | null;
}

export interface ChatMascotDerivedState {
  mood: MascotMood;
  label: string;
  tone: MascotStatusTone;
  gazeHint: number;
}

/**
 * Clamp and normalize a 0..1 typing position into a gentle -1..1 horizontal eye gaze hint.
 */
export function normalizeTypingGazeHint(ratio: number | undefined): number {
  if (typeof ratio !== "number" || !Number.isFinite(ratio)) {
    return 0;
  }
  const clamped = Math.max(0, Math.min(1, ratio));
  return Math.round((clamped * 2 - 1) * 100) / 100;
}

/**
 * Map a controlled tool name executed in the Intelligence & Evidence drawer
 * to its truthful mascot state.
 */
export function classifyToolMascotMood(toolName: string): "retrieving" | "reasoning" | "thinking" {
  if (RETRIEVAL_TOOLS.has(toolName)) {
    return "retrieving";
  }
  if (REASONING_TOOLS.has(toolName)) {
    return "reasoning";
  }
  return "thinking";
}

/**
 * Derive the mascot state strictly from real frontend application state.
 * Never fabricates retrieval or reasoning when no observable operation justifies it:
 * during an SSE stream between `turn.started` and the first `message.delta`,
 * SSE does not emit sub-stage frames, so `"thinking"` is reported unless
 * explicit user-attached knowledge sources or a retrieval/reasoning tool is running.
 */
export function deriveChatMascotState(
  input: ChatMascotDerivationInput
): ChatMascotDerivedState {
  const gazeHint = normalizeTypingGazeHint(input.typingCursorRatio);

  if (input.streamingPhase) {
    switch (input.streamingPhase) {
      case "stopping":
        return {
          mood: "cancelled",
          label: "Cancelling generation...",
          tone: "amber",
          gazeHint: 0,
        };
      case "generating":
        return {
          mood: "generating",
          label: "Generating response...",
          tone: "cyan",
          gazeHint: 0,
        };
      case "orchestrating":
        if (input.hasAttachedSourcesDuringTurn) {
          return {
            mood: "retrieving",
            label: "Retrieving attached knowledge...",
            tone: "cyan",
            gazeHint: 0,
          };
        }
        return {
          mood: "thinking",
          label: "Thinking · Routing & evaluating...",
          tone: "cyan",
          gazeHint: 0,
        };
      case "connecting":
      default:
        return {
          mood: "thinking",
          label: "Thinking · Connecting turn...",
          tone: "cyan",
          gazeHint: 0,
        };
    }
  }

  if (input.activeToolName) {
    const toolMood = classifyToolMascotMood(input.activeToolName);
    if (toolMood === "retrieving") {
      return {
        mood: "retrieving",
        label: "Retrieving knowledge...",
        tone: "cyan",
        gazeHint: 0,
      };
    }
    if (toolMood === "reasoning") {
      return {
        mood: "reasoning",
        label: "Reasoning · Deterministic inference...",
        tone: "indigo",
        gazeHint: 0,
      };
    }
    return {
      mood: "thinking",
      label: "Thinking · Running authorized tool...",
      tone: "cyan",
      gazeHint: 0,
    };
  }

  if (input.attachingKnowledgeFile) {
    return {
      mood: "retrieving",
      label: "Indexing knowledge source...",
      tone: "cyan",
      gazeHint: 0,
    };
  }

  if (input.hasTurnError) {
    return {
      mood: "error",
      label: "Attention · Turn encountered an error",
      tone: "amber",
      gazeHint: 0,
    };
  }

  if (input.transientOutcome === "cancelled") {
    return {
      mood: "cancelled",
      label: "Cancelled · Returning to idle",
      tone: "slate",
      gazeHint: 0,
    };
  }

  if (input.transientOutcome === "success") {
    return {
      mood: "success",
      label: "Response complete",
      tone: "emerald",
      gazeHint: 0,
    };
  }

  if (input.isTyping) {
    return {
      mood: "typing",
      label: "Listening to your prompt...",
      tone: "cyan",
      gazeHint,
    };
  }

  if (input.isEmptyConversation && input.welcomeActive) {
    return {
      mood: "welcome",
      label: "Welcome · Ready to assist",
      tone: "cyan",
      gazeHint: 0,
    };
  }

  return {
    mood: "idle",
    label: "Ready · Watching for your next question",
    tone: "slate",
    gazeHint: 0,
  };
}
