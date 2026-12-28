"use client";

import dynamic from "next/dynamic";
import { Fragment, useState } from "react";
import { type MascotMood, NexaMascot } from "@/components/brand/NexaMascot";
import {
  extractAutonomousAcquisition,
  extractIntentRoute,
  extractKnowledgeGrounding,
  extractMemoryProposal,
  extractMemoryUsage,
  extractResearchSummary,
  extractToolExecutions,
  extractVerificationSummary,
  formatFriendlyIntentLabel,
  parseActivatedRuleRef,
  summarizeKnowledgeClassification,
} from "@/lib/groundingMetadata";
import {
  cancelAutonomousProposal,
  resolveAutonomousProposal,
  retryAutonomousProposal,
} from "@/lib/knowledgeApi";
import { createMemory } from "@/lib/memoryApi";
import type { ProposalResolutionAction } from "@/types/knowledge";
import {
  parseInlineMarkdown,
  parseMarkdownBlocks,
  tokenizeCode,
  type CodeTokenKind,
  type InlineMarkdownToken,
} from "@/lib/markdownRenderer";
import type { AgentScope } from "@/types/agent";
import type { Message, ProviderModelMeta } from "@/types/chat";
import type { EvidenceSectionKey } from "@/types/grounding";

const KnowledgeEvidencePanel = dynamic(
  () =>
    import("@/components/chat/KnowledgeEvidencePanel").then(
      (mod) => mod.KnowledgeEvidencePanel
    )
);

const CODE_TOKEN_CLASSES: Record<CodeTokenKind, string> = {
  comment: "text-slate-500 italic",
  string: "text-emerald-300",
  keyword: "text-cyan-300 font-medium",
  number: "text-amber-300",
  type: "text-sky-300",
  plain: "text-slate-200",
};

function renderInlineTokens(tokens: InlineMarkdownToken[]): React.ReactNode {
  return tokens.map((token, idx) => {
    switch (token.kind) {
      case "text":
        return <Fragment key={idx}>{token.value}</Fragment>;
      case "code":
        return (
          <code
            key={idx}
            className="rounded bg-slate-800/90 px-1.5 py-0.5 font-mono text-[0.85em] text-cyan-300"
          >
            {token.value}
          </code>
        );
      case "strong":
        return (
          <strong key={idx} className="font-semibold text-white">
            {renderInlineTokens(token.children)}
          </strong>
        );
      case "em":
        return (
          <em key={idx} className="italic text-slate-200">
            {renderInlineTokens(token.children)}
          </em>
        );
      case "strike":
        return (
          <del key={idx} className="text-slate-400 line-through">
            {renderInlineTokens(token.children)}
          </del>
        );
      case "link":
        return (
          <a
            key={idx}
            href={token.href}
            target="_blank"
            rel="noopener noreferrer"
            className="text-cyan-300 underline decoration-cyan-400/50 underline-offset-2 transition hover:text-cyan-200"
          >
            {token.label}
          </a>
        );
    }
  });
}

function CodeBlock({ language, code }: { language: string; code: string }) {
  const [copied, setCopied] = useState(false);
  const tokens = tokenizeCode(code, language);

  const handleCopy = async () => {
    if (typeof navigator === "undefined" || !navigator.clipboard) {
      return;
    }
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // Ignore clipboard failures in restricted contexts.
    }
  };

  return (
    <div className="my-3 overflow-hidden rounded-xl border border-slate-800 bg-slate-950/95">
      <div className="flex items-center justify-between border-b border-slate-800/80 bg-slate-900/70 px-3.5 py-1.5 text-[11px]">
        <span className="font-mono uppercase tracking-wider text-slate-400">
          {language}
        </span>
        <button
          type="button"
          onClick={() => void handleCopy()}
          className="rounded px-2 py-0.5 font-medium text-slate-400 transition hover:bg-slate-800 hover:text-slate-100"
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="nexa-scroll overflow-x-auto p-3.5 font-mono text-xs leading-relaxed">
        <code>
          {tokens.map((token, idx) => (
            <span key={idx} className={CODE_TOKEN_CLASSES[token.kind]}>
              {token.value}
            </span>
          ))}
        </code>
      </pre>
    </div>
  );
}

