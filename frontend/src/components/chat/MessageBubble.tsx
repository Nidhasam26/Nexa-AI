"use client";

import dynamic from "next/dynamic";
import { Fragment, useEffect, useRef, useState } from "react";
import { type MascotMood, NexaMascot } from "@/components/brand/NexaMascot";
import {
  extractAutonomousAcquisition,
  extractIntentRoute,
  extractKnowledgeGrounding,
  extractMemoryProposal,
  extractResearchSummary,
  extractToolExecutions,
  extractVerificationSummary,
} from "@/lib/groundingMetadata";
import {
  copyTextToClipboard,
  extractMessageEdited,
  extractMessageFeedback,
  extractReplyTo,
  isSpeechSynthesisSupported,
  speakResponseText,
  stopSpeechSynthesis,
} from "@/lib/messageActions";
import {
  cancelAutonomousProposal,
  resolveAutonomousProposal,
  retryAutonomousProposal,
} from "@/lib/knowledgeApi";
import { createMemory } from "@/lib/memoryApi";
import type { ProposalResolutionAction } from "@/types/knowledge";
import {
  parseInlineMarkdown,
  parseMarkdownBlocks,
  tokenizeCode,
  type CodeTokenKind,
  type InlineMarkdownToken,
} from "@/lib/markdownRenderer";
import type { AgentScope } from "@/types/agent";
import type {
  Message,
  MessageFeedbackRating,
  ProviderModelMeta,
} from "@/types/chat";
import type { EvidenceSectionKey } from "@/types/grounding";

const KnowledgeEvidencePanel = dynamic(
  () =>
    import("@/components/chat/KnowledgeEvidencePanel").then(
      (mod) => mod.KnowledgeEvidencePanel
    )
);

const CODE_TOKEN_CLASSES: Record<CodeTokenKind, string> = {
  comment: "text-slate-500 dark:text-slate-400 italic",
  string: "text-emerald-700 dark:text-emerald-300",
  keyword: "text-sky-700 dark:text-cyan-300 font-medium",
  number: "text-amber-700 dark:text-amber-300",
  type: "text-blue-700 dark:text-sky-300",
  plain: "text-slate-800 dark:text-slate-200",
};

function renderInlineTokens(tokens: InlineMarkdownToken[]): React.ReactNode {
  return tokens.map((token, idx) => {
    switch (token.kind) {
      case "text":
        return <Fragment key={idx}>{token.value}</Fragment>;
      case "code":
        return (
          <code
            key={idx}
            className="rounded-md border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-1.5 py-0.5 font-mono text-[0.84em] text-[var(--nexa-accent-text)]"
          >
            {token.value}
          </code>
        );
      case "strong":
        return (
          <strong key={idx} className="font-semibold text-[var(--nexa-text-heading)]">
            {renderInlineTokens(token.children)}
          </strong>
        );
      case "em":
        return (
          <em key={idx} className="italic text-[var(--nexa-text-secondary)]">
            {renderInlineTokens(token.children)}
          </em>
        );
      case "strike":
        return (
          <del key={idx} className="text-[var(--nexa-text-muted)] line-through">
            {renderInlineTokens(token.children)}
          </del>
        );
      case "link":
        return (
          <a
            key={idx}
            href={token.href}
            target="_blank"
            rel="noopener noreferrer"
            className="text-[var(--nexa-accent-text)] underline decoration-sky-500/40 underline-offset-2 transition hover:text-[var(--nexa-accent)] dark:decoration-cyan-400/50"
          >
            {token.label}
          </a>
        );
    }
  });
}

function CodeBlock({ language, code }: { language: string; code: string }) {
  const [copied, setCopied] = useState(false);
  const tokens = tokenizeCode(code, language);

  const handleCopy = async () => {
    if (typeof navigator === "undefined" || !navigator.clipboard) {
      return;
    }
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // Ignore clipboard failures in restricted contexts.
    }
  };

  return (
    <div className="my-3.5 overflow-hidden rounded-xl border border-[var(--nexa-border)] bg-[var(--nexa-code-bg)]">
      <div className="flex items-center justify-between border-b border-[var(--nexa-border)] bg-[var(--nexa-code-header)] px-3.5 py-1.5 text-[11px]">
        <span className="font-mono uppercase tracking-wider text-[var(--nexa-text-muted)]">
          {language}
        </span>
        <button
          type="button"
          onClick={() => void handleCopy()}
          className="rounded px-2 py-0.5 font-medium text-[var(--nexa-text-secondary)] transition hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="nexa-scroll overflow-x-auto p-3.5 font-mono text-xs leading-relaxed">
        <code>
          {tokens.map((token, idx) => (
            <span key={idx} className={CODE_TOKEN_CLASSES[token.kind]}>
              {token.value}
            </span>
          ))}
        </code>
      </pre>
    </div>
  );
}

