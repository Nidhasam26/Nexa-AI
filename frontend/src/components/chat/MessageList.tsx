"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { NexaMascot } from "@/components/brand/NexaMascot";
import {
  MessageBubble,
  type StreamingActivityPhase,
  StreamingDraftBubble,
} from "@/components/chat/MessageBubble";
import {
  IconKnowledge,
  IconRules,
  IconShieldCheck,
  IconTool,
} from "@/components/ui/NexaIcons";
import type { Message, ProviderModelMeta } from "@/types/chat";

export interface TurnErrorBanner {
  message: string;
  code?: string;
  retryable: boolean;
  requestId?: string | null;
  userMessagePreserved: boolean;
}

export interface StreamingDraftState {
  text: string;
  stopping: boolean;
  phase: StreamingActivityPhase;
  providerModel: ProviderModelMeta | null;
}

const UNIFIED_STARTER_PROMPTS = [
  {
    category: "Knowledge Base",
    prompt: "What do you know about my knowledge base?",
  },
  {
    category: "Relationships",
    prompt: "Explain how two concepts are connected.",
  },
  {
    category: "Documents",
    prompt: "Find relevant information in my documents.",
  },
  {
    category: "Rule Reasoning",
    prompt: "Can you reason through a rule using available facts?",
  },
  {
    category: "Summary",
    prompt: "Summarize important information in my knowledge base.",
  },
] as const;

interface MessageListProps {
  messages: Message[];
  optimisticMessageId: string | null;
  loading: boolean;
  loadingOlder: boolean;
  hasMoreMessages: boolean;
  onLoadOlder: () => void;
  streamingDraft: StreamingDraftState | null;
  cancelledNotice: string | null;
  onDismissCancelled: () => void;
  turnError: TurnErrorBanner | null;
  onDismissError: () => void;
  onRetryLastPrompt?: () => void;
  onRegeneratePrompt?: (prompt: string) => void;
  onRefreshMessages: () => void;
  onSelectStarterPrompt: (prompt: string) => void;
  isArchived?: boolean;
  groundingEnabled?: boolean;
  toolsEnabled?: boolean;
}

