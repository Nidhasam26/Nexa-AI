"use client";

import { FormEvent, useState } from "react";
import type { Conversation, ListableConversationStatus } from "@/types/chat";

interface ConversationSidebarProps {
  conversations: Conversation[];
  selectedConversationId: string | null;
  streamingConversationId: string | null;
  statusFilter: ListableConversationStatus;
  loading: boolean;
  loadingMore: boolean;
  hasMore: boolean;
  error: string | null;
  mobileOpen: boolean;
  onCloseMobile: () => void;
  onChangeFilter: (next: ListableConversationStatus) => void;
  onNewChat: () => void;
  onSelectConversation: (conversation: Conversation) => void;
  onRenameConversation: (
    conversationId: string,
    title: string
  ) => Promise<boolean>;
  onArchiveConversation: (conversationId: string) => Promise<boolean>;
  onUnarchiveConversation: (conversationId: string) => Promise<boolean>;
  onDeleteConversation: (conversationId: string) => Promise<boolean>;
  onLoadMore: () => void;
  onRetryLoad: () => void;
  onOpenAgentManager: () => void;
}

function formatRelativeDate(iso: string | null): string {
  if (!iso) {
    return "";
  }
  const timestamp = Date.parse(iso);
  if (Number.isNaN(timestamp)) {
    return "";
  }
  const diffMs = Date.now() - timestamp;
  const diffMin = Math.floor(diffMs / 60_000);
  if (diffMin < 1) {
    return "Just now";
  }
  if (diffMin < 60) {
    return `${diffMin}m ago`;
  }
  const diffHours = Math.floor(diffMin / 60);
  if (diffHours < 24) {
    return `${diffHours}h ago`;
  }
  const diffDays = Math.floor(diffHours / 24);
  if (diffDays < 7) {
    return `${diffDays}d ago`;
  }
  return new Date(timestamp).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  });
}

