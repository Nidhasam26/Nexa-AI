"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import {
  IconActivity,
  IconArrowRight,
  IconChat,
  IconKnowledge,
  IconPlus,
  IconRules,
  IconShieldCheck,
  IconTool,
  NexaMark,
} from "@/components/ui/NexaIcons";
import { useAuth } from "@/context/AuthProvider";
import { fetchHealthReport } from "@/lib/api";
import { listConversations } from "@/lib/chatApi";
import {
  listKnowledgeFacts,
  listKnowledgeRules,
  listKnowledgeSources,
} from "@/lib/knowledgeApi";
import type { Conversation } from "@/types/chat";
import type { KnowledgeRule, KnowledgeSource } from "@/types/knowledge";

interface DashboardMetrics {
  conversationCount: number | null;
  sourceCount: number | null;
  factCount: number | null;
  ruleCount: number | null;
  recentConversations: Conversation[];
  recentSources: KnowledgeSource[];
  recentRules: KnowledgeRule[];
}

const INITIAL_METRICS: DashboardMetrics = {
  conversationCount: null,
  sourceCount: null,
  factCount: null,
  ruleCount: null,
  recentConversations: [],
  recentSources: [],
  recentRules: [],
};

const PIPELINE_STEPS = [
  {
    step: "01",
    title: "Understand Intent",
    detail: "Classifies lookups, rules, docs, tools, or open chat automatically.",
  },
  {
    step: "02",
    title: "Retrieve Knowledge",
    detail: "Queries verified structured facts, graph links, and uploaded documents.",
  },
  {
    step: "03",
    title: "Reason Deterministically",
    detail: "Applies explicit IF -> THEN declarative rules without hallucinating logic.",
  },
  {
    step: "04",
    title: "Run Controlled Tools",
    detail: "Executes policy-approved read-only knowledge tools with full auditing.",
  },
  {
    step: "05",
    title: "Explain with Evidence",
    detail: "Presents supporting facts, derived flags, conflicts, and sources.",
  },
];