function SafeMessageBody({ content }: { content: string }) {
  const blocks = parseMarkdownBlocks(content);
  return (
    <div className="space-y-2.5 break-words text-[14.5px] leading-[1.65] text-slate-100">
      {blocks.map((block, idx) => {
        switch (block.kind) {
          case "code":
            return (
              <CodeBlock
                key={idx}
                language={block.language}
                code={block.code}
              />
            );
          case "heading": {
            const cls =
              block.level === 1
                ? "text-base font-bold text-white pt-1"
                : block.level === 2
                  ? "text-[15px] font-semibold text-white pt-0.5"
                  : "text-sm font-semibold text-cyan-100 pt-0.5";
            return (
              <p key={idx} className={cls}>
                {renderInlineTokens(parseInlineMarkdown(block.text))}
              </p>
            );
          }
          case "blockquote":
            return (
              <blockquote
                key={idx}
                className="border-l-2 border-cyan-400/50 bg-slate-900/50 py-1.5 pl-3 pr-2 text-xs leading-relaxed text-slate-300"
              >
                <div className="whitespace-pre-wrap">
                  {renderInlineTokens(parseInlineMarkdown(block.text))}
                </div>
              </blockquote>
            );
          case "unordered-list":
            return (
              <ul key={idx} className="list-disc space-y-1 pl-5 text-slate-200">
                {block.items.map((item, i) => (
                  <li key={i}>{renderInlineTokens(parseInlineMarkdown(item))}</li>
                ))}
              </ul>
            );
          case "ordered-list":
            return (
              <ol key={idx} className="list-decimal space-y-1 pl-5 text-slate-200">
                {block.items.map((item, i) => (
                  <li key={i}>{renderInlineTokens(parseInlineMarkdown(item))}</li>
                ))}
              </ol>
            );
          case "table":
            return (
              <div
                key={idx}
                className="nexa-scroll my-2 overflow-x-auto rounded-lg border border-slate-400/20 bg-slate-950/70"
              >
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-slate-400/20 bg-slate-900/75 text-slate-200">
                      {block.headers.map((header, hIdx) => (
                        <th key={hIdx} className="px-3 py-2 font-semibold">
                          {renderInlineTokens(parseInlineMarkdown(header))}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70 text-slate-300">
                    {block.rows.map((row, rIdx) => (
                      <tr key={rIdx} className="hover:bg-slate-900/40">
                        {row.map((cell, cIdx) => (
                          <td key={cIdx} className="px-3 py-2 align-top">
                            {renderInlineTokens(parseInlineMarkdown(cell))}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
          case "hr":
            return <hr key={idx} className="border-slate-400/15" />;
          case "paragraph":
            return (
              <p key={idx} className="whitespace-pre-wrap">
                {renderInlineTokens(parseInlineMarkdown(block.text))}
              </p>
            );
        }
      })}
    </div>
  );
}

export interface ExtractedAssistantMetadata extends ProviderModelMeta {
  latencyMs?: number;
  totalTokens?: number;
  agentId?: string;
  agentSlug?: string;
  agentVersion?: number;
  agentScope?: AgentScope;
}

export function extractAssistantMetadata(
  message: Message
): ExtractedAssistantMetadata | null {
  const meta = message.metadata;
  if (!meta || typeof meta !== "object") {
    return null;
  }
  const provider =
    typeof meta.provider === "string" && meta.provider.trim()
      ? meta.provider.trim()
      : null;
  const model =
    typeof meta.model === "string" && meta.model.trim()
      ? meta.model.trim()
      : null;
  if (!provider || !model) {
    return null;
  }
  const latencyMs =
    typeof meta.latency_ms === "number" ? meta.latency_ms : undefined;
  const usage =
    meta.usage && typeof meta.usage === "object"
      ? (meta.usage as Record<string, unknown>)
      : null;
  const totalTokens =
    usage && typeof usage.total_tokens === "number"
      ? usage.total_tokens
      : undefined;

  const agentId =
    typeof meta.agent_id === "string" && meta.agent_id.trim()
      ? meta.agent_id.trim()
      : undefined;
  const agentSlug =
    typeof meta.agent_slug === "string" && meta.agent_slug.trim()
      ? meta.agent_slug.trim()
      : undefined;
  const agentVersion =
    typeof meta.agent_version === "number" &&
    Number.isInteger(meta.agent_version)
      ? meta.agent_version
      : undefined;
  const agentScope: AgentScope | undefined =
    meta.agent_scope === "system" || meta.agent_scope === "user"
      ? meta.agent_scope
      : undefined;

  return {
    provider,
    model,
    latencyMs,
    totalTokens,
    agentId,
    agentSlug,
    agentVersion,
    agentScope,
  };
}

function formatMessageTime(iso: string): string {
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) {
    return "";
  }
  return new Date(parsed).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
  });
}

interface MessageBubbleProps {
  message: Message;
  isOptimistic?: boolean;
  onRegenerate?: () => void;
}

export function MessageBubble({
  message,
  isOptimistic = false,
  onRegenerate,
}: MessageBubbleProps) {
  const [copied, setCopied] = useState(false);
  const [evidenceExpandSignal, setEvidenceExpandSignal] = useState<{
    seq: number;
    open: boolean;
    focusSection?: EvidenceSectionKey;
  }>({ seq: 0, open: false });
  const [memoryApproveState, setMemoryApproveState] = useState<
    "idle" | "saving" | "saved" | "dismissed" | "error"
  >("idle");
  const [acqBusy, setAcqBusy] = useState(false);
  const [acqStageOverride, setAcqStageOverride] = useState<string | null>(null);
  const [acqActionNote, setAcqActionNote] = useState<string | null>(null);
  const [acqError, setAcqError] = useState<string | null>(null);

  const handleCopyMessage = async () => {
    if (typeof navigator === "undefined" || !navigator.clipboard) {
      return;
    }
    try {
      await navigator.clipboard.writeText(message.content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // Ignore clipboard failures.
    }
  };

  if (message.role === "user") {
    return (
      <div
        data-testid="message-bubble-user"
        className="flex justify-end"
      >
        <div
          className={
            isOptimistic
              ? "max-w-[85%] rounded-2xl rounded-tr-xs border border-cyan-400/20 bg-gradient-to-br from-blue-600/20 to-cyan-500/10 px-4 py-3 text-slate-100 opacity-80 sm:max-w-[75%]"
              : "max-w-[85%] rounded-2xl rounded-tr-xs border border-cyan-400/25 bg-gradient-to-br from-blue-600/25 via-blue-500/18 to-cyan-500/12 px-4 py-3 text-slate-100 shadow-xs sm:max-w-[75%]"
          }
        >
          <div className="whitespace-pre-wrap break-words text-sm leading-relaxed">
            {message.content}
          </div>
          <div className="mt-1.5 flex items-center justify-end gap-2 text-[11px] text-blue-200/70">
            <span>{isOptimistic ? "Sending..." : formatMessageTime(message.created_at)}</span>
          </div>
        </div>
      </div>
    );
  }

  const assistantMeta = extractAssistantMetadata(message);
  const grounding = extractKnowledgeGrounding(message);
  const classification = grounding
    ? summarizeKnowledgeClassification(grounding)
    : null;
  const showGroundingPanel = grounding !== null;
  const toolExecutions = extractToolExecutions(message);
  const intentRoute = extractIntentRoute(message);
  const memoryUsage = extractMemoryUsage(message);
  const memoryProposal = extractMemoryProposal(message);
  const autonomousAcq = extractAutonomousAcquisition(message);
  const researchSummary = extractResearchSummary(message);
  const verificationSummary = extractVerificationSummary(message);

  const handleResolveAutonomous = async (action: ProposalResolutionAction) => {
    if (!autonomousAcq?.proposalId || acqBusy) return;
    setAcqBusy(true);
    setAcqError(null);
    try {
      const updated = await resolveAutonomousProposal(autonomousAcq.proposalId, {
        action,
      });
      setAcqStageOverride(updated.lifecycle_stage);
      const labelMap: Record<ProposalResolutionAction, string> = {
        confirm_all: "Confirmed as user-provided knowledge.",
        verify_all: "Verified and activated in Knowledge Base.",
        reject: "Rejected and rolled back candidate knowledge.",
        keep_existing: "Kept existing knowledge unchanged.",
        replace_existing: "Updated Knowledge Base with new policy/facts.",
        keep_both_disputed: "Preserved both entries marked as Conflicting.",
      };
      setAcqActionNote(labelMap[action]);
    } catch {
      setAcqError("Unable to apply knowledge resolution; refresh and retry.");
    } finally {
      setAcqBusy(false);
    }
  };

  const handleCancelAutonomous = async () => {
    if (!autonomousAcq?.proposalId || acqBusy) return;
    setAcqBusy(true);
    setAcqError(null);
    try {
      const updated = await cancelAutonomousProposal(autonomousAcq.proposalId);
      setAcqStageOverride(updated.lifecycle_stage);
      setAcqActionNote("Acquisition cancelled.");
    } catch {
      setAcqError("Unable to cancel proposal.");
    } finally {
      setAcqBusy(false);
    }
  };

  const handleRetryAutonomous = async () => {
    if (!autonomousAcq?.proposalId || acqBusy) return;
    setAcqBusy(true);
    setAcqError(null);
    try {
      const updated = await retryAutonomousProposal(autonomousAcq.proposalId);
      setAcqStageOverride(updated.lifecycle_stage);
      setAcqActionNote("Re-processed document cleanly.");
    } catch {
      setAcqError("Unable to retry extraction.");
    } finally {
      setAcqBusy(false);
    }
  };

  const handleApproveMemoryProposal = async () => {
    if (!memoryProposal || memoryApproveState === "saving") return;
    setMemoryApproveState("saving");
    try {
      await createMemory({
        category: memoryProposal.category,
        memory_key: memoryProposal.memoryKey,
        content: memoryProposal.content,
        provenance: "assistant_proposed_approved",
        source_conversation_id: message.conversation_id,
        overwrite_existing: true,
      });
      setMemoryApproveState("saved");
    } catch {
      setMemoryApproveState("error");
    }
  };

  const openEvidenceAt = (focusSection: EvidenceSectionKey) => {
    setEvidenceExpandSignal((prev) => ({
      seq: prev.seq + 1,
      open: true,
      focusSection,
    }));
  };

  return (
    <div
      data-testid="message-bubble-assistant"
      className="group flex items-start gap-3 sm:gap-3.5"
    >
      <NexaMascot
        size="avatar"
        animate={false}
        mood="welcome"
        className="mt-0.5 shrink-0"
      />
      <div className="min-w-0 flex-1">
        <div className="rounded-2xl rounded-tl-xs border border-slate-400/[0.14] bg-[#0b1224]/88 px-4 py-3.5 text-slate-100 shadow-[0_6px_22px_-16px_rgba(2,6,23,0.8)]">
          {(intentRoute || classification) && (
            <div className="mb-2.5 flex flex-wrap items-center gap-1.5">
              {intentRoute && (
                <span
                  data-testid="message-intent-badge"
                  className="inline-flex items-center gap-1.5 font-mono text-[10px] font-medium uppercase tracking-wider text-cyan-300/85"
                >
                  <span className="h-1 w-1 rounded-full bg-cyan-400/90" />
                  {formatFriendlyIntentLabel(intentRoute.intent)}
                </span>
              )}

              {classification?.hasStoredFacts && (
                <button
                  type="button"
                  data-testid="epistemic-badge-stored-fact"
                  onClick={() => openEvidenceAt("knowledge_retrieved")}
                  className="inline-flex items-center gap-1 rounded-md border border-cyan-400/30 bg-cyan-400/10 px-1.5 py-0.5 font-mono text-[10px] font-medium text-cyan-200 transition hover:border-cyan-300/60 hover:bg-cyan-400/15"
                >
                  Stored Fact · {classification.storedFactCount}
                </button>
              )}

              {classification?.hasInferredConclusions && (
                <button
                  type="button"
                  data-testid="epistemic-badge-inferred"
                  onClick={() => openEvidenceAt("reasoning_process")}
                  className="inline-flex items-center gap-1 rounded-md border border-purple-400/35 bg-purple-500/12 px-1.5 py-0.5 font-mono text-[10px] font-medium text-purple-200 transition hover:border-purple-300/60 hover:bg-purple-500/20"
                >
                  Inferred Conclusion · {classification.inferredCount}
                </button>
              )}

              {classification?.hasActivatedRules && (
                <button
                  type="button"
                  data-testid="epistemic-badge-rule-activated"
                  onClick={() => openEvidenceAt("reasoning_process")}
                  title={`Inspect activated rule${classification.activatedRules.length > 1 ? "s" : ""}: ${classification.activatedRules.join(", ")}`}
                  className="inline-flex items-center gap-1 rounded-md border border-teal-400/35 bg-teal-500/10 px-1.5 py-0.5 font-mono text-[10px] font-medium text-teal-200 transition hover:border-teal-300/60 hover:bg-teal-500/20"
                >
                  Rule Activated ·{" "}
                  {classification.activatedRules.length === 1
                    ? parseActivatedRuleRef(classification.activatedRules[0]).slug
                    : classification.activatedRules.length}
                </button>
              )}

              {classification?.hasConflicts && (
                <button
                  type="button"
                  data-testid="epistemic-badge-conflict"
                  onClick={() => openEvidenceAt("conflicts_limitations")}
                  className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/14 px-1.5 py-0.5 font-mono text-[10px] font-medium text-amber-200 transition hover:border-amber-400/70 hover:bg-amber-500/20"
                >
                  Conflicting Knowledge · {classification.conflictCount}
                </button>
              )}

              {classification?.hasInsufficientEvidence && (
                <button
                  type="button"
                  data-testid="epistemic-badge-insufficient"
                  onClick={() => openEvidenceAt("conflicts_limitations")}
                  className="inline-flex items-center gap-1 rounded-md border border-slate-400/30 bg-slate-800/70 px-1.5 py-0.5 font-mono text-[10px] font-medium text-slate-300 transition hover:border-amber-400/45 hover:text-amber-200"
                >
                  Insufficient Evidence
                </button>
              )}
            </div>
          )}
          <SafeMessageBody content={message.content} />
        </div>
        {showGroundingPanel && (
          <KnowledgeEvidencePanel
            message={message}
            toolExecutions={toolExecutions}
            intentRoute={intentRoute}
            expandSignal={evidenceExpandSignal}
          />
        )}
        {toolExecutions.length > 0 && (
          <div
            data-testid="message-tool-executions"
            className="mt-2 flex flex-wrap items-center gap-1.5 px-1 text-[10px]"
          >
            <span className="font-medium text-slate-400">
              Tools used:
            </span>
            {toolExecutions.map((item, idx) => (
              <span
                key={`${item.tool}-${idx}`}
                title={
                  item.error
                    ? `${item.tool}: ${item.status} (${item.error})`
                    : `${item.tool}: ${item.status}`
                }
                className={`max-w-full break-words rounded-md border px-2 py-0.5 font-mono ${
                  item.status === "succeeded"
                    ? "border-emerald-400/25 bg-emerald-400/10 text-emerald-300"
                    : "border-amber-400/30 bg-amber-400/10 text-amber-200"
                }`}
              >
                {item.tool} · {item.status}
              </span>
            ))}
          </div>
        )}
        {(memoryUsage || (memoryProposal && memoryApproveState !== "dismissed")) && (
          <div
            data-testid="message-memory-controls"
            className="mt-2 flex flex-wrap items-center gap-2 px-1 text-[10px]"
          >
            {memoryUsage && (
              <span
                data-testid="message-memory-used-badge"
                title={`Memory keys: ${memoryUsage.keys.join(", ")}`}
                className="rounded-md border border-indigo-400/30 bg-indigo-500/10 px-2 py-0.5 font-mono text-indigo-200"
              >
                Memory · {memoryUsage.count}
              </span>
            )}
            {memoryProposal && memoryApproveState !== "dismissed" && (
              <div
                data-testid="message-memory-proposal"
                className="flex flex-wrap items-center gap-2 rounded-lg border border-cyan-400/25 bg-cyan-500/10 px-2.5 py-1 text-slate-200"
              >
                <span>
                  Save memory ({memoryProposal.memoryKey}):{" "}
                  <strong className="font-medium text-white">
                    {memoryProposal.content}
                  </strong>
                </span>
                {memoryApproveState === "saved" ? (
                  <span className="font-semibold text-emerald-300">Saved</span>
                ) : (
                  <>
                    <button
                      type="button"
                      disabled={memoryApproveState === "saving"}
                      onClick={() => void handleApproveMemoryProposal()}
                      className="rounded border border-cyan-300/40 bg-cyan-500/20 px-2 py-0.5 font-medium text-cyan-100 hover:bg-cyan-500/30"
                    >
                      {memoryApproveState === "saving" ? "Saving..." : "Approve"}
                    </button>
                    <button
                      type="button"
                      onClick={() => setMemoryApproveState("dismissed")}
                      className="rounded border border-slate-600 px-2 py-0.5 text-slate-300 hover:text-white"
                    >
                      Dismiss
                    </button>
                    {memoryApproveState === "error" && (
                      <span className="text-rose-300">Failed to save</span>
                    )}
                  </>
                )}
              </div>
            )}
          </div>
        )}
        {autonomousAcq && (() => {
          const effectiveStage = acqStageOverride ?? autonomousAcq.lifecycleStage;
          const isConflict = effectiveStage === "conflict_detected" || autonomousAcq.counts.conflicts > 0;
          const isAwaiting = effectiveStage === "awaiting_confirmation";
          const isRejected = effectiveStage === "rejected" || effectiveStage === "cancelled";
          const isPersisted = effectiveStage === "persisted" || effectiveStage === "partially_persisted";
          const borderTone = isConflict
            ? "border-amber-400/35 bg-amber-950/20"
            : isAwaiting
              ? "border-cyan-400/35 bg-cyan-950/20"
              : isRejected
                ? "border-rose-400/30 bg-rose-950/15"
                : "border-emerald-400/25 bg-emerald-950/15";
          return (
            <div
              data-testid="message-autonomous-acquisition"
              data-lifecycle-stage={effectiveStage}
              className={`mt-2.5 rounded-xl border px-3.5 py-2.5 text-xs text-slate-200 ${borderTone}`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-semibold text-white">
                    Knowledge Acquisition · {autonomousAcq.title}
                  </span>
                  <span className="rounded border border-slate-500/40 bg-slate-900/70 px-1.5 py-0.5 font-mono text-[10px] uppercase text-slate-300">
                    {autonomousAcq.originalFormat}
                  </span>
                  <span
                    data-testid="autonomous-lifecycle-badge"
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                      isConflict
                        ? "border-amber-400/40 bg-amber-500/15 text-amber-200"
                        : isAwaiting
                          ? "border-cyan-400/40 bg-cyan-500/15 text-cyan-200"
                          : isRejected
                            ? "border-rose-400/35 bg-rose-500/15 text-rose-200"
                            : "border-emerald-400/35 bg-emerald-500/15 text-emerald-200"
                    }`}
                  >
                    {effectiveStage.replace(/_/g, " ")}
                  </span>
                  {autonomousAcq.deduplicated && (
                    <span className="rounded border border-slate-500/35 bg-slate-800/80 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                      duplicate prevented
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] text-slate-300">
                  {autonomousAcq.counts.factsExtracted > 0 && (
                    <span>{autonomousAcq.counts.factsExtracted} fact(s)</span>
                  )}
                  {autonomousAcq.counts.rulesIdentified > 0 && (
                    <span>{autonomousAcq.counts.rulesIdentified} rule(s)</span>
                  )}
                  {autonomousAcq.counts.segments > 0 && (
                    <span>{autonomousAcq.counts.segments} segment(s)</span>
                  )}
                  {autonomousAcq.counts.conflicts > 0 && (
                    <span className="text-amber-300">
                      {autonomousAcq.counts.conflicts} conflict(s)
                    </span>
                  )}
                </div>
              </div>

              {autonomousAcq.summaryText && (
                <p className="mt-1.5 text-[12px] text-slate-300">
                  {autonomousAcq.summaryText}
                </p>
              )}

              {autonomousAcq.injectionWarnings.length > 0 && (
                <p
                  data-testid="autonomous-injection-warning"
                  className="mt-1.5 rounded border border-amber-400/35 bg-amber-500/10 px-2 py-1 text-[11px] text-amber-200"
                >
                  Security notice: {autonomousAcq.injectionWarnings[0]}
                </p>
              )}

              {autonomousAcq.factSummaries.length > 0 && (
                <ul className="mt-2 space-y-1 text-[11px] text-slate-300">
                  {autonomousAcq.factSummaries.map((item, i) => (
                    <li key={i} className="font-mono text-cyan-100/90">
                      • {item}
                    </li>
                  ))}
                </ul>
              )}

              {autonomousAcq.ruleSummaries.length > 0 && (
                <ul className="mt-1.5 space-y-1 text-[11px] text-teal-200/90">
                  {autonomousAcq.ruleSummaries.map((item, i) => (
                    <li key={i} className="font-mono">
                      • Rule: {item}
                    </li>
                  ))}
                </ul>
              )}

              {autonomousAcq.conflictSummaries.length > 0 && (
                <div
                  data-testid="autonomous-conflict-list"
                  className="mt-2 space-y-1 rounded border border-amber-400/30 bg-amber-500/10 p-2 text-[11px] text-amber-100"
                >
                  {autonomousAcq.conflictSummaries.map((c, i) => (
                    <p key={i}>Conflict: {c}</p>
                  ))}
                </div>
              )}

              {autonomousAcq.ambiguityMessages.length > 0 && (
                <div className="mt-2 space-y-1 rounded border border-cyan-400/25 bg-cyan-500/10 p-2 text-[11px] text-cyan-100">
                  {autonomousAcq.ambiguityMessages.map((a, i) => (
                    <p key={i}>Clarification needed: {a}</p>
                  ))}
                </div>
              )}

              {autonomousAcq.archivedRules.length > 0 && (
                <p className="mt-1.5 font-mono text-[11px] text-slate-300">
                  Archived rules:{" "}
                  {autonomousAcq.archivedRules.map((r) => r.name).join(", ")}
                </p>
              )}

              {autonomousAcq.archivedFacts && autonomousAcq.archivedFacts.length > 0 && (
                <p className="mt-1.5 font-mono text-[11px] text-slate-300">
                  Archived facts: {autonomousAcq.archivedFacts.join(", ")}
                </p>
              )}

              {acqActionNote && (
                <p
                  data-testid="autonomous-resolution-note"
                  className="mt-2 text-[11px] font-medium text-emerald-300"
                >
                  {acqActionNote}
                </p>
              )}
              {acqError && (
                <p className="mt-2 text-[11px] text-rose-300">{acqError}</p>
              )}

              {autonomousAcq.proposalId && !acqActionNote && (
                <div className="mt-2.5 flex flex-wrap items-center gap-2">
                  {effectiveStage === "conflict_detected" && (
                    <>
                      <button
                        type="button"
                        disabled={acqBusy}
                        data-testid="autonomous-keep-existing-btn"
                        onClick={() => void handleResolveAutonomous("keep_existing")}
                        className="rounded border border-slate-500/50 bg-slate-900/70 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-slate-300 disabled:opacity-50"
                      >
                        Keep Existing
                      </button>
                      <button
                        type="button"
                        disabled={acqBusy}
                        data-testid="autonomous-replace-existing-btn"
                        onClick={() => void handleResolveAutonomous("replace_existing")}
                        className="rounded border border-amber-400/45 bg-amber-500/20 px-2.5 py-1 text-[11px] font-semibold text-amber-100 hover:bg-amber-500/30 disabled:opacity-50"
                      >
                        Replace Existing
                      </button>
                      <button
                        type="button"
                        disabled={acqBusy}
                        data-testid="autonomous-keep-disputed-btn"
                        onClick={() => void handleResolveAutonomous("keep_both_disputed")}
                        className="rounded border border-cyan-400/35 bg-cyan-500/15 px-2.5 py-1 text-[11px] text-cyan-100 hover:bg-cyan-500/25 disabled:opacity-50"
                      >
                        Keep Both Disputed
                      </button>
                    </>
                  )}
                  {effectiveStage === "awaiting_confirmation" && (
                    <>
                      <button
                        type="button"
                        disabled={acqBusy}
                        data-testid="autonomous-confirm-btn"
                        onClick={() => void handleResolveAutonomous("confirm_all")}
                        className="rounded border border-cyan-400/45 bg-cyan-500/20 px-2.5 py-1 text-[11px] font-semibold text-cyan-100 hover:bg-cyan-500/30 disabled:opacity-50"
                      >
                        Confirm &amp; Save
                      </button>
                      <button
                        type="button"
                        disabled={acqBusy}
                        data-testid="autonomous-verify-btn"
                        onClick={() => void handleResolveAutonomous("verify_all")}
                        className="rounded border border-emerald-400/45 bg-emerald-500/20 px-2.5 py-1 text-[11px] font-semibold text-emerald-100 hover:bg-emerald-500/30 disabled:opacity-50"
                      >
                        Verify &amp; Activate
                      </button>
                      <button
                        type="button"
                        disabled={acqBusy}
                        data-testid="autonomous-cancel-btn"
                        onClick={() => void handleCancelAutonomous()}
                        className="rounded border border-slate-600 px-2.5 py-1 text-[11px] text-slate-300 hover:text-white disabled:opacity-50"
                      >
                        Cancel
                      </button>
                    </>
                  )}
                  {isPersisted &&
                    (autonomousAcq.counts.factsPersisted > 0 ||
                      autonomousAcq.counts.rulesActivated > 0) && (
                      <>
                        <button
                          type="button"
                          disabled={acqBusy}
                          data-testid="autonomous-verify-btn"
                          onClick={() => void handleResolveAutonomous("verify_all")}
                          className="rounded border border-emerald-400/35 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-medium text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-50"
                        >
                          Mark Verified
                        </button>
                        <button
                          type="button"
                          disabled={acqBusy}
                          data-testid="autonomous-reject-btn"
                          onClick={() => void handleResolveAutonomous("reject")}
                          className="rounded border border-rose-400/35 bg-rose-500/10 px-2.5 py-1 text-[11px] text-rose-200 hover:bg-rose-500/20 disabled:opacity-50"
                        >
                          Reject
                        </button>
                      </>
                    )}
                  {(effectiveStage === "cancelled" || effectiveStage === "failed") && (
                    <button
                      type="button"
                      disabled={acqBusy}
                      data-testid="autonomous-retry-btn"
                      onClick={() => void handleRetryAutonomous()}
                      className="rounded border border-cyan-400/40 bg-cyan-500/15 px-2.5 py-1 text-[11px] font-medium text-cyan-100 hover:bg-cyan-500/25 disabled:opacity-50"
                    >
                      Retry Extraction
                    </button>
                  )}
                </div>
              )}
            </div>
          );
        })()}
        {researchSummary && (
          <div
            data-testid="message-research-citations"
            className="mt-2 flex flex-wrap items-center gap-1.5 px-1 text-[10px]"
          >
            <span className="font-medium text-slate-400">
              Web sources ({researchSummary.sourceCount}):
            </span>
            {researchSummary.hasContradictions && (
              <span className="rounded border border-amber-400/35 bg-amber-500/15 px-1.5 py-0.5 font-medium text-amber-200">
                Discrepancies detected across sources
              </span>
            )}
            {researchSummary.errorReason && (
              <span
                data-testid="message-research-status-note"
                className="rounded border border-amber-400/35 bg-amber-500/15 px-1.5 py-0.5 font-medium text-amber-200"
              >
                {researchSummary.errorReason === "ssrf_blocked"
                  ? "Restricted/private URL blocked by SSRF security policy"
                  : researchSummary.errorReason === "search_provider_unconfigured"
                    ? "External web search provider not configured"
                    : researchSummary.errorReason === "research_disabled"
                      ? "Web research disabled on server"
                      : researchSummary.errorReason === "timeout"
                        ? "External research timed out"
                        : researchSummary.errorReason === "rate_limited"
                          ? "External search rate limit reached"
                          : researchSummary.errorReason === "search_auth_error"
                            ? "External search authentication failed"
                            : researchSummary.errorReason === "search_backend_error"
                              ? "External search service temporarily unavailable"
                              : researchSummary.errorReason === "network_error"
                                ? "External source network error"
                                : researchSummary.errorReason === "research_error"
                                  ? "External research encountered an error"
                                  : `Research incomplete (${researchSummary.errorReason})`}
              </span>
            )}
            {researchSummary.citations.map((cite) => (
              <a
                key={cite.url}
                href={cite.url}
                target="_blank"
                rel="noopener noreferrer"
                className="max-w-[240px] truncate rounded-md border border-sky-400/30 bg-sky-500/10 px-2 py-0.5 text-sky-200 transition hover:border-sky-300/60 hover:bg-sky-500/20"
                title={cite.url}
              >
                {cite.title}
              </a>
            ))}
          </div>
        )}
        <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 px-1 text-[11px] text-slate-500">
          <span>{formatMessageTime(message.created_at)}</span>
          {assistantMeta && (
            <span className="font-mono text-slate-400">
              {assistantMeta.provider} · {assistantMeta.model}
            </span>
          )}
          {verificationSummary && (
            <span
              data-testid="message-verification-badge"
              title={`Verification status: ${verificationSummary.status} (${verificationSummary.attempts} attempt)`}
              className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                verificationSummary.passed
                  ? "border-emerald-400/25 bg-emerald-400/10 text-emerald-300"
                  : "border-amber-400/35 bg-amber-500/10 text-amber-200"
              }`}
            >
              {verificationSummary.corrected
                ? "Verified · Self-Corrected"
                : verificationSummary.passed
                  ? "Verified"
                  : "Verification Warning"}
            </span>
          )}
          {assistantMeta?.agentSlug && (
            <span
              data-testid="message-agent-provenance"
              className="rounded border border-cyan-400/25 bg-cyan-400/10 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300"
            >
              agent:{assistantMeta.agentSlug}
              {assistantMeta.agentVersion !== undefined
                ? ` v${assistantMeta.agentVersion}`
                : ""}
            </span>
          )}
          {assistantMeta?.latencyMs !== undefined && (
            <span className="font-mono">
              {Math.round(assistantMeta.latencyMs)}ms
            </span>
          )}
          {assistantMeta?.totalTokens !== undefined && (
            <span className="font-mono">{assistantMeta.totalTokens} tok</span>
          )}
          <button
            type="button"
            onClick={() => void handleCopyMessage()}
            className="text-slate-400 opacity-85 transition hover:text-slate-100 focus:opacity-100 sm:opacity-60 sm:group-hover:opacity-100"
          >
            {copied ? "Copied" : "Copy"}
          </button>
          {onRegenerate && (
            <button
              type="button"
              data-testid="regenerate-response-button"
              onClick={onRegenerate}
              className="text-slate-400 opacity-85 transition hover:text-cyan-200 focus:opacity-100 sm:opacity-60 sm:group-hover:opacity-100"
            >
              Regenerate
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

export type StreamingActivityPhase =
  | "connecting"
  | "orchestrating"
  | "generating"
  | "stopping";

interface StreamingDraftBubbleProps {
  text: string;
  stopping: boolean;
  phase?: StreamingActivityPhase;
  mascotMood?: MascotMood;
  providerModel: ProviderModelMeta | null;
  agentName?: string | null;
  groundingEnabled?: boolean;
  toolsEnabled?: boolean;
}

export function StreamingDraftBubble({
  text,
  stopping,
  phase = "connecting",
  mascotMood,
  providerModel,
  agentName = null,
  groundingEnabled = false,
  toolsEnabled = false,
}: StreamingDraftBubbleProps) {
  const resolvedPhase: StreamingActivityPhase = stopping
    ? "stopping"
    : text
      ? "generating"
      : phase;

  const preStreamActivity =
    resolvedPhase === "stopping"
      ? "Cancelling generation safely..."
      : resolvedPhase === "connecting"
        ? "Connecting & recording your message..."
        : groundingEnabled && toolsEnabled
          ? "Understanding question & running knowledge, rules, and authorized tools..."
          : groundingEnabled
            ? "Searching knowledge & applying deterministic rules..."
            : toolsEnabled
              ? "Running authorized read-only knowledge tools..."
              : "Understanding question & preparing answer...";

  const streamFooterActivity =
    resolvedPhase === "stopping"
      ? "Cancelling turn..."
      : resolvedPhase === "generating"
        ? groundingEnabled
          ? "Streaming grounded response..."
          : "Streaming response..."
        : resolvedPhase === "orchestrating"
          ? "Executing server reasoning & retrieval..."
          : "Opening turn stream...";

  const resolvedAvatarMood: MascotMood =
    resolvedPhase === "stopping"
      ? "cancelled"
      : mascotMood ??
        (resolvedPhase === "generating" ? "generating" : "thinking");

  return (
    <div
      data-testid="streaming-assistant-bubble"
      data-activity-phase={resolvedPhase}
      aria-live="polite"
      className="nexa-fade-in flex items-start gap-3 sm:gap-3.5"
    >
      <NexaMascot
        size="avatar"
        animate={true}
        mood={resolvedAvatarMood}
        className="mt-0.5 shrink-0"
      />
      <div className="min-w-0 flex-1">
        <div className="rounded-2xl rounded-tl-xs border border-cyan-400/30 bg-[#0b1224]/92 px-4 py-3.5 text-slate-100 shadow-[0_8px_24px_-16px_rgba(56,189,248,0.2)]">
          {text ? (
            <div className="break-words text-sm leading-relaxed">
              <SafeMessageBody content={text} />
              <span
                aria-hidden="true"
                className="nexa-stream-caret ml-0.5 inline-block h-4 w-1.5 align-middle rounded-xs bg-cyan-400"
              />
            </div>
          ) : (
            <div
              data-testid="streaming-activity-indicator"
              className="space-y-1.5 text-sm text-slate-300"
            >
              <div className="flex items-center gap-2.5">
                <span className="inline-flex h-2 w-2 shrink-0 animate-pulse rounded-full bg-cyan-400 motion-reduce:animate-none" />
                <span className="font-medium text-slate-100">
                  {preStreamActivity}
                </span>
              </div>
              {resolvedPhase === "orchestrating" && (
                <p className="text-[11px] text-slate-400">
                  Waiting for server response stream — activity will update automatically as tokens arrive.
                </p>
              )}
            </div>
          )}
        </div>
        <div className="mt-1.5 flex flex-wrap items-center gap-2 px-1 text-[11px] text-cyan-300/90">
          <span className="inline-flex h-1.5 w-1.5 animate-pulse rounded-full bg-cyan-400 motion-reduce:animate-none" />
          <span>{streamFooterActivity}</span>
          {agentName && (
            <span className="text-slate-400">· {agentName}</span>
          )}
          {providerModel && (
            <span className="font-mono text-slate-400">
              · {providerModel.provider} · {providerModel.model}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}
