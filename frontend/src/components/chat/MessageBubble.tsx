"use client";

import { Fragment, useState } from "react";
import type { AgentScope } from "@/types/agent";
import type { Message, ProviderModelMeta } from "@/types/chat";

type ContentSegment =
  | { kind: "text"; text: string }
  | { kind: "code"; language: string; code: string };

/**
 * Pure, XSS-safe content segmenter supporting fenced code blocks and inline code
 * strictly as React text nodes (never uses dangerouslySetInnerHTML).
 */
function parseContentSegments(raw: string): ContentSegment[] {
  const segments: ContentSegment[] = [];
  const fenceRegex = /```([A-Za-z0-9_+-]*)\n?([\s\S]*?)```/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null = fenceRegex.exec(raw);

  while (match !== null) {
    if (match.index > lastIndex) {
      segments.push({
        kind: "text",
        text: raw.slice(lastIndex, match.index),
      });
    }
    segments.push({
      kind: "code",
      language: match[1] || "text",
      code: match[2].replace(/\n$/, ""),
    });
    lastIndex = match.index + match[0].length;
    match = fenceRegex.exec(raw);
  }

  if (lastIndex < raw.length) {
    segments.push({ kind: "text", text: raw.slice(lastIndex) });
  }

  return segments.length > 0 ? segments : [{ kind: "text", text: raw }];
}

