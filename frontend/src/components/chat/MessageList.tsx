"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AgentSelector } from "@/components/agents/AgentSelector";
import {
  MessageBubble,
  StreamingDraftBubble,
} from "@/components/chat/MessageBubble";
import type { AgentResponse } from "@/types/agent";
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
  providerModel: ProviderModelMeta | null;
}

const STARTER_PROMPTS = [
  "Summarize the key principles of clean modular monolith architecture.",
  "Help me draft a crisp technical checklist for deploying an SSE streaming API.",
  "Explain how rotating refresh tokens with reuse detection prevent session hijacking.",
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
  onRefreshMessages: () => void;
  onSelectStarterPrompt: (prompt: string) => void;
  agents?: readonly AgentResponse[];
  agentsLoading?: boolean;
  agentsError?: string | null;
  selectedAgentId?: string | null;
  agentSelectorDisabled?: boolean;
  onSelectAgent?: (agentId: string | null) => void;
  onRetryLoadAgents?: () => void;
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
  onRefreshMessages,
  onSelectStarterPrompt,
  agents = [],
  agentsLoading = false,
  agentsError = null,
  selectedAgentId = null,
  agentSelectorDisabled = false,
  onSelectAgent,
  onRetryLoadAgents,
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

  useEffect(() => {
    if (pinnedToBottom) {
      bottomAnchorRef.current?.scrollIntoView({ behavior: "auto", block: "end" });
    }
  }, [messages.length, streamingDraft?.text, pinnedToBottom]);

  if (loading) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 px-6 text-sm text-slate-400">
        <span className="h-6 w-6 animate-spin rounded-full border-2 border-slate-700 border-t-sky-400" />
        <span>Loading conversation history...</span>
      </div>
    );
  }

  const isEmpty = messages.length === 0 && !streamingDraft;

  return (
    <div className="relative flex flex-1 flex-col overflow-hidden">
      <div
        ref={scrollContainerRef}
        onScroll={handleScroll}
        className="nexa-scroll flex-1 overflow-y-auto px-4 py-6 sm:px-6"
      >
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-5">
          {hasMoreMessages && (
            <div className="flex justify-center">
              <button
                type="button"
                onClick={onLoadOlder}
                disabled={loadingOlder}
                className="rounded-lg border border-slate-800 bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-slate-300 transition hover:border-slate-700 hover:bg-slate-800 disabled:opacity-50"
              >
                {loadingOlder ? "Loading..." : "Load more messages"}
              </button>
            </div>
          )}

          {isEmpty && (
            <div className="my-auto flex flex-col items-center justify-center py-10 text-center">
              <div className="inline-flex h-12 w-12 items-center justify-center rounded-2xl bg-sky-500/15 font-mono text-lg font-bold text-sky-400 ring-1 ring-sky-500/30">
                N
              </div>
              <h2 className="mt-4 text-xl font-semibold tracking-tight text-white">
                Start a conversation with Nexa-AI
              </h2>
              <p className="mt-2 max-w-md text-sm leading-relaxed text-slate-400">
                Messages stream live over Server-Sent Events and persist to your
                private PostgreSQL conversation history.
              </p>

              {onSelectAgent && (
                <div className="mt-5 w-full max-w-md rounded-2xl border border-slate-800/90 bg-slate-900/60 p-3.5 text-left">
                  <label
                    htmlFor="new-chat-agent-selector"
                    className="block text-[11px] font-semibold uppercase tracking-wider text-slate-400"
                  >
                    Conversation Agent
                  </label>
                  <div className="mt-1.5">
                    <AgentSelector
                      id="new-chat-agent-selector"
                      dataTestId="new-chat-agent-selector"
                      ariaLabel="Select agent for new conversation"
                      agents={agents}
                      selectedAgentId={selectedAgentId}
                      disabled={agentSelectorDisabled}
                      loading={agentsLoading}
                      error={agentsError}
                      onChange={onSelectAgent}
                      onRetryLoad={onRetryLoadAgents}
                    />
                  </div>
                  <p className="mt-1.5 text-xs text-slate-400">
                    {selectedAgentId === null
                      ? "Standard Chat mode sends turns without an agent binding."
                      : agents.find((a) => a.id === selectedAgentId)
                          ?.description ||
                        "Bound agent instructions and policy apply to this conversation."}
                  </p>
                </div>
              )}

              <div className="mt-6 grid w-full max-w-2xl gap-2.5 sm:grid-cols-3">
                {STARTER_PROMPTS.map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    onClick={() => onSelectStarterPrompt(prompt)}
                    className="rounded-xl border border-slate-800/90 bg-slate-900/60 p-3.5 text-left text-xs leading-relaxed text-slate-300 transition hover:border-sky-500/40 hover:bg-slate-900 hover:text-white"
                  >
                    {prompt}
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((message) => (
            <MessageBubble
              key={message.id}
              message={message}
              isOptimistic={message.id === optimisticMessageId}
            />
          ))}

          {streamingDraft && (
            <StreamingDraftBubble
              text={streamingDraft.text}
              stopping={streamingDraft.stopping}
              providerModel={streamingDraft.providerModel}
            />
          )}

          {cancelledNotice && (
            <div
              role="status"
              data-testid="turn-cancelled-banner"
              className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/30 bg-amber-950/25 px-4 py-3 text-xs text-amber-200"
            >
              <span>{cancelledNotice}</span>
              <button
                type="button"
                onClick={onDismissCancelled}
                className="font-medium text-amber-300 underline-offset-2 hover:underline"
              >
                Dismiss
              </button>
            </div>
          )}

          {turnError && (
            <div
              role="alert"
              data-testid="turn-error-banner"
              className="rounded-xl border border-rose-500/35 bg-rose-950/30 px-4 py-3.5 text-sm text-rose-200"
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="space-y-1">
                  <p className="font-medium text-rose-100">{turnError.message}</p>
                  {turnError.userMessagePreserved && (
                    <p className="text-xs text-rose-200/80">
                      Your message was saved; no incomplete assistant reply was
                      stored.
                    </p>
                  )}
                  {(turnError.code || turnError.requestId) && (
                    <p className="font-mono text-[11px] text-rose-300/75">
                      {turnError.code ? `code=${turnError.code}` : ""}
                      {turnError.code && turnError.requestId ? " | " : ""}
                      {turnError.requestId
                        ? `request_id=${turnError.requestId}`
                        : ""}
                    </p>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  {turnError.retryable && onRetryLastPrompt && (
                    <button
                      type="button"
                      onClick={onRetryLastPrompt}
                      className="rounded-lg border border-rose-400/40 bg-rose-500/15 px-3 py-1.5 text-xs font-semibold text-rose-100 transition hover:bg-rose-500/25"
                    >
                      Retry
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={onRefreshMessages}
                    className="rounded-lg border border-slate-700 bg-slate-900/80 px-2.5 py-1.5 text-xs font-medium text-slate-300 transition hover:bg-slate-800"
                  >
                    Sync
                  </button>
                  <button
                    type="button"
                    onClick={onDismissError}
                    className="rounded-lg px-2 py-1.5 text-xs text-slate-400 hover:text-slate-200"
                  >
                    Dismiss
                  </button>
                </div>
              </div>
            </div>
          )}

          <div ref={bottomAnchorRef} className="h-2 shrink-0" />
        </div>
      </div>

      {!pinnedToBottom && (messages.length > 0 || streamingDraft) && (
        <button
          type="button"
          onClick={() => scrollToBottom("smooth")}
          className="absolute bottom-4 left-1/2 -translate-x-1/2 rounded-full border border-slate-700 bg-slate-900/95 px-3.5 py-1.5 text-xs font-medium text-slate-200 shadow-lg shadow-black/40 transition hover:border-sky-500/50 hover:text-white"
        >
          Jump to latest
        </button>
      )}
    </div>
  );
}