export function MessageList({
  messages,
  optimisticMessageId,
  loading,
  loadingOlder,
  hasMoreMessages,
  onLoadOlder,
  streamingDraft,
  cancelledNotice,
  onDismissCancelled,
  turnError,
  onDismissError,
  onRetryLastPrompt,
  onRegeneratePrompt,
  onRefreshMessages,
  onSelectStarterPrompt,
  isArchived = false,
  groundingEnabled = true,
  toolsEnabled = true,
}: MessageListProps) {
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const bottomAnchorRef = useRef<HTMLDivElement | null>(null);
  const [pinnedToBottom, setPinnedToBottom] = useState(true);

  const handleScroll = useCallback(() => {
    const el = scrollContainerRef.current;
    if (!el) {
      return;
    }
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    setPinnedToBottom(distanceFromBottom < 120);
  }, []);

  const scrollToBottom = useCallback((behavior: ScrollBehavior = "smooth") => {
    bottomAnchorRef.current?.scrollIntoView({ behavior, block: "end" });
    setPinnedToBottom(true);
  }, []);

  const isEmpty = messages.length === 0 && !streamingDraft;

  useEffect(() => {
    if (isEmpty) {
      if (scrollContainerRef.current) {
        scrollContainerRef.current.scrollTop = 0;
      }
      return;
    }
    if (pinnedToBottom) {
      bottomAnchorRef.current?.scrollIntoView({ behavior: "auto", block: "end" });
    }
  }, [isEmpty, messages.length, streamingDraft?.text, pinnedToBottom]);

  if (loading) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 px-6 text-sm text-slate-400">
        <span className="h-6 w-6 animate-spin rounded-full border-2 border-slate-700 border-t-cyan-400" />
        <span>Loading conversation history...</span>
      </div>
    );
  }

  return (
    <div className="relative flex flex-1 flex-col overflow-hidden">
      <div
        ref={scrollContainerRef}
        onScroll={handleScroll}
        className="nexa-scroll flex-1 overflow-y-auto px-4 py-4 sm:px-6 sm:py-5"
      >
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-5">
          {hasMoreMessages && (
            <div className="flex justify-center">
              <button
                type="button"
                onClick={onLoadOlder}
                disabled={loadingOlder}
                className="nexa-btn-secondary rounded-lg px-3.5 py-1.5 text-xs disabled:opacity-50"
              >
                {loadingOlder ? "Loading..." : "Load more messages"}
              </button>
            </div>
          )}

          {isEmpty && (
            <div
              data-testid="chat-welcome-screen"
              className="nexa-fade-in flex flex-col items-center justify-center py-2 text-center sm:py-4"
            >
              <div className="relative mb-2 flex items-center justify-center">
                <div
                  aria-hidden="true"
                  className="pointer-events-none absolute h-24 w-24 rounded-full bg-[radial-gradient(circle_at_center,rgba(56,189,248,0.14)_0%,transparent_72%)]"
                />
                <NexaMascot
                  size="compact"
                  mood={turnError ? "error" : "welcome"}
                  floating={!isArchived && !turnError}
                  className="relative"
                />
              </div>

              <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.18em] text-cyan-300/85">
                NEXA-AI · Unified Assistant
              </p>
              <h2 className="mt-1.5 max-w-xl text-xl font-bold tracking-tight text-white sm:text-[26px]">
                More than answers. Intelligence built on knowledge.
              </h2>
              <p className="mt-1.5 max-w-lg text-[13px] leading-relaxed text-slate-400 sm:text-sm">
                Ask across structured facts, documents, deterministic rules, and
                verifiable evidence in one continuous conversation.
              </p>

              {/* Minimal inline capabilities strip (no pill clutter) */}
              <div className="mt-3.5 flex max-w-2xl flex-wrap items-center justify-center gap-x-5 gap-y-1.5 text-[11.5px] text-slate-300">
                <span className="inline-flex items-center gap-1.5">
                  <IconKnowledge className="h-3.5 w-3.5 text-cyan-300/90" />
                  <span>Knowledge-grounded answers</span>
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <IconRules className="h-3.5 w-3.5 text-sky-300/90" />
                  <span>Connected relationships</span>
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <IconShieldCheck className="h-3.5 w-3.5 text-emerald-300/90" />
                  <span>Deterministic reasoning</span>
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <IconTool className="h-3.5 w-3.5 text-blue-300/90" />
                  <span>Authorized tools</span>
                </span>
              </div>

              {isArchived ? (
                <p className="mt-4 rounded-xl border border-amber-500/30 bg-amber-950/20 px-4 py-2.5 text-xs text-amber-200">
                  This conversation is archived. Unarchive it below to send new
                  messages.
                </p>
              ) : (
                <div className="mt-5 w-full max-w-3xl text-left">
                  <h3 className="mb-2.5 text-center font-mono text-[10px] font-semibold uppercase tracking-[0.16em] text-slate-400">
                    Start a conversation with Nexa-AI
                  </h3>
                  <div className="flex flex-wrap justify-center gap-2.5">
                    {UNIFIED_STARTER_PROMPTS.map((item, idx) => (
                      <button
                        key={item.prompt}
                        type="button"
                        data-testid={`starter-prompt-${idx}`}
                        onClick={() => onSelectStarterPrompt(item.prompt)}
                        className="group flex min-h-[76px] w-full flex-col justify-between gap-2 rounded-xl border border-slate-400/[0.12] bg-slate-900/30 px-3.5 py-2.5 text-left transition hover:border-cyan-400/35 hover:bg-slate-900/75 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/60 sm:w-[calc(50%-0.3125rem)] lg:w-[calc(33.333%-0.42rem)]"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-mono text-[10px] font-semibold uppercase tracking-[0.1em] text-cyan-300/85">
                            {item.category}
                          </span>
                          <span
                            aria-hidden="true"
                            className="text-xs text-slate-500 transition group-hover:translate-x-0.5 group-hover:text-cyan-300"
                          >
                            →
                          </span>
                        </div>
                        <span className="text-xs leading-relaxed text-slate-200 group-hover:text-white">
                          {item.prompt}
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              )}

            </div>
          )}

          {messages.map((message, index) => {
            let regenerateHandler: (() => void) | undefined;
            if (
              onRegeneratePrompt &&
              !isArchived &&
              !streamingDraft &&
              message.role === "assistant" &&
              index === messages.length - 1
            ) {
              for (let back = index - 1; back >= 0; back -= 1) {
                if (messages[back].role === "user" && messages[back].content.trim()) {
                  const targetPrompt = messages[back].content;
                  regenerateHandler = () => onRegeneratePrompt(targetPrompt);
                  break;
                }
              }
            }
            return (
              <MessageBubble
                key={message.id}
                message={message}
                isOptimistic={message.id === optimisticMessageId}
                onRegenerate={regenerateHandler}
              />
            );
          })}

          {streamingDraft && (
            <StreamingDraftBubble
              text={streamingDraft.text}
              stopping={streamingDraft.stopping}
              phase={streamingDraft.phase}
              providerModel={streamingDraft.providerModel}
              agentName="Nexa-AI Assistant"
              groundingEnabled={groundingEnabled}
              toolsEnabled={toolsEnabled}
            />
          )}

          {cancelledNotice && (
            <div
              role="status"
              data-testid="turn-cancelled-banner"
              className="flex items-start justify-between gap-3 rounded-xl border border-amber-400/35 bg-amber-950/30 px-4 py-3 text-xs text-amber-200 sm:text-sm"
            >
              <p>{cancelledNotice}</p>
              <button
                type="button"
                onClick={onDismissCancelled}
                className="shrink-0 font-semibold text-amber-300 underline-offset-2 hover:underline"
              >
                Dismiss
              </button>
            </div>
          )}

          {turnError && (
            <div
              role="alert"
              data-testid="turn-error-banner"
              className="rounded-xl border border-rose-500/40 bg-rose-950/35 px-4 py-3 text-xs text-rose-200 sm:text-sm"
            >
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="flex items-start gap-2.5">
                  <NexaMascot
                    size="avatar"
                    animate={false}
                    mood="error"
                    className="mt-0.5 shrink-0"
                  />
                  <div className="space-y-1">
                    <p className="font-medium text-rose-100">{turnError.message}</p>
                  <p className="text-xs text-rose-300/80">
                    {turnError.userMessagePreserved
                      ? "Your prompt was saved in conversation history."
                      : "Your prompt remains in the input box so you can retry."}
                  </p>
                    {turnError.code || turnError.requestId ? (
                      <p className="font-mono text-[11px] text-rose-300/75">
                        {turnError.code ? `code=${turnError.code}` : ""}
                        {turnError.code && turnError.requestId ? " · " : ""}
                        {turnError.requestId
                          ? `request_id=${turnError.requestId}`
                          : ""}
                      </p>
                    ) : null}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  {turnError.retryable && onRetryLastPrompt && (
                    <button
                      type="button"
                      onClick={onRetryLastPrompt}
                      className="rounded-lg bg-rose-500/20 px-3 py-1.5 text-xs font-semibold text-rose-100 hover:bg-rose-500/30"
                    >
                      Retry
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={onRefreshMessages}
                    className="rounded-lg border border-rose-500/30 px-2.5 py-1.5 text-xs text-rose-200 hover:bg-rose-950/60"
                  >
                    Sync
                  </button>
                  <button
                    type="button"
                    onClick={onDismissError}
                    className="px-2 py-1 text-xs text-rose-300 hover:underline"
                  >
                    Dismiss
                  </button>
                </div>
              </div>
            </div>
          )}

          <div ref={bottomAnchorRef} className="h-2" />
        </div>
      </div>

      {!pinnedToBottom && !isEmpty && (
        <button
          type="button"
          onClick={() => scrollToBottom("smooth")}
          className="nexa-btn-secondary absolute right-6 bottom-4 rounded-full px-3.5 py-1.5 text-xs shadow-lg"
        >
          Jump to latest
        </button>
      )}
    </div>
  );
}