function renderInlineCode(text: string): React.ReactNode {
  const parts = text.split(/(`[^`\n]+`)/g);
  return parts.map((part, idx) => {
    if (part.length >= 2 && part.startsWith("`") && part.endsWith("`")) {
      return (
        <code
          key={idx}
          className="rounded bg-slate-800/90 px-1.5 py-0.5 font-mono text-[0.85em] text-sky-300"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    return <Fragment key={idx}>{part}</Fragment>;
  });
}

function CodeBlock({ language, code }: { language: string; code: string }) {
  const [copied, setCopied] = useState(false);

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
    <div className="my-3 overflow-hidden rounded-xl border border-slate-800 bg-slate-950/95">
      <div className="flex items-center justify-between border-b border-slate-800/80 bg-slate-900/70 px-3.5 py-1.5 text-[11px]">
        <span className="font-mono uppercase tracking-wider text-slate-400">
          {language}
        </span>
        <button
          type="button"
          onClick={() => void handleCopy()}
          className="rounded px-2 py-0.5 font-medium text-slate-400 transition hover:bg-slate-800 hover:text-slate-100"
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="nexa-scroll overflow-x-auto p-3.5 font-mono text-xs leading-relaxed text-slate-200">
        <code>{code}</code>
      </pre>
    </div>
  );
}

function SafeMessageBody({ content }: { content: string }) {
  const segments = parseContentSegments(content);
  return (
    <div className="space-y-2 break-words text-sm leading-relaxed">
      {segments.map((segment, idx) => {
        if (segment.kind === "code") {
          return (
            <CodeBlock
              key={idx}
              language={segment.language}
              code={segment.code}
            />
          );
        }
        return (
          <div key={idx} className="whitespace-pre-wrap">
            {renderInlineCode(segment.text)}
          </div>
        );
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
}

export function MessageBubble({
  message,
  isOptimistic = false,
}: MessageBubbleProps) {
  const [copied, setCopied] = useState(false);

  const handleCopyMessage = async () => {
    if (typeof navigator === "undefined" || !navigator.clipboard) {
      return;
    }
    try {
      await navigator.clipboard.writeText(message.content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // Ignore clipboard failures.
    }
  };

  if (message.role === "user") {
    return (
      <div
        data-testid="message-bubble-user"
        className="flex justify-end"
      >
        <div
          className={
            isOptimistic
              ? "max-w-[85%] rounded-2xl rounded-tr-sm border border-sky-500/25 bg-sky-500/12 px-4 py-3 text-slate-100 opacity-80 sm:max-w-[75%]"
              : "max-w-[85%] rounded-2xl rounded-tr-sm border border-sky-500/30 bg-sky-500/15 px-4 py-3 text-slate-100 sm:max-w-[75%]"
          }
        >
          <div className="whitespace-pre-wrap break-words text-sm leading-relaxed">
            {message.content}
          </div>
          <div className="mt-1.5 flex items-center justify-end gap-2 text-[11px] text-sky-200/60">
            <span>{isOptimistic ? "Sending..." : formatMessageTime(message.created_at)}</span>
          </div>
        </div>
      </div>
    );
  }

  const assistantMeta = extractAssistantMetadata(message);

  return (
    <div
      data-testid="message-bubble-assistant"
      className="group flex items-start gap-3 sm:gap-4"
    >
      <div className="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-sky-500/15 font-mono text-xs font-bold text-sky-400 ring-1 ring-sky-500/30">
        N
      </div>
      <div className="min-w-0 flex-1">
        <div className="rounded-2xl rounded-tl-sm border border-slate-800/80 bg-slate-900/70 px-4 py-3.5 text-slate-100">
          <SafeMessageBody content={message.content} />
        </div>
        <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 px-1 text-[11px] text-slate-500">
          <span>{formatMessageTime(message.created_at)}</span>
          {assistantMeta && (
            <span className="font-mono text-slate-400">
              {assistantMeta.provider} · {assistantMeta.model}
            </span>
          )}
          {assistantMeta?.agentSlug && (
            <span
              data-testid="message-agent-provenance"
              className="rounded border border-sky-500/25 bg-sky-500/10 px-1.5 py-0.5 font-mono text-[10px] text-sky-300"
            >
              agent:{assistantMeta.agentSlug}
              {assistantMeta.agentVersion !== undefined
                ? ` v${assistantMeta.agentVersion}`
                : ""}
            </span>
          )}
          {assistantMeta?.latencyMs !== undefined && (
            <span className="font-mono">
              {Math.round(assistantMeta.latencyMs)}ms
            </span>
          )}
          {assistantMeta?.totalTokens !== undefined && (
            <span className="font-mono">{assistantMeta.totalTokens} tok</span>
          )}
          <button
            type="button"
            onClick={() => void handleCopyMessage()}
            className="text-slate-500 opacity-0 transition hover:text-slate-200 focus:opacity-100 group-hover:opacity-100"
          >
            {copied ? "Copied" : "Copy"}
          </button>
        </div>
      </div>
    </div>
  );
}

interface StreamingDraftBubbleProps {
  text: string;
  stopping: boolean;
  providerModel: ProviderModelMeta | null;
}

export function StreamingDraftBubble({
  text,
  stopping,
  providerModel,
}: StreamingDraftBubbleProps) {
  return (
    <div
      data-testid="streaming-assistant-bubble"
      aria-live="polite"
      className="flex items-start gap-3 sm:gap-4"
    >
      <div className="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-sky-500/20 font-mono text-xs font-bold text-sky-300 ring-1 ring-sky-400/40">
        N
      </div>
      <div className="min-w-0 flex-1">
        <div className="rounded-2xl rounded-tl-sm border border-sky-500/30 bg-slate-900/85 px-4 py-3.5 text-slate-100 shadow-lg shadow-sky-950/20">
          {text ? (
            <div className="break-words text-sm leading-relaxed">
              <SafeMessageBody content={text} />
              <span
                aria-hidden="true"
                className="nexa-stream-caret ml-0.5 inline-block h-4 w-1.5 align-middle rounded-xs bg-sky-400"
              />
            </div>
          ) : (
            <div className="flex items-center gap-2 text-sm text-slate-400">
              <span className="inline-flex h-2 w-2 animate-pulse rounded-full bg-sky-400" />
              <span>{stopping ? "Stopping generation..." : "Thinking..."}</span>
            </div>
          )}
        </div>
        <div className="mt-1.5 flex items-center gap-2 px-1 text-[11px] text-sky-300/80">
          <span className="inline-flex h-1.5 w-1.5 animate-pulse rounded-full bg-sky-400" />
          <span>{stopping ? "Cancelling turn..." : "Streaming response"}</span>
          {providerModel && (
            <span className="font-mono text-slate-400">
              · {providerModel.provider} · {providerModel.model}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}