function SafeMessageBody({ content }: { content: string }) {
  const blocks = parseMarkdownBlocks(content);
  return (
    <div className="space-y-3 break-words text-[14.5px] leading-[1.68] text-[var(--nexa-text)]">
      {blocks.map((block, idx) => {
        switch (block.kind) {
          case "code":
            return (
              <CodeBlock
                key={idx}
                language={block.language}
                code={block.code}
              />
            );
          case "heading": {
            const cls =
              block.level === 1
                ? "text-base font-bold text-[var(--nexa-text-heading)] pt-1.5"
                : block.level === 2
                  ? "text-[15px] font-semibold text-[var(--nexa-text-heading)] pt-1"
                  : "text-sm font-semibold text-[var(--nexa-accent-text)] pt-0.5";
            return (
              <p key={idx} className={cls}>
                {renderInlineTokens(parseInlineMarkdown(block.text))}
              </p>
            );
          }
          case "blockquote":
            return (
              <blockquote
                key={idx}
                className="rounded-r-lg border-l-2 border-[var(--nexa-accent)] bg-[var(--nexa-inset)] py-2 pl-3.5 pr-3 text-xs leading-relaxed text-[var(--nexa-text-secondary)]"
              >
                <div className="whitespace-pre-wrap">
                  {renderInlineTokens(parseInlineMarkdown(block.text))}
                </div>
              </blockquote>
            );
          case "unordered-list":
            return (
              <ul key={idx} className="list-disc space-y-1.5 pl-5 text-[var(--nexa-text)]">
                {block.items.map((item, i) => (
                  <li key={i}>{renderInlineTokens(parseInlineMarkdown(item))}</li>
                ))}
              </ul>
            );
          case "ordered-list":
            return (
              <ol key={idx} className="list-decimal space-y-1.5 pl-5 text-[var(--nexa-text)]">
                {block.items.map((item, i) => (
                  <li key={i}>{renderInlineTokens(parseInlineMarkdown(item))}</li>
                ))}
              </ol>
            );
          case "table":
            return (
              <div
                key={idx}
                className="nexa-scroll my-2.5 overflow-x-auto rounded-xl border border-[var(--nexa-border)] bg-[var(--nexa-code-bg)]"
              >
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-[var(--nexa-border)] bg-[var(--nexa-inset)] text-[var(--nexa-text-heading)]">
                      {block.headers.map((header, hIdx) => (
                        <th key={hIdx} className="px-3 py-2 font-semibold">
                          {renderInlineTokens(parseInlineMarkdown(header))}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--nexa-border)] text-[var(--nexa-text-secondary)]">
                    {block.rows.map((row, rIdx) => (
                      <tr key={rIdx} className="hover:bg-[var(--nexa-surface-hover)]">
                        {row.map((cell, cIdx) => (
                          <td key={cIdx} className="px-3 py-2 align-top">
                            {renderInlineTokens(parseInlineMarkdown(cell))}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
          case "hr":
            return <hr key={idx} className="border-[var(--nexa-border)]" />;
          case "paragraph":
            return (
              <p key={idx} className="whitespace-pre-wrap">
                {renderInlineTokens(parseInlineMarkdown(block.text))}
              </p>
            );
        }
      })}
    </div>
  );
}

export interface ExtractedAssistantMetadata extends ProviderModelMeta {
  latencyMs?: number;
  totalTokens?: number;
  agentId?: string;
  agentSlug?: string;
  agentVersion?: number;
  agentScope?: AgentScope;
}

export function extractAssistantMetadata(
  message: Message
): ExtractedAssistantMetadata | null {
  const meta = message.metadata;
  if (!meta || typeof meta !== "object") {
    return null;
  }
  const provider =
    typeof meta.provider === "string" && meta.provider.trim()
      ? meta.provider.trim()
      : null;
  const model =
    typeof meta.model === "string" && meta.model.trim()
      ? meta.model.trim()
      : null;
  if (!provider || !model) {
    return null;
  }
  const latencyMs =
    typeof meta.latency_ms === "number" ? meta.latency_ms : undefined;
  const usage =
    meta.usage && typeof meta.usage === "object"
      ? (meta.usage as Record<string, unknown>)
      : null;
  const totalTokens =
    usage && typeof usage.total_tokens === "number"
      ? usage.total_tokens
      : undefined;

  const agentId =
    typeof meta.agent_id === "string" && meta.agent_id.trim()
      ? meta.agent_id.trim()
      : undefined;
  const agentSlug =
    typeof meta.agent_slug === "string" && meta.agent_slug.trim()
      ? meta.agent_slug.trim()
      : undefined;
  const agentVersion =
    typeof meta.agent_version === "number" &&
      Number.isInteger(meta.agent_version)
      ? meta.agent_version
      : undefined;
  const agentScope: AgentScope | undefined =
    meta.agent_scope === "system" || meta.agent_scope === "user"
      ? meta.agent_scope
      : undefined;

  return {
    provider,
    model,
    latencyMs,
    totalTokens,
    agentId,
    agentSlug,
    agentVersion,
    agentScope,
  };
}

function formatMessageTime(iso: string): string {
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) {
    return "";
  }
  return new Date(parsed).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
  });
}

interface MessageBubbleProps {
  message: Message;
  isOptimistic?: boolean;
  isArchived?: boolean;
  isBusyTurn?: boolean;
  isHighlighted?: boolean;
  onRegenerate?: () => void;
  onReply?: (message: Message) => void;
  onShare?: (message: Message) => void;
  onSetFeedback?: (
    messageId: string,
    rating: MessageFeedbackRating | null
  ) => Promise<boolean>;
  onEditMessage?: (messageId: string, content: string) => Promise<boolean>;
  onEditAndResubmit?: (messageId: string, content: string) => Promise<boolean>;
  onDeleteMessage?: (messageId: string) => Promise<boolean>;
  onJumpToMessage?: (messageId: string) => void;
}

export function MessageBubble({
  message,
  isOptimistic = false,
  isArchived = false,
  isBusyTurn = false,
  isHighlighted = false,
  onRegenerate,
  onReply,
  onShare,
  onSetFeedback,
  onEditMessage,
  onEditAndResubmit,
  onDeleteMessage,
  onJumpToMessage,
}: MessageBubbleProps) {
  const [copied, setCopied] = useState(false);
  const [actionFeedback, setActionFeedback] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [feedbackBusy, setFeedbackBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [editDraft, setEditDraft] = useState(message.content);
  const [editSaving, setEditSaving] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);
  const [readingAloud, setReadingAloud] = useState(false);
  const [speechSupported, setSpeechSupported] = useState(false);
  const menuContainerRef = useRef<HTMLDivElement | null>(null);
  const menuButtonRef = useRef<HTMLButtonElement | null>(null);
  const editTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const readingAloudRef = useRef(false);

  useEffect(() => {
    setSpeechSupported(isSpeechSynthesisSupported());
  }, []);

  useEffect(() => {
    readingAloudRef.current = readingAloud;
  }, [readingAloud]);
  const [evidenceExpandSignal, setEvidenceExpandSignal] = useState<{
    seq: number;
    open: boolean;
    focusSection?: EvidenceSectionKey;
  }>({ seq: 0, open: false });
  const [memoryApproveState, setMemoryApproveState] = useState<
    "idle" | "saving" | "saved" | "dismissed" | "error"
  >("idle");
  const [acqBusy, setAcqBusy] = useState(false);
  const [acqStageOverride, setAcqStageOverride] = useState<string | null>(null);
  const [acqActionNote, setAcqActionNote] = useState<string | null>(null);
  const [acqError, setAcqError] = useState<string | null>(null);

  useEffect(() => {
    if (!editing) {
      setEditDraft(message.content);
    } else {
      setTimeout(() => editTextareaRef.current?.focus(), 0);
    }
  }, [editing, message.content]);

  useEffect(() => {
    if (!menuOpen) {
      return;
    }
    const items = menuContainerRef.current?.querySelectorAll<HTMLButtonElement>(
      '[role="menuitem"]:not([disabled])'
    );
    items?.[0]?.focus();

    const handleOutside = (event: MouseEvent) => {
      if (
        menuContainerRef.current &&
        !menuContainerRef.current.contains(event.target as Node)
      ) {
        setMenuOpen(false);
      }
    };
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setMenuOpen(false);
        setTimeout(() => menuButtonRef.current?.focus(), 0);
      }
    };
    window.addEventListener("mousedown", handleOutside);
    window.addEventListener("keydown", handleEscape, true);
    return () => {
      window.removeEventListener("mousedown", handleOutside);
      window.removeEventListener("keydown", handleEscape, true);
    };
  }, [menuOpen]);

  useEffect(() => {
    return () => {
      if (readingAloudRef.current) {
        stopSpeechSynthesis();
      }
    };
  }, []);

  const replyTo = extractReplyTo(message);
  const currentFeedback = extractMessageFeedback(message);
  const editedMeta = extractMessageEdited(message);

  const showTempStatus = (label: string) => {
    setActionFeedback(label);
    setTimeout(() => {
      setActionFeedback((curr) => (curr === label ? null : curr));
    }, 2200);
  };

  const handleCopyMessage = async () => {
    const ok = await copyTextToClipboard(message.content);
    if (ok) {
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } else {
      showTempStatus("Clipboard unavailable");
    }
  };

  const handleTriggerFeedback = async (rating: MessageFeedbackRating) => {
    if (!onSetFeedback || feedbackBusy || isOptimistic) {
      return;
    }
    setFeedbackBusy(true);
    try {
      const nextRating = currentFeedback?.rating === rating ? null : rating;
      const ok = await onSetFeedback(message.id, nextRating);
      if (!ok) {
        showTempStatus("Could not save rating");
      }
    } finally {
      setFeedbackBusy(false);
    }
  };

  const handleConfirmDelete = async () => {
    if (!onDeleteMessage || deleting || isBusyTurn) {
      return;
    }
    setDeleting(true);
    try {
      const ok = await onDeleteMessage(message.id);
      if (!ok) {
        showTempStatus("Delete failed");
      } else {
        setConfirmingDelete(false);
      }
    } finally {
      setDeleting(false);
    }
  };

  const handleSaveUserEdit = async (resubmit: boolean) => {
    const trimmed = editDraft.trim();
    if (!trimmed) {
      setEditError("Message cannot be empty.");
      return;
    }
    if (editSaving || isBusyTurn) {
      return;
    }
    setEditSaving(true);
    setEditError(null);
    try {
      const fn = resubmit ? onEditAndResubmit : onEditMessage;
      if (!fn) {
        return;
      }
      const ok = await fn(message.id, trimmed);
      if (ok) {
        setEditing(false);
      } else {
        setEditError("Could not update this message.");
      }
    } finally {
      setEditSaving(false);
    }
  };

  const handleToggleReadAloud = () => {
    if (!speechSupported) {
      return;
    }
    if (readingAloud) {
      stopSpeechSynthesis();
      setReadingAloud(false);
      return;
    }
    const started = speakResponseText(message.content, {
      onEnd: () => setReadingAloud(false),
      onError: () => {
        setReadingAloud(false);
        showTempStatus("Speech playback stopped");
      },
    });
    if (started) {
      setReadingAloud(true);
      setMenuOpen(false);
    } else {
      showTempStatus("Speech unavailable");
    }
  };

  if (message.role === "user") {
    const canModifyUserMessage =
      !isOptimistic && !isArchived && !isBusyTurn;
    return (
      <div
        id={`msg-${message.id}`}
        data-testid="message-bubble-user"
        className={`group flex flex-col items-end transition ${isHighlighted ? "rounded-2xl ring-2 ring-[var(--nexa-accent)]/70 ring-offset-2 ring-offset-[var(--nexa-canvas)]" : ""
          }`}
      >
        <div
          style={{ background: "var(--nexa-user-bubble-bg)" }}
          className={
            isOptimistic
              ? "max-w-[85%] rounded-2xl rounded-tr-sm border border-[var(--nexa-user-bubble-border)] px-4 py-3 text-[var(--nexa-user-bubble-text)] opacity-80 sm:max-w-[75%]"
              : "max-w-[85%] rounded-2xl rounded-tr-sm border border-[var(--nexa-user-bubble-border)] px-4 py-3 text-[var(--nexa-user-bubble-text)] shadow-xs sm:max-w-[75%]"
          }
        >
          {replyTo && (
            <button
              type="button"
              data-testid="message-reply-quote"
              onClick={() => onJumpToMessage?.(replyTo.message_id)}
              className="mb-2 flex w-full flex-col items-start rounded-lg border-l-2 border-[var(--nexa-accent)] bg-black/5 px-2.5 py-1.5 text-left text-[11px] transition hover:bg-black/10 dark:bg-white/5 dark:hover:bg-white/10"
            >
              <span className="font-semibold text-[var(--nexa-accent-text)]">
                Replying to {replyTo.role === "assistant" ? "NEXA-AI" : "You"}
              </span>
              <span className="line-clamp-2 text-[var(--nexa-text-secondary)]">
                {replyTo.excerpt}
              </span>
            </button>
          )}

          {editing ? (
            <div data-testid="user-edit-form" className="min-w-[240px] space-y-2 sm:min-w-[340px]">
              <textarea
                ref={editTextareaRef}
                value={editDraft}
                onChange={(event) => {
                  setEditDraft(event.target.value);
                  if (editError) setEditError(null);
                }}
                onKeyDown={(event) => {
                  if (event.key === "Escape") {
                    event.stopPropagation();
                    setEditing(false);
                    setEditError(null);
                  }
                }}
                rows={3}
                aria-label="Edit user message"
                data-testid="user-edit-textarea"
                className="nexa-scroll w-full resize-y rounded-lg border border-[var(--nexa-border-accent)] bg-[var(--nexa-surface-elevated)] px-3 py-2 text-sm text-[var(--nexa-text)] focus:outline-none"
              />
              {editError && (
                <p className="text-xs text-rose-600 dark:text-rose-300">
                  {editError}
                </p>
              )}
              <div className="flex flex-wrap items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={() => {
                    setEditing(false);
                    setEditError(null);
                  }}
                  disabled={editSaving}
                  className="rounded-lg border border-[var(--nexa-border-strong)] px-2.5 py-1 text-xs text-[var(--nexa-text-secondary)] hover:text-[var(--nexa-text-heading)]"
                >
                  Cancel
                </button>
                {onEditMessage && (
                  <button
                    type="button"
                    data-testid="user-edit-save-button"
                    disabled={editSaving || !editDraft.trim()}
                    onClick={() => void handleSaveUserEdit(false)}
                    className="nexa-btn-secondary rounded-lg px-2.5 py-1 text-xs disabled:opacity-50"
                  >
                    {editSaving ? "Saving..." : "Save edit"}
                  </button>
                )}
                {onEditAndResubmit && (
                  <button
                    type="button"
                    data-testid="user-edit-resubmit-button"
                    disabled={editSaving || !editDraft.trim()}
                    onClick={() => void handleSaveUserEdit(true)}
                    className="nexa-btn-primary rounded-lg px-2.5 py-1 text-xs disabled:opacity-50"
                  >
                    {editSaving ? "Updating..." : "Save & Resubmit"}
                  </button>
                )}
              </div>
            </div>
          ) : (
            <div className="whitespace-pre-wrap break-words text-[14.5px] leading-relaxed">
              {message.content}
            </div>
          )}

          <div className="mt-1.5 flex items-center justify-end gap-2 text-[11px] text-[var(--nexa-accent-text)] opacity-85">
            {editedMeta.edited && (
              <span
                data-testid="message-edited-badge"
                title={editedMeta.editedAt ? `Edited ${editedMeta.editedAt}` : "Edited"}
                className="font-mono text-[10px] font-medium opacity-95"
              >
                Edited
              </span>
            )}
            <span>{isOptimistic ? "Sending..." : formatMessageTime(message.created_at)}</span>
          </div>
        </div>

        {!editing && (
          <div className="mt-1 flex flex-wrap items-center justify-end gap-1 px-1 text-[11px] text-[var(--nexa-text-muted)]">
            {actionFeedback && (
              <span className="mr-1 text-[var(--nexa-accent-text)]">{actionFeedback}</span>
            )}
            {confirmingDelete ? (
              <div
                data-testid="user-delete-confirm"
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/35 bg-rose-50 px-2 py-0.5 text-rose-800 dark:bg-rose-950/40 dark:text-rose-200"
              >
                <span>Delete message?</span>
                <button
                  type="button"
                  data-testid="user-delete-confirm-button"
                  disabled={deleting}
                  onClick={() => void handleConfirmDelete()}
                  className="font-semibold text-rose-700 hover:underline dark:text-rose-200"
                >
                  {deleting ? "Deleting..." : "Confirm"}
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmingDelete(false)}
                  className="text-[var(--nexa-text-muted)] hover:underline"
                >
                  Cancel
                </button>
              </div>
            ) : (
              <div className="flex items-center gap-1 opacity-100 transition-opacity sm:opacity-0 sm:group-hover:opacity-100 sm:group-focus-within:opacity-100">
                <button
                  type="button"
                  data-testid="user-copy-button"
                  onClick={() => void handleCopyMessage()}
                  className="rounded-md px-1.5 py-0.5 transition hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
                >
                  {copied ? "Copied" : "Copy"}
                </button>
                {onReply && !isArchived && !isOptimistic && (
                  <button
                    type="button"
                    data-testid="user-reply-button"
                    onClick={() => onReply(message)}
                    className="rounded-md px-1.5 py-0.5 transition hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
                  >
                    Reply
                  </button>
                )}
                {canModifyUserMessage && onEditMessage && (
                  <button
                    type="button"
                    data-testid="user-edit-button"
                    onClick={() => {
                      setEditDraft(message.content);
                      setEditError(null);
                      setEditing(true);
                    }}
                    className="rounded-md px-1.5 py-0.5 transition hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
                  >
                    Edit
                  </button>
                )}
                {canModifyUserMessage && onDeleteMessage && (
                  <button
                    type="button"
                    data-testid="user-delete-button"
                    onClick={() => setConfirmingDelete(true)}
                    className="rounded-md px-1.5 py-0.5 transition hover:bg-rose-500/10 hover:text-rose-600 dark:hover:text-rose-300"
                  >
                    Delete
                  </button>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    );
  }

  const assistantMeta = extractAssistantMetadata(message);
  const grounding = extractKnowledgeGrounding(message);
  const showGroundingPanel = grounding !== null;
  const toolExecutions = extractToolExecutions(message);
  const intentRoute = extractIntentRoute(message);
  const memoryProposal = extractMemoryProposal(message);
  const autonomousAcq = extractAutonomousAcquisition(message);
  const researchSummary = extractResearchSummary(message);
  const verificationSummary = extractVerificationSummary(message);
  // Keep helper callable cleanly without exposing model/token clutter on default surface.
  void assistantMeta;

  const handleResolveAutonomous = async (action: ProposalResolutionAction) => {
    if (!autonomousAcq?.proposalId || acqBusy) return;
    setAcqBusy(true);
    setAcqError(null);
    try {
      const updated = await resolveAutonomousProposal(autonomousAcq.proposalId, {
        action,
      });
      setAcqStageOverride(updated.lifecycle_stage);
      const labelMap: Record<ProposalResolutionAction, string> = {
        confirm_all: "Confirmed as user-provided knowledge.",
        verify_all: "Verified and activated in Knowledge Base.",
        reject: "Rejected and rolled back candidate knowledge.",
        keep_existing: "Kept existing knowledge unchanged.",
        replace_existing: "Updated Knowledge Base with new policy/facts.",
        keep_both_disputed: "Preserved both entries marked as Conflicting.",
      };
      setAcqActionNote(labelMap[action]);
    } catch {
      setAcqError("Unable to apply knowledge resolution; refresh and retry.");
    } finally {
      setAcqBusy(false);
    }
  };

  const handleCancelAutonomous = async () => {
    if (!autonomousAcq?.proposalId || acqBusy) return;
    setAcqBusy(true);
    setAcqError(null);
    try {
      const updated = await cancelAutonomousProposal(autonomousAcq.proposalId);
      setAcqStageOverride(updated.lifecycle_stage);
      setAcqActionNote("Acquisition cancelled.");
    } catch {
      setAcqError("Unable to cancel proposal.");
    } finally {
      setAcqBusy(false);
    }
  };

  const handleRetryAutonomous = async () => {
    if (!autonomousAcq?.proposalId || acqBusy) return;
    setAcqBusy(true);
    setAcqError(null);
    try {
      const updated = await retryAutonomousProposal(autonomousAcq.proposalId);
      setAcqStageOverride(updated.lifecycle_stage);
      setAcqActionNote("Re-processed document cleanly.");
    } catch {
      setAcqError("Unable to retry extraction.");
    } finally {
      setAcqBusy(false);
    }
  };

  const handleApproveMemoryProposal = async () => {
    if (!memoryProposal || memoryApproveState === "saving") return;
    setMemoryApproveState("saving");
    try {
      await createMemory({
        category: memoryProposal.category,
        memory_key: memoryProposal.memoryKey,
        content: memoryProposal.content,
        provenance: "assistant_proposed_approved",
        source_conversation_id: message.conversation_id,
        overwrite_existing: true,
      });
      setMemoryApproveState("saved");
    } catch {
      setMemoryApproveState("error");
    }
  };

  const openEvidenceAt = (focusSection: EvidenceSectionKey) => {
    setEvidenceExpandSignal((prev) => ({
      seq: prev.seq + 1,
      open: true,
      focusSection,
    }));
  };

  return (
    <div
      id={`msg-${message.id}`}
      data-testid="message-bubble-assistant"
      className={`group flex items-start gap-3 transition sm:gap-3.5 ${isHighlighted ? "rounded-2xl ring-2 ring-[var(--nexa-accent)]/70 ring-offset-2 ring-offset-[var(--nexa-canvas)]" : ""
        }`}
    >
      <NexaMascot
        size="avatar"
        animate={false}
        mood="welcome"
        className="mt-0.5 shrink-0"
      />
      <div className="min-w-0 flex-1">
        <div className="rounded-2xl rounded-tl-sm border border-[var(--nexa-assistant-border)] bg-[var(--nexa-assistant-bg)] px-4 py-3.5 text-[var(--nexa-text)] shadow-[var(--nexa-panel-shadow)] sm:px-5 sm:py-4">
          <SafeMessageBody content={message.content} />
        </div>
        {memoryProposal && memoryApproveState !== "dismissed" && (
          <div
            data-testid="message-memory-controls"
            className="mt-2 flex flex-wrap items-center gap-2 px-1 text-[10px]"
          >
            <div
              data-testid="message-memory-proposal"
              className="flex flex-wrap items-center gap-2 rounded-lg border border-[var(--nexa-border-accent)] bg-[var(--nexa-accent-soft)] px-2.5 py-1 text-[var(--nexa-text)]"
            >
              <span>
                Save memory ({memoryProposal.memoryKey}):{" "}
                <strong className="font-medium text-[var(--nexa-text-heading)]">
                  {memoryProposal.content}
                </strong>
              </span>
              {memoryApproveState === "saved" ? (
                <span className="font-semibold text-emerald-700 dark:text-emerald-300">Saved</span>
              ) : (
                <>
                  <button
                    type="button"
                    disabled={memoryApproveState === "saving"}
                    onClick={() => void handleApproveMemoryProposal()}
                    className="rounded border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 font-medium text-sky-800 hover:bg-sky-500/25 dark:border-cyan-300/40 dark:bg-cyan-500/20 dark:text-cyan-100"
                  >
                    {memoryApproveState === "saving" ? "Saving..." : "Approve"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setMemoryApproveState("dismissed")}
                    className="rounded border border-[var(--nexa-border-strong)] px-2 py-0.5 text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text-heading)]"
                  >
                    Dismiss
                  </button>
                  {memoryApproveState === "error" && (
                    <span className="text-rose-700 dark:text-rose-300">Failed to save</span>
                  )}
                </>
              )}
            </div>
          </div>
        )}
        {autonomousAcq && (() => {
          const effectiveStage = acqStageOverride ?? autonomousAcq.lifecycleStage;
          const isConflict = effectiveStage === "conflict_detected" || autonomousAcq.counts.conflicts > 0;
          const isAwaiting = effectiveStage === "awaiting_confirmation";
          const isRejected = effectiveStage === "rejected" || effectiveStage === "cancelled";
          const isPersisted = effectiveStage === "persisted" || effectiveStage === "partially_persisted";
          const borderTone = isConflict
            ? "border-amber-500/35 bg-amber-50 dark:border-amber-400/35 dark:bg-amber-950/20"
            : isAwaiting
              ? "border-sky-500/35 bg-sky-50 dark:border-cyan-400/35 dark:bg-cyan-950/20"
              : isRejected
                ? "border-rose-500/30 bg-rose-50 dark:border-rose-400/30 dark:bg-rose-950/15"
                : "border-emerald-500/25 bg-emerald-50 dark:border-emerald-400/25 dark:bg-emerald-950/15";
          return (
            <div
              data-testid="message-autonomous-acquisition"
              data-lifecycle-stage={effectiveStage}
              className={`mt-2.5 rounded-xl border px-3.5 py-2.5 text-xs text-[var(--nexa-text)] ${borderTone}`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-semibold text-[var(--nexa-text-heading)]">
                    Knowledge Acquisition · {autonomousAcq.title}
                  </span>
                  <span className="rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-surface)] px-1.5 py-0.5 font-mono text-[10px] uppercase text-[var(--nexa-text-secondary)]">
                    {autonomousAcq.originalFormat}
                  </span>
                  <span
                    data-testid="autonomous-lifecycle-badge"
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${isConflict
                        ? "border-amber-500/40 bg-amber-500/15 text-amber-800 dark:text-amber-200"
                        : isAwaiting
                          ? "border-sky-500/40 bg-sky-500/15 text-sky-800 dark:text-cyan-200"
                          : isRejected
                            ? "border-rose-500/35 bg-rose-500/15 text-rose-800 dark:text-rose-200"
                            : "border-emerald-500/35 bg-emerald-500/15 text-emerald-800 dark:text-emerald-200"
                      }`}
                  >
                    {effectiveStage.replace(/_/g, " ")}
                  </span>
                  {autonomousAcq.deduplicated && (
                    <span className="rounded border border-[var(--nexa-border)] bg-[var(--nexa-surface)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--nexa-text-muted)]">
                      duplicate prevented
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] text-[var(--nexa-text-secondary)]">
                  {autonomousAcq.counts.factsExtracted > 0 && (
                    <span>{autonomousAcq.counts.factsExtracted} fact(s)</span>
                  )}
                  {autonomousAcq.counts.rulesIdentified > 0 && (
                    <span>{autonomousAcq.counts.rulesIdentified} rule(s)</span>
                  )}
                  {autonomousAcq.counts.segments > 0 && (
                    <span>{autonomousAcq.counts.segments} segment(s)</span>
                  )}
                  {autonomousAcq.counts.conflicts > 0 && (
                    <span className="text-amber-700 dark:text-amber-300">
                      {autonomousAcq.counts.conflicts} conflict(s)
                    </span>
                  )}
                </div>
              </div>

              {autonomousAcq.summaryText && (
                <p className="mt-1.5 text-[12px] text-[var(--nexa-text-secondary)]">
                  {autonomousAcq.summaryText}
                </p>
              )}

              {autonomousAcq.injectionWarnings.length > 0 && (
                <p
                  data-testid="autonomous-injection-warning"
                  className="mt-1.5 rounded border border-amber-500/35 bg-amber-500/10 px-2 py-1 text-[11px] text-amber-800 dark:text-amber-200"
                >
                  Security notice: {autonomousAcq.injectionWarnings[0]}
                </p>
              )}

              {autonomousAcq.factSummaries.length > 0 && (
                <ul className="mt-2 space-y-1 text-[11px] text-[var(--nexa-text-secondary)]">
                  {autonomousAcq.factSummaries.map((item, i) => (
                    <li key={i} className="font-mono text-sky-800 dark:text-cyan-100/90">
                      • {item}
                    </li>
                  ))}
                </ul>
              )}

              {autonomousAcq.ruleSummaries.length > 0 && (
                <ul className="mt-1.5 space-y-1 text-[11px] text-teal-800 dark:text-teal-200/90">
                  {autonomousAcq.ruleSummaries.map((item, i) => (
                    <li key={i} className="font-mono">
                      • Rule: {item}
                    </li>
                  ))}
                </ul>
              )}

              {autonomousAcq.conflictSummaries.length > 0 && (
                <div
                  data-testid="autonomous-conflict-list"
                  className="mt-2 space-y-1 rounded border border-amber-500/30 bg-amber-500/10 p-2 text-[11px] text-amber-900 dark:text-amber-100"
                >
                  {autonomousAcq.conflictSummaries.map((c, i) => (
                    <p key={i}>Conflict: {c}</p>
                  ))}
                </div>
              )}

              {autonomousAcq.ambiguityMessages.length > 0 && (
                <div className="mt-2 space-y-1 rounded border border-sky-500/25 bg-sky-500/10 p-2 text-[11px] text-sky-900 dark:text-cyan-100">
                  {autonomousAcq.ambiguityMessages.map((a, i) => (
                    <p key={i}>Clarification needed: {a}</p>
                  ))}
                </div>
              )}

              {autonomousAcq.archivedRules.length > 0 && (
                <p className="mt-1.5 font-mono text-[11px] text-[var(--nexa-text-secondary)]">
                  Archived rules:{" "}
                  {autonomousAcq.archivedRules.map((r) => r.name).join(", ")}
                </p>
              )}

              {autonomousAcq.archivedFacts && autonomousAcq.archivedFacts.length > 0 && (
                <p className="mt-1.5 font-mono text-[11px] text-[var(--nexa-text-secondary)]">
                  Archived facts: {autonomousAcq.archivedFacts.join(", ")}
                </p>
              )}

              {acqActionNote && (
                <p
                  data-testid="autonomous-resolution-note"
                  className="mt-2 text-[11px] font-medium text-emerald-700 dark:text-emerald-300"
                >
                  {acqActionNote}
                </p>
              )}
              {acqError && (
                <p className="mt-2 text-[11px] text-rose-700 dark:text-rose-300">{acqError}</p>
              )}

              {autonomousAcq.proposalId && !acqActionNote && (
                <div className="mt-2.5 flex flex-wrap items-center gap-2">
                  {effectiveStage === "conflict_detected" && (
                    <>
                      <button
                        type="button"
                        disabled={acqBusy}
                        data-testid="autonomous-keep-existing-btn"
                        onClick={() => void handleResolveAutonomous("keep_existing")}
                        className="rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-surface)] px-2.5 py-1 text-[11px] font-medium text-[var(--nexa-text)] hover:border-[var(--nexa-border-accent)] disabled:opacity-50"
                      >
                        Keep Existing
                      </button>
                      <button
                        type="button"
                        disabled={acqBusy}
                        data-testid="autonomous-replace-existing-btn"
                        onClick={() => void handleResolveAutonomous("replace_existing")}
                        className="rounded border border-amber-500/45 bg-amber-500/15 px-2.5 py-1 text-[11px] font-semibold text-amber-900 hover:bg-amber-500/25 disabled:opacity-50 dark:text-amber-100"
                      >
                        Replace Existing
                      </button>
                      <button
                        type="button"
                        disabled={acqBusy}
                        data-testid="autonomous-keep-disputed-btn"
                        onClick={() => void handleResolveAutonomous("keep_both_disputed")}
                        className="rounded border border-sky-500/35 bg-sky-500/10 px-2.5 py-1 text-[11px] text-sky-900 hover:bg-sky-500/20 disabled:opacity-50 dark:text-cyan-100"
                      >
                        Keep Both Disputed
                      </button>
                    </>
                  )}
                  {effectiveStage === "awaiting_confirmation" && (
                    <>
                      <button
                        type="button"
                        disabled={acqBusy}
                        data-testid="autonomous-confirm-btn"
                        onClick={() => void handleResolveAutonomous("confirm_all")}
                        className="rounded border border-sky-500/45 bg-sky-500/15 px-2.5 py-1 text-[11px] font-semibold text-sky-900 hover:bg-sky-500/25 disabled:opacity-50 dark:text-cyan-100"
                      >
                        Confirm &amp; Save
                      </button>
                      <button
                        type="button"
                        disabled={acqBusy}
                        data-testid="autonomous-verify-btn"
                        onClick={() => void handleResolveAutonomous("verify_all")}
                        className="rounded border border-emerald-500/45 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-900 hover:bg-emerald-500/25 disabled:opacity-50 dark:text-emerald-100"
                      >
                        Verify &amp; Activate
                      </button>
                      <button
                        type="button"
                        disabled={acqBusy}
                        data-testid="autonomous-cancel-btn"
                        onClick={() => void handleCancelAutonomous()}
                        className="rounded border border-[var(--nexa-border-strong)] px-2.5 py-1 text-[11px] text-[var(--nexa-text-secondary)] hover:text-[var(--nexa-text-heading)] disabled:opacity-50"
                      >
                        Cancel
                      </button>
                    </>
                  )}
                  {isPersisted &&
                    (autonomousAcq.counts.factsPersisted > 0 ||
                      autonomousAcq.counts.rulesActivated > 0) && (
                      <>
                        <button
                          type="button"
                          disabled={acqBusy}
                          data-testid="autonomous-verify-btn"
                          onClick={() => void handleResolveAutonomous("verify_all")}
                          className="rounded border border-emerald-500/35 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-medium text-emerald-800 hover:bg-emerald-500/25 disabled:opacity-50 dark:text-emerald-200"
                        >
                          Mark Verified
                        </button>
                        <button
                          type="button"
                          disabled={acqBusy}
                          data-testid="autonomous-reject-btn"
                          onClick={() => void handleResolveAutonomous("reject")}
                          className="rounded border border-rose-500/35 bg-rose-500/10 px-2.5 py-1 text-[11px] text-rose-800 hover:bg-rose-500/20 disabled:opacity-50 dark:text-rose-200"
                        >
                          Reject
                        </button>
                      </>
                    )}
                  {(effectiveStage === "cancelled" || effectiveStage === "failed") && (
                    <button
                      type="button"
                      disabled={acqBusy}
                      data-testid="autonomous-retry-btn"
                      onClick={() => void handleRetryAutonomous()}
                      className="rounded border border-sky-500/40 bg-sky-500/15 px-2.5 py-1 text-[11px] font-medium text-sky-900 hover:bg-sky-500/25 disabled:opacity-50 dark:text-cyan-100"
                    >
                      Retry Extraction
                    </button>
                  )}
                </div>
              )}
            </div>
          );
        })()}
        {researchSummary && (
          <div
            data-testid="message-research-citations"
            className="mt-2 flex flex-wrap items-center gap-1.5 px-1 text-[10px]"
          >
            <span className="font-medium text-[var(--nexa-text-muted)]">
              Web sources ({researchSummary.sourceCount}):
            </span>
            {researchSummary.hasContradictions && (
              <span className="rounded border border-amber-500/35 bg-amber-500/10 px-1.5 py-0.5 font-medium text-amber-800 dark:text-amber-200">
                Discrepancies detected across sources
              </span>
            )}
            {researchSummary.errorReason && (
              <span
                data-testid="message-research-status-note"
                className="rounded border border-amber-500/35 bg-amber-500/10 px-1.5 py-0.5 font-medium text-amber-800 dark:text-amber-200"
              >
                {researchSummary.errorReason === "ssrf_blocked"
                  ? "Restricted/private URL blocked by SSRF security policy"
                  : researchSummary.errorReason === "search_provider_unconfigured"
                    ? "External web search provider not configured"
                    : researchSummary.errorReason === "research_disabled"
                      ? "Web research disabled on server"
                      : researchSummary.errorReason === "timeout"
                        ? "External research timed out"
                        : researchSummary.errorReason === "rate_limited"
                          ? "External search rate limit reached"
                          : researchSummary.errorReason === "search_auth_error"
                            ? "External search authentication failed"
                            : researchSummary.errorReason === "search_backend_error"
                              ? "External search service temporarily unavailable"
                              : researchSummary.errorReason === "network_error"
                                ? "External source network error"
                                : researchSummary.errorReason === "research_error"
                                  ? "External research encountered an error"
                                  : `Research incomplete (${researchSummary.errorReason})`}
              </span>
            )}
            {researchSummary.citations.map((cite) => (
              <a
                key={cite.url}
                href={cite.url}
                target="_blank"
                rel="noopener noreferrer"
                className="max-w-[240px] truncate rounded-full border border-sky-500/30 bg-sky-500/10 px-2.5 py-0.5 text-sky-800 transition hover:border-sky-500/60 hover:bg-sky-500/20 dark:border-sky-400/30 dark:text-sky-200"
                title={cite.url}
              >
                {cite.title}
              </a>
            ))}
          </div>
        )}
        <div className="mt-2 flex flex-wrap items-center justify-between gap-2 px-1 text-[11px] text-[var(--nexa-text-muted)]">
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
            <span>{formatMessageTime(message.created_at)}</span>
          </div>

          {confirmingDelete ? (
            <div
              data-testid="assistant-delete-confirm"
              className="inline-flex items-center gap-2 rounded-lg border border-rose-500/35 bg-rose-50 px-2.5 py-0.5 text-rose-800 dark:bg-rose-950/40 dark:text-rose-200"
            >
              <span>Delete response?</span>
              <button
                type="button"
                data-testid="assistant-delete-confirm-button"
                disabled={deleting}
                onClick={() => void handleConfirmDelete()}
                className="font-semibold text-rose-700 hover:underline dark:text-rose-200"
              >
                {deleting ? "Deleting..." : "Confirm"}
              </button>
              <button
                type="button"
                onClick={() => setConfirmingDelete(false)}
                className="text-[var(--nexa-text-muted)] hover:underline"
              >
                Cancel
              </button>
            </div>
          ) : (
            <div
              aria-label="Message actions"
              className="flex flex-wrap items-center gap-1 opacity-100 transition-opacity sm:opacity-75 sm:group-hover:opacity-100 sm:group-focus-within:opacity-100"
            >
              {actionFeedback && (
                <span role="status" className="mr-1 text-[var(--nexa-accent-text)]">
                  {actionFeedback}
                </span>
              )}
              <button
                type="button"
                data-testid="assistant-copy-button"
                onClick={() => void handleCopyMessage()}
                className="rounded-md px-1.5 py-0.5 transition hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
              >
                {copied ? "Copied" : "Copy"}
              </button>
              {onReply && !isArchived && (
                <button
                  type="button"
                  data-testid="assistant-reply-button"
                  onClick={() => onReply(message)}
                  className="rounded-md px-1.5 py-0.5 transition hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
                >
                  Reply
                </button>
              )}
              {onRegenerate && (
                <button
                  type="button"
                  data-testid="regenerate-response-button"
                  onClick={onRegenerate}
                  className="rounded-md px-1.5 py-0.5 transition hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-accent-text)]"
                >
                  Regenerate
                </button>
              )}
              {onSetFeedback && (
                <>
                  <button
                    type="button"
                    data-testid="feedback-like-button"
                    aria-label="Like response"
                    aria-pressed={currentFeedback?.rating === "like"}
                    disabled={feedbackBusy}
                    onClick={() => void handleTriggerFeedback("like")}
                    className={`rounded-md px-1.5 py-0.5 transition ${currentFeedback?.rating === "like"
                        ? "bg-emerald-500/15 font-semibold text-emerald-700 dark:text-emerald-300"
                        : "hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
                      }`}
                  >
                    Like
                  </button>
                  <button
                    type="button"
                    data-testid="feedback-dislike-button"
                    aria-label="Dislike response"
                    aria-pressed={currentFeedback?.rating === "dislike"}
                    disabled={feedbackBusy}
                    onClick={() => void handleTriggerFeedback("dislike")}
                    className={`rounded-md px-1.5 py-0.5 transition ${currentFeedback?.rating === "dislike"
                        ? "bg-rose-500/15 font-semibold text-rose-700 dark:text-rose-300"
                        : "hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
                      }`}
                  >
                    Dislike
                  </button>
                </>
              )}
              <div ref={menuContainerRef} className="relative">
                <button
                  ref={menuButtonRef}
                  type="button"
                  data-testid="assistant-more-actions-button"
                  aria-label="More message actions"
                  aria-haspopup="menu"
                  aria-expanded={menuOpen}
                  onClick={() => setMenuOpen((prev) => !prev)}
                  className="inline-flex h-8 w-8 items-center justify-center rounded-md transition hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)] sm:h-6 sm:w-6"
                >
                  ⋯
                </button>
                {menuOpen && (
                  <div
                    role="menu"
                    data-testid="assistant-actions-menu"
                    onKeyDown={(event) => {
                      const items = Array.from(
                        menuContainerRef.current?.querySelectorAll<HTMLButtonElement>(
                          '[role="menuitem"]:not([disabled])'
                        ) ?? []
                      );
                      if (items.length === 0) return;
                      const currentIdx = items.indexOf(
                        document.activeElement as HTMLButtonElement
                      );
                      if (event.key === "ArrowDown") {
                        event.preventDefault();
                        items[(currentIdx + 1) % items.length]?.focus();
                      } else if (event.key === "ArrowUp") {
                        event.preventDefault();
                        items[(currentIdx - 1 + items.length) % items.length]?.focus();
                      } else if (event.key === "Home") {
                        event.preventDefault();
                        items[0]?.focus();
                      } else if (event.key === "End") {
                        event.preventDefault();
                        items[items.length - 1]?.focus();
                      }
                    }}
                    className="absolute right-0 bottom-8 z-30 min-w-[180px] rounded-xl border border-[var(--nexa-border-strong)] bg-[var(--nexa-surface-elevated)] p-1 text-xs text-[var(--nexa-text)] shadow-xl sm:bottom-7"
                  >
                    {onShare && (
                      <button
                        type="button"
                        role="menuitem"
                        data-testid="menu-share-response"
                        onClick={() => {
                          setMenuOpen(false);
                          onShare(message);
                        }}
                        className="flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left transition hover:bg-[var(--nexa-surface-hover)]"
                      >
                        <span>Share response</span>
                      </button>
                    )}
                    <button
                      type="button"
                      role="menuitem"
                      data-testid="menu-read-aloud"
                      disabled={!speechSupported}
                      onClick={handleToggleReadAloud}
                      className="flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left transition hover:bg-[var(--nexa-surface-hover)] disabled:cursor-not-allowed disabled:opacity-45"
                    >
                      <span>
                        {!speechSupported
                          ? "Read aloud (unsupported)"
                          : readingAloud
                            ? "Stop reading aloud"
                            : "Read aloud"}
                      </span>
                    </button>
                    {showGroundingPanel && (
                      <button
                        type="button"
                        role="menuitem"
                        data-testid="menu-view-evidence"
                        onClick={() => {
                          setMenuOpen(false);
                          openEvidenceAt("reasoning_process");
                        }}
                        className="flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left transition hover:bg-[var(--nexa-surface-hover)]"
                      >
                        <span>View reasoning</span>
                      </button>
                    )}
                    {onDeleteMessage && !isArchived && !isBusyTurn && (
                      <button
                        type="button"
                        role="menuitem"
                        data-testid="menu-delete-message"
                        onClick={() => {
                          setMenuOpen(false);
                          setConfirmingDelete(true);
                        }}
                        className="flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-rose-600 transition hover:bg-rose-500/10 dark:text-rose-300"
                      >
                        <span>Delete response</span>
                      </button>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
        {showGroundingPanel && (
          <KnowledgeEvidencePanel
            message={message}
            toolExecutions={toolExecutions}
            intentRoute={intentRoute}
            verificationSummary={verificationSummary}
            expandSignal={evidenceExpandSignal}
          />
        )}
      </div>
    </div>
  );
}

export type StreamingActivityPhase =
  | "connecting"
  | "orchestrating"
  | "generating"
  | "stopping";

interface StreamingDraftBubbleProps {
  text: string;
  stopping: boolean;
  phase?: StreamingActivityPhase;
  mascotMood?: MascotMood;
  providerModel: ProviderModelMeta | null;
  agentName?: string | null;
  groundingEnabled?: boolean;
  toolsEnabled?: boolean;
}

export function StreamingDraftBubble({
  text,
  stopping,
  phase = "connecting",
  mascotMood,
  providerModel: _providerModel,
  agentName = null,
  groundingEnabled = false,
  toolsEnabled = false,
}: StreamingDraftBubbleProps) {
  void _providerModel;
  void agentName;
  const resolvedPhase: StreamingActivityPhase = stopping
    ? "stopping"
    : text
      ? "generating"
      : phase;

  const preStreamActivity =
    resolvedPhase === "stopping"
      ? "Cancelling generation safely..."
      : resolvedPhase === "connecting"
        ? "Connecting & recording your message..."
        : groundingEnabled && toolsEnabled
          ? "Understanding question & running knowledge, rules, and authorized tools..."
          : groundingEnabled
            ? "Searching knowledge & applying deterministic rules..."
            : toolsEnabled
              ? "Running authorized read-only knowledge tools..."
              : "Understanding question & preparing answer...";

  const streamFooterActivity =
    resolvedPhase === "stopping"
      ? "Cancelling turn..."
      : resolvedPhase === "generating"
        ? groundingEnabled
          ? "Streaming grounded response..."
          : "Streaming response..."
        : resolvedPhase === "orchestrating"
          ? "Executing server reasoning & retrieval..."
          : "Opening turn stream...";

  const resolvedAvatarMood: MascotMood =
    resolvedPhase === "stopping"
      ? "cancelled"
      : mascotMood ??
      (resolvedPhase === "generating" ? "generating" : "thinking");

  return (
    <div
      data-testid="streaming-assistant-bubble"
      data-activity-phase={resolvedPhase}
      aria-live="polite"
      className="nexa-fade-in flex items-start gap-3 sm:gap-3.5"
    >
      <NexaMascot
        size="avatar"
        animate={true}
        mood={resolvedAvatarMood}
        className="mt-0.5 shrink-0"
      />
      <div className="min-w-0 flex-1">
        <div className="rounded-2xl rounded-tl-sm border border-[var(--nexa-border-accent)] bg-[var(--nexa-assistant-bg)] px-5 py-4 text-[var(--nexa-text)] shadow-[var(--nexa-panel-shadow)]">
          {text ? (
            <div className="break-words text-sm leading-relaxed">
              <SafeMessageBody content={text} />
              <span
                aria-hidden="true"
                className="nexa-stream-caret ml-0.5 inline-block h-4 w-1.5 align-middle rounded-xs bg-[var(--nexa-accent)]"
              />
            </div>
          ) : (
            <div
              data-testid="streaming-activity-indicator"
              className="space-y-1.5 text-sm text-[var(--nexa-text-secondary)]"
            >
              <div className="flex items-center gap-2.5">
                <span className="inline-flex h-2 w-2 shrink-0 animate-pulse rounded-full bg-[var(--nexa-accent)] motion-reduce:animate-none" />
                <span className="font-medium text-[var(--nexa-text-heading)]">
                  {preStreamActivity}
                </span>
              </div>
              {resolvedPhase === "orchestrating" && (
                <p className="text-[11px] text-[var(--nexa-text-muted)]">
                  Waiting for server response stream — activity will update automatically as tokens arrive.
                </p>
              )}
            </div>
          )}
        </div>
        <div className="mt-1.5 flex flex-wrap items-center gap-2 px-1 text-[11px] text-[var(--nexa-accent-text)]">
          <span className="inline-flex h-1.5 w-1.5 animate-pulse rounded-full bg-[var(--nexa-accent)] motion-reduce:animate-none" />
          <span>{streamFooterActivity}</span>
        </div>
      </div>
    </div>
  );
}
