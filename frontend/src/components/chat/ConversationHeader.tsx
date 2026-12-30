"use client";

import { FormEvent, useEffect, useState } from "react";
import { IconPanel } from "@/components/ui/NexaIcons";
import type { Conversation, ProviderModelMeta } from "@/types/chat";

interface ConversationHeaderProps {
  conversation: Conversation | null;
  providerModel: ProviderModelMeta | null;
  isStreaming: boolean;
  unifiedMode?: boolean;
  contextPanelOpen?: boolean;
  canShare?: boolean;
  desktopSidebarCollapsed?: boolean;
  onExpandDesktopSidebar?: () => void;
  onToggleContextPanel?: () => void;
  onShareConversation?: () => void;
  onOpenMobileSidebar: () => void;
  onRename: (conversationId: string, nextTitle: string) => Promise<boolean>;
}

export function ConversationHeader({
  conversation,
  providerModel: _providerModel,
  isStreaming,
  unifiedMode = true,
  contextPanelOpen = false,
  canShare = false,
  desktopSidebarCollapsed = false,
  onExpandDesktopSidebar,
  onToggleContextPanel,
  onShareConversation,
  onOpenMobileSidebar,
  onRename,
}: ConversationHeaderProps) {
  void _providerModel;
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
    if (!trimmed) {
      setEditing(false);
      return;
    }
    setSaving(true);
    try {
      const ok = await onRename(conversation.id, trimmed);
      if (ok) {
        setEditing(false);
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="shrink-0 border-b border-[var(--nexa-border)] bg-[var(--nexa-header-bg)] backdrop-blur-md">
      <div className="flex min-h-13 flex-wrap items-center justify-between gap-2 px-4 py-2 sm:px-6">
        <div className="flex min-w-0 items-center gap-2.5">
          {desktopSidebarCollapsed && onExpandDesktopSidebar && (
            <button
              type="button"
              data-testid="expand-sidebar-button"
              onClick={onExpandDesktopSidebar}
              aria-label="Expand conversations sidebar"
              title="Show conversations sidebar"
              className="hidden h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] text-[var(--nexa-text-secondary)] transition hover:border-[var(--nexa-border-accent)] hover:text-[var(--nexa-text-heading)] lg:inline-flex"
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
                  d="M3.75 6.75h16.5M3.75 12h16.5m-16.5 5.25h16.5"
                />
              </svg>
            </button>
          )}
          <button
            type="button"
            onClick={onOpenMobileSidebar}
            aria-label="Open conversations"
            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] text-[var(--nexa-text-secondary)] transition hover:border-[var(--nexa-border-accent)] hover:text-[var(--nexa-text-heading)] lg:hidden"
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
                d="M3.75 6.75h16.5M3.75 12h16.5m-16.5 5.25h16.5"
              />
            </svg>
          </button>

          {editing && conversation ? (
            <form
              onSubmit={(event) => void handleRenameSubmit(event)}
              className="flex min-w-0 flex-wrap items-center gap-2"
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
                    event.stopPropagation();
                    setEditing(false);
                  }
                }}
                className="min-w-0 flex-1 rounded-lg border border-[var(--nexa-accent)] bg-[var(--nexa-surface)] px-2.5 py-1 text-sm text-[var(--nexa-text-heading)] focus:outline-none sm:w-72 sm:flex-none"
              />
              <button
                type="submit"
                disabled={saving || !draftTitle.trim()}
                className="nexa-btn-primary rounded-lg px-2.5 py-1 text-xs disabled:opacity-50"
              >
                Save
              </button>
              <button
                type="button"
                onClick={() => setEditing(false)}
                className="rounded-lg px-2 py-1 text-xs text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text)]"
              >
                Cancel
              </button>
            </form>
          ) : (
            <div className="flex min-w-0 items-center gap-2">
              <h1 className="truncate text-sm font-semibold text-[var(--nexa-text-heading)] sm:text-base">
                {conversation ? conversation.title : "Conversational Workspace"}
              </h1>
              {conversation && (
                <button
                  type="button"
                  onClick={startEditing}
                  aria-label="Rename conversation"
                  title="Rename conversation"
                  className="rounded-md p-1 text-[var(--nexa-text-muted)] transition hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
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
                <span className="shrink-0 rounded-md border border-amber-500/35 bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-800 dark:text-amber-300">
                  Archived
                </span>
              )}
            </div>
          )}
        </div>

        <div className="flex max-w-full min-w-0 flex-wrap items-center gap-2">
          {unifiedMode ? (
            <span
              data-testid="header-unified-capability-pill"
              title="Nexa-AI automatically routes questions across your Knowledge Base, deterministic rules, and read-only tools"
              className="hidden items-center gap-1.5 rounded-full border border-[var(--nexa-border-accent)] bg-[var(--nexa-accent-soft)] px-2.5 py-1 text-[11px] font-medium text-[var(--nexa-accent-soft-text)] md:inline-flex"
            >
              <span className="h-1.5 w-1.5 rounded-full bg-[var(--nexa-accent)]" />
              Nexa-AI · Knowledge &amp; Rules
            </span>
          ) : (
            conversation?.agent && (
              <span className="hidden items-center gap-1.5 rounded-full border border-[var(--nexa-border)] bg-[var(--nexa-surface)] px-2.5 py-1 text-[11px] text-[var(--nexa-text-secondary)] md:inline-flex">
                Historical mode: {conversation.agent.name}
              </span>
            )
          )}
          {isStreaming && (
            <span className="hidden items-center gap-1.5 rounded-full border border-sky-500/35 bg-sky-500/15 px-2.5 py-1 text-[11px] font-medium text-sky-700 dark:text-blue-200 sm:inline-flex">
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-[var(--nexa-accent)]" />
              Live
            </span>
          )}
          {conversation && canShare && onShareConversation && (
            <button
              type="button"
              data-testid="share-conversation-button"
              onClick={onShareConversation}
              aria-label="Share conversation"
              title="Share or export conversation"
              className="inline-flex items-center gap-1.5 rounded-full border border-[var(--nexa-border)] bg-[var(--nexa-surface)] px-2.5 py-1 text-[11px] font-medium text-[var(--nexa-text-secondary)] transition hover:border-[var(--nexa-border-accent)] hover:text-[var(--nexa-text-heading)]"
            >
              <svg
                className="h-3.5 w-3.5"
                viewBox="0 0 20 20"
                fill="currentColor"
                aria-hidden="true"
              >
                <path d="M13 4.5a2.5 2.5 0 11.702 1.737L6.97 9.604a2.518 2.518 0 010 .792l6.733 3.367a2.5 2.5 0 11-.671 1.341l-6.733-3.367a2.5 2.5 0 110-3.475l6.733-3.366A2.52 2.52 0 0113 4.5z" />
              </svg>
              <span className="hidden sm:inline">Share</span>
            </button>
          )}
          {onToggleContextPanel && (
            <button
              type="button"
              data-testid="toggle-context-panel"
              aria-expanded={contextPanelOpen}
              onClick={onToggleContextPanel}
              className={
                contextPanelOpen
                  ? "inline-flex items-center gap-1.5 rounded-full border border-[var(--nexa-border-accent)] bg-[var(--nexa-accent-soft)] px-2.5 py-1 text-[11px] font-medium text-[var(--nexa-accent-soft-text)] transition"
                  : "inline-flex items-center gap-1.5 rounded-full border border-[var(--nexa-border)] bg-[var(--nexa-surface)] px-2.5 py-1 text-[11px] font-medium text-[var(--nexa-text-secondary)] transition hover:border-[var(--nexa-border-accent)] hover:text-[var(--nexa-text-heading)]"
              }
            >
              <IconPanel className="h-3.5 w-3.5" />
              <span>Intelligence &amp; Evidence</span>
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
