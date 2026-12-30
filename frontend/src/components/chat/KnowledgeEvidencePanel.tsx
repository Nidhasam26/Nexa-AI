"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  buildGenuineActivitySteps,
  extractCognitivePlan,
  extractExecutionTrace,
  extractKnowledgeGrounding,
  extractMemoryUsage,
  formatFriendlyIntentLabel,
  formatFriendlyToolName,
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
  IntentRouteSummary,
  ToolExecutionSummaryItem,
  VerificationSummary,
} from "@/types/grounding";

interface KnowledgeEvidencePanelProps {
  message: Message;
  toolExecutions?: readonly ToolExecutionSummaryItem[];
  intentRoute?: IntentRouteSummary | null;
  verificationSummary?: VerificationSummary | null;
  expandSignal?: {
    seq: number;
    open: boolean;
    focusSection?: EvidenceSectionKey;
  };
}

function ReasoningSectionCard({
  sectionId,
  title,
  subtitle,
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
      className={`rounded-xl border transition-colors ${
        highlighted
          ? "border-[var(--nexa-border-accent)] bg-[var(--nexa-accent-soft)]"
          : "border-[var(--nexa-border)] bg-[var(--nexa-inset)]"
      }`}
    >
      <button
        type="button"
        aria-expanded={open}
        aria-controls={sectionId}
        onClick={onToggle}
        className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left transition hover:bg-[var(--nexa-surface-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--nexa-accent)]"
      >
        <span className="min-w-0">
          <span className={`font-semibold ${accentClass}`}>{title}</span>
          <span className="ml-2 text-[10.5px] text-[var(--nexa-text-muted)]">
            {subtitle}
          </span>
        </span>
        <svg
          aria-hidden="true"
          viewBox="0 0 20 20"
          fill="currentColor"
          className={`h-3.5 w-3.5 shrink-0 text-[var(--nexa-text-muted)] transition-transform duration-150 ${
            open ? "rotate-180" : ""
          }`}
        >
          <path
            fillRule="evenodd"
            d="M5.23 7.21a.75.75 0 0 1 1.06.02L10 11.168l3.71-3.938a.75.75 0 1 1 1.08 1.04l-4.25 4.5a.75.75 0 0 1-1.08 0l-4.25-4.5a.75.75 0 0 1 .02-1.06Z"
            clipRule="evenodd"
          />
        </svg>
      </button>
      {open && (
        <div
          id={sectionId}
          className="nexa-fade-in space-y-2.5 border-t border-[var(--nexa-border)] p-3"
        >
          {children}
        </div>
      )}
    </div>
  );
}

function pluralize(count: number, singular: string, plural?: string): string {
  return `${count} ${count === 1 ? singular : (plural ?? `${singular}s`)}`;
}

function mapFocusSection(
  key: EvidenceSectionKey
):
  | "knowledge_used"
  | "reasoning_process"
  | "supporting_evidence"
  | "unverified_information"
  | "conflicts_limitations" {
  switch (key) {
    case "knowledge_retrieved":
    case "knowledge_used":
      return "knowledge_used";
    case "reasoning_process":
      return "reasoning_process";
    case "evidence_provenance":
    case "supporting_evidence":
      return "supporting_evidence";
    case "unverified_information":
      return "unverified_information";
    case "conflicts_limitations":
      return "conflicts_limitations";
  }
}

