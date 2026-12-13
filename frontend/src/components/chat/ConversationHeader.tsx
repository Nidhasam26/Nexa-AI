"use client";

import { FormEvent, useEffect, useState } from "react";
import {
  AgentSelector,
  resolveDefaultAgentId,
} from "@/components/agents/AgentSelector";
import type { AgentResponse } from "@/types/agent";
import type { Conversation, ProviderModelMeta } from "@/types/chat";

interface ConversationHeaderProps {
  conversation: Conversation | null;
  providerModel: ProviderModelMeta | null;
  isStreaming: boolean;
  agents: readonly AgentResponse[];
  agentsLoading: boolean;
  agentsError: string | null;
  updatingAgent: boolean;
  onOpenMobileSidebar: () => void;
  onRename: (conversationId: string, nextTitle: string) => Promise<boolean>;
  onChangeAgent: (
    conversationId: string,
    nextAgentId: string | null
  ) => Promise<boolean>;
  onRetryLoadAgents: () => void;
}

export function ConversationHeader({
  conversation,
  providerModel,
  isStreaming,
  agents,
  agentsLoading,
  agentsError,
  updatingAgent,
  onOpenMobileSidebar,
  onRename,
  onChangeAgent,
  onRetryLoadAgents,
}: ConversationHeaderProps) {
  const [editing, setEditing] = useState(false);
  const [draftTitle, setDraftTitle] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setEditing(false);
    setDraftTitle(conversation?.title ?? "");
  }, [conversation?.id, conversation?.title]);

  const startEditing = () => {
    if (!conversation) {
      return;
    }
    setDraftTitle(conversation.title);
    setEditing(true);
  };

  const handleRenameSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!conversation || saving) {
      return;
    }
    const trimmed = draftTitle.trim();
    if (!trimmed || trimmed === conversation.title) {
      setEditing(false);
      return;
    }
    setSaving(true);
    try {
      const ok = await onRename(conversation.id, trimmed);
      if (ok) {
        setEditing(false);
      }
    } catch {
      // Errors are surfaced via ChatWorkspace's mutation error banner.
    } finally {
      setSaving(false);
    }
  };

  const defaultActiveAgentId = resolveDefaultAgentId(agents);
  const boundStatus = conversation?.agent?.status;
  const hasUnavailableAgent = Boolean(
    conversation?.agent_id &&
      (boundStatus === "disabled" ||
        boundStatus === "deleted" ||
        !conversation.agent)
  );

  return (
    <div className="shrink-0 border-b border-slate-800/80 bg-slate-950/80">
      <div className="flex min-h-14 flex-wrap items-center justify-between gap-2.5 px-4 py-2.5 sm:px-6">
      <div className="flex min-w-0 items-center gap-2.5">
        <button
          type="button"
          onClick={onOpenMobileSidebar}
          aria-label="Open conversations"
          className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-slate-800 bg-slate-900 text-slate-300 transition hover:bg-slate-800 hover:text-white lg:hidden"
        >
          <svg
            className="h-4 w-4"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth={2}
            aria-hidden="true"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              d="M4 6h16M4 12h16M4 18h16"
            />
          </svg>
        </button>

        {editing && conversation ? (
          <form
            onSubmit={(event) => void handleRenameSubmit(event)}
            className="flex min-w-0 items-center gap-2"
          >
            <input
              type="text"
              value={draftTitle}
              onChange={(event) => setDraftTitle(event.target.value)}
              maxLength={200}
              autoFocus
              aria-label="Conversation title"
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  setEditing(false);
                }
              }}
              className="w-48 rounded-lg border border-sky-500/60 bg-slate-900 px-2.5 py-1 text-sm text-white focus:outline-none sm:w-72"
            />
            <button
              type="submit"
              disabled={saving || !draftTitle.trim()}
              className="rounded-lg bg-sky-500 px-2.5 py-1 text-xs font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-50"
            >
              Save
            </button>
            <button
              type="button"
              onClick={() => setEditing(false)}
              className="rounded-lg px-2 py-1 text-xs text-slate-400 hover:text-slate-200"
            >
              Cancel
            </button>
          </form>
        ) : (
          <div className="flex min-w-0 items-center gap-2">
            <h1 className="truncate text-sm font-semibold text-white sm:text-base">
              {conversation ? conversation.title : "Conversational Workspace"}
            </h1>
            {conversation && (
              <button
                type="button"
                onClick={startEditing}
                aria-label="Rename conversation"
                title="Rename conversation"
                className="rounded-md p-1 text-slate-500 transition hover:bg-slate-800 hover:text-slate-200"
              >
                <svg
                  className="h-3.5 w-3.5"
                  viewBox="0 0 20 20"
                  fill="currentColor"
                  aria-hidden="true"
                >
                  <path d="M2.695 14.763l-1.262 3.154a.5.5 0 00.65.65l3.155-1.262a4 4 0 001.343-.885L17.5 5.5a2.121 2.121 0 00-3-3L3.58 13.42a4 4 0 00-.885 1.343z" />
                </svg>
              </button>
            )}
            {conversation?.status === "archived" && (
              <span className="shrink-0 rounded-full border border-amber-500/35 bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-300">
                Archived
              </span>
            )}
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {conversation && (
          <AgentSelector
            compact
            dataTestId="conversation-agent-selector"
            ariaLabel="Bound conversation agent"
            agents={agents}
            selectedAgentId={conversation.agent_id ?? null}
            boundAgentSummary={conversation.agent ?? null}
            disabled={
              isStreaming || updatingAgent || conversation.status === "archived"
            }
            loading={agentsLoading}
            error={agentsError}
            onChange={(nextAgentId) => {
              void onChangeAgent(conversation.id, nextAgentId);
            }}
            onRetryLoad={onRetryLoadAgents}
          />
        )}
        {isStreaming && (
          <span className="hidden items-center gap-1.5 rounded-full border border-sky-500/35 bg-sky-500/15 px-2.5 py-1 text-[11px] font-medium text-sky-300 sm:inline-flex">
            <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-sky-400" />
            Live
          </span>
        )}
        <span
          data-testid="model-indicator"
          className="inline-flex items-center gap-1.5 rounded-full border border-slate-800 bg-slate-900/90 px-2.5 py-1 font-mono text-[11px] text-slate-300"
          title="Server-configured AI provider and model"
        >
          <span
            className={
              providerModel
                ? "h-1.5 w-1.5 rounded-full bg-emerald-400"
                : "h-1.5 w-1.5 rounded-full bg-slate-500"
            }
          />
          {providerModel
            ? `${providerModel.provider} · ${providerModel.model}`
            : "Server-managed model"}
        </span>
      </div>
      </div>

      {hasUnavailableAgent && conversation && (
        <div
          role="status"
          data-testid="unavailable-agent-banner"
          className="flex flex-wrap items-center justify-between gap-2 border-t border-amber-500/25 bg-amber-950/25 px-4 py-2 text-xs text-amber-200 sm:px-6"
        >
          <span>
            Bound agent{" "}
            <strong className="font-semibold">
              {conversation.agent?.name ?? conversation.agent_id}
            </strong>{" "}
            is {conversation.agent?.status ?? "unavailable"}. Switch agents or
            use Standard Chat to continue.
          </span>
          {conversation.status === "active" && !isStreaming && (
            <div className="flex flex-wrap items-center gap-2">
              {defaultActiveAgentId && (
                <button
                  type="button"
                  disabled={updatingAgent}
                  onClick={() =>
                    void onChangeAgent(conversation.id, defaultActiveAgentId)
                  }
                  className="rounded-md bg-amber-400/90 px-2.5 py-1 text-[11px] font-semibold text-slate-950 transition hover:bg-amber-300 disabled:opacity-50"
                >
                  Use Default Agent
                </button>
              )}
              <button
                type="button"
                disabled={updatingAgent}
                onClick={() => void onChangeAgent(conversation.id, null)}
                className="rounded-md border border-amber-400/40 bg-amber-950/40 px-2.5 py-1 text-[11px] font-medium text-amber-100 transition hover:bg-amber-900/50 disabled:opacity-50"
              >
                Switch to Standard Chat
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
