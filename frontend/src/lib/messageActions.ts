import type {
  Message,
  MessageFeedback,
  MessageReplyReference,
  MessageRole,
} from "../types/chat.ts";

function sanitizeDisplayString(
  value: unknown,
  maxLength: number = 280
): string | null {
  if (typeof value !== "string") {
    return null;
  }
  let stripped = "";
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if ((code >= 0 && code <= 31) || code === 127) {
      stripped += " ";
    } else {
      stripped += value[i];
    }
  }
  const collapsed = stripped.replace(/\s+/g, " ").trim();
  if (!collapsed) {
    return null;
  }
  if (collapsed.length > maxLength) {
    return `${collapsed.slice(0, Math.max(1, maxLength - 3)).trimEnd()}...`;
  }
  return collapsed;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

const VALID_MESSAGE_ROLES: ReadonlySet<string> = new Set([
  "user",
  "assistant",
  "system",
  "tool",
]);

/**
 * Extract structured reply-to metadata from a persisted or optimistic message.
 */
export function extractReplyTo(message: Message): MessageReplyReference | null {
  if (!isPlainRecord(message.metadata)) {
    return null;
  }
  const raw = message.metadata.reply_to;
  if (!isPlainRecord(raw)) {
    return null;
  }
  const messageId = sanitizeDisplayString(raw.message_id, 128);
  const roleRaw = typeof raw.role === "string" ? raw.role : "";
  const excerpt = sanitizeDisplayString(raw.excerpt, 240);
  if (!messageId || !VALID_MESSAGE_ROLES.has(roleRaw) || !excerpt) {
    return null;
  }
  return {
    message_id: messageId,
    role: roleRaw as MessageRole,
    excerpt,
  };
}

/**
 * Extract persisted user rating ("like" | "dislike") from message metadata.
 */
export function extractMessageFeedback(message: Message): MessageFeedback | null {
  if (!isPlainRecord(message.metadata)) {
    return null;
  }
  const raw = message.metadata.feedback;
  if (!isPlainRecord(raw)) {
    return null;
  }
  if (raw.rating !== "like" && raw.rating !== "dislike") {
    return null;
  }
  const reason = sanitizeDisplayString(raw.reason, 500) ?? undefined;
  const updatedAt = sanitizeDisplayString(raw.updated_at, 64) ?? undefined;
  return {
    rating: raw.rating,
    ...(reason ? { reason } : {}),
    ...(updatedAt ? { updated_at: updatedAt } : {}),
  };
}

/**
 * Extract edited indicator from message metadata.
 */
export function extractMessageEdited(message: Message): {
  edited: boolean;
  editedAt: string | null;
} {
  if (!isPlainRecord(message.metadata)) {
    return { edited: false, editedAt: null };
  }
  const edited = message.metadata.edited === true;
  const editedAt = edited
    ? sanitizeDisplayString(message.metadata.edited_at, 64)
    : null;
  return { edited, editedAt };
}

/**
 * Build bounded reply reference metadata payload for a user turn.
 */
export function buildReplyReference(
  message: Message,
  maxExcerptLength: number = 180
): MessageReplyReference {
  const collapsed = sanitizeDisplayString(message.content, maxExcerptLength);
  return {
    message_id: message.id,
    role: message.role,
    excerpt: collapsed || "(Empty message)",
  };
}

/**
 * Format a single assistant response cleanly for sharing or Markdown export.
 */
export function formatResponseForShare(
  message: Message,
  conversationTitle?: string
): string {
  const titleLine = conversationTitle?.trim()
    ? `# ${conversationTitle.trim()}\n\n`
    : "";
  const speaker = message.role === "user" ? "User" : "NEXA-AI";
  return `${titleLine}**${speaker}:**\n\n${message.content.trim()}`;
}

/**
 * Format an entire conversation thread as portable Markdown.
 */
export function formatConversationForShare(
  title: string,
  messages: Message[]
): string {
  const cleanTitle = title.trim() || "NEXA-AI Conversation";
  const blocks = messages
    .filter((m) => m.role === "user" || m.role === "assistant")
    .map((m) => {
      const speaker = m.role === "user" ? "You" : "NEXA-AI";
      return `### ${speaker}\n\n${m.content.trim()}`;
    });
  return `# ${cleanTitle}\n\n${blocks.join("\n\n---\n\n")}\n`;
}

/**
 * Convert markdown prose into clean plain text suitable for Web Speech API synthesis.
 */
export function stripMarkdownForSpeech(markdown: string): string {
  if (!markdown) {
    return "";
  }
  let text = markdown;
  // Replace fenced code blocks with a brief spoken placeholder so TTS stays natural.
  text = text.replace(/```[\s\S]*?```/g, " code snippet omitted ");
  // Convert [label](url) to label
  text = text.replace(/\[([^\]]+)\]\([^)]+\)/g, "$1");
  // Remove inline code backticks while preserving identifier text
  text = text.replace(/`([^`]+)`/g, "$1");
  // Strip heading hashes, blockquotes, list markers, emphasis, and table pipes
  text = text.replace(/^#{1,6}\s+/gm, "");
  text = text.replace(/^>\s?/gm, "");
  text = text.replace(/^\s*[-*+]\s+/gm, "");
  text = text.replace(/^\s*\d+\.\s+/gm, "");
  text = text.replace(/[*_~]+/g, "");
  text = text.replace(/\|+/g, ", ");
  return text.replace(/\s+/g, " ").trim();
}

export function isSpeechSynthesisSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    "speechSynthesis" in window &&
    typeof SpeechSynthesisUtterance !== "undefined"
  );
}

export function stopSpeechSynthesis(): void {
  if (!isSpeechSynthesisSupported()) {
    return;
  }
  try {
    window.speechSynthesis.cancel();
  } catch {
    // Ignore browser synthesis teardown quirks
  }
}

export function speakResponseText(
  markdownText: string,
  handlers: {
    onEnd?: () => void;
    onError?: () => void;
  } = {}
): boolean {
  if (!isSpeechSynthesisSupported()) {
    return false;
  }
  const cleanText = stripMarkdownForSpeech(markdownText);
  if (!cleanText) {
    return false;
  }
  try {
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(cleanText);
    utterance.rate = 1;
    utterance.pitch = 1;
    if (handlers.onEnd) {
      utterance.onend = handlers.onEnd;
    }
    if (handlers.onError) {
      utterance.onerror = handlers.onError;
    }
    window.speechSynthesis.speak(utterance);
    return true;
  } catch {
    return false;
  }
}

export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fallback below
    }
  }
  if (typeof document === "undefined") {
    return false;
  }
  try {
    const el = document.createElement("textarea");
    el.value = text;
    el.setAttribute("readonly", "");
    el.style.position = "fixed";
    el.style.opacity = "0";
    document.body.appendChild(el);
    el.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(el);
    return ok;
  } catch {
    return false;
  }
}
