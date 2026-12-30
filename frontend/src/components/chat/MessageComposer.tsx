"use client";

import {
  ChangeEvent,
  FormEvent,
  KeyboardEvent,
  type RefObject,
  useEffect,
  useRef,
  useState,
} from "react";
import { ApiHttpError } from "@/lib/api";
import { ingestAutonomousFile } from "@/lib/knowledgeApi";
import type { MessageReplyReference } from "@/types/chat";

const MAX_MESSAGE_LENGTH = 32_768;
const MAX_ATTACHED_FILE_BYTES = 262_144;
const MAX_ATTACHED_BINARY_BYTES = 524_288;
const MAX_STAGED_ATTACHMENTS = 5;

const IMAGE_EXTENSIONS: ReadonlySet<string> = new Set([
  "png",
  "jpg",
  "jpeg",
  "webp",
  "gif",
  "bmp",
  "svg",
  "heic",
]);

interface AttachedKnowledgeSummary {
  id: string;
  sourceId?: string;
  fileName: string;
  title: string;
  extBadge: string;
  sizeLabel: string;
  detail: string;
}

function formatFileSize(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function normalizeSourceTitle(fileName: string): string {
  const withoutExt = fileName
    .replace(/\.(pdf|docx|xlsx|md|markdown|txt|csv|json)$/i, "")
    .trim();
  const normalized = withoutExt || fileName.trim() || "Uploaded Knowledge File";
  return normalized.slice(0, 180);
}

function arrayBufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  const chunkSize = 8192;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const slice = bytes.subarray(i, i + chunkSize);
    binary += String.fromCharCode(...slice);
  }
  return btoa(binary);
}

interface MessageComposerProps {
  value: string;
  onChange: (nextValue: string) => void;
  onSubmit: () => void;
  onStop: () => void;
  isStreaming: boolean;
  isStopping: boolean;
  isSubmitting: boolean;
  isArchived: boolean;
  unarchiving: boolean;
  onUnarchive: () => void;
  unifiedMode?: boolean;
  legacyAgentName?: string | null;
  replyTo?: MessageReplyReference | null;
  onCancelReply?: () => void;
  composerRef?: RefObject<HTMLTextAreaElement | null>;
  onAttachedSource?: (source: { id: string; title: string; proposalId?: string }) => void;
  onRemoveAttachedSource?: (sourceId: string) => void;
  onClearAttachedSources?: () => void;
  attachmentResetSeq?: number;
  onTypingActivity?: (typing: boolean, gazeRatio: number) => void;
  onAttachmentBusyChange?: (busy: boolean) => void;
}