export function ConversationSidebar({
  conversations,
  selectedConversationId,
  streamingConversationId,
  statusFilter,
  loading,
  loadingMore,
  hasMore,
  error,
  mobileOpen,
  onCloseMobile,
  onChangeFilter,
  onNewChat,
  onSelectConversation,
  onRenameConversation,
  onArchiveConversation,
  onUnarchiveConversation,
  onDeleteConversation,
  onLoadMore,
  onRetryLoad,
  onOpenAgentManager,
}: ConversationSidebarProps) {
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const startRename = (conversation: Conversation) => {
    setConfirmDeleteId(null);
    setRenamingId(conversation.id);
    setRenameDraft(conversation.title);
  };

  const submitRename = async (event: FormEvent, conversationId: string) => {
    event.preventDefault();
    const trimmed = renameDraft.trim();
    if (!trimmed) {
      setRenamingId(null);
      return;
    }
    setBusyId(conversationId);
    try {
      const ok = await onRenameConversation(conversationId, trimmed);
      if (ok) {
        setRenamingId(null);
      }
    } catch {
      // Errors are surfaced via ChatWorkspace's mutation error banner.
    } finally {
      setBusyId(null);
    }
  };

  const handleArchiveToggle = async (conversation: Conversation) => {
    setBusyId(conversation.id);
    setConfirmDeleteId(null);
    try {
      if (conversation.status === "archived") {
        await onUnarchiveConversation(conversation.id);
      } else {
        await onArchiveConversation(conversation.id);
      }
    } catch {
      // Errors are surfaced via ChatWorkspace's mutation error banner.
    } finally {
      setBusyId(null);
    }
  };

  const handleConfirmDelete = async (conversationId: string) => {
    setBusyId(conversationId);
    try {
      const ok = await onDeleteConversation(conversationId);
      if (ok) {
        setConfirmDeleteId(null);
      }
    } catch {
      // Errors are surfaced via ChatWorkspace's mutation error banner.
    } finally {
      setBusyId(null);
    }
  };

  const sidebarBody = (
    <div className="flex h-full flex-col bg-[#070d1b]">
      <div className="flex items-center justify-between gap-2 border-b border-slate-800/80 p-3">
        <button
          type="button"
          onClick={() => {
            onNewChat();
            onCloseMobile();
          }}
          className="flex flex-1 items-center justify-center gap-2 rounded-xl bg-sky-500 px-3.5 py-2 text-xs font-semibold text-slate-950 transition hover:bg-sky-400"
        >
          <svg
            className="h-4 w-4"
            viewBox="0 0 20 20"
            fill="currentColor"
            aria-hidden="true"
          >
            <path d="M10.75 4.75a.75.75 0 00-1.5 0v4.5h-4.5a.75.75 0 000 1.5h4.5v4.5a.75.75 0 001.5 0v-4.5h4.5a.75.75 0 000-1.5h-4.5v-4.5z" />
          </svg>
          <span>New chat</span>
        </button>

        <button
          type="button"
          onClick={onCloseMobile}
          aria-label="Close conversations"
          className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-slate-800 bg-slate-900 text-slate-400 hover:text-white lg:hidden"
        >
          <svg
            className="h-4 w-4"
            viewBox="0 0 20 20"
            fill="currentColor"
            aria-hidden="true"
          >
            <path d="M6.28 5.22a.75.75 0 00-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 101.06 1.06L10 11.06l3.72 3.72a.75.75 0 101.06-1.06L11.06 10l3.72-3.72a.75.75 0 00-1.06-1.06L10 8.94 6.28 5.22z" />
          </svg>
        </button>
      </div>

      <div className="px-3 pt-3 pb-2">
        <div
          role="tablist"
          aria-label="Conversation status filter"
          className="grid grid-cols-2 rounded-lg border border-slate-800/80 bg-slate-950/70 p-0.5"
        >
          <button
            type="button"
            role="tab"
            aria-selected={statusFilter === "active"}
            onClick={() => onChangeFilter("active")}
            className={
              statusFilter === "active"
                ? "rounded-md bg-slate-800 py-1.5 text-xs font-medium text-white"
                : "rounded-md py-1.5 text-xs font-medium text-slate-400 hover:text-slate-200"
            }
          >
            Active
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={statusFilter === "archived"}
            onClick={() => onChangeFilter("archived")}
            className={
              statusFilter === "archived"
                ? "rounded-md bg-slate-800 py-1.5 text-xs font-medium text-white"
                : "rounded-md py-1.5 text-xs font-medium text-slate-400 hover:text-slate-200"
            }
          >
            Archived
          </button>
        </div>
      </div>

      <div className="nexa-scroll flex-1 overflow-y-auto px-2 py-2">
        {loading && (
          <div className="space-y-2 px-1">
            {[1, 2, 3].map((item) => (
              <div
                key={item}
                className="h-12 animate-pulse rounded-xl bg-slate-900/80"
              />
            ))}
          </div>
        )}

        {!loading && error && (
          <div className="mx-1 rounded-xl border border-rose-500/30 bg-rose-950/25 p-3 text-xs text-rose-200">
            <p>{error}</p>
            <button
              type="button"
              onClick={onRetryLoad}
              className="mt-2 font-semibold text-rose-300 underline-offset-2 hover:underline"
            >
              Retry
            </button>
          </div>
        )}

        {!loading && !error && conversations.length === 0 && (
          <div className="px-3 py-8 text-center text-xs text-slate-500">
            {statusFilter === "active"
              ? "No active conversations yet. Start a new chat above."
              : "No archived conversations."}
          </div>
        )}

        {!loading && !error && conversations.length > 0 && (
          <ul className="space-y-1" aria-label="Conversations">
            {conversations.map((conversation) => {
              const isSelected = conversation.id === selectedConversationId;
              const isLive = conversation.id === streamingConversationId;
              const isRenaming = renamingId === conversation.id;
              const isConfirmingDelete = confirmDeleteId === conversation.id;
              const isBusy = busyId === conversation.id;

              return (
                <li key={conversation.id}>
                  <div
                    className={
                      isSelected
                        ? "group rounded-xl border border-sky-500/30 bg-slate-900/95 p-2.5 transition"
                        : "group rounded-xl border border-transparent p-2.5 transition hover:border-slate-800 hover:bg-slate-900/50"
                    }
                  >
                    {isRenaming ? (
                      <form
                        onSubmit={(event) =>
                          void submitRename(event, conversation.id)
                        }
                        className="space-y-2"
                      >
                        <input
                          type="text"
                          value={renameDraft}
                          onChange={(event) =>
                            setRenameDraft(event.target.value)
                          }
                          maxLength={200}
                          autoFocus
                          aria-label="Edit conversation title"
                          onKeyDown={(event) => {
                            if (event.key === "Escape") {
                              setRenamingId(null);
                            }
                          }}
                          className="w-full rounded-lg border border-sky-500/60 bg-slate-950 px-2.5 py-1.5 text-xs text-white focus:outline-none"
                        />
                        <div className="flex items-center gap-1.5">
                          <button
                            type="submit"
                            disabled={isBusy || !renameDraft.trim()}
                            className="rounded-md bg-sky-500 px-2.5 py-1 text-[11px] font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-50"
                          >
                            Save
                          </button>
                          <button
                            type="button"
                            onClick={() => setRenamingId(null)}
                            className="rounded-md px-2 py-1 text-[11px] text-slate-400 hover:text-slate-200"
                          >
                            Cancel
                          </button>
                        </div>
                      </form>
                    ) : (
                      <>
                        <button
                          type="button"
                          onClick={() => {
                            onSelectConversation(conversation);
                            onCloseMobile();
                          }}
                          className="flex w-full items-start justify-between gap-2 text-left"
                        >
                          <span className="line-clamp-1 flex-1 text-xs font-medium text-slate-100">
                            {conversation.title}
                          </span>
                          {isLive && (
                            <span
                              title="Streaming in progress"
                              className="mt-1 h-2 w-2 shrink-0 animate-pulse rounded-full bg-sky-400"
                            />
                          )}
                        </button>

                        <div className="mt-1.5 flex items-center justify-between gap-2">
                          <span className="truncate text-[11px] text-slate-500">
                            {formatRelativeDate(
                              conversation.last_message_at ||
                                conversation.updated_at
                            )}
                            {conversation.agent
                              ? ` · ${conversation.agent.name}${conversation.agent.status !== "active" ? ` (${conversation.agent.status})` : ""}`
                              : conversation.agent_id
                                ? " · Unavailable agent"
                                : ""}
                          </span>

                          {isConfirmingDelete ? (
                            <div className="flex items-center gap-1.5">
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() =>
                                  void handleConfirmDelete(conversation.id)
                                }
                                className="rounded bg-rose-500/20 px-2 py-0.5 text-[11px] font-semibold text-rose-300 hover:bg-rose-500/30"
                              >
                                Delete
                              </button>
                              <button
                                type="button"
                                onClick={() => setConfirmDeleteId(null)}
                                className="rounded px-1.5 py-0.5 text-[11px] text-slate-400 hover:text-slate-200"
                              >
                                Cancel
                              </button>
                            </div>
                          ) : (
                            <div
                              className={
                                isSelected
                                  ? "flex items-center gap-1 opacity-100"
                                  : "flex items-center gap-1 opacity-0 transition group-focus-within:opacity-100 group-hover:opacity-100"
                              }
                            >
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() => startRename(conversation)}
                                title="Rename"
                                aria-label={`Rename ${conversation.title}`}
                                className="rounded px-1.5 py-0.5 text-[11px] text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                              >
                                Rename
                              </button>
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() =>
                                  void handleArchiveToggle(conversation)
                                }
                                title={
                                  conversation.status === "archived"
                                    ? "Unarchive"
                                    : "Archive"
                                }
                                aria-label={`${conversation.status === "archived" ? "Unarchive" : "Archive"} ${conversation.title}`}
                                className="rounded px-1.5 py-0.5 text-[11px] text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                              >
                                {conversation.status === "archived"
                                  ? "Restore"
                                  : "Archive"}
                              </button>
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() =>
                                  setConfirmDeleteId(conversation.id)
                                }
                                title="Delete"
                                aria-label={`Delete ${conversation.title}`}
                                className="rounded px-1.5 py-0.5 text-[11px] text-slate-400 hover:bg-rose-950/60 hover:text-rose-300"
                              >
                                Delete
                              </button>
                            </div>
                          )}
                        </div>
                      </>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}

        {hasMore && !loading && (
          <div className="mt-3 px-1">
            <button
              type="button"
              onClick={onLoadMore}
              disabled={loadingMore}
              className="w-full rounded-lg border border-slate-800 bg-slate-900/70 py-1.5 text-xs font-medium text-slate-300 transition hover:bg-slate-800 disabled:opacity-50"
            >
              {loadingMore ? "Loading..." : "Load more"}
            </button>
          </div>
        )}
      </div>

      <div className="border-t border-slate-800/80 p-3">
        <button
          type="button"
          data-testid="manage-agents-button"
          onClick={() => {
            onOpenAgentManager();
            onCloseMobile();
          }}
          className="flex w-full items-center justify-center gap-2 rounded-xl border border-slate-800 bg-slate-900/80 px-3 py-2 text-xs font-medium text-slate-200 transition hover:border-slate-700 hover:bg-slate-800 hover:text-white"
        >
          <span>Manage Agents</span>
        </button>
      </div>
    </div>
  );

  return (
    <>
      {/* Desktop persistent sidebar */}
      <aside
        aria-label="Conversation history"
        className="hidden h-full w-72 shrink-0 border-r border-slate-800/80 lg:block"
      >
        {sidebarBody}
      </aside>

      {/* Mobile slide-over drawer */}
      {mobileOpen && (
        <div
          className="fixed inset-0 z-40 flex lg:hidden"
          role="dialog"
          aria-modal="true"
          aria-label="Conversation history"
        >
          <div
            className="fixed inset-0 bg-black/70 backdrop-blur-xs"
            onClick={onCloseMobile}
          />
          <aside className="relative z-10 h-full w-80 max-w-[85vw] border-r border-slate-800 shadow-2xl">
            {sidebarBody}
          </aside>
        </div>
      )}
    </>
  );
}