export function KnowledgeEvidencePanel({
  message,
  toolExecutions = [],
  intentRoute = null,
  verificationSummary = null,
  expandSignal,
}: KnowledgeEvidencePanelProps) {
  const [expanded, setExpanded] = useState(false);
  const [openSections, setOpenSections] = useState<{
    knowledge_used: boolean;
    reasoning_process: boolean;
    supporting_evidence: boolean;
    unverified_information: boolean;
    conflicts_limitations: boolean;
  }>({
    knowledge_used: true,
    reasoning_process: true,
    supporting_evidence: true,
    unverified_information: true,
    conflicts_limitations: true,
  });
  const [focusedSection, setFocusedSection] = useState<string | null>(null);
  const [resolving, setResolving] = useState(false);
  const [resolved, setResolved] = useState<ResolvedEvidenceBundle | null>(null);
  const resolveSeqRef = useRef(0);
  const autoAttemptedMessageIdRef = useRef<string | null>(null);
  const lastExpandSeqRef = useRef<number>(0);

  const grounding = useMemo(
    () => extractKnowledgeGrounding(message),
    [message]
  );
  const memoryUsage = useMemo(
    () => extractMemoryUsage(message),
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
    if (
      !expandSignal ||
      expandSignal.seq === 0 ||
      expandSignal.seq === lastExpandSeqRef.current
    ) {
      return;
    }
    lastExpandSeqRef.current = expandSignal.seq;
    setExpanded(expandSignal.open);
    if (expandSignal.focusSection) {
      const target = mapFocusSection(expandSignal.focusSection);
      setFocusedSection(target);
      setOpenSections((prev) => ({ ...prev, [target]: true }));
    }
  }, [expandSignal]);

  const toggleSection = (
    key:
      | "knowledge_used"
      | "reasoning_process"
      | "supporting_evidence"
      | "unverified_information"
      | "conflicts_limitations"
  ) => {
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
  const { counts } = grounding;
  const sourceCount =
    grounding.sources?.length ?? grounding.source_ids.length;

  const verifiedCount = Math.max(
    counts.verified_facts,
    grounding.verified_facts?.length ?? 0,
    resolvedVerifiedFacts.length
  );
  const unverifiedCount = Math.max(
    counts.unverified_facts,
    grounding.unverified_facts?.length ?? 0,
    resolvedUnverifiedFacts.length
  );
  const conflictCount = Math.max(
    counts.conflicts,
    grounding.conflicts?.length ?? 0,
    grounding.conflict_summaries?.length ?? 0
  );

  const hasVerifiedFacts = verifiedCount > 0;
  const hasUnverifiedFacts = unverifiedCount > 0;
  const hasConflicts = conflictCount > 0;
  const hasDerivedConclusions =
    counts.derived_facts > 0 ||
    (grounding.derived_facts?.length ?? 0) > 0 ||
    (grounding.derived_summaries?.length ?? 0) > 0;

  const hasAnyEvidence =
    hasVerifiedFacts ||
    hasUnverifiedFacts ||
    hasDerivedConclusions ||
    counts.emitted_flags > 0 ||
    hasConflicts ||
    counts.semantic_hits > 0 ||
    grounding.fact_ids.length > 0 ||
    grounding.source_ids.length > 0 ||
    grounding.rule_refs.length > 0 ||
    grounding.flag_codes.length > 0 ||
    (grounding.emitted_flags?.length ?? 0) > 0 ||
    (grounding.sources?.length ?? 0) > 0;

  // Determine exact visibility for each of the 5 sections (hide empty sections cleanly)
  const showSectionKnowledgeUsed =
    hasVerifiedFacts ||
    hasUnverifiedFacts ||
    counts.semantic_hits > 0 ||
    Boolean(memoryUsage);

  const showSectionReasoningProcess =
    hasDerivedConclusions ||
    (classification?.hasActivatedRules ?? false) ||
    counts.emitted_flags > 0 ||
    grounding.flag_codes.length > 0 ||
    toolExecutions.length > 0 ||
    activitySteps.length > 0 ||
    Boolean(cognitivePlan) ||
    executionTrace.length > 0 ||
    Boolean(intentRoute) ||
    !hasAnyEvidence;

  const hasProvenanceRefs =
    Boolean(verificationSummary) ||
    grounding.rule_refs.length > 0 ||
    sourceCount > 0 ||
    resolvedSources.length > 0 ||
    grounding.source_ids.length > 0 ||
    unresolvedFacts.length > 0 ||
    unresolvedSources.length > 0 ||
    (resolved?.omittedFactCount ?? 0) > 0 ||
    (resolved?.omittedSourceCount ?? 0) > 0 ||
    grounding.fact_ids.length > 0;

  const showSectionSupportingEvidence =
    hasDerivedConclusions || hasProvenanceRefs;

  const showSectionUnverified =
    hasUnverifiedFacts ||
    hasDerivedConclusions ||
    (counts.semantic_hits > 0 && !hasVerifiedFacts);

  const showSectionConflictsLimitations =
    hasConflicts ||
    badge.isIncomplete ||
    !hasAnyEvidence ||
    !grounding.semantic_available;

  return (
    <div data-testid="knowledge-grounding-container" className="mt-1.5 min-w-0">
      <button
        type="button"
        id={triggerId}
        aria-expanded={expanded}
        aria-controls={panelId}
        data-testid="knowledge-grounding-toggle"
        onClick={() => setExpanded((prev) => !prev)}
        className="inline-flex items-center gap-1.5 rounded-lg border border-transparent px-2 py-1 text-xs font-medium text-[var(--nexa-text-muted)] transition hover:border-[var(--nexa-border-accent)] hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-accent-text)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--nexa-accent)]"
      >
        <svg
          aria-hidden="true"
          viewBox="0 0 20 20"
          fill="none"
          stroke="currentColor"
          strokeWidth={1.6}
          className="h-3.5 w-3.5 shrink-0 text-[var(--nexa-accent)]"
        >
          <circle cx="10" cy="10" r="7.5" />
          <path strokeLinecap="round" d="M10 9v4" />
          <circle cx="10" cy="6.25" r="0.75" fill="currentColor" stroke="none" />
        </svg>
        <span>{expanded ? "Hide reasoning" : "View reasoning"}</span>
        <svg
          aria-hidden="true"
          viewBox="0 0 20 20"
          fill="currentColor"
          className={`h-3.5 w-3.5 shrink-0 opacity-75 transition-transform duration-150 ${
            expanded ? "rotate-180" : ""
          }`}
        >
          <path
            fillRule="evenodd"
            d="M5.23 7.21a.75.75 0 0 1 1.06.02L10 11.168l3.71-3.938a.75.75 0 1 1 1.08 1.04l-4.25 4.5a.75.75 0 0 1-1.08 0l-4.25-4.5a.75.75 0 0 1 .02-1.06Z"
            clipRule="evenodd"
          />
        </svg>
      </button>

      {expanded && (
        <section
          id={panelId}
          aria-labelledby={triggerId}
          data-testid="knowledge-grounding-panel"
          className="nexa-fade-in mt-2 space-y-2.5 rounded-2xl border border-[var(--nexa-border)] bg-[var(--nexa-surface)] p-3.5 text-xs text-[var(--nexa-text)] shadow-[var(--nexa-panel-shadow)] sm:p-4"
        >
          {resolving && (
            <div
              role="status"
              aria-live="polite"
              data-testid="grounding-resolving-status"
              className="flex items-center gap-2 rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-3 py-2 text-[11px] text-[var(--nexa-text-secondary)]"
            >
              <span
                aria-hidden="true"
                className="h-2 w-2 animate-pulse rounded-full bg-[var(--nexa-accent)]"
              />
              Loading supporting knowledge details...
            </div>
          )}

          {resolved?.hasTransientErrors && !resolving && (
            <div
              role="status"
              data-testid="grounding-resolution-retry-banner"
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-50 px-3 py-2 text-[11px] text-amber-800 dark:bg-amber-500/10 dark:text-amber-200"
            >
              <span>Some evidence details could not be loaded right now.</span>
              <button
                type="button"
                onClick={() => void triggerResolution()}
                className="rounded border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 font-medium text-amber-900 transition hover:bg-amber-500/25 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--nexa-accent)] dark:text-amber-100"
              >
                Retry resolution
              </button>
            </div>
          )}

          {/* A. Knowledge Used */}
          {showSectionKnowledgeUsed && (
            <ReasoningSectionCard
              sectionId={`${panelId}-knowledge-used`}
              testId="evidence-section-knowledge-used"
              title="A. Knowledge Used"
              subtitle="Stored facts and retrieved knowledge context"
              accentClass="text-sky-700 dark:text-cyan-200"
              open={openSections.knowledge_used}
              highlighted={focusedSection === "knowledge_used"}
              onToggle={() => toggleSection("knowledge_used")}
            >
              {(hasVerifiedFacts || resolvedVerifiedFacts.length > 0) && (
                <div
                  data-testid="grounding-section-verified"
                  className="min-w-0 rounded-lg border border-sky-500/25 bg-[var(--nexa-surface)] p-2.5 dark:border-cyan-400/25"
                >
                  <div className="flex items-center justify-between gap-2">
                    <h4 className="font-semibold text-sky-800 dark:text-cyan-200">
                      Verified stored knowledge
                    </h4>
                    <span className="rounded border border-sky-500/25 bg-sky-500/10 px-1.5 py-0.5 font-mono text-[10px] text-sky-800 dark:border-cyan-400/25 dark:text-cyan-200">
                      {verifiedCount}
                    </span>
                  </div>
                  {grounding.verified_facts &&
                  grounding.verified_facts.length > 0 ? (
                    <ul className="mt-2 space-y-1.5 text-[11px] text-[var(--nexa-text)]">
                      {grounding.verified_facts.map((fact) => (
                        <li
                          key={fact.id}
                          className="break-words rounded border border-sky-500/20 bg-[var(--nexa-inset)] px-2.5 py-1.5 dark:border-cyan-400/20"
                        >
                          {fact.statement}
                        </li>
                      ))}
                    </ul>
                  ) : resolvedVerifiedFacts.length > 0 ? (
                    <ul
                      data-testid="grounding-resolved-verified-list"
                      className="mt-2 space-y-1.5 text-[11px] text-[var(--nexa-text)]"
                    >
                      {resolvedVerifiedFacts.map((fact) => (
                        <li
                          key={fact.id}
                          className="break-words rounded border border-sky-500/20 bg-[var(--nexa-inset)] px-2.5 py-1.5 dark:border-cyan-400/20"
                        >
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span>{fact.statement}</span>
                            <span className="rounded border border-sky-500/30 bg-sky-500/10 px-1 py-0.5 font-mono text-[9px] uppercase text-sky-800 dark:border-cyan-400/30 dark:text-cyan-200">
                              Verified fact
                            </span>
                            {fact.archived && (
                              <span className="rounded border border-amber-500/30 bg-amber-500/10 px-1 py-0.5 text-[10px] text-amber-800 dark:text-amber-300">
                                Archived
                              </span>
                            )}
                          </div>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-1.5 text-[11px] text-[var(--nexa-text-muted)]">
                      Retrieved {pluralize(verifiedCount, "verified stored fact")}.
                    </p>
                  )}
                </div>
              )}

              {(hasUnverifiedFacts || resolvedUnverifiedFacts.length > 0) &&
                !hasVerifiedFacts && (
                  <p className="text-[11px] text-[var(--nexa-text-secondary)]">
                    Retrieved {pluralize(unverifiedCount, "unverified stored entry", "unverified stored entries")} —
                    detailed under{" "}
                    <span className="font-medium text-amber-700 dark:text-amber-300">
                      Unverified Information
                    </span>{" "}
                    below.
                  </p>
                )}

              {counts.semantic_hits > 0 && (
                <div className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] p-2.5 text-[11px]">
                  <span className="font-medium text-[var(--nexa-text-heading)]">
                    Semantic &amp; document retrieval:
                  </span>{" "}
                  <span
                    data-testid="grounding-semantic-status"
                    className="text-[var(--nexa-text-secondary)]"
                  >
                    {pluralize(counts.semantic_hits, "relevant document excerpt")} matched
                  </span>
                </div>
              )}

              {memoryUsage && (
                <div
                  data-testid="grounding-memory-used"
                  className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] p-2.5 text-[11px]"
                >
                  <span className="font-medium text-[var(--nexa-text-heading)]">
                    Persistent memory applied:
                  </span>{" "}
                  <span className="text-[var(--nexa-text-secondary)]">
                    {pluralize(memoryUsage.count, "saved preference or memory")}
                    {memoryUsage.keys.length > 0
                      ? ` (${memoryUsage.keys.join(", ")})`
                      : ""}
                    {memoryUsage.truncated ? " (truncated)" : ""}
                  </span>
                </div>
              )}
            </ReasoningSectionCard>
          )}

          {/* B. Reasoning Process */}
          {showSectionReasoningProcess && (
            <ReasoningSectionCard
              sectionId={`${panelId}-reasoning-process`}
              testId="evidence-section-reasoning-process"
              title="B. Reasoning Process"
              subtitle="How NEXA-AI evaluated rules, tools, and steps"
              accentClass="text-purple-700 dark:text-purple-200"
              open={openSections.reasoning_process}
              highlighted={focusedSection === "reasoning_process"}
              onToggle={() => toggleSection("reasoning_process")}
            >
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {intentRoute && (
                  <div className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] p-2.5">
                    <span className="text-[10px] uppercase tracking-wider text-[var(--nexa-text-muted)]">
                      Query approach
                    </span>
                    <div className="mt-0.5 font-medium text-[var(--nexa-text)]">
                      {formatFriendlyIntentLabel(intentRoute.intent)}
                    </div>
                  </div>
                )}
                <div className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] p-2.5">
                  <span className="text-[10px] uppercase tracking-wider text-[var(--nexa-text-muted)]">
                    Reasoning outcome
                  </span>
                  <div
                    data-testid="grounding-reasoning-status"
                    className="mt-0.5 break-words font-medium text-[var(--nexa-text)]"
                  >
                    {grounding.reasoning_complete && !grounding.reasoning_truncated
                      ? "Complete"
                      : "Incomplete"}{" "}
                    <span className="font-normal text-[var(--nexa-text-muted)]">
                      — {formatTerminationReason(grounding.termination_reason)}
                    </span>
                  </div>
                  <p className="mt-1 text-[10.5px] text-[var(--nexa-text-secondary)]">
                    {hasDerivedConclusions
                      ? "Deterministic rule conclusion derived from evaluated premises."
                      : "No deterministic rule conclusion derived."}
                  </p>
                </div>
              </div>

              {!hasDerivedConclusions &&
                !(classification?.hasActivatedRules ?? false) &&
                !hasAnyEvidence && (
                  <p
                    data-testid="grounding-no-deterministic-notice"
                    className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] px-2.5 py-2 text-[11px] text-[var(--nexa-text-secondary)]"
                  >
                    Generated conversationally without deterministic Knowledge Base rule
                    deductions — no reasoning steps are fabricated.
                  </p>
                )}

              {classification && classification.hasActivatedRules && (
                <div
                  data-testid="evidence-activated-rules"
                  className="rounded-lg border border-teal-500/25 bg-teal-500/[0.06] p-2.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h4 className="font-semibold text-teal-800 dark:text-teal-200">
                      Activated Deterministic Rules (
                      {classification.activatedRules.length})
                    </h4>
                    <Link
                      href="/rules"
                      className="rounded border border-teal-500/30 bg-teal-500/10 px-2 py-0.5 text-[10px] font-medium text-teal-800 transition hover:bg-teal-500/20 dark:text-teal-200"
                    >
                      Inspect in Rules Studio →
                    </Link>
                  </div>
                  <ul className="mt-2 space-y-1.5">
                    {classification.activatedRules.map((ref) => {
                      const parsed = parseActivatedRuleRef(ref);
                      const matchingDerived = (
                        grounding.derived_facts ?? []
                      ).filter((df) => df.rule_ref === ref);
                      const matchingFlags = (
                        grounding.emitted_flags ?? []
                      ).filter((fl) => fl.rule_ref === ref);
                      return (
                        <li
                          key={ref}
                          className="rounded border border-teal-500/20 bg-[var(--nexa-surface)] px-2.5 py-2 text-[11px]"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-1.5">
                            <span className="font-mono font-medium text-teal-800 dark:text-teal-200">
                              {parsed.slug}
                            </span>
                            {parsed.versionLabel && (
                              <span className="rounded border border-teal-500/25 bg-teal-500/10 px-1.5 py-0.5 font-mono text-[10px] text-teal-700 dark:text-teal-300">
                                {parsed.versionLabel}
                              </span>
                            )}
                          </div>
                          {matchingDerived.length > 0 && (
                            <p className="mt-1 text-[10.5px] text-purple-800 dark:text-purple-200">
                              Concluded:{" "}
                              {matchingDerived.map((d) => d.statement).join(" · ")}
                            </p>
                          )}
                          {matchingFlags.length > 0 && (
                            <p className="mt-0.5 text-[10.5px] text-amber-800 dark:text-amber-200">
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

              {(counts.emitted_flags > 0 ||
                grounding.flag_codes.length > 0 ||
                (grounding.emitted_flags?.length ?? 0) > 0 ||
                (grounding.flag_summaries?.length ?? 0) > 0) && (
                <div
                  data-testid="grounding-section-flags"
                  className="rounded-lg border border-amber-500/25 bg-[var(--nexa-surface)] p-2.5"
                >
                  <h4 className="font-semibold text-amber-800 dark:text-amber-200">
                    Rule notifications ({counts.emitted_flags || grounding.flag_codes.length})
                  </h4>
                  {grounding.emitted_flags &&
                  grounding.emitted_flags.length > 0 ? (
                    <ul className="mt-1.5 space-y-1 text-[11px]">
                      {grounding.emitted_flags.map((flag, idx) => (
                        <li
                          key={`${flag.flag_code}-${idx}`}
                          className="rounded border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-2 py-1"
                        >
                          <span className="font-mono text-amber-700 dark:text-amber-300">
                            {flag.flag_code}
                          </span>
                          {flag.message && (
                            <span className="ml-1.5 text-[var(--nexa-text-secondary)]">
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
                      className="mt-1.5 space-y-1 text-[11px] text-amber-900 dark:text-amber-100"
                    >
                      {grounding.flag_summaries.map((summary, idx) => (
                        <li
                          key={`flag-summary-${idx}`}
                          className="rounded border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-2 py-1"
                        >
                          {summary}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <div className="mt-1.5 flex flex-wrap gap-1">
                      {grounding.flag_codes.map((code) => (
                        <span
                          key={code}
                          className="rounded border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[10px] text-amber-800 dark:text-amber-200"
                        >
                          {code}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {toolExecutions.length > 0 && (
                <div
                  data-testid="reasoning-tools-used"
                  className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] p-2.5 text-[11px]"
                >
                  <p className="font-medium text-[var(--nexa-text-heading)]">
                    Authorized knowledge actions executed
                  </p>
                  <ul className="mt-1.5 space-y-1">
                    {toolExecutions.map((item, idx) => (
                      <li
                        key={`${item.tool}-${idx}`}
                        className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-2.5 py-1"
                      >
                        <span className="text-[var(--nexa-text)]">
                          {formatFriendlyToolName(item.tool)}
                        </span>
                        <span
                          className={`font-mono text-[10px] ${
                            item.status === "succeeded"
                              ? "text-emerald-700 dark:text-emerald-300"
                              : "text-amber-700 dark:text-amber-300"
                          }`}
                        >
                          {item.status}
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {cognitivePlan && (
                <div
                  data-testid="evidence-cognitive-plan"
                  className="rounded-lg border border-sky-500/20 bg-sky-500/[0.06] p-2.5 text-[11px]"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold text-sky-800 dark:text-sky-200">
                      Reasoning plan · {cognitivePlan.domain.replace(/_/g, " ")}
                    </span>
                    <span className="font-mono text-[10px] text-[var(--nexa-text-secondary)]">
                      {pluralize(cognitivePlan.subtaskCount, "step")}
                    </span>
                  </div>
                  {cognitivePlan.phasesCompleted.length > 0 && (
                    <p className="mt-1 font-mono text-[10px] text-[var(--nexa-text-muted)]">
                      Stages: {cognitivePlan.phasesCompleted.join(" → ")}
                    </p>
                  )}
                </div>
              )}

              {activitySteps.length > 0 && (
                <div
                  data-testid="grounding-activity-steps"
                  className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] p-2.5"
                >
                  <p className="font-mono text-[10px] font-semibold uppercase tracking-wider text-[var(--nexa-text-muted)]">
                    Reasoning trace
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
                              ? "mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500 dark:bg-amber-400"
                              : step.outcome === "empty"
                                ? "mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-slate-400"
                                : "mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-500 dark:bg-emerald-400"
                          }
                        />
                        <div className="min-w-0 flex-1">
                          <span className="font-medium text-[var(--nexa-text-heading)]">
                            {step.title}:{" "}
                          </span>
                          <span className="break-words text-[var(--nexa-text-muted)]">
                            {step.detail}
                          </span>
                        </div>
                      </li>
                    ))}
                  </ol>
                </div>
              )}

              {executionTrace.length > 0 && (
                <div
                  data-testid="evidence-execution-trace"
                  className="flex flex-wrap items-center gap-1.5 rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] p-2.5 text-[10px]"
                >
                  {executionTrace.map((step, idx) => (
                    <span
                      key={`${step.stage}-${idx}`}
                      className="inline-flex items-center gap-1 rounded border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-1.5 py-0.5 font-mono text-[var(--nexa-text-secondary)]"
                    >
                      <span className="text-[var(--nexa-accent-text)]">
                        {step.stage}
                      </span>
                      <span className="text-[var(--nexa-text-muted)]">:</span>
                      <span>{step.status}</span>
                    </span>
                  ))}
                </div>
              )}
            </ReasoningSectionCard>
          )}

          {/* C. Supporting Evidence */}
          {showSectionSupportingEvidence && (
            <ReasoningSectionCard
              sectionId={`${panelId}-supporting-evidence`}
              testId="evidence-section-supporting-evidence"
              title="C. Supporting Evidence"
              subtitle="Derived conclusions, sources & provenance"
              accentClass="text-[var(--nexa-text-heading)]"
              open={openSections.supporting_evidence}
              highlighted={focusedSection === "supporting_evidence"}
              onToggle={() => toggleSection("supporting_evidence")}
            >
              {hasDerivedConclusions && (
                <div
                  data-testid="grounding-section-derived"
                  className="min-w-0 rounded-lg border border-purple-500/25 bg-[var(--nexa-surface)] p-2.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <h4 className="font-semibold text-purple-800 dark:text-purple-200">
                      Rule-derived conclusions
                    </h4>
                    <span className="rounded border border-purple-500/30 bg-purple-500/10 px-1.5 py-0.5 text-[10px] font-medium text-purple-800 dark:text-purple-200">
                      Rule-inferred · Provisional
                    </span>
                  </div>
                  {grounding.derived_facts &&
                  grounding.derived_facts.length > 0 ? (
                    <ul className="mt-2 space-y-1.5 text-[11px] text-[var(--nexa-text)]">
                      {grounding.derived_facts.map((item, idx) => (
                        <li
                          key={`${item.rule_ref}-${idx}`}
                          className="break-words rounded border border-purple-500/20 bg-[var(--nexa-inset)] px-2.5 py-1.5"
                        >
                          <span>{item.statement}</span>
                          <span className="ml-1.5 font-mono text-[10px] text-teal-700 dark:text-teal-300">
                            ({item.rule_ref})
                          </span>
                        </li>
                      ))}
                    </ul>
                  ) : grounding.derived_summaries &&
                    grounding.derived_summaries.length > 0 ? (
                    <ul
                      data-testid="grounding-derived-summaries-list"
                      className="mt-2 space-y-1.5 text-[11px] text-[var(--nexa-text)]"
                    >
                      {grounding.derived_summaries.map((summary, idx) => (
                        <li
                          key={`derived-summary-${idx}`}
                          className="break-words rounded border border-purple-500/20 bg-[var(--nexa-inset)] px-2.5 py-1.5"
                        >
                          {summary}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-1.5 text-[11px] text-[var(--nexa-text-muted)]">
                      Inferred deterministically via active knowledge rules.
                    </p>
                  )}
                </div>
              )}

              {hasProvenanceRefs && (
                <div
                  data-testid="grounding-provenance-refs"
                  className="space-y-2 rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] p-2.5"
                >
                {verificationSummary && (
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                    <span className="text-[var(--nexa-text-muted)]">
                      Response consistency check:
                    </span>
                    <span
                      data-testid="reasoning-verification-status"
                      className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                        verificationSummary.passed
                          ? "border-emerald-500/25 bg-emerald-500/10 text-emerald-800 dark:text-emerald-200"
                          : "border-amber-500/35 bg-amber-500/10 text-amber-800 dark:text-amber-200"
                      }`}
                    >
                      {verificationSummary.corrected
                        ? "Passed (self-corrected)"
                        : verificationSummary.passed
                          ? "Passed"
                          : "Warnings present"}
                    </span>
                  </div>
                )}

                {grounding.rule_refs.length > 0 && (
                  <div className="min-w-0">
                    <span className="text-[11px] text-[var(--nexa-text-muted)]">
                      Rule provenance ({grounding.rule_refs.length}):
                    </span>
                    <div className="nexa-scroll mt-1 flex max-h-24 flex-wrap gap-1 overflow-y-auto">
                      {grounding.rule_refs.map((ref) => (
                        <span
                          key={ref}
                          className="break-all rounded border border-teal-500/25 bg-teal-500/10 px-1.5 py-0.5 font-mono text-[10px] text-teal-800 dark:text-teal-200"
                        >
                          {ref}
                        </span>
                      ))}
                    </div>
                  </div>
                )}

                {grounding.sources && grounding.sources.length > 0 ? (
                  <div className="min-w-0">
                    <span className="text-[11px] text-[var(--nexa-text-muted)]">
                      Knowledge sources ({grounding.sources.length}):
                    </span>
                    <ul className="nexa-scroll mt-1 max-h-32 space-y-1 overflow-y-auto text-[11px]">
                      {grounding.sources.map((src) => (
                        <li
                          key={src.id}
                          className="flex flex-wrap items-center gap-1.5 break-all rounded border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-2 py-1"
                        >
                          {src.title ? (
                            <span className="text-[var(--nexa-text)]">
                              {src.title}
                            </span>
                          ) : null}
                          <span className="font-mono text-[10px] text-[var(--nexa-text-muted)]">
                            {src.id}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : resolvedSources.length > 0 ? (
                  <div className="min-w-0">
                    <span className="text-[11px] text-[var(--nexa-text-muted)]">
                      Resolved sources ({resolvedSources.length}):
                    </span>
                    <ul
                      data-testid="grounding-resolved-sources-list"
                      className="nexa-scroll mt-1 max-h-32 space-y-1 overflow-y-auto text-[11px]"
                    >
                      {resolvedSources.map((src) => (
                        <li
                          key={src.id}
                          className="flex flex-wrap items-center gap-1.5 break-words rounded border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-2 py-1"
                        >
                          <span className="font-medium text-[var(--nexa-text-heading)]">
                            {src.title}
                          </span>
                          {src.sourceType && (
                            <span className="rounded bg-[var(--nexa-surface)] px-1 py-0.5 font-mono text-[10px] text-[var(--nexa-text-muted)]">
                              {src.sourceType}
                            </span>
                          )}
                          {src.archived && (
                            <span className="rounded border border-amber-500/30 bg-amber-500/10 px-1 py-0.5 text-[10px] text-amber-800 dark:text-amber-300">
                              Archived
                            </span>
                          )}
                          {src.uri && (
                            <a
                              href={src.uri}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="break-all text-[10px] text-[var(--nexa-accent-text)] underline hover:text-[var(--nexa-accent)]"
                            >
                              Source link
                            </a>
                          )}
                          <span className="break-all font-mono text-[10px] text-[var(--nexa-text-muted)]">
                            {src.id}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : grounding.source_ids.length > 0 ? (
                  <div className="min-w-0">
                    <span className="text-[11px] text-[var(--nexa-text-muted)]">
                      Source IDs ({grounding.source_ids.length}):
                    </span>
                    <div className="nexa-scroll mt-1 flex max-h-24 flex-wrap gap-1 overflow-y-auto">
                      {grounding.source_ids.map((id) => (
                        <span
                          key={id}
                          className="break-all rounded border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--nexa-text-secondary)]"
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
                    className="min-w-0 rounded border border-[var(--nexa-border)] bg-[var(--nexa-inset)] p-2"
                  >
                    <span className="text-[11px] font-medium text-[var(--nexa-text-secondary)]">
                      Unresolved or inaccessible references (
                      {unresolvedFacts.length + unresolvedSources.length}):
                    </span>
                    <ul className="nexa-scroll mt-1 max-h-24 space-y-1 overflow-y-auto text-[10px]">
                      {unresolvedFacts.map((item) => (
                        <li
                          key={`uf-${item.id}`}
                          className="flex flex-wrap items-center gap-1.5 break-all text-[var(--nexa-text-muted)]"
                        >
                          <span className="font-mono text-[var(--nexa-text-secondary)]">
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
                          className="flex flex-wrap items-center gap-1.5 break-all text-[var(--nexa-text-muted)]"
                        >
                          <span className="font-mono text-[var(--nexa-text-secondary)]">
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
                  <p className="text-[10px] text-[var(--nexa-text-muted)]">
                    Resolution bounded to {MAX_RESOLVE_SOURCE_IDS} references per
                    category ({resolved?.omittedFactCount ?? 0} more facts,{" "}
                    {resolved?.omittedSourceCount ?? 0} more sources as IDs).
                  </p>
                )}

                {grounding.fact_ids.length > 0 && (
                  <div className="min-w-0">
                    <span className="text-[11px] text-[var(--nexa-text-muted)]">
                      Supporting fact IDs ({grounding.fact_ids.length}):
                    </span>
                    <div className="nexa-scroll mt-1 flex max-h-24 flex-wrap gap-1 overflow-y-auto">
                      {grounding.fact_ids.map((id) => (
                        <span
                          key={id}
                          className="break-all rounded border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--nexa-text-secondary)]"
                        >
                          {id}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
                </div>
              )}
            </ReasoningSectionCard>
          )}

          {/* D. Unverified Information */}
          {showSectionUnverified && (
            <ReasoningSectionCard
              sectionId={`${panelId}-unverified-info`}
              testId="evidence-section-unverified-information"
              title="D. Unverified Information"
              subtitle="Provisional claims separated from verified facts"
              accentClass="text-amber-700 dark:text-amber-200"
              open={openSections.unverified_information}
              highlighted={focusedSection === "unverified_information"}
              onToggle={() => toggleSection("unverified_information")}
            >
              {(hasUnverifiedFacts || resolvedUnverifiedFacts.length > 0) && (
                <div
                  data-testid="grounding-section-unverified"
                  className="rounded-lg border border-amber-500/25 bg-[var(--nexa-surface)] p-2.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <h4 className="font-semibold text-amber-800 dark:text-amber-200">
                      Unverified stored records
                    </h4>
                    <span className="rounded border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[10px] text-amber-800 dark:text-amber-200">
                      {unverifiedCount}
                    </span>
                  </div>
                  {grounding.unverified_facts &&
                  grounding.unverified_facts.length > 0 ? (
                    <ul className="mt-2 space-y-1.5 text-[11px] text-[var(--nexa-text)]">
                      {grounding.unverified_facts.map((fact) => (
                        <li
                          key={fact.id}
                          className="break-words rounded border border-amber-500/20 bg-[var(--nexa-inset)] px-2.5 py-1.5"
                        >
                          {fact.statement}
                        </li>
                      ))}
                    </ul>
                  ) : resolvedUnverifiedFacts.length > 0 ? (
                    <ul
                      data-testid="grounding-resolved-unverified-list"
                      className="mt-2 space-y-1.5 text-[11px] text-[var(--nexa-text)]"
                    >
                      {resolvedUnverifiedFacts.map((fact) => (
                        <li
                          key={fact.id}
                          className="break-words rounded border border-amber-500/20 bg-[var(--nexa-inset)] px-2.5 py-1.5"
                        >
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span>{fact.statement}</span>
                            <span className="rounded border border-amber-500/30 bg-amber-500/10 px-1 py-0.5 font-mono text-[9.5px] uppercase text-amber-800 dark:text-amber-200">
                              {fact.verificationStatus ?? "unverified"}
                            </span>
                          </div>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-1.5 text-[11px] text-[var(--nexa-text-secondary)]">
                      {pluralize(counts.unverified_facts, "unverified record")} participated
                      under user-confirmed or provisional policy.
                    </p>
                  )}
                </div>
              )}

              {hasDerivedConclusions && (
                <p
                  data-testid="grounding-provisional-notice"
                  className="rounded-lg border border-amber-500/25 bg-amber-50/70 px-2.5 py-2 text-[11px] text-amber-900 dark:bg-amber-500/10 dark:text-amber-100"
                >
                  Rule-derived conclusions are deterministic inferences and remain{" "}
                  <strong className="font-semibold">provisional</strong> — they are not
                  independently verified Knowledge Base facts.
                </p>
              )}

              {counts.semantic_hits > 0 && !hasVerifiedFacts && (
                <p className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] px-2.5 py-2 text-[11px] text-[var(--nexa-text-secondary)]">
                  Document excerpts retrieved without matching verified structured facts are
                  treated as unverified supporting context.
                </p>
              )}
            </ReasoningSectionCard>
          )}

          {/* E. Conflicts & Limitations */}
          {showSectionConflictsLimitations && (
            <ReasoningSectionCard
              sectionId={`${panelId}-conflicts-limitations`}
              testId="evidence-section-conflicts-limitations"
              title="E. Conflicts & Limitations"
              subtitle="Contradictions, missing knowledge & reasoning limits"
              accentClass="text-amber-700 dark:text-amber-200"
              open={openSections.conflicts_limitations}
              highlighted={focusedSection === "conflicts_limitations"}
              onToggle={() => toggleSection("conflicts_limitations")}
            >
              {hasConflicts && (
                <div
                  role="note"
                  data-testid="grounding-conflicts-alert"
                  className="rounded-lg border border-amber-500/35 bg-amber-50 p-2.5 text-amber-900 dark:bg-amber-500/10 dark:text-amber-100"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold text-amber-800 dark:text-amber-200">
                      Unresolved knowledge conflicts detected
                    </span>
                    <span className="font-mono text-[11px] text-amber-700 dark:text-amber-300">
                      {pluralize(conflictCount, "conflict")}
                    </span>
                  </div>
                  <p className="mt-1 text-[10.5px] text-amber-800/85 dark:text-amber-200/85">
                    Conflicting facts remain preserved — NEXA-AI refuses to silently pick
                    one disputed claim over another.
                  </p>
                  {grounding.conflicts && grounding.conflicts.length > 0 ? (
                    <ul className="mt-2 space-y-1.5">
                      {grounding.conflicts.map((item, idx) => (
                        <li
                          key={`${item.conflict_type}-${idx}`}
                          className="rounded border border-amber-500/25 bg-[var(--nexa-surface)] px-2 py-1.5 text-[11px]"
                        >
                          <span className="font-mono text-amber-700 dark:text-amber-300">
                            {item.conflict_type}
                          </span>
                          <span className="mx-1.5 text-[var(--nexa-text-muted)]">
                            ·
                          </span>
                          <span className="text-[var(--nexa-text-secondary)]">
                            {item.resolution}
                          </span>
                          {item.summary && (
                            <p className="mt-1 break-words text-[var(--nexa-text)]">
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
                          className="break-words rounded border border-amber-500/25 bg-[var(--nexa-surface)] px-2 py-1.5 text-[11px] text-amber-900 dark:text-amber-100"
                        >
                          {summary}
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </div>
              )}

              {badge.isIncomplete && (
                <div
                  role="note"
                  data-testid="grounding-incomplete-warning"
                  className="rounded-lg border border-amber-500/35 bg-amber-50 p-2.5 text-amber-800 dark:bg-amber-500/10 dark:text-amber-200"
                >
                  <div className="font-semibold text-amber-800 dark:text-amber-200">
                    Incomplete or bounded reasoning
                  </div>
                  <p className="mt-1 text-[11px]">
                    Deterministic reasoning or graph traversal hit execution bounds (
                    {formatTerminationReason(grounding.termination_reason)}). Conclusions
                    were not exhaustively proven.
                  </p>
                  {grounding.graph_truncated && (
                    <p className="mt-1 font-mono text-[10.5px] text-amber-700 dark:text-amber-300">
                      Graph neighborhood lookup was truncated at limit.
                    </p>
                  )}
                </div>
              )}

              {!hasAnyEvidence && (
                <p
                  data-testid="grounding-empty-notice"
                  className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] px-3 py-2 text-[11px] text-[var(--nexa-text-secondary)]"
                >
                  No directly matching stored facts, document excerpts, or active rules
                  were found in your Knowledge Base. Missing values are never fabricated.
                </p>
              )}

              {!grounding.semantic_available && (
                <p
                  data-testid="grounding-semantic-unavailable"
                  className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] px-2.5 py-1.5 text-[11px] text-[var(--nexa-text-muted)]"
                >
                  Semantic retrieval:{" "}
                  <span
                    data-testid={
                      counts.semantic_hits === 0
                        ? "grounding-semantic-status"
                        : undefined
                    }
                    className="font-medium text-[var(--nexa-text-secondary)]"
                  >
                    {formatSemanticAvailability(grounding)}
                  </span>
                  {hasAnyEvidence
                    ? " — relied on structured keyword, rule, and graph retrieval."
                    : "."}
                </p>
              )}
            </ReasoningSectionCard>
          )}
        </section>
      )}
    </div>
  );
}