export function MessageComposer({
  value,
  onChange,
  onSubmit,
  onStop,
  isStreaming,
  isStopping,
  isSubmitting,
  isArchived,
  unarchiving,
  onUnarchive,
  unifiedMode = true,
  legacyAgentName = null,
  replyTo = null,
  onCancelReply,
  composerRef,
  onAttachedSource,
  onRemoveAttachedSource,
  onClearAttachedSources,
  attachmentResetSeq = 0,
  onTypingActivity,
  onAttachmentBusyChange,
}: MessageComposerProps) {
  const internalTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const attachmentResetSeqRef = useRef(attachmentResetSeq);
  const mountedRef = useRef(true);
  const [attachingFile, setAttachingFile] = useState(false);
  const [attachedItems, setAttachedItems] = useState<AttachedKnowledgeSummary[]>([]);
  const [attachmentError, setAttachmentError] = useState<string | null>(null);
  const [isWideComposer, setIsWideComposer] = useState(false);

  const assignTextareaRef = (node: HTMLTextAreaElement | null) => {
    internalTextareaRef.current = node;
    if (composerRef) {
      composerRef.current = node;
    }
  };

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return;
    }
    const mq = window.matchMedia("(min-width: 640px)");
    const syncWidth = () => setIsWideComposer(mq.matches);
    syncWidth();
    mq.addEventListener("change", syncWidth);
    return () => mq.removeEventListener("change", syncWidth);
  }, []);

  useEffect(() => {
    const el = internalTextareaRef.current;
    if (!el) {
      return;
    }
    const syncHeight = () => {
      el.style.height = "auto";
      const nextHeight = Math.min(el.scrollHeight, 176);
      el.style.height = `${nextHeight}px`;
      el.style.overflowY = el.scrollHeight > 176 ? "auto" : "hidden";
    };
    syncHeight();
    window.addEventListener("resize", syncHeight);
    return () => window.removeEventListener("resize", syncHeight);
  }, [value, isWideComposer, isStreaming]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      onAttachmentBusyChange?.(false);
    };
  }, [onAttachmentBusyChange]);

  useEffect(() => {
    attachmentResetSeqRef.current = attachmentResetSeq;
    if (attachmentResetSeq > 0) {
      setAttachedItems([]);
      setAttachmentError(null);
      setAttachingFile(false);
      onAttachmentBusyChange?.(false);
    }
  }, [attachmentResetSeq, onAttachmentBusyChange]);

  const trimmedLength = value.trim().length;
  const overLimit = value.length > MAX_MESSAGE_LENGTH;
  const canSend =
    !isArchived &&
    !isStreaming &&
    !isSubmitting &&
    trimmedLength > 0 &&
    !overLimit;

  const handleFormSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (canSend) {
      onSubmit();
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (canSend) {
        onSubmit();
      }
    }
  };

  const handleFileSelected = async (event: ChangeEvent<HTMLInputElement>) => {
    const selectedFiles = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (selectedFiles.length === 0) {
      return;
    }
    setAttachmentError(null);

    const uploadResetSeq = attachmentResetSeqRef.current;
    setAttachingFile(true);
    onAttachmentBusyChange?.(true);

    let rollingPrompt = value;

    const clearPriorOnSingleFailure = () => {
      if (selectedFiles.length === 1) {
        setAttachedItems([]);
        onClearAttachedSources?.();
      }
    };

    if (selectedFiles.length > MAX_STAGED_ATTACHMENTS) {
      setAttachmentError(
        `Up to ${MAX_STAGED_ATTACHMENTS} files can be staged at once; processing first ${MAX_STAGED_ATTACHMENTS}.`
      );
    }

    try {
      for (const file of selectedFiles.slice(0, MAX_STAGED_ATTACHMENTS)) {
        if (!mountedRef.current || attachmentResetSeqRef.current !== uploadResetSeq) {
          return;
        }
        const lowerName = file.name.toLowerCase();
        const ext = lowerName.split(".").pop() || "file";

        if (IMAGE_EXTENSIONS.has(ext)) {
          clearPriorOnSingleFailure();
          setAttachmentError(
            "Image vision/OCR is not enabled on this backend. Describe image details in text or attach .pdf, .docx, .xlsx, .md, .txt, .csv, .json, or code files."
          );
          continue;
        }

        const isBinaryKbFile =
          lowerName.endsWith(".pdf") ||
          lowerName.endsWith(".docx") ||
          lowerName.endsWith(".xlsx");
        const isTextKbFile =
          lowerName.endsWith(".md") ||
          lowerName.endsWith(".markdown") ||
          lowerName.endsWith(".txt") ||
          lowerName.endsWith(".csv") ||
          lowerName.endsWith(".json");
        const isKbFile = isBinaryKbFile || isTextKbFile;
        const isCodeFile =
          lowerName.endsWith(".py") ||
          lowerName.endsWith(".ts") ||
          lowerName.endsWith(".tsx") ||
          lowerName.endsWith(".js") ||
          lowerName.endsWith(".sql");

        if (!isKbFile && !isCodeFile) {
          clearPriorOnSingleFailure();
          setAttachmentError(
            `Unsupported file type (${file.name}). Attach .pdf, .docx, .xlsx, .md, .txt, .csv, .json, or code files (.py, .ts, .js, .sql).`
          );
          continue;
        }
        const maxBytes = isBinaryKbFile
          ? MAX_ATTACHED_BINARY_BYTES
          : MAX_ATTACHED_FILE_BYTES;
        if (file.size === 0 || file.size > maxBytes) {
          clearPriorOnSingleFailure();
          setAttachmentError(
            isBinaryKbFile
              ? `${file.name}: binary document must be non-empty and at most 512 KB.`
              : `${file.name}: file must be non-empty and at most 256 KB.`
          );
          continue;
        }

        if (isCodeFile) {
          const content = await file.text();
          if (!mountedRef.current || attachmentResetSeqRef.current !== uploadResetSeq) {
            return;
          }
          if (!content.trim()) {
            setAttachmentError(`${file.name} is empty.`);
            continue;
          }
          const lang =
            ext === "py"
              ? "python"
              : ext === "tsx" || ext === "ts"
                ? "typescript"
                : ext === "js"
                  ? "javascript"
                  : "sql";
          const boundedCode = content.slice(0, 7_500);
          const fence = `\n\`\`\`${lang}\n${boundedCode}\n\`\`\`\n`;
          rollingPrompt = rollingPrompt.trim()
            ? `${rollingPrompt.trim()}${fence}`
            : `Analyze this ${lang} code:${fence}`;
          onChange(rollingPrompt.slice(0, MAX_MESSAGE_LENGTH));
          setAttachedItems((prev) => [
            ...prev.filter((item) => item.fileName !== file.name),
            {
              id: `code-${file.name}-${Date.now()}`,
              fileName: file.name,
              title: file.name.slice(0, 120),
              extBadge: ext.toUpperCase(),
              sizeLabel: formatFileSize(file.size),
              detail: "attached code snippet for static analysis",
            },
          ].slice(-MAX_STAGED_ATTACHMENTS));
          continue;
        }

        const title = normalizeSourceTitle(file.name);
        let proposalResponse;
        if (isBinaryKbFile) {
          const buf = await file.arrayBuffer();
          if (!mountedRef.current || attachmentResetSeqRef.current !== uploadResetSeq) {
            return;
          }
          proposalResponse = await ingestAutonomousFile({
            filename: file.name,
            title,
            content_base64: arrayBufferToBase64(buf),
          });
        } else {
          const content = await file.text();
          if (!mountedRef.current || attachmentResetSeqRef.current !== uploadResetSeq) {
            return;
          }
          if (!content.trim()) {
            setAttachmentError(`${file.name} is empty.`);
            continue;
          }
          proposalResponse = await ingestAutonomousFile({
            filename: file.name,
            title,
            content_text: content,
          });
        }

        if (!mountedRef.current || attachmentResetSeqRef.current !== uploadResetSeq) {
          return;
        }

        const cands = proposalResponse.candidates ?? {};
        const segs = cands.segments_created ?? 0;
        const factsCount =
          proposalResponse.persisted_fact_ids.length ||
          (cands.facts?.length ?? 0) ||
          (cands.structured_facts_created ?? 0);
        const rulesCount =
          proposalResponse.persisted_rule_ids.length || (cands.rules?.length ?? 0);
        const conflictsCount = cands.conflicts?.length ?? 0;

        const detailParts: string[] = [];
        if (segs > 0) detailParts.push(`${segs} segments`);
        if (factsCount > 0) detailParts.push(`${factsCount} facts`);
        if (rulesCount > 0) detailParts.push(`${rulesCount} rules`);
        if (conflictsCount > 0) {
          detailParts.push(`${conflictsCount} conflict(s) detected`);
        } else if (proposalResponse.lifecycle_stage === "awaiting_confirmation") {
          detailParts.push("confirmation requested");
        }
        if (proposalResponse.deduplicated) {
          detailParts.push("already indexed");
        }
        const resolvedSourceId = proposalResponse.source_id || proposalResponse.id;
        setAttachedItems((prev) => [
          ...prev.filter((item) => item.sourceId !== resolvedSourceId),
          {
            id: resolvedSourceId,
            sourceId: resolvedSourceId,
            fileName: file.name,
            title: proposalResponse.title,
            extBadge: ext.toUpperCase(),
            sizeLabel: formatFileSize(file.size),
            detail:
              detailParts.length > 0
                ? detailParts.join(" · ")
                : "indexed & analyzed autonomously",
          },
        ].slice(-MAX_STAGED_ATTACHMENTS));
        onAttachedSource?.({
          id: resolvedSourceId,
          title: proposalResponse.title,
          proposalId: proposalResponse.id,
        });
      }
    } catch (error) {
      if (!mountedRef.current || attachmentResetSeqRef.current !== uploadResetSeq) {
        return;
      }
      const msg =
        error instanceof ApiHttpError
          ? error.message
          : "Unable to ingest attached file into Knowledge Base.";
      setAttachmentError(msg);
    } finally {
      if (mountedRef.current && attachmentResetSeqRef.current === uploadResetSeq) {
        setAttachingFile(false);
        onAttachmentBusyChange?.(false);
      }
    }
  };

  if (isArchived) {
    return (
      <div className="border-t border-[var(--nexa-border)] bg-[var(--nexa-header-bg)] px-4 py-4 sm:px-6">
        <div className="mx-auto flex max-w-3xl flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/30 bg-amber-50 px-4 py-3 dark:bg-amber-950/20">
          <p className="text-xs text-amber-800 dark:text-amber-200 sm:text-sm">
            This conversation is archived and read-only. Unarchive it to send
            new messages.
          </p>
          <button
            type="button"
            onClick={onUnarchive}
            disabled={unarchiving}
            className="rounded-lg bg-amber-400/90 px-3.5 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-amber-300 disabled:opacity-60"
          >
            {unarchiving ? "Unarchiving..." : "Unarchive conversation"}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="border-t border-[var(--nexa-border)] bg-[var(--nexa-header-bg)] px-4 py-3.5 backdrop-blur-md sm:px-6">
      <form onSubmit={handleFormSubmit} className="mx-auto max-w-3xl">
        {attachmentError && (
          <div
            role="alert"
            data-testid="composer-attachment-error"
            className="mb-2 flex items-center justify-between gap-2 rounded-lg border border-rose-300 bg-rose-50 px-3 py-1.5 text-xs text-rose-800 dark:border-rose-500/35 dark:bg-rose-950/30 dark:text-rose-200"
          >
            <span>{attachmentError}</span>
            <button
              type="button"
              onClick={() => setAttachmentError(null)}
              className="shrink-0 font-medium text-rose-700 hover:underline dark:text-rose-300"
            >
              Dismiss
            </button>
          </div>
        )}
        {replyTo && (
          <div
            data-testid="composer-reply-banner"
            className="mb-2 flex items-center justify-between gap-2 rounded-lg border-l-2 border-[var(--nexa-accent)] bg-[var(--nexa-accent-soft)] px-3 py-1.5 text-xs text-[var(--nexa-text)]"
          >
            <div className="min-w-0">
              <span className="font-semibold text-[var(--nexa-accent-text)]">
                Replying to {replyTo.role === "assistant" ? "NEXA-AI" : "yourself"}:
              </span>{" "}
              <span className="truncate text-[var(--nexa-text-secondary)]">
                {replyTo.excerpt}
              </span>
            </div>
            <button
              type="button"
              data-testid="cancel-reply-button"
              onClick={onCancelReply}
              aria-label="Cancel reply"
              className="shrink-0 rounded px-1.5 py-0.5 text-[var(--nexa-text-muted)] hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
            >
              ×
            </button>
          </div>
        )}
        {attachedItems.length > 0 && (
          <div className="mb-2 flex flex-wrap gap-2">
            {attachedItems.map((item) => (
              <div
                key={item.id}
                role="status"
                data-testid="composer-attachment-chip"
                className="flex max-w-full items-center gap-2 rounded-lg border border-[var(--nexa-border-accent)] bg-[var(--nexa-accent-soft)] px-2.5 py-1.5 text-xs text-[var(--nexa-accent-soft-text)]"
              >
                <span className="rounded border border-[var(--nexa-border-accent)] bg-[var(--nexa-surface)] px-1.5 py-0.5 font-mono text-[10px] font-semibold">
                  {item.extBadge}
                </span>
                <span className="min-w-0 truncate">
                  <strong className="font-semibold">{item.title}</strong>{" "}
                  <span className="opacity-80">
                    ({item.sizeLabel} · {item.detail})
                  </span>
                </span>
                <button
                  type="button"
                  data-testid="remove-attachment-button"
                  onClick={() => {
                    setAttachedItems((prev) =>
                      prev.filter((entry) => entry.id !== item.id)
                    );
                    if (item.sourceId) {
                      onRemoveAttachedSource?.(item.sourceId);
                    }
                    if (attachedItems.length <= 1) {
                      onClearAttachedSources?.();
                    }
                  }}
                  aria-label={
                    attachedItems.length === 1
                      ? "Dismiss indexed knowledge notice"
                      : `Remove attachment ${item.title}`
                  }
                  className="shrink-0 rounded px-1 text-[var(--nexa-accent-text)] hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
                >
                  ×
                </button>
              </div>
            ))}
          </div>
        )}
        <div className="flex items-end gap-2 rounded-2xl border border-[var(--nexa-border-strong)] bg-[var(--nexa-surface-elevated)] p-2 shadow-[var(--nexa-panel-shadow)] transition focus-within:border-[var(--nexa-accent)] focus-within:ring-2 focus-within:ring-sky-500/15 dark:focus-within:ring-cyan-400/15">
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept=".pdf,.docx,.xlsx,.md,.markdown,.txt,.csv,.json,.py,.ts,.tsx,.js,.sql"
            onChange={(event) => void handleFileSelected(event)}
            className="hidden"
            data-testid="knowledge-file-input"
          />
          <button
            type="button"
            data-testid="attach-knowledge-file-button"
            onClick={() => fileInputRef.current?.click()}
            disabled={attachingFile || isSubmitting || isStreaming}
            title="Attach .pdf, .docx, .xlsx, .md, .txt, .csv, or .json into your Knowledge Base"
            aria-label="Attach knowledge file"
            className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-inset)] text-[var(--nexa-text-secondary)] transition hover:border-[var(--nexa-border-accent)] hover:text-[var(--nexa-accent-text)] disabled:cursor-not-allowed disabled:opacity-50"
          >
            {attachingFile ? (
              <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-slate-300 border-t-[var(--nexa-accent)] dark:border-slate-600" />
            ) : (
              <svg
                className="h-4 w-4"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth={1.9}
                aria-hidden="true"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  d="M18.375 12.739l-7.693 7.693a4.5 4.5 0 01-6.364-6.364l10.94-10.94A3 3 0 1119.5 7.372L8.552 18.32a1.5 1.5 0 01-2.121-2.121l9.88-9.88"
                />
              </svg>
            )}
          </button>
          <label htmlFor="nexa-message-input" className="sr-only">
            Message Nexa-AI
          </label>
          <textarea
            ref={assignTextareaRef}
            id="nexa-message-input"
            rows={1}
            value={value}
            onChange={(event) => {
              const nextText = event.target.value;
              onChange(nextText);
              const sel =
                typeof event.currentTarget.selectionStart === "number"
                  ? event.currentTarget.selectionStart
                  : nextText.length;
              const lastNl = nextText.lastIndexOf("\n", Math.max(0, sel - 1));
              const col = sel - (lastNl + 1);
              const ratio = Math.min(1, Math.max(0, col / 52));
              onTypingActivity?.(nextText.length > 0, ratio);
            }}
            onBlur={() => onTypingActivity?.(false, 0.5)}
            onKeyDown={handleKeyDown}
            disabled={isSubmitting}
            placeholder={
              isStreaming
                ? isWideComposer
                  ? "Streaming response... press Stop to cancel"
                  : "Streaming..."
                : isWideComposer
                  ? "Ask Nexa-AI across your knowledge, rules, or general topics..."
                  : "Ask Nexa-AI..."
            }
            className="nexa-scroll max-h-44 min-h-[40px] min-w-0 flex-1 resize-none bg-transparent px-2.5 py-2 text-sm leading-relaxed text-[var(--nexa-text)] placeholder:truncate placeholder:text-[var(--nexa-text-muted)] focus:outline-none disabled:opacity-60"
          />

          {isStreaming ? (
            <button
              type="button"
              onClick={onStop}
              disabled={isStopping}
              aria-label="Stop generation"
              className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-50 px-3.5 text-xs font-semibold text-rose-700 transition hover:bg-rose-100 disabled:cursor-not-allowed disabled:opacity-60 dark:bg-rose-500/15 dark:text-rose-200 dark:hover:bg-rose-500/25"
            >
              <span className="h-2.5 w-2.5 rounded-xs bg-rose-500 dark:bg-rose-400" />
              <span>{isStopping ? "Stopping..." : "Stop"}</span>
            </button>
          ) : (
            <button
              type="submit"
              disabled={!canSend}
              aria-label="Send message"
              className="nexa-btn-primary inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg px-4 text-xs disabled:cursor-not-allowed disabled:bg-slate-200 disabled:text-slate-400 disabled:shadow-none dark:disabled:bg-slate-800 dark:disabled:text-slate-500"
            >
              <span>{isSubmitting ? "Sending..." : "Send"}</span>
              <svg
                className="h-3.5 w-3.5"
                viewBox="0 0 20 20"
                fill="currentColor"
                aria-hidden="true"
              >
                <path d="M3.105 2.289a.75.75 0 00-.826.95l1.414 4.925A1.5 1.5 0 005.135 9.25h6.115a.75.75 0 010 1.5H5.135a1.5 1.5 0 00-1.442 1.086l-1.414 4.926a.75.75 0 00.826.95 28.896 28.897 0 0015.293-7.154.75.75 0 000-1.115A28.897 28.897 0 003.105 2.289z" />
              </svg>
            </button>
          )}
        </div>

        <div className="mt-2 flex flex-wrap items-center justify-between gap-2 px-1 text-[11px] text-[var(--nexa-text-muted)]">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            {unifiedMode ? (
              <span className="inline-flex min-w-0 flex-wrap items-center gap-1.5 text-[var(--nexa-text-secondary)]">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--nexa-accent)]" />
                <span className="font-medium">Nexa-AI</span>
                <span className="text-[var(--nexa-accent-text)]">
                  · Adaptive routing across Knowledge, Rules &amp; Tools
                </span>
              </span>
            ) : (
              <span className="text-[var(--nexa-text-muted)]">
                Historical conversation{legacyAgentName ? ` · ${legacyAgentName}` : ""}
              </span>
            )}
          </div>
          <div className="flex items-center gap-3 text-[var(--nexa-text-muted)]">
            <span className="hidden sm:inline">
              Attach docs/code · Enter send · Shift+Enter newline · / focus · Ctrl+Shift+O new chat
            </span>
            {overLimit && (
              <span className="font-medium text-rose-600 dark:text-rose-400">
                {value.length.toLocaleString()} /{" "}
                {MAX_MESSAGE_LENGTH.toLocaleString()} chars
              </span>
            )}
          </div>
        </div>
      </form>
    </div>
  );
}
