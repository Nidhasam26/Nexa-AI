"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { AuthForm } from "@/components/auth/AuthForm";
import {
  IconActivity,
  IconArrowRight,
  IconChat,
  IconKnowledge,
  IconRules,
} from "@/components/ui/NexaIcons";
import { useAuth } from "@/context/AuthProvider";
import { listConversations } from "@/lib/chatApi";
import {
  listKnowledgeRules,
  listKnowledgeSources,
} from "@/lib/knowledgeApi";

type ActivityCategory = "all" | "conversation" | "source" | "rule";

interface ActivityEntry {
  id: string;
  category: Exclude<ActivityCategory, "all">;
  title: string;
  subtitle: string;
  statusLabel: string;
  timestamp: string;
  href: string;
}

function toTimestampMs(iso: string): number {
  const ms = Date.parse(iso);
  return Number.isNaN(ms) ? 0 : ms;
}

export function ActivityWorkspace() {
  const { status: authStatus, user } = useAuth();
  const [entries, setEntries] = useState<ActivityEntry[]>([]);
  const [categoryFilter, setCategoryFilter] =
    useState<ActivityCategory>("all");
  const [loading, setLoading] = useState(false);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);

  useEffect(() => {
    if (authStatus !== "authenticated" || !user) {
      setEntries([]);
      setErrorBanner(null);
      return;
    }

    let cancelled = false;
    const controller = new AbortController();
    setLoading(true);
    setErrorBanner(null);

    void Promise.allSettled([
      listConversations({ status: "active", limit: 25 }),
      listConversations({ status: "archived", limit: 15 }),
      listKnowledgeSources(
        { status: "active", scope: "user", limit: 25 },
        controller.signal
      ),
      listKnowledgeSources(
        { status: "archived", scope: "user", limit: 15 },
        controller.signal
      ),
      listKnowledgeRules(
        { status: "active", scope: "user", limit: 25 },
        controller.signal
      ),
    ]).then(([actConvs, archConvs, actSources, archSources, actRules]) => {
      if (cancelled) {
        return;
      }

      const items: ActivityEntry[] = [];
      let failedCalls = 0;

      if (actConvs.status === "fulfilled") {
        for (const c of actConvs.value.items) {
          items.push({
            id: `conv-${c.id}`,
            category: "conversation",
            title: c.title || "Untitled conversation",
            subtitle: c.agent?.name
              ? `Legacy thread (${c.agent.name}) · Active conversation`
              : "Nexa-AI Unified Assistant conversation",
            statusLabel: "Active",
            timestamp: c.last_message_at || c.updated_at || c.created_at,
            href: `/chat?conversation=${encodeURIComponent(c.id)}`,
          });
        }
      } else {
        failedCalls += 1;
      }

      if (archConvs.status === "fulfilled") {
        for (const c of archConvs.value.items) {
          items.push({
            id: `conv-arch-${c.id}`,
            category: "conversation",
            title: c.title || "Untitled conversation",
            subtitle: "Archived conversation",
            statusLabel: "Archived",
            timestamp: c.last_message_at || c.updated_at || c.created_at,
            href: `/chat?conversation=${encodeURIComponent(c.id)}`,
          });
        }
      } else {
        failedCalls += 1;
      }

      if (actSources.status === "fulfilled") {
        for (const s of actSources.value.items) {
          items.push({
            id: `src-${s.id}`,
            category: "source",
            title: s.title,
            subtitle: `Knowledge Source · ${s.source_type}`,
            statusLabel: "Active",
            timestamp: s.updated_at || s.created_at,
            href: "/knowledge",
          });
        }
      } else {
        failedCalls += 1;
      }

      if (archSources.status === "fulfilled") {
        for (const s of archSources.value.items) {
          items.push({
            id: `src-arch-${s.id}`,
            category: "source",
            title: s.title,
            subtitle: `Archived Knowledge Source · ${s.source_type}`,
            statusLabel: "Archived",
            timestamp: s.updated_at || s.created_at,
            href: "/knowledge",
          });
        }
      } else {
        failedCalls += 1;
      }

      if (actRules.status === "fulfilled") {
        for (const r of actRules.value.items) {
          items.push({
            id: `rule-${r.id}`,
            category: "rule",
            title: r.name,
            subtitle: `Declarative Rule (${r.slug}) · Priority ${r.priority}`,
            statusLabel: r.is_enabled ? "Enabled" : "Paused",
            timestamp: r.updated_at || r.created_at,
            href: "/rules",
          });
        }
      } else {
        failedCalls += 1;
      }

      items.sort(
        (a, b) => toTimestampMs(b.timestamp) - toTimestampMs(a.timestamp)
      );
      setEntries(items);
      if (failedCalls > 0) {
        setErrorBanner(
          "Some activity feeds could not be loaded right now. Showing available records."
        );
      }
      setLoading(false);
    });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [authStatus, user, reloadNonce]);

  const filteredEntries = useMemo(() => {
    if (categoryFilter === "all") {
      return entries;
    }
    return entries.filter((entry) => entry.category === categoryFilter);
  }, [entries, categoryFilter]);

  if (authStatus === "loading") {
    return (
      <div className="space-y-4">
        <div className="h-24 animate-pulse rounded-2xl border border-[var(--nexa-border)] bg-[var(--nexa-surface)]" />
        <div className="h-64 animate-pulse rounded-2xl border border-[var(--nexa-border)] bg-[var(--nexa-surface)]" />
      </div>
    );
  }

  if (authStatus === "unauthenticated" || !user) {
    return (
      <div className="mx-auto max-w-md py-6" data-testid="activity-auth-gate">
        <div className="mb-5 text-center">
          <h1 className="text-2xl font-semibold text-[var(--nexa-text-heading)]">
            Activity & History
          </h1>
          <p className="mt-1 text-sm text-[var(--nexa-text-muted)]">
            Sign in to view your real conversation timeline, knowledge updates,
            and rule changes.
          </p>
        </div>
        <AuthForm />
      </div>
    );
  }

  return (
    <div data-testid="activity-workspace" className="space-y-6">
      <div className="nexa-panel flex flex-wrap items-start justify-between gap-4 p-5 sm:p-6">
        <div>
          <span className="inline-flex items-center gap-1.5 rounded-full border border-sky-500/25 bg-sky-500/10 px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-[0.12em] text-sky-700 dark:border-cyan-400/30 dark:bg-cyan-500/10 dark:text-cyan-200">
            <IconActivity className="h-3.5 w-3.5" />
            Workspace Timeline
          </span>
          <h1 className="mt-2 text-2xl font-semibold tracking-tight text-[var(--nexa-text-heading)]">
            Activity & History
          </h1>
          <p className="mt-1 max-w-2xl text-sm text-[var(--nexa-text-secondary)]">
            Chronological log of your real Nexa-AI conversations, ingested
            knowledge sources, and active reasoning rules.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={loading}
            onClick={() => setReloadNonce((n) => n + 1)}
            className="nexa-btn-secondary px-3.5 py-2 text-xs disabled:opacity-50"
          >
            {loading ? "Refreshing..." : "Refresh Feed"}
          </button>
          <Link href="/chat" className="nexa-btn-primary px-3.5 py-2 text-xs">
            Open Chat <IconArrowRight className="h-3.5 w-3.5" />
          </Link>
        </div>
      </div>

      <div
        role="tablist"
        aria-label="Filter activity by category"
        className="flex flex-wrap gap-2"
      >
        {(
          [
            { id: "all", label: `All Activity (${entries.length})` },
            {
              id: "conversation",
              label: `Conversations (${entries.filter((e) => e.category === "conversation").length})`,
            },
            {
              id: "source",
              label: `Knowledge Sources (${entries.filter((e) => e.category === "source").length})`,
            },
            {
              id: "rule",
              label: `Rules (${entries.filter((e) => e.category === "rule").length})`,
            },
          ] as const
        ).map((tab) => {
          const active = categoryFilter === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              data-testid={`activity-filter-${tab.id}`}
              onClick={() => setCategoryFilter(tab.id)}
              className={
                active
                  ? "nexa-btn-primary px-3.5 py-2 text-xs"
                  : "nexa-btn-secondary px-3.5 py-2 text-xs"
              }
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {errorBanner && (
        <div
          role="status"
          className="rounded-xl border border-amber-500/35 bg-amber-50 px-4 py-3 text-xs text-amber-800 dark:bg-amber-950/30 dark:text-amber-200"
        >
          {errorBanner}
        </div>
      )}

      {loading && entries.length === 0 ? (
        <div className="nexa-panel p-8 text-center text-xs text-[var(--nexa-text-muted)]">
          Loading workspace history...
        </div>
      ) : filteredEntries.length === 0 ? (
        <div className="nexa-panel p-8 text-center">
          <p className="text-sm font-semibold text-[var(--nexa-text-heading)]">
            No matching activity yet
          </p>
          <p className="mt-1 text-xs text-[var(--nexa-text-muted)]">
            Start a conversation, acquire knowledge, or define a rule to populate
            your timeline.
          </p>
          <div className="mt-4 flex flex-wrap justify-center gap-2">
            <Link href="/knowledge" className="nexa-btn-secondary px-3.5 py-2 text-xs">
              Add Knowledge
            </Link>
            <Link href="/chat" className="nexa-btn-primary px-3.5 py-2 text-xs">
              Ask Nexa-AI
            </Link>
          </div>
        </div>
      ) : (
        <ul className="space-y-2.5" data-testid="activity-timeline-list">
          {filteredEntries.map((item) => (
            <li
              key={item.id}
              data-testid={`activity-item-${item.category}`}
              className="nexa-panel flex flex-wrap items-center justify-between gap-3 px-4 py-3.5"
            >
              <div className="flex min-w-0 flex-1 items-start gap-3">
                <span
                  className={
                    item.category === "conversation"
                      ? "mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-blue-500/30 bg-blue-500/10 text-blue-700 dark:border-blue-400/30 dark:text-blue-300"
                      : item.category === "source"
                        ? "mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-sky-500/30 bg-sky-500/10 text-sky-700 dark:border-cyan-400/30 dark:text-cyan-300"
                        : "mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-indigo-500/30 bg-indigo-500/10 text-indigo-700 dark:border-indigo-400/30 dark:text-indigo-300"
                  }
                >
                  {item.category === "conversation" ? (
                    <IconChat className="h-4 w-4" />
                  ) : item.category === "source" ? (
                    <IconKnowledge className="h-4 w-4" />
                  ) : (
                    <IconRules className="h-4 w-4" />
                  )}
                </span>
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <p className="truncate text-sm font-semibold text-[var(--nexa-text-heading)]">
                      {item.title}
                    </p>
                    <span className="rounded-full border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-2 py-0.5 text-[10px] font-medium text-[var(--nexa-text-secondary)]">
                      {item.statusLabel}
                    </span>
                  </div>
                  <p className="mt-0.5 text-xs text-[var(--nexa-text-muted)]">
                    {item.subtitle}
                  </p>
                </div>
              </div>

              <div className="flex items-center gap-3">
                <span className="nexa-tabular text-[11px] text-[var(--nexa-text-muted)]">
                  {item.timestamp
                    ? new Date(item.timestamp).toLocaleString()
                    : "—"}
                </span>
                <Link
                  href={item.href}
                  className="nexa-btn-secondary px-3 py-1.5 text-[11px]"
                >
                  Open
                </Link>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
