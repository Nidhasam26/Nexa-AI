"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  buildGenuineActivitySteps,
  extractCognitivePlan,
  extractExecutionTrace,
  extractKnowledgeGrounding,
  formatSemanticAvailability,
  formatTerminationReason,
  getGroundingSummaryBadge,
  parseActivatedRuleRef,
  summarizeKnowledgeClassification,
} from "@/lib/groundingMetadata";
import {
  MAX_RESOLVE_SOURCE_IDS,
  resolveGroundingEvidence,
  type ResolvedEvidenceBundle,
} from "@/lib/knowledgeEvidenceApi";
import type { Message } from "@/types/chat";
import type {
  EvidenceSectionKey,
  GroundingBadgeVariant,
  IntentRouteSummary,
  ToolExecutionSummaryItem,
} from "@/types/grounding";

interface KnowledgeEvidencePanelProps {
  message: Message;
  toolExecutions?: readonly ToolExecutionSummaryItem[];
  intentRoute?: IntentRouteSummary | null;
  expandSignal?: {
    seq: number;
    open: boolean;
    focusSection?: EvidenceSectionKey;
  };
}

const BADGE_STYLE_MAP: Readonly<
  Record<
    GroundingBadgeVariant,
    { dot: string; text: string; border: string; bg: string }
  >
> = {
  grounded: {
    dot: "bg-cyan-400",
    text: "text-cyan-200",
    border: "border-cyan-400/30",
    bg: "bg-cyan-400/10",
  },
  incomplete: {
    dot: "bg-amber-400",
    text: "text-amber-200",
    border: "border-amber-500/30",
    bg: "bg-amber-500/10",
  },
  degraded: {
    dot: "bg-amber-400",
    text: "text-amber-200",
    border: "border-amber-500/35",
    bg: "bg-amber-500/12",
  },
  empty: {
    dot: "bg-slate-400",
    text: "text-slate-300",
    border: "border-slate-700/80",
    bg: "bg-slate-800/50",
  },
};

function CollapsibleEvidenceSection({
  sectionId,
  title,
  subtitle,
  countBadge,
  accentClass,
  open,
  highlighted,
  onToggle,
  testId,
  children,
}: {
  sectionId: string;
  title: string;
  subtitle: string;
  countBadge?: string;
  accentClass: string;
  open: boolean;
  highlighted: boolean;
  onToggle: () => void;
  testId: string;
  children: React.ReactNode;
}) {
  return (
    <div
      data-testid={testId}
      className={`rounded-lg border transition ${
        highlighted
          ? "border-cyan-400/50 bg-[#0b152a]"
          : "border-slate-400/[0.14] bg-[#080f20]/85"
      }`}
    >
      <button
        type="button"
        aria-expanded={open}
        aria-controls={sectionId}
        onClick={onToggle}
        className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left transition hover:bg-white/[0.03] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/70"
      >
        <span className="min-w-0">
          <span className={`font-semibold ${accentClass}`}>{title}</span>
          <span className="ml-2 text-[10px] text-slate-400">{subtitle}</span>
        </span>
        <span className="flex shrink-0 items-center gap-2">
          {countBadge && (
            <span className="rounded border border-slate-400/20 bg-slate-900/80 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
              {countBadge}
            </span>
          )}
          <svg
            aria-hidden="true"
            viewBox="0 0 20 20"
            fill="currentColor"
            className={`h-3.5 w-3.5 text-slate-400 transition-transform ${
              open ? "rotate-180" : ""
            }`}
          >
            <path
              fillRule="evenodd"
              d="M5.23 7.21a.75.75 0 0 1 1.06.02L10 11.168l3.71-3.938a.75.75 0 1 1 1.08 1.04l-4.25 4.5a.75.75 0 0 1-1.08 0l-4.25-4.5a.75.75 0 0 1 .02-1.06Z"
              clipRule="evenodd"
            />
          </svg>
        </span>
      </button>
      {open && (
        <div id={sectionId} className="space-y-2.5 border-t border-slate-400/[0.1] p-2.5">
          {children}
        </div>
      )}
    </div>
  );
}

function pluralize(count: number, singular: string, plural?: string): string {
  return `${count} ${count === 1 ? singular : (plural ?? `${singular}s`)}`;
}

