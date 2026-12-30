"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { NexaLogo } from "@/components/brand/NexaLogo";
import type { UserProfile } from "@/types/auth";
import type { Conversation, ListableConversationStatus } from "@/types/chat";

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

interface ConversationSidebarProps {
  user?: UserProfile | null;
  conversations: Conversation[];
  selectedConversationId: string | null;
  streamingConversationId: string | null;
  statusFilter: ListableConversationStatus;
  loading: boolean;
  loadingMore: boolean;
  hasMore: boolean;
  error: string | null;
  mobileOpen: boolean;
  desktopCollapsed?: boolean;
  onToggleDesktopCollapse?: () => void;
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
  desktopCollapsed = false,
  onToggleDesktopCollapse,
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
}: ConversationSidebarProps) {
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const mobileDrawerRef = useRef<HTMLElement | null>(null);
  const closeMobileBtnRef = useRef<HTMLButtonElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);

  const normalizedSearch = searchQuery.trim().toLowerCase();
  const visibleConversations = normalizedSearch
    ? conversations.filter((item) =>
        item.title.toLowerCase().includes(normalizedSearch)
      )
    : conversations;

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

  useEffect(() => {
    if (!mobileOpen) {
      return;
    }

    previousFocusRef.current =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;

    const frameId = window.requestAnimationFrame(() => {
      closeMobileBtnRef.current?.focus();
    });

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCloseMobile();
        return;
      }
      if (event.key === "Tab" && mobileDrawerRef.current) {
        const focusables = Array.from(
          mobileDrawerRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)
        ).filter(
          (el) =>
            !el.hasAttribute("disabled") &&
            el.getAttribute("aria-hidden") !== "true"
        );
        if (focusables.length === 0) {
          event.preventDefault();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        if (event.shiftKey) {
          if (active === first || !mobileDrawerRef.current.contains(active)) {
            event.preventDefault();
            last.focus();
          }
        } else if (active === last || !mobileDrawerRef.current.contains(active)) {
          event.preventDefault();
          first.focus();
        }
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.cancelAnimationFrame(frameId);
      window.removeEventListener("keydown", handleKeyDown);
      const prev = previousFocusRef.current;
      if (prev && document.contains(prev)) {
        prev.focus();
      }
    };
  }, [mobileOpen, onCloseMobile]);

  const sidebarBody = (
    <div className="nexa-rail flex h-full w-full flex-col overflow-hidden">
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-[var(--nexa-border)] px-4 pt-3 pb-2.5">
        <NexaLogo size="sm" showTag={false} />
        <div className="flex items-center gap-1.5">
          {onToggleDesktopCollapse && (
            <button
              type="button"
              data-testid="collapse-sidebar-button"
              onClick={onToggleDesktopCollapse}
              aria-label="Collapse conversations sidebar"
              title="Collapse sidebar"
              className="hidden h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] text-[var(--nexa-text-muted)] transition hover:border-[var(--nexa-border-accent)] hover:text-[var(--nexa-text-heading)] lg:inline-flex"
            >
              <svg
                className="h-4 w-4"
                viewBox="0 0 20 20"
                fill="currentColor"
                aria-hidden="true"
              >
                <path
                  fillRule="evenodd"
                  d="M12.79 5.23a.75.75 0 01-.02 1.06L8.832 10l3.938 3.71a.75.75 0 11-1.04 1.08l-4.5-4.25a.75.75 0 010-1.08l4.5-4.25a.75.75 0 011.06.02z"
                  clipRule="evenodd"
                />
              </svg>
            </button>
          )}

          <button
            ref={mobileOpen ? closeMobileBtnRef : undefined}
            type="button"
            onClick={onCloseMobile}
            aria-label="Close conversations"
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text-heading)] lg:hidden"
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
      </div>

      <div className="px-4 pt-3">
        <button
          type="button"
          onClick={() => {
            onNewChat();
            onCloseMobile();
          }}
          className="nexa-btn-primary flex w-full items-center justify-center gap-2 rounded-lg px-3.5 py-2 text-xs"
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
      </div>

      <div className="space-y-2 px-4 pt-3 pb-2">
        <div className="relative">
          <input
            type="search"
            value={searchQuery}
            onChange={(event) => setSearchQuery(event.target.value)}
            placeholder="Search conversations..."
            aria-label="Search conversations"
            data-testid="conversation-search-input"
            className="w-full rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] py-1.5 pr-7 pl-2.5 text-xs text-[var(--nexa-text)] placeholder:text-[var(--nexa-text-muted)] focus:border-[var(--nexa-accent)] focus:outline-none"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => setSearchQuery("")}
              aria-label="Clear conversation search"
              className="absolute top-1/2 right-2 -translate-y-1/2 text-xs text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text-heading)]"
            >
              ×
            </button>
          )}
        </div>
        <div
          role="tablist"
          aria-label="Conversation status filter"
          className="nexa-inset grid grid-cols-2 rounded-lg p-0.5"
        >
          <button
            type="button"
            role="tab"
            aria-selected={statusFilter === "active"}
            onClick={() => onChangeFilter("active")}
            className={
              statusFilter === "active"
                ? "rounded-md bg-[var(--nexa-surface)] py-1.5 text-xs font-medium text-[var(--nexa-text-heading)] shadow-xs"
                : "rounded-md py-1.5 text-xs font-medium text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text)]"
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
                ? "rounded-md bg-[var(--nexa-surface)] py-1.5 text-xs font-medium text-[var(--nexa-text-heading)] shadow-xs"
                : "rounded-md py-1.5 text-xs font-medium text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text)]"
            }
          >
            Archived
          </button>
        </div>
      </div>

      <div className="nexa-scroll min-w-0 flex-1 overflow-y-auto px-3.5 py-2.5">
        <p className="pb-2 font-mono text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--nexa-text-muted)]">
          {statusFilter === "archived"
            ? "Conversation History"
            : "Recent Conversations"}
        </p>
        {loading && (
          <div className="space-y-2">
            {[1, 2, 3].map((item) => (
              <div
                key={item}
                className="h-12 animate-pulse rounded-lg bg-slate-200/70 dark:bg-white/[0.04]"
              />
            ))}
          </div>
        )}

        {!loading && error && (
          <div className="rounded-xl border border-rose-500/30 bg-rose-50 p-3 text-xs text-rose-800 dark:bg-rose-950/25 dark:text-rose-200">
            <p>{error}</p>
            <button
              type="button"
              onClick={onRetryLoad}
              className="mt-2 font-semibold text-rose-700 underline-offset-2 hover:underline dark:text-rose-300"
            >
              Retry
            </button>
          </div>
        )}

        {!loading && !error && visibleConversations.length === 0 && (
          <div className="px-1 py-8 text-center text-xs text-[var(--nexa-text-muted)]">
            {normalizedSearch
              ? `No conversations match "${searchQuery.trim()}".`
              : statusFilter === "active"
                ? "No active conversations yet. Start a new chat above."
                : "No archived conversations."}
          </div>
        )}

        {!loading && !error && visibleConversations.length > 0 && (
          <ul className="space-y-1.5" aria-label="Conversations">
            {visibleConversations.map((conversation) => {
              const isSelected = conversation.id === selectedConversationId;
              const isLive = conversation.id === streamingConversationId;
              const isRenaming = renamingId === conversation.id;
              const isConfirmingDelete = confirmDeleteId === conversation.id;
              const isBusy = busyId === conversation.id;

              return (
                <li key={conversation.id} className="min-w-0">
                  <div
                    className={
                      isSelected
                        ? "group relative min-w-0 rounded-lg border border-[var(--nexa-border-accent)] bg-[var(--nexa-surface-active)] p-2.5 pl-3 transition"
                        : "group min-w-0 rounded-lg border border-transparent p-2.5 transition hover:border-[var(--nexa-border)] hover:bg-[var(--nexa-surface-hover)]"
                    }
                  >
                    {isSelected && (
                      <span
                        aria-hidden="true"
                        className="absolute inset-y-2 left-1 w-0.5 rounded-full bg-[var(--nexa-accent)]"
                      />
                    )}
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
                          className="w-full rounded-lg border border-[var(--nexa-accent)] bg-[var(--nexa-surface)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)] focus:outline-none"
                        />
                        <div className="flex items-center gap-1.5">
                          <button
                            type="submit"
                            disabled={isBusy || !renameDraft.trim()}
                            className="nexa-btn-primary rounded-md px-2.5 py-1 text-[11px] disabled:opacity-50"
                          >
                            Save
                          </button>
                          <button
                            type="button"
                            onClick={() => setRenamingId(null)}
                            className="rounded-md px-2 py-1 text-[11px] text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text)]"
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
                          <span className="line-clamp-1 flex-1 text-xs font-medium text-[var(--nexa-text-heading)]">
                            {conversation.title}
                          </span>
                          {isLive && (
                            <span
                              title="Streaming in progress"
                              className="mt-1 h-2 w-2 shrink-0 animate-pulse rounded-full bg-[var(--nexa-accent)]"
                            />
                          )}
                        </button>

                        <div className="mt-1.5 flex items-center justify-between gap-2">
                          <span className="truncate text-[11px] text-[var(--nexa-text-muted)]">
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
                                className="rounded bg-rose-500/15 px-2 py-0.5 text-[11px] font-semibold text-rose-700 hover:bg-rose-500/25 dark:text-rose-300"
                              >
                                Delete
                              </button>
                              <button
                                type="button"
                                onClick={() => setConfirmDeleteId(null)}
                                className="rounded px-1.5 py-0.5 text-[11px] text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text)]"
                              >
                                Cancel
                              </button>
                            </div>
                          ) : (
                            <div
                              className={
                                isSelected
                                  ? "flex shrink-0 items-center gap-1 opacity-100"
                                  : "flex shrink-0 items-center gap-1 opacity-100 transition lg:opacity-0 lg:group-focus-within:opacity-100 lg:group-hover:opacity-100"
                              }
                            >
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() => startRename(conversation)}
                                title="Rename"
                                aria-label={`Rename ${conversation.title}`}
                                className="rounded px-1.5 py-0.5 text-[11px] text-[var(--nexa-text-muted)] hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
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
                                className="rounded px-1.5 py-0.5 text-[11px] text-[var(--nexa-text-muted)] hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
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
                                className="rounded px-1.5 py-0.5 text-[11px] text-[var(--nexa-text-muted)] hover:bg-rose-500/15 hover:text-rose-700 dark:hover:text-rose-300"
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
          <div className="mt-3">
            <button
              type="button"
              onClick={onLoadMore}
              disabled={loadingMore}
              className="nexa-btn-secondary w-full rounded-lg py-1.5 text-xs disabled:opacity-50"
            >
              {loadingMore ? "Loading..." : "Load more"}
            </button>
          </div>
        )}
      </div>

      <div className="shrink-0 border-t border-[var(--nexa-border)] px-4 py-3">
        <div className="flex items-center justify-between gap-2 text-[11px] font-medium tracking-wide text-[var(--nexa-text-muted)]">
          <span className="inline-flex min-w-0 items-center gap-2 truncate">
            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--nexa-accent)]" />
            <span className="truncate">NEXA-AI · Ready</span>
          </span>
        </div>
      </div>
    </div>
  );

  return (
    <>
      {/* Desktop persistent sidebar */}
      {!desktopCollapsed && (
        <aside
          aria-label="Conversation history"
          className="hidden h-full w-72 shrink-0 border-r border-[var(--nexa-border)] lg:block"
        >
          {sidebarBody}
        </aside>
      )}

      {/* Mobile slide-over drawer */}
      {mobileOpen && (
        <div
          className="fixed inset-0 z-40 flex lg:hidden"
          role="dialog"
          aria-modal="true"
          aria-label="Conversation history"
        >
          <div
            className="fixed inset-0 bg-black/50 backdrop-blur-xs dark:bg-black/75"
            onClick={onCloseMobile}
          />
          <aside
            ref={mobileDrawerRef}
            className="relative z-10 h-full w-80 max-w-[85vw] border-r border-[var(--nexa-border-strong)] shadow-2xl"
          >
            {sidebarBody}
          </aside>
        </div>
      )}
    </>
  );
}