export function DashboardOverview() {
  const { status: authStatus, user } = useAuth();
  const [metrics, setMetrics] = useState<DashboardMetrics>(INITIAL_METRICS);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [systemStatus, setSystemStatus] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    void fetchHealthReport()
      .then((res) => {
        if (!cancelled) {
          setSystemStatus(res.status || "ok");
        }
      })
      .catch(() => {
        if (!cancelled) {
          setSystemStatus(null);
        }
      });

    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (authStatus !== "authenticated" || !user) {
      setMetrics(INITIAL_METRICS);
      setLoadError(null);
      return;
    }

    let cancelled = false;
    const controller = new AbortController();
    setMetrics(INITIAL_METRICS);
    setLoading(true);
    setLoadError(null);

    void Promise.allSettled([
      listConversations({ status: "active", limit: 5 }),
      listKnowledgeSources(
        { status: "active", scope: "user", limit: 5 },
        controller.signal
      ),
      listKnowledgeFacts({ scope: "user", limit: 1 }, controller.signal),
      listKnowledgeRules(
        { status: "active", scope: "user", limit: 5 },
        controller.signal
      ),
    ]).then(([convsRes, sourcesRes, factsRes, rulesRes]) => {
      if (cancelled) {
        return;
      }
      const next: DashboardMetrics = {
        conversationCount:
          convsRes.status === "fulfilled" ? convsRes.value.total : null,
        sourceCount:
          sourcesRes.status === "fulfilled" ? sourcesRes.value.total : null,
        factCount:
          factsRes.status === "fulfilled" ? factsRes.value.total : null,
        ruleCount:
          rulesRes.status === "fulfilled" ? rulesRes.value.total : null,
        recentConversations:
          convsRes.status === "fulfilled" ? convsRes.value.items : [],
        recentSources:
          sourcesRes.status === "fulfilled" ? sourcesRes.value.items : [],
        recentRules:
          rulesRes.status === "fulfilled" ? rulesRes.value.items : [],
      };
      const anyFailed = [convsRes, sourcesRes, factsRes, rulesRes].some(
        (r) => r.status === "rejected"
      );
      if (anyFailed) {
        setLoadError(
          "Some live workspace counts could not be refreshed right now."
        );
      }
      setMetrics(next);
      setLoading(false);
    });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [authStatus, user]);

  function formatMetric(value: number | null): string {
    if (loading && value === null) {
      return "...";
    }
    return value === null ? "—" : String(value);
  }

  return (
    <div data-testid="dashboard-overview" className="space-y-8">
      {authStatus !== "authenticated" || !user ? (
        <>
          <section className="nexa-panel relative overflow-hidden p-6 sm:p-10">
            <div className="pointer-events-none absolute -right-24 -top-24 h-72 w-72 rounded-full bg-blue-500/10 blur-3xl dark:bg-blue-500/12" />
            <div className="pointer-events-none absolute -bottom-24 left-1/3 h-64 w-64 rounded-full bg-sky-400/10 blur-3xl dark:bg-cyan-400/10" />

            <div className="relative grid gap-8 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,0.95fr)] lg:items-center">
              <div className="space-y-5">
                <div className="inline-flex items-center gap-2 rounded-full border border-sky-500/25 bg-sky-500/10 px-3 py-1 text-[11px] font-semibold uppercase tracking-[0.14em] text-sky-700 dark:border-cyan-400/30 dark:bg-cyan-500/10 dark:text-cyan-200">
                  <NexaMark className="h-4 w-4" />
                  NEXA-AI · Beyond Artificial Conversation
                </div>

                <h1 className="text-3xl font-semibold tracking-tight text-[var(--nexa-text-heading)] sm:text-5xl sm:leading-[1.1]">
                  One intelligent assistant backed by structured knowledge and
                  deterministic rules.
                </h1>

                <p className="max-w-2xl text-sm leading-relaxed text-[var(--nexa-text-secondary)] sm:text-base">
                  Ask questions, upload organization documents, encode exact IF
                  then THEN logic, and inspect every verified fact, derived
                  conclusion, and provenance citation in one unified workspace.
                </p>

                <div className="flex flex-wrap items-center gap-3 pt-1">
                  <Link
                    href="/login?mode=register"
                    data-testid="landing-get-started-cta"
                    className="nexa-btn-primary px-5 py-2.5 text-sm"
                  >
                    Get Started Free
                    <IconArrowRight className="h-4 w-4" />
                  </Link>
                  <Link
                    href="/login"
                    data-testid="landing-sign-in-cta"
                    className="nexa-btn-secondary px-5 py-2.5 text-sm"
                  >
                    Sign In
                  </Link>
                  <Link
                    href="/chat"
                    className="nexa-btn-secondary px-4 py-2.5 text-sm"
                  >
                    <IconChat className="h-4 w-4 text-[var(--nexa-accent)]" />
                    Open Chat
                  </Link>
                </div>

                <div className="flex flex-wrap items-center gap-3 pt-2 text-xs text-[var(--nexa-text-muted)]">
                  <span className="nexa-inset inline-flex items-center gap-1.5 px-3 py-1.5">
                    <span
                      className={`h-2 w-2 rounded-full ${
                        systemStatus ? "bg-emerald-500 dark:bg-emerald-400" : "bg-amber-500 dark:bg-amber-400"
                      }`}
                    />
                    {systemStatus === "ok"
                      ? "System Ready"
                      : systemStatus
                        ? "Core Engine Online"
                        : "Auth-ready local intelligence workspace"}
                  </span>
                  <span className="nexa-inset px-3 py-1.5">
                    Provider-independent reasoning engine
                  </span>
                  <span className="nexa-inset px-3 py-1.5">
                    Full evidence provenance
                  </span>
                </div>
              </div>

              <div className="nexa-inset space-y-3 p-5">
                <div className="flex items-center justify-between border-b border-[var(--nexa-border)] pb-3">
                  <span className="text-xs font-semibold uppercase tracking-[0.12em] text-[var(--nexa-accent-text)]">
                    Intelligence Pipeline
                  </span>
                  <span className="rounded-full border border-blue-500/25 bg-blue-500/10 px-2.5 py-0.5 text-[11px] font-medium text-blue-700 dark:border-blue-400/30 dark:text-blue-200">
                    5-Stage Architecture
                  </span>
                </div>

                <ol className="space-y-2.5">
                  {PIPELINE_STEPS.map((item) => (
                    <li
                      key={item.step}
                      className="flex items-start gap-3 rounded-xl border border-[var(--nexa-border)] bg-[var(--nexa-surface)] px-3.5 py-2.5"
                    >
                      <span className="nexa-tabular mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-[var(--nexa-border-accent)] bg-[var(--nexa-accent-soft)] text-[11px] font-semibold text-[var(--nexa-accent-text)]">
                        {item.step}
                      </span>
                      <div className="min-w-0">
                        <p className="text-xs font-semibold text-[var(--nexa-text-heading)]">
                          {item.title}
                        </p>
                        <p className="mt-0.5 text-[11px] leading-relaxed text-[var(--nexa-text-muted)]">
                          {item.detail}
                        </p>
                      </div>
                    </li>
                  ))}
                </ol>
              </div>
            </div>
          </section>

          <section className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <div className="nexa-panel p-5">
              <div className="mb-3 flex h-9 w-9 items-center justify-center rounded-xl border border-blue-500/25 bg-blue-500/10 text-blue-700 dark:border-blue-400/30 dark:text-blue-300">
                <IconChat className="h-4.5 w-4.5" />
              </div>
              <h2 className="text-sm font-semibold text-[var(--nexa-text-heading)]">
                Unified Intent Routing
              </h2>
              <p className="mt-1.5 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                Ask naturally without picking bots or configuring modes. Nexa-AI
                routes between facts, rules, documents, and general help.
              </p>
            </div>

            <div className="nexa-panel p-5">
              <div className="mb-3 flex h-9 w-9 items-center justify-center rounded-xl border border-sky-500/25 bg-sky-500/10 text-sky-700 dark:border-cyan-400/30 dark:text-cyan-300">
                <IconKnowledge className="h-4.5 w-4.5" />
              </div>
              <h2 className="text-sm font-semibold text-[var(--nexa-text-heading)]">
                Structured Knowledge Graph
              </h2>
              <p className="mt-1.5 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                Store entities, subject-relation-object triples, Markdown notes,
                CSV imports, and JSON bundles with strict source attribution.
              </p>
            </div>

            <div className="nexa-panel p-5">
              <div className="mb-3 flex h-9 w-9 items-center justify-center rounded-xl border border-indigo-500/25 bg-indigo-500/10 text-indigo-700 dark:border-indigo-400/30 dark:text-indigo-300">
                <IconRules className="h-4.5 w-4.5" />
              </div>
              <h2 className="text-sm font-semibold text-[var(--nexa-text-heading)]">
                Deterministic Rule Engine
              </h2>
              <p className="mt-1.5 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                Define declarative Datalog-style IF then THEN rules for alerts,
                compliance checks, derived conclusions, and conflict detection.
              </p>
            </div>

            <div className="nexa-panel p-5">
              <div className="mb-3 flex h-9 w-9 items-center justify-center rounded-xl border border-emerald-500/25 bg-emerald-500/10 text-emerald-700 dark:border-emerald-400/30 dark:text-emerald-300">
                <IconShieldCheck className="h-4.5 w-4.5" />
              </div>
              <h2 className="text-sm font-semibold text-[var(--nexa-text-heading)]">
                Transparent Provenance
              </h2>
              <p className="mt-1.5 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                Every grounded response exposes its used facts, tool traces,
                confidence levels, contradictions, and source records.
              </p>
            </div>
          </section>
        </>
      ) : (
        <>
          <section className="nexa-panel relative overflow-hidden p-6 sm:p-8">
            <div className="pointer-events-none absolute -right-16 -top-16 h-56 w-56 rounded-full bg-blue-500/10 blur-3xl" />
            <div className="relative flex flex-wrap items-start justify-between gap-4">
              <div className="max-w-3xl space-y-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="inline-flex items-center gap-1.5 rounded-full border border-[var(--nexa-border-accent)] bg-[var(--nexa-accent-soft)] px-3 py-1 text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--nexa-accent-soft-text)]">
                    <span
                      className={`h-2 w-2 rounded-full ${
                        systemStatus ? "bg-emerald-500 dark:bg-emerald-400" : "bg-[var(--nexa-accent)]"
                      }`}
                    />
                    Nexa-AI Active · Unified Intelligence
                  </span>
                  {systemStatus && (
                    <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-[11px] font-medium text-emerald-700 dark:text-emerald-200">
                      {systemStatus === "ok" ? "System Ready" : "Core Engine Online"}
                    </span>
                  )}
                </div>

                <h1 className="text-2xl font-semibold tracking-tight text-[var(--nexa-text-heading)] sm:text-3xl">
                  Welcome back, {user.display_name}
                </h1>
                <p className="text-sm leading-relaxed text-[var(--nexa-text-secondary)]">
                  Manage your private knowledge base, configure declarative
                  reasoning rules, and ask Nexa-AI grounded questions with full
                  evidence provenance.
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-2.5">
                <Link
                  href="/chat"
                  data-testid="dashboard-ask-nexa-cta"
                  className="nexa-btn-primary px-4 py-2 text-xs sm:text-sm"
                >
                  <IconChat className="h-4 w-4" />
                  Ask Nexa-AI
                </Link>
                <Link
                  href="/knowledge"
                  className="nexa-btn-secondary px-4 py-2 text-xs sm:text-sm"
                >
                  <IconPlus className="h-4 w-4 text-[var(--nexa-accent)]" />
                  Add Knowledge
                </Link>
              </div>
            </div>
          </section>

          {loadError && (
            <div
              role="status"
              className="rounded-xl border border-amber-500/35 bg-amber-50 px-4 py-3 text-xs text-amber-800 dark:bg-amber-950/30 dark:text-amber-200"
            >
              {loadError}
            </div>
          )}

          <section
            data-testid="dashboard-metrics-grid"
            className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4"
          >
            <Link
              href="/knowledge"
              className="nexa-panel group p-5 transition hover:border-[var(--nexa-border-accent)]"
            >
              <div className="flex items-center justify-between">
                <p className="text-xs font-medium text-[var(--nexa-text-muted)]">
                  Knowledge Sources
                </p>
                <IconKnowledge className="h-4 w-4 text-[var(--nexa-accent)]" />
              </div>
              <p
                data-testid="dashboard-stat-sources"
                className="nexa-tabular mt-2 text-3xl font-semibold text-[var(--nexa-text-heading)]"
              >
                {formatMetric(metrics.sourceCount)}
              </p>
              <p className="mt-1 text-[11px] text-[var(--nexa-text-muted)] group-hover:text-[var(--nexa-accent-text)]">
                Active documents, CSVs &amp; bundles
              </p>
            </Link>

            <Link
              href="/knowledge?tab=facts"
              className="nexa-panel group p-5 transition hover:border-emerald-500/45"
            >
              <div className="flex items-center justify-between">
                <p className="text-xs font-medium text-[var(--nexa-text-muted)]">
                  Structured Facts
                </p>
                <IconShieldCheck className="h-4 w-4 text-emerald-600 dark:text-emerald-300" />
              </div>
              <p
                data-testid="dashboard-stat-facts"
                className="nexa-tabular mt-2 text-3xl font-semibold text-[var(--nexa-text-heading)]"
              >
                {formatMetric(metrics.factCount)}
              </p>
              <p className="mt-1 text-[11px] text-[var(--nexa-text-muted)] group-hover:text-emerald-700 dark:group-hover:text-emerald-200">
                Inspect &amp; verify provenance
              </p>
            </Link>

            <Link
              href="/rules"
              className="nexa-panel group p-5 transition hover:border-indigo-500/45"
            >
              <div className="flex items-center justify-between">
                <p className="text-xs font-medium text-[var(--nexa-text-muted)]">
                  Reasoning Rules
                </p>
                <IconRules className="h-4 w-4 text-indigo-600 dark:text-indigo-300" />
              </div>
              <p
                data-testid="dashboard-stat-rules"
                className="nexa-tabular mt-2 text-3xl font-semibold text-[var(--nexa-text-heading)]"
              >
                {formatMetric(metrics.ruleCount)}
              </p>
              <p className="mt-1 text-[11px] text-[var(--nexa-text-muted)] group-hover:text-indigo-700 dark:group-hover:text-indigo-200">
                Active deterministic IF → THEN logic
              </p>
            </Link>

            <Link
              href="/chat"
              className="nexa-panel group p-5 transition hover:border-blue-500/45"
            >
              <div className="flex items-center justify-between">
                <p className="text-xs font-medium text-[var(--nexa-text-muted)]">
                  Conversations
                </p>
                <IconChat className="h-4 w-4 text-blue-600 dark:text-blue-300" />
              </div>
              <p
                data-testid="dashboard-stat-conversations"
                className="nexa-tabular mt-2 text-3xl font-semibold text-[var(--nexa-text-heading)]"
              >
                {formatMetric(metrics.conversationCount)}
              </p>
              <p className="mt-1 text-[11px] text-[var(--nexa-text-muted)] group-hover:text-blue-700 dark:group-hover:text-blue-200">
                Resume or start unified chat
              </p>
            </Link>
          </section>

          <section
            data-testid="dashboard-onboarding-guide"
            className="nexa-panel p-6"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-[var(--nexa-text-heading)]">
                  Unified Intelligent Workflow
                </h2>
                <p className="mt-1 text-xs text-[var(--nexa-text-muted)]">
                  Three steps to get verified, rule-checked answers from Nexa-AI.
                </p>
              </div>
              <Link
                href="/activity"
                className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--nexa-accent-text)] hover:underline"
              >
                <IconActivity className="h-3.5 w-3.5" />
                View full activity history
              </Link>
            </div>

            <div className="mt-4 grid gap-3 md:grid-cols-3">
              <div className="nexa-inset flex flex-col justify-between p-4">
                <div>
                  <span className="inline-flex items-center rounded-md border border-sky-500/25 bg-sky-500/10 px-2 py-0.5 text-[11px] font-semibold text-sky-700 dark:border-cyan-400/30 dark:text-cyan-200">
                    Step 1
                  </span>
                  <h3 className="mt-2 text-sm font-semibold text-[var(--nexa-text-heading)]">
                    Add Knowledge
                  </h3>
                  <p className="mt-1 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                    Ingest JSON bundles, CSV triples, or Markdown notes in the
                    Knowledge Base to establish facts with source proof.
                  </p>
                </div>
                <Link
                  href="/knowledge"
                  className="mt-3 inline-flex items-center gap-1 text-xs font-semibold text-[var(--nexa-accent-text)] hover:underline"
                >
                  Open Knowledge Base
                  <IconArrowRight className="h-3.5 w-3.5" />
                </Link>
              </div>

              <div className="nexa-inset flex flex-col justify-between p-4">
                <div>
                  <span className="inline-flex items-center rounded-md border border-indigo-500/25 bg-indigo-500/10 px-2 py-0.5 text-[11px] font-semibold text-indigo-700 dark:border-indigo-400/30 dark:text-indigo-200">
                    Step 2
                  </span>
                  <h3 className="mt-2 text-sm font-semibold text-[var(--nexa-text-heading)]">
                    Define Rules
                  </h3>
                  <p className="mt-1 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                    Build IF then THEN rules and test forward deterministic
                    inference before enabling them across conversations.
                  </p>
                </div>
                <Link
                  href="/rules"
                  className="mt-3 inline-flex items-center gap-1 text-xs font-semibold text-indigo-700 hover:underline dark:text-indigo-300"
                >
                  Open Rules Studio
                  <IconArrowRight className="h-3.5 w-3.5" />
                </Link>
              </div>

              <div className="nexa-inset flex flex-col justify-between p-4">
                <div>
                  <span className="inline-flex items-center rounded-md border border-blue-500/25 bg-blue-500/10 px-2 py-0.5 text-[11px] font-semibold text-blue-700 dark:border-blue-400/30 dark:text-blue-200">
                    Step 3
                  </span>
                  <h3 className="mt-2 text-sm font-semibold text-[var(--nexa-text-heading)]">
                    Ask Nexa-AI
                  </h3>
                  <p className="mt-1 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                    Chat naturally. Nexa-AI routes your intent, retrieves facts,
                    runs deterministic rules, and attaches live evidence.
                  </p>
                </div>
                <Link
                  href="/chat"
                  className="mt-3 inline-flex items-center gap-1 text-xs font-semibold text-blue-700 hover:underline dark:text-blue-300"
                >
                  Open Chat Workspace
                  <IconArrowRight className="h-3.5 w-3.5" />
                </Link>
              </div>
            </div>
          </section>

          <section className="grid gap-6 lg:grid-cols-2">
            <div
              data-testid="dashboard-recent-conversations"
              className="nexa-panel p-6"
            >
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-[var(--nexa-text-heading)]">
                  Recent Conversations
                </h2>
                <Link
                  href="/chat"
                  className="text-xs font-medium text-[var(--nexa-accent-text)] hover:underline"
                >
                  Open Chat
                </Link>
              </div>

              {metrics.recentConversations.length === 0 ? (
                <div className="nexa-inset mt-4 px-4 py-6 text-center">
                  <p className="text-xs text-[var(--nexa-text-secondary)]">
                    {loading
                      ? "Loading recent conversations..."
                      : "No active conversations yet. Start a conversation to interact with Nexa-AI."}
                  </p>
                  {!loading && (
                    <Link
                      href="/chat"
                      className="nexa-btn-primary mt-3 px-3.5 py-1.5 text-xs"
                    >
                      Start First Conversation
                    </Link>
                  )}
                </div>
              ) : (
                <ul className="mt-4 space-y-2">
                  {metrics.recentConversations.map((conv) => (
                    <li
                      key={conv.id}
                      className="nexa-inset flex items-center justify-between gap-3 px-3.5 py-2.5"
                    >
                      <div className="min-w-0">
                        <Link
                          href={`/chat?conversation=${encodeURIComponent(conv.id)}`}
                          className="block truncate text-xs font-medium text-[var(--nexa-text-heading)] hover:text-[var(--nexa-accent-text)]"
                        >
                          {conv.title || "Untitled conversation"}
                        </Link>
                        <p className="mt-0.5 text-[11px] text-[var(--nexa-text-muted)]">
                          {conv.agent?.name
                            ? `Legacy thread (${conv.agent.name})`
                            : "Nexa-AI Unified Assistant"}
                          {conv.last_message_at
                            ? ` · Updated ${new Date(conv.last_message_at).toLocaleDateString()}`
                            : ""}
                        </p>
                      </div>
                      <Link
                        href={`/chat?conversation=${encodeURIComponent(conv.id)}`}
                        className="nexa-btn-secondary shrink-0 px-2.5 py-1 text-[11px]"
                      >
                        Resume
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div
              data-testid="dashboard-recent-knowledge"
              className="nexa-panel p-6"
            >
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-[var(--nexa-text-heading)]">
                  Recent Knowledge &amp; Rules
                </h2>
                <div className="flex items-center gap-3 text-xs">
                  <Link
                    href="/knowledge"
                    className="font-medium text-[var(--nexa-accent-text)] hover:underline"
                  >
                    Knowledge
                  </Link>
                  <Link
                    href="/rules"
                    className="font-medium text-indigo-700 hover:underline dark:text-indigo-300"
                  >
                    Rules
                  </Link>
                </div>
              </div>

              {metrics.recentSources.length === 0 &&
              metrics.recentRules.length === 0 ? (
                <div className="nexa-inset mt-4 px-4 py-6 text-center text-xs text-[var(--nexa-text-secondary)]">
                  {loading
                    ? "Loading recent knowledge items..."
                    : "No knowledge sources or rules added yet."}
                </div>
              ) : (
                <div className="mt-4 space-y-3">
                  {metrics.recentSources.slice(0, 3).map((src) => (
                    <div
                      key={src.id}
                      className="nexa-inset flex items-center justify-between gap-2 px-3.5 py-2.5 text-xs"
                    >
                      <div className="min-w-0">
                        <p className="truncate font-medium text-[var(--nexa-text-heading)]">
                          {src.title}
                        </p>
                        <p className="mt-0.5 text-[11px] text-[var(--nexa-text-muted)]">
                          Source · {src.source_type}
                        </p>
                      </div>
                      <span className="shrink-0 rounded-full border border-[var(--nexa-border-accent)] bg-[var(--nexa-accent-soft)] px-2.5 py-0.5 text-[10px] font-medium text-[var(--nexa-accent-text)]">
                        {src.status}
                      </span>
                    </div>
                  ))}
                  {metrics.recentRules.slice(0, 3).map((rule) => (
                    <div
                      key={rule.id}
                      className="nexa-inset flex items-center justify-between gap-2 px-3.5 py-2.5 text-xs"
                    >
                      <div className="min-w-0">
                        <p className="truncate font-medium text-[var(--nexa-text-heading)]">
                          {rule.name}
                        </p>
                        <p className="mt-0.5 text-[11px] text-[var(--nexa-text-muted)]">
                          Rule · Priority {rule.priority}
                        </p>
                      </div>
                      <span className="shrink-0 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-[10px] font-medium text-emerald-700 dark:text-emerald-200">
                        {rule.is_enabled ? "Enabled" : "Paused"}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </section>

          <section className="nexa-inset flex flex-wrap items-center justify-between gap-3 px-5 py-3.5 text-xs text-[var(--nexa-text-secondary)]">
            <span className="inline-flex items-center gap-2">
              <IconTool className="h-4 w-4 text-[var(--nexa-accent)]" />
              All conversations automatically route through Nexa-AI Intent
              Understanding, Verified Facts, Deterministic Rules, and Controlled
              Tools.
            </span>
            <Link
              href="/account"
              className="inline-flex items-center gap-1 font-medium text-[var(--nexa-accent-text)] hover:underline"
            >
              Manage Account &amp; Sessions
              <IconArrowRight className="h-3.5 w-3.5" />
            </Link>
          </section>
        </>
      )}
    </div>
  );
}