export function KnowledgeEvidencePanel({
  message,
  toolExecutions = [],
  intentRoute = null,
  expandSignal,
}: KnowledgeEvidencePanelProps) {
  const [expanded, setExpanded] = useState(false);
  const [openSections, setOpenSections] = useState<
    Record<EvidenceSectionKey, boolean>
  >({
    knowledge_retrieved: true,
    reasoning_process: true,
    evidence_provenance: true,
    conflicts_limitations: true,
  });
  const [focusedSection, setFocusedSection] =
    useState<EvidenceSectionKey | null>(null);
  const [resolving, setResolving] = useState(false);
  const [resolved, setResolved] = useState<ResolvedEvidenceBundle | null>(null);
  const resolveSeqRef = useRef(0);
  const autoAttemptedMessageIdRef = useRef<string | null>(null);
  const lastExpandSeqRef = useRef<number>(0);

  const grounding = useMemo(
    () => extractKnowledgeGrounding(message),
    [message]
  );
  const cognitivePlan = useMemo(
    () => extractCognitivePlan(message),
    [message]
  );
  const executionTrace = useMemo(
    () => extractExecutionTrace(message),
    [message]
  );
  const classification = useMemo(
    () => (grounding ? summarizeKnowledgeClassification(grounding) : null),
    [grounding]
  );
  const activitySteps = useMemo(
    () =>
      grounding
        ? buildGenuineActivitySteps(grounding, toolExecutions, intentRoute)
        : [],
    [grounding, toolExecutions, intentRoute]
  );

  useEffect(() => {
    if (!expandSignal || expandSignal.seq === 0 || expandSignal.seq === lastExpandSeqRef.current) {
      return;
    }
    lastExpandSeqRef.current = expandSignal.seq;
    setExpanded(expandSignal.open);
    if (expandSignal.focusSection) {
      const target = expandSignal.focusSection;
      setFocusedSection(target);
      setOpenSections((prev) => ({ ...prev, [target]: true }));
    }
  }, [expandSignal]);

  const toggleSection = (key: EvidenceSectionKey) => {
    setFocusedSection(null);
    setOpenSections((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const needsFactResolution = Boolean(
    grounding &&
      grounding.fact_ids.length > 0 &&
      !(grounding.verified_facts?.length || grounding.unverified_facts?.length)
  );
  const needsSourceResolution = Boolean(
    grounding &&
      grounding.source_ids.length > 0 &&
      !grounding.sources?.length
  );
  const canLazyResolve = needsFactResolution || needsSourceResolution;

  useEffect(() => {
    resolveSeqRef.current += 1;
    autoAttemptedMessageIdRef.current = null;
    setResolved(null);
    setResolving(false);
  }, [message.id]);

  const triggerResolution = useCallback(async () => {
    if (!grounding || !canLazyResolve) {
      return;
    }
    const seq = ++resolveSeqRef.current;
    setResolving(true);
    try {
      const bundle = await resolveGroundingEvidence({
        factIds: needsFactResolution ? grounding.fact_ids : [],
        sourceIds: needsSourceResolution ? grounding.source_ids : [],
      });
      if (seq === resolveSeqRef.current) {
        setResolved(bundle);
      }
    } finally {
      if (seq === resolveSeqRef.current) {
        setResolving(false);
      }
    }
  }, [grounding, canLazyResolve, needsFactResolution, needsSourceResolution]);

  useEffect(() => {
    if (
      !expanded ||
      !canLazyResolve ||
      autoAttemptedMessageIdRef.current === message.id
    ) {
      return;
    }
    autoAttemptedMessageIdRef.current = message.id;
    void triggerResolution();
  }, [expanded, canLazyResolve, message.id, triggerResolution]);

  useEffect(() => {
    return () => {
      resolveSeqRef.current += 1;
    };
  }, []);

  if (!grounding) {
    return null;
  }

  const resolvedVerifiedFacts = (resolved?.facts ?? []).filter(
    (f) => f.resolutionStatus === "resolved" && f.verificationStatus === "verified"
  );
  const resolvedUnverifiedFacts = (resolved?.facts ?? []).filter(
    (f) =>
      f.resolutionStatus === "resolved" && f.verificationStatus !== "verified"
  );
  const unresolvedFacts = (resolved?.facts ?? []).filter(
    (f) => f.resolutionStatus !== "resolved"
  );
  const resolvedSources = (resolved?.sources ?? []).filter(
    (s) => s.resolutionStatus === "resolved"
  );
  const unresolvedSources = (resolved?.sources ?? []).filter(
    (s) => s.resolutionStatus !== "resolved"
  );

  const safeId = message.id.replace(/[^A-Za-z0-9_-]/g, "");
  const triggerId = `nexa-grounding-trigger-${safeId}`;
  const panelId = `nexa-grounding-panel-${safeId}`;

  const badge = getGroundingSummaryBadge(grounding);
  const badgeStyle = BADGE_STYLE_MAP[badge.variant];
  const { counts } = grounding;
  const sourceCount =
    grounding.sources?.length ?? grounding.source_ids.length;

  const hasAnyEvidence =
    counts.verified_facts > 0 ||
    counts.unverified_facts > 0 ||
    counts.derived_facts > 0 ||
    counts.emitted_flags > 0 ||
    counts.conflicts > 0 ||
    counts.semantic_hits > 0 ||
    grounding.fact_ids.length > 0 ||
    grounding.source_ids.length > 0 ||
    grounding.rule_refs.length > 0 ||
    grounding.flag_codes.length > 0 ||
    (grounding.verified_facts?.length ?? 0) > 0 ||
    (grounding.unverified_facts?.length ?? 0) > 0 ||
    (grounding.derived_facts?.length ?? 0) > 0 ||
    (grounding.emitted_flags?.length ?? 0) > 0 ||
    (grounding.conflicts?.length ?? 0) > 0 ||
    (grounding.sources?.length ?? 0) > 0;

  return (
    <div
      data-testid="knowledge-grounding-container"
      className="mt-2 min-w-0"
    >
      <button
        type="button"
        id={triggerId}
        aria-expanded={expanded}
        aria-controls={panelId}
        data-testid="knowledge-grounding-toggle"
        onClick={() => setExpanded((prev) => !prev)}
        className="flex w-full min-w-0 flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-400/[0.12] bg-[#080e1e]/85 px-3 py-2 text-left text-xs transition hover:border-cyan-400/35 hover:bg-[#0c1428] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/70"
      >
        <span className="flex min-w-0 flex-wrap items-center gap-1.5">
          <span
            data-testid="knowledge-grounding-status"
            className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 font-medium ${badgeStyle.border} ${badgeStyle.bg} ${badgeStyle.text}`}
          >
            <span
              aria-hidden="true"
              className={`h-1.5 w-1.5 shrink-0 rounded-full ${badgeStyle.dot}`}
            />
            {badge.label}
          </span>

          {grounding.epistemic_status && (
            <span
              data-testid="grounding-epistemic-status"
              className="rounded-md border border-slate-700 bg-slate-900/90 px-1.5 py-0.5 font-mono text-[10px] text-slate-200"
            >
              {grounding.epistemic_status}
            </span>
          )}

          {counts.conflicts > 0 && (
            <span
              data-testid="grounding-chip-conflicts"
              className="rounded-md border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[11px] font-medium text-amber-200"
            >
              {pluralize(counts.conflicts, "conflict")}
            </span>
          )}

          {counts.verified_facts > 0 && (
            <span
              data-testid="grounding-chip-verified"
              className="rounded-md border border-cyan-400/25 bg-cyan-400/10 px-1.5 py-0.5 font-mono text-[11px] text-cyan-200"
            >
              {counts.verified_facts} verified
            </span>
          )}

          {counts.unverified_facts > 0 && (
            <span
              data-testid="grounding-chip-unverified"
              className="rounded-md border border-amber-500/25 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[11px] text-amber-200"
            >
              {counts.unverified_facts} unverified
            </span>
          )}

          {counts.derived_facts > 0 && (
            <span
              data-testid="grounding-chip-derived"
              className="rounded-md border border-purple-400/30 bg-purple-500/10 px-1.5 py-0.5 font-mono text-[11px] text-purple-200"
            >
              {counts.derived_facts} derived
            </span>
          )}

          {classification && classification.hasActivatedRules && (
            <span
              data-testid="grounding-chip-rules"
              className="rounded-md border border-teal-400/30 bg-teal-500/10 px-1.5 py-0.5 font-mono text-[11px] text-teal-200"
            >
              {pluralize(classification.activatedRules.length, "rule")}
            </span>
          )}

          {counts.emitted_flags > 0 && (
            <span
              data-testid="grounding-chip-flags"
              className="rounded-md border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[11px] text-amber-200"
            >
              {pluralize(counts.emitted_flags, "flag")}
            </span>
          )}

          {sourceCount > 0 && (
            <span
              data-testid="grounding-chip-sources"
              className="rounded-md border border-white/[0.1] bg-white/[0.04] px-1.5 py-0.5 font-mono text-[11px] text-zinc-300"
            >
              {pluralize(sourceCount, "source")}
            </span>
          )}
        </span>

        <span className="inline-flex shrink-0 items-center gap-1 text-[11px] text-zinc-400">
          <span>{expanded ? "Hide details" : "How it reasoned"}</span>
          <svg
            aria-hidden="true"
            viewBox="0 0 20 20"
            fill="currentColor"
            className={`h-3.5 w-3.5 transition-transform ${
              expanded ? "rotate-180" : ""
            }`}
          >
            <path
              fillRule="evenodd"
              d="M5.23 7.21a.75.75 0 0 1 1.06.02L10 11.168l3.71-3.938a.75.75 0 1 1 1.08 1.04l-4.25 4.5a.75.75 0 0 1-1.08 0l-4.25-4.5a.75.75 0 0 1 .02-1.06Z"
              clipRule="evenodd"
            />
          </svg>
        </span>
      </button>

      {expanded && (
        <section
          id={panelId}
          aria-labelledby={triggerId}
          data-testid="knowledge-grounding-panel"
          className="nexa-fade-in nexa-panel mt-1.5 space-y-2.5 rounded-xl p-3.5 text-xs text-zinc-200"
        >
          {/* Human summary & epistemic distinction banner */}
          <div
            data-testid="grounding-human-summary"
            className="rounded-lg border border-cyan-400/20 bg-cyan-400/[0.06] px-3 py-2 text-[11px] leading-relaxed text-slate-200"
          >
            {hasAnyEvidence ? (
              <span>
                Retrieved{" "}
                <strong className="font-semibold text-cyan-200">
                  {pluralize(counts.verified_facts, "verified stored fact")}
                </strong>
                {counts.unverified_facts > 0
                  ? `, ${pluralize(counts.unverified_facts, "unverified stored fact")}`
                  : ""}
                {counts.derived_facts > 0
                  ? `, inferred ${pluralize(counts.derived_facts, "conclusion")} via rules`
                  : ""}
                {classification && classification.hasActivatedRules
                  ? ` (${pluralize(classification.activatedRules.length, "rule")} fired)`
                  : ""}
                {counts.emitted_flags > 0
                  ? `, raised ${pluralize(counts.emitted_flags, "flag")}`
                  : ""}
                {sourceCount > 0
                  ? `, backed by ${pluralize(sourceCount, "knowledge source")}`
                  : ""}
                .
              </span>
            ) : (
              <span>
                Insufficient evidence: checked the Knowledge Base and active rules,
                and found no directly matching structured facts for this question.
              </span>
            )}
            <p
              data-testid="grounding-epistemic-distinction"
              className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-slate-400/15 pt-1.5 text-[10px] text-slate-400"
            >
              <span className="inline-flex items-center gap-1">
                <span className="h-1.5 w-1.5 rounded-full bg-cyan-400" />
                Stored facts = retrieved verbatim from KB
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="h-1.5 w-1.5 rounded-full bg-purple-400" />
                Inferred = derived deterministically by rules (not verified KB facts)
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="h-1.5 w-1.5 rounded-full bg-slate-400" />
                Answer text = synthesized by LLM from grounded context
              </span>
            </p>
          </div>

          {resolving && (
            <div
              role="status"
              aria-live="polite"
              data-testid="grounding-resolving-status"
              className="flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-2 text-[11px] text-slate-300"
            >
              <span
                aria-hidden="true"
                className="h-2 w-2 animate-pulse rounded-full bg-cyan-400"
              />
              Resolving knowledge evidence details...
            </div>
          )}

          {resolved?.hasTransientErrors && !resolving && (
            <div
              role="status"
              data-testid="grounding-resolution-retry-banner"
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200"
            >
              <span>Some evidence details could not be loaded right now.</span>
              <button
                type="button"
                onClick={() => void triggerResolution()}
                className="rounded border border-amber-400/40 bg-amber-500/15 px-2 py-0.5 font-medium text-amber-100 transition hover:bg-amber-500/25 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/70"
              >
                Retry resolution
              </button>
            </div>
          )}

          {/* Section D surfaced prominently inside collapsible section when conflicts, limitations, or empty evidence occur */}
          {(counts.conflicts > 0 ||
            badge.isIncomplete ||
            !hasAnyEvidence ||
            !grounding.semantic_available) && (
            <CollapsibleEvidenceSection
              sectionId={`${panelId}-conflicts`}
              testId="evidence-section-conflicts-limitations"
              title="Conflicts & Limitations"
              subtitle="Disputes, missing evidence & retrieval bounds"
              countBadge={
                counts.conflicts > 0
                  ? pluralize(counts.conflicts, "conflict")
                  : badge.isIncomplete
                    ? "Incomplete"
                    : !hasAnyEvidence
                      ? "No KB match"
                      : "Notice"
              }
              accentClass="text-amber-200"
              open={openSections.conflicts_limitations}
              highlighted={focusedSection === "conflicts_limitations"}
              onToggle={() => toggleSection("conflicts_limitations")}
            >
              {counts.conflicts > 0 && (
                <div
                  role="note"
                  data-testid="grounding-conflicts-alert"
                  className="rounded-lg border border-amber-500/35 bg-amber-500/10 p-2.5 text-amber-100"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold text-amber-200">
                      Unresolved knowledge conflicts detected
                    </span>
                    <span className="font-mono text-[11px] text-amber-300">
                      {pluralize(counts.conflicts, "conflict")}
                    </span>
                  </div>
                  <p className="mt-1 text-[10px] text-amber-200/80">
                    Conflicting facts remain preserved below — NEXA-AI does not
                    silently pick one disputed claim as authoritative.
                  </p>
                  {grounding.conflicts && grounding.conflicts.length > 0 ? (
                    <ul className="mt-2 space-y-1.5">
                      {grounding.conflicts.map((item, idx) => (
                        <li
                          key={`${item.conflict_type}-${idx}`}
                          className="rounded border border-amber-500/25 bg-slate-950/60 px-2 py-1.5 text-[11px]"
                        >
                          <span className="font-mono text-amber-300">
                            {item.conflict_type}
                          </span>
                          <span className="mx-1.5 text-slate-500">·</span>
                          <span className="text-slate-300">{item.resolution}</span>
                          {item.summary && (
                            <p className="mt-1 break-words text-slate-200">
                              {item.summary}
                            </p>
                          )}
                        </li>
                      ))}
                    </ul>
                  ) : grounding.conflict_summaries &&
                    grounding.conflict_summaries.length > 0 ? (
                    <ul
                      data-testid="grounding-conflict-summaries-list"
                      className="mt-2 space-y-1.5"
                    >
                      {grounding.conflict_summaries.map((summary, idx) => (
                        <li
                          key={`conflict-summary-${idx}`}
                          className="break-words rounded border border-amber-500/25 bg-slate-950/60 px-2 py-1.5 text-[11px] text-amber-100"
                        >
                          {summary}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-1 text-[11px] text-amber-200/80">
                      Conflicting facts or rule conclusions were recorded during
                      reasoning. Detailed conflict descriptions are not included in
                      compact metadata.
                    </p>
                  )}
                </div>
              )}

              {badge.isIncomplete && (
                <div
                  role="note"
                  data-testid="grounding-incomplete-warning"
                  className="rounded-lg border border-amber-500/35 bg-amber-500/10 p-2.5 text-amber-200"
                >
                  <div className="font-semibold text-amber-200">
                    Incomplete or truncated reasoning
                  </div>
                  <p className="mt-1 text-[11px] text-amber-100/85">
                    Deterministic reasoning or graph retrieval did not finish
                    exhaustively ({formatTerminationReason(grounding.termination_reason)}).
                    Conclusions were not exhaustively proven.
                  </p>
                  {grounding.graph_truncated && (
                    <p className="mt-1 font-mono text-[11px] text-amber-300">
                      Graph neighborhood retrieval was truncated at limit.
                    </p>
                  )}
                </div>
              )}

              {!hasAnyEvidence && (
                <p
                  data-testid="grounding-empty-notice"
                  className="rounded-lg border border-slate-700/70 bg-slate-900/60 px-3 py-2 text-[11px] text-slate-300"
                >
                  No matching structured facts, derived conclusions, or knowledge
                  sources were found for this turn. Any assistant response below is
                  unverified language-model prose unless supported by sources.
                </p>
              )}

              {!grounding.semantic_available && (
                <p className="rounded-lg border border-slate-800/80 bg-slate-900/45 px-2.5 py-1.5 text-[11px] text-slate-400">
                  Semantic retrieval status:{" "}
                  <span className="font-medium text-slate-300">
                    {formatSemanticAvailability(grounding)}
                  </span>
                  {hasAnyEvidence
                    ? " — retrieval relied on structured keyword and graph matching."
                    : "."}
                </p>
              )}
            </CollapsibleEvidenceSection>
          )}

          {hasAnyEvidence && (
            <>
              {/* Section A: Knowledge Retrieved */}
              <CollapsibleEvidenceSection
                sectionId={`${panelId}-retrieved`}
                testId="evidence-section-knowledge-retrieved"
                title="A. Knowledge Retrieved"
                subtitle="Authoritative stored facts, segments & graph links"
                countBadge={`${counts.verified_facts + counts.unverified_facts} facts · ${sourceCount} sources`}
                accentClass="text-cyan-200"
                open={openSections.knowledge_retrieved}
                highlighted={focusedSection === "knowledge_retrieved"}
                onToggle={() => toggleSection("knowledge_retrieved")}
              >
                <div className="grid grid-cols-1 gap-2 rounded-lg border border-slate-800/80 bg-slate-900/50 p-2.5 sm:grid-cols-2">
                  <div className="min-w-0">
                    <span className="text-[10px] uppercase tracking-wider text-slate-400">
                      Semantic &amp; document retrieval
                    </span>
                    <div
                      data-testid="grounding-semantic-status"
                      className="mt-0.5 break-words font-medium text-slate-200"
                    >
                      {formatSemanticAvailability(grounding)}
                      {counts.semantic_hits > 0 && (
                        <span className="ml-1.5 font-mono text-[11px] font-normal text-slate-400">
                          ({pluralize(counts.semantic_hits, "excerpt")})
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="min-w-0">
                    <span className="text-[10px] uppercase tracking-wider text-slate-400">
                      Graph &amp; entity scope
                    </span>
                    <div className="mt-0.5 text-slate-300">
                      {grounding.graph_truncated
                        ? "Graph neighborhood truncated at limit"
                        : sourceCount > 0 || grounding.fact_ids.length > 0
                          ? "Bounded entity & relationship lookup completed"
                          : "No graph links referenced"}
                    </div>
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  <div
                    data-testid="grounding-section-verified"
                    className="min-w-0 rounded-lg border border-cyan-400/25 bg-slate-900/55 p-2.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <h4 className="font-semibold text-cyan-200">
                        Verified facts
                      </h4>
                      <span className="font-mono text-[11px] text-cyan-200">
                        {counts.verified_facts}
                      </span>
                    </div>
                    {grounding.verified_facts &&
                    grounding.verified_facts.length > 0 ? (
                      <ul className="mt-2 space-y-1.5 text-[11px] text-slate-200">
                        {grounding.verified_facts.map((fact) => (
                          <li
                            key={fact.id}
                            className="break-words rounded border border-cyan-400/20 bg-slate-950/60 px-2 py-1"
                          >
                            {fact.statement}
                          </li>
                        ))}
                      </ul>
                    ) : resolvedVerifiedFacts.length > 0 ? (
                      <ul
                        data-testid="grounding-resolved-verified-list"
                        className="mt-2 space-y-1.5 text-[11px] text-slate-200"
                      >
                        {resolvedVerifiedFacts.map((fact) => (
                          <li
                            key={fact.id}
                            className="break-words rounded border border-cyan-400/20 bg-slate-950/60 px-2 py-1.5"
                          >
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span>{fact.statement}</span>
                              <span className="rounded border border-cyan-400/30 bg-cyan-400/10 px-1 py-0.5 font-mono text-[9px] uppercase text-cyan-200">
                                Stored Fact
                              </span>
                              {fact.archived && (
                                <span className="rounded border border-amber-500/30 bg-amber-500/10 px-1 py-0.5 text-[10px] text-amber-300">
                                  Archived
                                </span>
                              )}
                            </div>
                            <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono text-[10px] text-slate-400">
                              {fact.confidence !== undefined && (
                                <span>
                                  confidence {Math.round(fact.confidence * 100)}%
                                </span>
                              )}
                              {fact.sourceIds && fact.sourceIds.length > 0 && (
                                <span>
                                  {pluralize(fact.sourceIds.length, "source ref")}
                                </span>
                              )}
                            </div>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="mt-1 text-[11px] text-slate-400">
                        {counts.verified_facts > 0
                          ? grounding.fact_ids.length > 0
                            ? "Verified fact IDs are listed in Evidence & Provenance below."
                            : "Verified fact count recorded in compact metadata."
                          : "None matched."}
                      </p>
                    )}
                  </div>

                  <div
                    data-testid="grounding-section-unverified"
                    className="min-w-0 rounded-lg border border-amber-500/25 bg-slate-900/55 p-2.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <h4 className="font-semibold text-amber-200">
                        Unverified facts
                      </h4>
                      <span className="font-mono text-[11px] text-amber-200">
                        {counts.unverified_facts}
                      </span>
                    </div>
                    {grounding.unverified_facts &&
                    grounding.unverified_facts.length > 0 ? (
                      <ul className="mt-2 space-y-1.5 text-[11px] text-slate-200">
                        {grounding.unverified_facts.map((fact) => (
                          <li
                            key={fact.id}
                            className="break-words rounded border border-amber-500/20 bg-slate-950/60 px-2 py-1"
                          >
                            {fact.statement}
                          </li>
                        ))}
                      </ul>
                    ) : resolvedUnverifiedFacts.length > 0 ? (
                      <ul
                        data-testid="grounding-resolved-unverified-list"
                        className="mt-2 space-y-1.5 text-[11px] text-slate-200"
                      >
                        {resolvedUnverifiedFacts.map((fact) => (
                          <li
                            key={fact.id}
                            className="break-words rounded border border-amber-500/20 bg-slate-950/60 px-2 py-1.5"
                          >
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span>{fact.statement}</span>
                              {fact.verificationStatus && (
                                <span className="rounded border border-amber-500/30 bg-amber-500/10 px-1 py-0.5 text-[10px] text-amber-300">
                                  {fact.verificationStatus}
                                </span>
                              )}
                              {fact.archived && (
                                <span className="rounded border border-amber-500/30 bg-amber-500/10 px-1 py-0.5 text-[10px] text-amber-300">
                                  Archived
                                </span>
                              )}
                            </div>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="mt-1 text-[11px] text-slate-400">
                        {counts.unverified_facts > 0
                          ? grounding.fact_ids.length > 0
                            ? "Unverified or disputed fact IDs are listed in Evidence & Provenance below."
                            : "Unverified fact count recorded in compact metadata."
                          : "None matched."}
                      </p>
                    )}
                  </div>
                </div>
              </CollapsibleEvidenceSection>

              {/* Section B: Reasoning Process */}
              <CollapsibleEvidenceSection
                sectionId={`${panelId}-reasoning`}
                testId="evidence-section-reasoning-process"
                title="B. Reasoning Process"
                subtitle="Activated rules, derived conclusions & derivation trace"
                countBadge={
                  classification && classification.hasActivatedRules
                    ? `${classification.activatedRules.length} rules · ${counts.derived_facts} derived`
                    : `${counts.derived_facts} derived`
                }
                accentClass="text-purple-200"
                open={openSections.reasoning_process}
                highlighted={focusedSection === "reasoning_process"}
                onToggle={() => toggleSection("reasoning_process")}
              >
                <div className="rounded-lg border border-slate-800/80 bg-slate-900/50 p-2.5">
                  <dt className="text-[10px] uppercase tracking-wider text-slate-400">
                    Reasoning status
                  </dt>
                  <dd
                    data-testid="grounding-reasoning-status"
                    className="mt-0.5 break-words font-medium text-slate-200"
                  >
                    {grounding.reasoning_complete && !grounding.reasoning_truncated
                      ? "Complete"
                      : "Incomplete"}{" "}
                    <span className="font-normal text-slate-400">
                      — {formatTerminationReason(grounding.termination_reason)}
                    </span>
                  </dd>
                </div>

                {/* Cognitive Execution Plan & Capability Trace (when present) */}
                {cognitivePlan && (
                  <div
                    data-testid="evidence-cognitive-plan"
                    className="rounded-lg border border-sky-400/20 bg-sky-500/[0.04] p-2.5 text-[11px]"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-sky-200">
                        Cognitive Plan · {cognitivePlan.domain.replace(/_/g, " ")}
                      </span>
                      <span className="font-mono text-[10px] text-slate-300">
                        {cognitivePlan.subtaskCount} subtask
                        {cognitivePlan.subtaskCount === 1 ? "" : "s"} ·{" "}
                        {cognitivePlan.verified ? "verified" : "unverified"}
                      </span>
                    </div>
                    {cognitivePlan.capabilities.length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {cognitivePlan.capabilities.map((cap) => (
                          <span
                            key={cap}
                            className="rounded border border-sky-400/25 bg-sky-500/10 px-1.5 py-0.5 font-mono text-[10px] text-sky-200"
                          >
                            {cap}
                          </span>
                        ))}
                      </div>
                    )}
                    {cognitivePlan.phasesCompleted.length > 0 && (
                      <p className="mt-1.5 font-mono text-[10px] text-slate-400">
                        Lifecycle: {cognitivePlan.phasesCompleted.join(" → ")}
                      </p>
                    )}
                  </div>
                )}

                {executionTrace.length > 0 && (
                  <div
                    data-testid="evidence-execution-trace"
                    className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5 text-[11px]"
                  >
                    <div className="mb-1.5 text-[10px] font-medium uppercase tracking-wider text-slate-400">
                      Execution Pipeline Trace
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      {executionTrace.map((step, idx) => (
                        <span
                          key={`${step.stage}-${idx}`}
                          className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
                        >
                          <span className="text-cyan-300">{step.stage}</span>
                          <span className="text-slate-500">:</span>
                          <span>{step.status}</span>
                        </span>
                      ))}
                    </div>
                  </div>
                )}

                {/* Rule-firing inspector: renders ONLY rules that genuinely fired */}
                {classification && classification.hasActivatedRules && (
                  <div
                    data-testid="evidence-activated-rules"
                    className="rounded-lg border border-teal-400/25 bg-teal-500/[0.06] p-2.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="h-1.5 w-1.5 rounded-full bg-teal-400" />
                        <h4 className="font-semibold text-teal-200">
                          Rules Activated ({classification.activatedRules.length})
                        </h4>
                      </div>
                      <Link
                        href="/rules"
                        className="rounded border border-teal-400/30 bg-teal-500/10 px-2 py-0.5 text-[10px] font-medium text-teal-200 transition hover:border-teal-300/60 hover:bg-teal-500/20"
                      >
                        Inspect in Rules Studio →
                      </Link>
                    </div>
                    <p className="mt-1 text-[10px] text-slate-400">
                      Only rules that matched premise facts and produced conclusions
                      or flags on this turn are listed.
                    </p>
                    <ul className="mt-2 space-y-1.5">
                      {classification.activatedRules.map((ref) => {
                        const parsed = parseActivatedRuleRef(ref);
                        const matchingDerived = (grounding.derived_facts ?? []).filter(
                          (df) => df.rule_ref === ref
                        );
                        const matchingFlags = (grounding.emitted_flags ?? []).filter(
                          (fl) => fl.rule_ref === ref
                        );
                        return (
                          <li
                            key={ref}
                            className="rounded border border-teal-400/20 bg-slate-950/65 px-2.5 py-2 text-[11px]"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-1.5">
                              <span className="font-mono font-medium text-teal-200">
                                {parsed.slug}
                              </span>
                              {parsed.versionLabel && (
                                <span className="rounded border border-teal-400/25 bg-teal-500/10 px-1.5 py-0.5 font-mono text-[10px] text-teal-300">
                                  {parsed.versionLabel}
                                </span>
                              )}
                            </div>
                            {matchingDerived.length > 0 && (
                              <p className="mt-1 text-[10.5px] text-purple-200">
                                Derived:{" "}
                                {matchingDerived.map((d) => d.statement).join(" · ")}
                              </p>
                            )}
                            {matchingFlags.length > 0 && (
                              <p className="mt-0.5 text-[10.5px] text-amber-200">
                                Emitted:{" "}
                                {matchingFlags
                                  .map((f) => f.message ?? f.flag_code)
                                  .join(" · ")}
                              </p>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                )}

                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  <div
                    data-testid="grounding-section-derived"
                    className="min-w-0 rounded-lg border border-purple-400/25 bg-slate-900/55 p-2.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1.5">
                      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                        <h4 className="font-semibold text-purple-200">
                          Derived conclusions
                        </h4>
                        <span className="rounded border border-purple-400/35 bg-purple-500/12 px-1.5 py-0.5 text-[10px] font-medium text-purple-200">
                          Rule-inferred · Not verified
                        </span>
                      </div>
                      <span className="font-mono text-[11px] text-purple-200">
                        {counts.derived_facts}
                      </span>
                    </div>
                    {grounding.derived_facts &&
                    grounding.derived_facts.length > 0 ? (
                      <ul className="mt-2 space-y-1.5 text-[11px] text-slate-200">
                        {grounding.derived_facts.map((item, idx) => (
                          <li
                            key={`${item.rule_ref}-${idx}`}
                            className="break-words rounded border border-purple-400/20 bg-slate-950/60 px-2 py-1"
                          >
                            <span>{item.statement}</span>
                            <span className="ml-1.5 font-mono text-[10px] text-teal-300">
                              ({item.rule_ref})
                            </span>
                          </li>
                        ))}
                      </ul>
                    ) : grounding.derived_summaries &&
                      grounding.derived_summaries.length > 0 ? (
                      <ul
                        data-testid="grounding-derived-summaries-list"
                        className="mt-2 space-y-1.5 text-[11px] text-slate-200"
                      >
                        {grounding.derived_summaries.map((summary, idx) => (
                          <li
                            key={`derived-summary-${idx}`}
                            className="break-words rounded border border-purple-400/20 bg-slate-950/60 px-2 py-1"
                          >
                            {summary}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="mt-1 text-[11px] text-slate-400">
                        {counts.derived_facts > 0
                          ? "Inferred deterministically from active rules (not verified facts)."
                          : "None derived."}
                      </p>
                    )}
                    {counts.derived_facts > 0 && grounding.fact_ids.length > 0 && (
                      <p className="mt-1.5 text-[10px] text-slate-400">
                        Supporting premise fact IDs preserved in Evidence &amp;
                        Provenance ({grounding.fact_ids.length} refs).
                      </p>
                    )}
                  </div>

                  <div
                    data-testid="grounding-section-flags"
                    className="min-w-0 rounded-lg border border-amber-500/20 bg-slate-900/55 p-2.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <h4 className="font-semibold text-amber-200">
                        Emitted flags
                      </h4>
                      <span className="font-mono text-[11px] text-amber-200">
                        {counts.emitted_flags}
                      </span>
                    </div>
                    {grounding.emitted_flags &&
                    grounding.emitted_flags.length > 0 ? (
                      <ul className="mt-2 space-y-1.5 text-[11px]">
                        {grounding.emitted_flags.map((flag, idx) => (
                          <li
                            key={`${flag.flag_code}-${idx}`}
                            className="break-words rounded border border-slate-800/80 bg-slate-950/60 px-2 py-1"
                          >
                            <span className="font-mono text-amber-300">
                              {flag.flag_code}
                            </span>
                            {flag.message && (
                              <span className="ml-1.5 text-slate-300">
                                {flag.message}
                              </span>
                            )}
                          </li>
                        ))}
                      </ul>
                    ) : grounding.flag_summaries &&
                      grounding.flag_summaries.length > 0 ? (
                      <ul
                        data-testid="grounding-flag-summaries-list"
                        className="mt-2 space-y-1.5 text-[11px] text-amber-100"
                      >
                        {grounding.flag_summaries.map((summary, idx) => (
                          <li
                            key={`flag-summary-${idx}`}
                            className="break-words rounded border border-slate-800/80 bg-slate-950/60 px-2 py-1"
                          >
                            {summary}
                          </li>
                        ))}
                      </ul>
                    ) : grounding.flag_codes.length > 0 ? (
                      <div className="mt-2 flex flex-wrap gap-1">
                        {grounding.flag_codes.map((code) => (
                          <span
                            key={code}
                            className="break-all rounded border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[10px] text-amber-200"
                          >
                            {code}
                          </span>
                        ))}
                      </div>
                    ) : (
                      <p className="mt-1 text-[11px] text-slate-400">
                        None emitted.
                      </p>
                    )}
                  </div>
                </div>

                {activitySteps.length > 0 && (
                  <div
                    data-testid="grounding-activity-steps"
                    className="nexa-inset rounded-lg p-2.5"
                  >
                    <p className="font-mono text-[10px] font-semibold uppercase tracking-widest text-zinc-400">
                      Derivation &amp; execution trace
                    </p>
                    <ol className="mt-2 space-y-1.5">
                      {activitySteps.map((step) => (
                        <li
                          key={step.id}
                          className="flex items-start gap-2.5 text-[11px]"
                        >
                          <span
                            aria-hidden="true"
                            className={
                              step.outcome === "warning"
                                ? "mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400"
                                : step.outcome === "empty"
                                  ? "mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-zinc-400"
                                  : "mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-400"
                            }
                          />
                          <div className="min-w-0 flex-1">
                            <span className="font-medium text-zinc-100">
                              {step.title}:{" "}
                            </span>
                            <span className="break-words text-zinc-400">
                              {step.detail}
                            </span>
                          </div>
                        </li>
                      ))}
                    </ol>
                  </div>
                )}
              </CollapsibleEvidenceSection>

              {/* Section C: Evidence & Provenance */}
              {(grounding.rule_refs.length > 0 ||
                grounding.fact_ids.length > 0 ||
                grounding.source_ids.length > 0 ||
                (grounding.sources && grounding.sources.length > 0)) && (
                <CollapsibleEvidenceSection
                  sectionId={`${panelId}-provenance`}
                  testId="evidence-section-provenance"
                  title="C. Evidence & Provenance"
                  subtitle="Source documents, IDs & verification status"
                  countBadge={`${sourceCount} sources · ${grounding.fact_ids.length} facts`}
                  accentClass="text-slate-200"
                  open={openSections.evidence_provenance}
                  highlighted={focusedSection === "evidence_provenance"}
                  onToggle={() => toggleSection("evidence_provenance")}
                >
                  <div
                    data-testid="grounding-provenance-refs"
                    className="space-y-2 rounded-lg border border-slate-800/80 bg-slate-900/40 p-2.5"
                  >
                    {grounding.rule_refs.length > 0 && (
                      <div className="min-w-0">
                        <span className="text-[11px] text-slate-400">
                          Activated rule refs ({grounding.rule_refs.length}):
                        </span>
                        <div className="nexa-scroll mt-1 flex max-h-24 flex-wrap gap-1 overflow-y-auto">
                          {grounding.rule_refs.map((ref) => (
                            <span
                              key={ref}
                              className="break-all rounded border border-teal-400/25 bg-teal-500/10 px-1.5 py-0.5 font-mono text-[10px] text-teal-200"
                            >
                              {ref}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}

                    {grounding.sources && grounding.sources.length > 0 ? (
                      <div className="min-w-0">
                        <span className="text-[11px] text-slate-400">
                          Source documents ({grounding.sources.length}):
                        </span>
                        <ul className="nexa-scroll mt-1 max-h-32 space-y-1 overflow-y-auto text-[11px]">
                          {grounding.sources.map((src) => (
                            <li
                              key={src.id}
                              className="flex flex-wrap items-center gap-1.5 break-all rounded border border-slate-800/80 bg-slate-950/60 px-2 py-1"
                            >
                              {src.title ? (
                                <span className="text-slate-200">{src.title}</span>
                              ) : null}
                              <span className="font-mono text-[10px] text-slate-400">
                                {src.id}
                              </span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : resolvedSources.length > 0 ? (
                      <div className="min-w-0">
                        <span className="text-[11px] text-slate-400">
                          Resolved source documents ({resolvedSources.length}):
                        </span>
                        <ul
                          data-testid="grounding-resolved-sources-list"
                          className="nexa-scroll mt-1 max-h-32 space-y-1 overflow-y-auto text-[11px]"
                        >
                          {resolvedSources.map((src) => (
                            <li
                              key={src.id}
                              className="flex flex-wrap items-center gap-1.5 break-words rounded border border-slate-800/80 bg-slate-950/60 px-2 py-1"
                            >
                              <span className="font-medium text-slate-200">
                                {src.title}
                              </span>
                              {src.sourceType && (
                                <span className="rounded bg-slate-800 px-1 py-0.5 font-mono text-[10px] text-slate-400">
                                  {src.sourceType}
                                </span>
                              )}
                              {src.archived && (
                                <span className="rounded border border-amber-500/30 bg-amber-500/10 px-1 py-0.5 text-[10px] text-amber-300">
                                  Archived
                                </span>
                              )}
                              {src.uri && (
                                <a
                                  href={src.uri}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="break-all text-[10px] text-cyan-400 underline hover:text-cyan-300"
                                >
                                  Source link
                                </a>
                              )}
                              <span className="break-all font-mono text-[10px] text-slate-500">
                                {src.id}
                              </span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : grounding.source_ids.length > 0 ? (
                      <div className="min-w-0">
                        <span className="text-[11px] text-slate-400">
                          Source IDs ({grounding.source_ids.length}):
                        </span>
                        <div className="nexa-scroll mt-1 flex max-h-24 flex-wrap gap-1 overflow-y-auto">
                          {grounding.source_ids.map((id) => (
                            <span
                              key={id}
                              className="break-all rounded border border-slate-700/80 bg-slate-900/90 px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
                            >
                              {id}
                            </span>
                          ))}
                        </div>
                      </div>
                    ) : null}

                    {(unresolvedFacts.length > 0 ||
                      unresolvedSources.length > 0) && (
                      <div
                        data-testid="grounding-unresolved-references"
                        className="min-w-0 rounded border border-slate-800/80 bg-slate-950/50 p-2"
                      >
                        <span className="text-[11px] font-medium text-slate-300">
                          Unresolved or inaccessible references (
                          {unresolvedFacts.length + unresolvedSources.length}):
                        </span>
                        <ul className="nexa-scroll mt-1 max-h-24 space-y-1 overflow-y-auto text-[10px]">
                          {unresolvedFacts.map((item) => (
                            <li
                              key={`uf-${item.id}`}
                              className="flex flex-wrap items-center gap-1.5 break-all text-slate-400"
                            >
                              <span className="font-mono text-slate-300">
                                fact:{item.id}
                              </span>
                              <span>
                                —{" "}
                                {item.resolutionStatus === "unavailable"
                                  ? "Deleted or inaccessible"
                                  : item.resolutionStatus === "invalid"
                                    ? "Invalid reference"
                                    : "Temporarily unavailable"}
                              </span>
                            </li>
                          ))}
                          {unresolvedSources.map((item) => (
                            <li
                              key={`us-${item.id}`}
                              className="flex flex-wrap items-center gap-1.5 break-all text-slate-400"
                            >
                              <span className="font-mono text-slate-300">
                                source:{item.id}
                              </span>
                              <span>
                                —{" "}
                                {item.resolutionStatus === "unavailable"
                                  ? "Deleted or inaccessible"
                                  : item.resolutionStatus === "invalid"
                                    ? "Invalid reference"
                                    : "Temporarily unavailable"}
                              </span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {((resolved?.omittedFactCount ?? 0) > 0 ||
                      (resolved?.omittedSourceCount ?? 0) > 0) && (
                      <div className="space-y-1.5">
                        <p className="text-[10px] text-slate-400">
                          Resolution is bounded to {MAX_RESOLVE_SOURCE_IDS}{" "}
                          references per category (
                          {resolved?.omittedFactCount ?? 0} additional fact IDs,{" "}
                          {resolved?.omittedSourceCount ?? 0} additional source
                          IDs shown as references only).
                        </p>
                        {(resolved?.omittedSourceCount ?? 0) > 0 &&
                          resolvedSources.length > 0 && (
                            <div className="min-w-0">
                              <span className="text-[11px] text-slate-400">
                                Additional Source IDs (
                                {grounding.source_ids.slice(MAX_RESOLVE_SOURCE_IDS)
                                  .length}
                                ):
                              </span>
                              <div className="nexa-scroll mt-1 flex max-h-24 flex-wrap gap-1 overflow-y-auto">
                                {grounding.source_ids
                                  .slice(MAX_RESOLVE_SOURCE_IDS)
                                  .map((id) => (
                                    <span
                                      key={`omitted-src-${id}`}
                                      className="break-all rounded border border-slate-700/80 bg-slate-900/90 px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
                                    >
                                      {id}
                                    </span>
                                  ))}
                              </div>
                            </div>
                          )}
                      </div>
                    )}

                    {grounding.fact_ids.length > 0 && (
                      <div className="min-w-0">
                        <span className="text-[11px] text-slate-400">
                          Supporting Fact IDs ({grounding.fact_ids.length}):
                        </span>
                        <div className="nexa-scroll mt-1 flex max-h-24 flex-wrap gap-1 overflow-y-auto">
                          {grounding.fact_ids.map((id) => (
                            <span
                              key={id}
                              className="break-all rounded border border-slate-700/80 bg-slate-900/90 px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
                            >
                              {id}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                </CollapsibleEvidenceSection>
              )}
            </>
          )}
        </section>
      )}
    </div>
  );
}
