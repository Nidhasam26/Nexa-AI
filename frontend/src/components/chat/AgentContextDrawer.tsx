"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import {
  buildGenuineActivitySteps,
  extractIntentRoute,
  extractKnowledgeGrounding,
  extractToolExecutions,
  formatFriendlyIntentLabel,
  formatFriendlyToolName,
} from "@/lib/groundingMetadata";
import {
  listKnowledgeFacts,
  listKnowledgeRules,
  listKnowledgeSources,
} from "@/lib/knowledgeApi";
import {
  executeControlledTool,
  listAvailableTools,
  type ToolDescriptorItem,
  type ToolExecuteResponse,
} from "@/lib/toolsApi";
import { ApiHttpError } from "@/lib/api";
import type { ConversationAgentSummary } from "@/types/agent";
import type { Message } from "@/types/chat";

interface AgentContextDrawerProps {
  open: boolean;
  userId: string | null;
  unifiedMode: boolean;
  legacyAgentSummary: ConversationAgentSummary | null;
  hasModalAbove?: boolean;
  messages: readonly Message[];
  onClose: () => void;
}

interface WorkspaceKnowledgeStats {
  sourcesTotal: number | null;
  factsTotal: number | null;
  rulesTotal: number | null;
}

const EMPTY_STATS: WorkspaceKnowledgeStats = {
  sourcesTotal: null,
  factsTotal: null,
  rulesTotal: null,
};

const DEFAULT_TOOL_ARGS: Record<string, string> = {
  "math.evaluate_expression": '{\n  "expression": "120 * 1.15"\n}',
  "knowledge.search_entities": '{\n  "query": "",\n  "limit": 5\n}',
  "knowledge.lookup_record": '{\n  "record_type": "entity",\n  "record_id": "00000000-0000-0000-0000-000000000000"\n}',
  "knowledge.run_inference": '{\n  "include_system": true\n}',
  "knowledge.retrieve_documents": '{\n  "query": "summary",\n  "include_system": true,\n  "limit": 3\n}',
  "memory.lookup": '{\n  "query": "",\n  "limit": 5\n}',
  "memory.propose_save": '{\n  "category": "preference",\n  "memory_key": "response_style",\n  "content": "Prefer concise, evidence-cited summaries",\n  "overwrite_existing": true\n}',
  "code.analyze_snippet": '{\n  "language": "python",\n  "code": "def add(a, b):\\n    return a + b\\n"\n}',
  "document.analyze_text": '{\n  "title": "Quick Note",\n  "content": "Key operational findings and owners."\n}',
  "research.inspect_url": '{\n  "url": "https://example.com"\n}',
};

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  '[tabindex]:not([tabindex="-1"])',
].join(", ");

export function AgentContextDrawer({
  open,
  userId,
  unifiedMode,
  legacyAgentSummary,
  hasModalAbove = false,
  messages,
  onClose,
}: AgentContextDrawerProps) {
  const [stats, setStats] = useState<WorkspaceKnowledgeStats>(EMPTY_STATS);
  const [statsLoading, setStatsLoading] = useState(false);
  const [statsError, setStatsError] = useState<string | null>(null);
  const [isOverlayViewport, setIsOverlayViewport] = useState(false);
  const [availableTools, setAvailableTools] = useState<ToolDescriptorItem[]>([]);
  const [selectedToolName, setSelectedToolName] = useState<string>("");
  const [toolArgsJson, setToolArgsJson] = useState<string>('{\n  "expression": "120 * 1.15"\n}');
  const [pendingApproval, setPendingApproval] = useState<{
    tool: ToolDescriptorItem;
    args: Record<string, unknown>;
  } | null>(null);
  const [toolExecuting, setToolExecuting] = useState(false);
  const [toolResult, setToolResult] = useState<ToolExecuteResponse | null>(null);
  const [toolError, setToolError] = useState<string | null>(null);

  const drawerRef = useRef<HTMLElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const mountedRef = useRef(true);
  const currentUserIdRef = useRef<string | null>(userId);
  const toolExecSeqRef = useRef(0);
  const toolAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      toolExecSeqRef.current += 1;
      toolAbortRef.current?.abort();
      toolAbortRef.current = null;
    };
  }, []);

  useEffect(() => {
    currentUserIdRef.current = userId;
    toolExecSeqRef.current += 1;
    toolAbortRef.current?.abort();
    toolAbortRef.current = null;
    setStats(EMPTY_STATS);
    setStatsError(null);
    setStatsLoading(false);
    setAvailableTools([]);
    setSelectedToolName("");
    setToolArgsJson(DEFAULT_TOOL_ARGS["math.evaluate_expression"]);
    setPendingApproval(null);
    setToolExecuting(false);
    setToolResult(null);
    setToolError(null);
  }, [userId]);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return;
    }
    const mq = window.matchMedia("(max-width: 1279px)");
    const sync = () => setIsOverlayViewport(mq.matches);
    sync();
    mq.addEventListener("change", sync);
    return () => mq.removeEventListener("change", sync);
  }, []);

  useEffect(() => {
    if (!open || !userId) {
      setStatsLoading(false);
      return;
    }

    let cancelled = false;
    const controller = new AbortController();
    setStatsLoading(true);
    setStatsError(null);

    void Promise.allSettled([
      listKnowledgeSources({ status: "active", scope: "user", limit: 1 }, controller.signal),
      listKnowledgeFacts({ scope: "user", limit: 1 }, controller.signal),
      listKnowledgeRules({ status: "active", scope: "user", limit: 1 }, controller.signal),
      listAvailableTools(controller.signal),
    ]).then(([sourcesRes, factsRes, rulesRes, toolsRes]) => {
      if (cancelled) {
        return;
      }
      setStats({
        sourcesTotal:
          sourcesRes.status === "fulfilled" ? sourcesRes.value.total : null,
        factsTotal: factsRes.status === "fulfilled" ? factsRes.value.total : null,
        rulesTotal: rulesRes.status === "fulfilled" ? rulesRes.value.total : null,
      });
      if (toolsRes.status === "fulfilled") {
        const execTools = toolsRes.value.tools.filter((t) => t.supports_execution);
        setAvailableTools(execTools);
        if (execTools.length > 0) {
          setSelectedToolName((prev) => {
            if (prev && execTools.some((t) => t.name === prev)) return prev;
            const initial = execTools[0].name;
            setToolArgsJson(DEFAULT_TOOL_ARGS[initial] ?? "{}");
            return initial;
          });
        }
      }
      if (
        sourcesRes.status === "rejected" &&
        factsRes.status === "rejected" &&
        rulesRes.status === "rejected"
      ) {
        setStatsError("Unable to load knowledge counts right now.");
      }
      setStatsLoading(false);
    });

    return () => {
      cancelled = true;
      controller.abort();
      setStatsLoading(false);
    };
  }, [open, userId]);

  useEffect(() => {
    if (!open) {
      return;
    }

    previousFocusRef.current =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;

    if (isOverlayViewport) {
      const frameId = window.requestAnimationFrame(() => {
        closeButtonRef.current?.focus();
      });
      return () => {
        window.cancelAnimationFrame(frameId);
        previousFocusRef.current?.focus();
      };
    }

    return () => {
      previousFocusRef.current?.focus();
    };
  }, [open, isOverlayViewport]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (hasModalAbove) {
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key === "Tab" && isOverlayViewport && drawerRef.current) {
        const focusables = Array.from(
          drawerRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)
        ).filter(
          (el) => !el.hasAttribute("disabled") && el.getAttribute("aria-hidden") !== "true"
        );
        if (focusables.length === 0) {
          event.preventDefault();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        if (event.shiftKey) {
          if (active === first || !drawerRef.current.contains(active)) {
            event.preventDefault();
            last.focus();
          }
        } else if (active === last || !drawerRef.current.contains(active)) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [open, hasModalAbove, isOverlayViewport, onClose]);

  if (!open) {
    return null;
  }

  let latestAssistantMsg: Message | null = null;
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    if (messages[i].role === "assistant") {
      latestAssistantMsg = messages[i];
      break;
    }
  }

  const latestIntent = latestAssistantMsg
    ? extractIntentRoute(latestAssistantMsg)
    : null;
  const latestGrounding = latestAssistantMsg
    ? extractKnowledgeGrounding(latestAssistantMsg)
    : null;
  const latestTools = latestAssistantMsg
    ? extractToolExecutions(latestAssistantMsg)
    : [];
  const latestSteps = latestGrounding
    ? buildGenuineActivitySteps(latestGrounding, latestTools, latestIntent)
    : [];

  return (
    <>
      <div
        aria-hidden="true"
        onClick={onClose}
        className="fixed inset-0 z-30 bg-slate-950/65 backdrop-blur-xs xl:hidden"
      />
      <aside
        ref={drawerRef}
        role={isOverlayViewport ? "dialog" : "complementary"}
        aria-modal={isOverlayViewport ? true : undefined}
        aria-label="Intelligence and evidence context"
        data-testid="agent-context-drawer"
        className="nexa-rail fixed inset-y-0 right-0 z-40 flex w-80 max-w-[92vw] shrink-0 flex-col border-l border-slate-400/[0.14] shadow-2xl xl:static xl:z-auto xl:w-80 xl:shadow-none"
      >
        <div className="flex items-center justify-between gap-2 border-b border-slate-400/[0.14] px-4 py-3.5">
          <div className="min-w-0">
            <h2 className="truncate text-sm font-semibold text-white">
              Intelligence &amp; Evidence
            </h2>
            <p className="text-[11px] text-slate-400">
              System capabilities &amp; provenance
            </p>
          </div>
          <button
            ref={closeButtonRef}
            type="button"
            onClick={onClose}
            aria-label="Close intelligence and evidence context"
            className="rounded-lg border border-slate-400/20 px-2 py-1 text-xs text-slate-300 transition hover:border-cyan-400/40 hover:text-white"
          >
            Close
          </button>
        </div>

        <div className="nexa-scroll flex-1 space-y-4 overflow-y-auto p-4 text-xs">
          {/* Unified Assistant Capability Card */}
          <section className="nexa-panel space-y-2.5 rounded-xl p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-mono text-[10px] font-semibold uppercase tracking-widest text-cyan-300">
                Assistant Status
              </span>
              <span className="rounded border border-cyan-400/30 bg-cyan-400/10 px-2 py-0.5 text-[10px] font-medium text-cyan-200">
                {unifiedMode ? "Unified Core" : "Historical"}
              </span>
            </div>

            <p className="break-words text-sm font-semibold text-white">
              {unifiedMode
                ? "Nexa-AI Intelligent Assistant"
                : legacyAgentSummary?.name || "Historical Session"}
            </p>
            <p className="break-words leading-relaxed text-slate-300">
              {unifiedMode
                ? "Automatically routes questions across your Knowledge Base, deterministic rules, conversation context, and read-only tools."
                : "Preserved historical conversation."}
            </p>

            <div className="space-y-1.5 border-t border-slate-400/[0.14] pt-2.5 text-[11px]">
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-400">Intent Routing</span>
                <span className={unifiedMode ? "font-medium text-cyan-300" : "font-medium text-slate-400"}>
                  {unifiedMode ? "Active" : "Inactive (Historical)"}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-400">Knowledge Grounding</span>
                <span className={unifiedMode ? "font-medium text-emerald-300" : "font-medium text-slate-400"}>
                  {unifiedMode ? "Active" : "Historical config"}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-400">Deterministic Rules</span>
                <span className={unifiedMode ? "font-medium text-indigo-300" : "font-medium text-slate-400"}>
                  {unifiedMode ? "Active" : "Historical config"}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-400">Controlled Tools</span>
                <span className={unifiedMode ? "font-medium text-blue-300" : "font-medium text-slate-400"}>
                  {unifiedMode ? "Read-only" : "Historical config"}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-400">Conversation Memory</span>
                <Link
                  href="/account"
                  className="font-medium text-indigo-300 hover:text-indigo-200 hover:underline"
                >
                  Short-term + Persistent
                </Link>
              </div>
            </div>
          </section>

          {/* Controlled Tools & Approval Console */}
          <section
            data-testid="controlled-tools-panel"
            className="nexa-panel space-y-2.5 rounded-xl p-3.5"
          >
            <div className="flex items-center justify-between gap-2">
              <h3 className="font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-400">
                Authorized Tools
              </h3>
              <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                {availableTools.length}
              </span>
            </div>
            {availableTools.length === 0 ? (
              <p className="text-[11px] text-slate-400">
                No executable tools loaded yet.
              </p>
            ) : (
              <div className="space-y-2">
                <label className="block space-y-1">
                  <span className="text-[10px] text-slate-400">Select tool</span>
                  <select
                    data-testid="tool-select"
                    value={selectedToolName}
                    onChange={(e) => {
                      const nextName = e.target.value;
                      setSelectedToolName(nextName);
                      setToolArgsJson(DEFAULT_TOOL_ARGS[nextName] ?? "{}");
                      setPendingApproval(null);
                      setToolResult(null);
                      setToolError(null);
                    }}
                    className="w-full rounded-lg border border-slate-700 bg-[#070c1b] px-2 py-1.5 font-mono text-[11px] text-slate-100 focus:border-cyan-400 focus:outline-none"
                  >
                    {availableTools.map((tool) => (
                      <option key={tool.name} value={tool.name}>
                        {tool.name} ({tool.classification})
                      </option>
                    ))}
                  </select>
                </label>

                <label className="block space-y-1">
                  <span className="text-[10px] text-slate-400">Arguments (JSON)</span>
                  <textarea
                    data-testid="tool-arguments-input"
                    rows={3}
                    value={toolArgsJson}
                    onChange={(e) => {
                      setToolArgsJson(e.target.value);
                      setPendingApproval(null);
                    }}
                    className="nexa-scroll w-full rounded-lg border border-slate-700 bg-[#070c1b] p-2 font-mono text-[11px] text-slate-100 focus:border-cyan-400 focus:outline-none"
                  />
                </label>

                {pendingApproval ? (
                  <div
                    data-testid="tool-approval-prompt"
                    className="space-y-2 rounded-lg border border-amber-400/40 bg-amber-950/30 p-2.5 text-[11px] text-amber-100"
                  >
                    <p className="font-medium">
                      Approval required for{" "}
                      <span className="font-mono text-amber-200">
                        {pendingApproval.tool.name}
                      </span>
                    </p>
                    <p className="text-[10px] text-amber-200/80">
                      This action modifies persistent state and requires your explicit approval.
                    </p>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        data-testid="approve-tool-button"
                        disabled={toolExecuting}
                        onClick={() => {
                          const { tool, args } = pendingApproval;
                          toolExecSeqRef.current += 1;
                          const execSeq = toolExecSeqRef.current;
                          const execUserId = currentUserIdRef.current;
                          toolAbortRef.current?.abort();
                          const controller = new AbortController();
                          toolAbortRef.current = controller;
                          setToolExecuting(true);
                          setToolError(null);
                          void executeControlledTool(
                            {
                              tool_name: tool.name,
                              arguments: args,
                              approved: true,
                            },
                            controller.signal
                          )
                            .then((res) => {
                              if (
                                !mountedRef.current ||
                                toolExecSeqRef.current !== execSeq ||
                                currentUserIdRef.current !== execUserId
                              ) {
                                return;
                              }
                              setToolResult(res);
                              setPendingApproval(null);
                            })
                            .catch((err) => {
                              if (
                                !mountedRef.current ||
                                toolExecSeqRef.current !== execSeq ||
                                currentUserIdRef.current !== execUserId
                              ) {
                                return;
                              }
                              setToolError(
                                err instanceof ApiHttpError
                                  ? err.message
                                  : "Tool execution failed."
                              );
                            })
                            .finally(() => {
                              if (
                                mountedRef.current &&
                                toolExecSeqRef.current === execSeq &&
                                currentUserIdRef.current === execUserId
                              ) {
                                setToolExecuting(false);
                              }
                            });
                        }}
                        className="rounded-md bg-amber-400 px-2.5 py-1 text-[11px] font-semibold text-slate-950 hover:bg-amber-300 disabled:opacity-60"
                      >
                        {toolExecuting ? "Executing..." : "Approve & Execute"}
                      </button>
                      <button
                        type="button"
                        data-testid="reject-tool-button"
                        onClick={() => setPendingApproval(null)}
                        className="rounded-md border border-slate-600 px-2 py-1 text-[11px] text-slate-300 hover:text-white"
                      >
                        Reject
                      </button>
                    </div>
                  </div>
                ) : (
                  <button
                    type="button"
                    data-testid="run-tool-button"
                    disabled={toolExecuting || !selectedToolName}
                    onClick={() => {
                      setToolError(null);
                      setToolResult(null);
                      let parsedArgs: Record<string, unknown>;
                      try {
                        const rawParsed: unknown = JSON.parse(toolArgsJson || "{}");
                        if (!rawParsed || typeof rawParsed !== "object" || Array.isArray(rawParsed)) {
                          setToolError("Arguments must be a valid JSON object.");
                          return;
                        }
                        parsedArgs = rawParsed as Record<string, unknown>;
                      } catch {
                        setToolError("Malformed JSON arguments.");
                        return;
                      }
                      const chosen = availableTools.find((t) => t.name === selectedToolName);
                      if (!chosen) return;
                      if (chosen.classification === "requires_approval") {
                        setPendingApproval({ tool: chosen, args: parsedArgs });
                        return;
                      }
                      toolExecSeqRef.current += 1;
                      const execSeq = toolExecSeqRef.current;
                      const execUserId = currentUserIdRef.current;
                      toolAbortRef.current?.abort();
                      const controller = new AbortController();
                      toolAbortRef.current = controller;
                      setToolExecuting(true);
                      void executeControlledTool(
                        {
                          tool_name: chosen.name,
                          arguments: parsedArgs,
                          approved: false,
                        },
                        controller.signal
                      )
                        .then((res) => {
                          if (
                            !mountedRef.current ||
                            toolExecSeqRef.current !== execSeq ||
                            currentUserIdRef.current !== execUserId
                          ) {
                            return;
                          }
                          setToolResult(res);
                        })
                        .catch((err) => {
                          if (
                            !mountedRef.current ||
                            toolExecSeqRef.current !== execSeq ||
                            currentUserIdRef.current !== execUserId
                          ) {
                            return;
                          }
                          setToolError(
                            err instanceof ApiHttpError
                              ? err.message
                              : "Tool execution failed."
                          );
                        })
                        .finally(() => {
                          if (
                            mountedRef.current &&
                            toolExecSeqRef.current === execSeq &&
                            currentUserIdRef.current === execUserId
                          ) {
                            setToolExecuting(false);
                          }
                        });
                    }}
                    className="nexa-btn-primary w-full py-1.5 text-[11px]"
                  >
                    {toolExecuting ? "Running tool..." : "Run Tool"}
                  </button>
                )}

                {toolError && (
                  <p
                    role="alert"
                    data-testid="tool-execution-error"
                    className="rounded-lg border border-rose-500/35 bg-rose-950/30 p-2 text-[11px] text-rose-200"
                  >
                    {toolError}
                  </p>
                )}

                {toolResult && (
                  <div
                    data-testid="tool-execution-output"
                    className="space-y-1 rounded-lg border border-emerald-400/30 bg-emerald-950/20 p-2 text-[10px]"
                  >
                    <div className="flex items-center justify-between font-mono text-emerald-200">
                      <span>{toolResult.tool_name}</span>
                      <span>
                        {toolResult.status} · {toolResult.duration_ms}ms
                      </span>
                    </div>
                    {toolResult.data && (
                      <pre className="nexa-scroll max-h-28 overflow-auto whitespace-pre-wrap break-all font-mono text-[10px] text-slate-200">
                        {JSON.stringify(toolResult.data, null, 2)}
                      </pre>
                    )}
                  </div>
                )}
              </div>
            )}
          </section>

          {/* Knowledge Base Snapshot */}
          <section className="nexa-panel space-y-2.5 rounded-xl p-3.5">
            <div className="flex items-center justify-between gap-2">
              <h3 className="font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-400">
                Your Knowledge Base
              </h3>
              {statsLoading && (
                <span className="text-[10px] text-slate-500">Syncing...</span>
              )}
            </div>
            {statsError && (
              <p className="text-[11px] text-amber-300">{statsError}</p>
            )}
            <div className="grid grid-cols-3 gap-2 text-center">
              <Link
                href="/knowledge"
                className="nexa-inset rounded-lg p-2 transition hover:border-cyan-400/40"
              >
                <p className="nexa-tabular font-mono text-sm font-semibold text-white">
                  {stats.sourcesTotal ?? "—"}
                </p>
                <p className="text-[10px] text-slate-400">Sources</p>
              </Link>
              <Link
                href="/knowledge"
                className="nexa-inset rounded-lg p-2 transition hover:border-cyan-400/40"
              >
                <p className="nexa-tabular font-mono text-sm font-semibold text-white">
                  {stats.factsTotal ?? "—"}
                </p>
                <p className="text-[10px] text-slate-400">Facts</p>
              </Link>
              <Link
                href="/rules"
                className="nexa-inset rounded-lg p-2 transition hover:border-cyan-400/40"
              >
                <p className="nexa-tabular font-mono text-sm font-semibold text-white">
                  {stats.rulesTotal ?? "—"}
                </p>
                <p className="text-[10px] text-slate-400">Rules</p>
              </Link>
            </div>
            <div className="flex flex-wrap gap-3 text-[11px]">
              <Link
                href="/knowledge"
                className="text-cyan-300 hover:text-cyan-200 hover:underline"
              >
                Explore sources &amp; facts →
              </Link>
              <Link
                href="/rules"
                className="text-cyan-300 hover:text-cyan-200 hover:underline"
              >
                Test rules →
              </Link>
            </div>
          </section>

          {/* Latest Turn Activity */}
          <section className="nexa-panel space-y-2.5 rounded-xl p-3.5">
            <h3 className="font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-400">
              Latest Answer Trace
            </h3>
            {latestIntent && (
              <div className="flex items-center justify-between rounded-lg border border-cyan-400/20 bg-cyan-400/10 px-2.5 py-1.5 text-[11px]">
                <span className="text-slate-300">Intent Route</span>
                <span className="font-mono font-medium text-cyan-200">
                  {formatFriendlyIntentLabel(latestIntent.intent)}
                </span>
              </div>
            )}
            {latestGrounding ? (
              <div className="space-y-2">
                <ul className="space-y-1.5">
                  {latestSteps.map((step) => (
                    <li
                      key={step.id}
                      className="nexa-inset rounded-lg px-2.5 py-1.5"
                    >
                      <p className="font-medium text-slate-100">{step.title}</p>
                      <p className="mt-0.5 break-words text-[11px] text-slate-400">
                        {step.detail}
                      </p>
                    </li>
                  ))}
                </ul>
                {latestTools.length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {latestTools.map((item, idx) => (
                      <span
                        key={`${item.tool}-${idx}`}
                        title={
                          item.error
                            ? `${item.tool}: ${item.status} (${item.error})`
                            : `${item.tool}: ${item.status}`
                        }
                        className={
                          item.status === "succeeded"
                            ? "max-w-full break-words rounded-md border border-emerald-400/25 bg-emerald-400/10 px-2 py-0.5 text-[10px] text-emerald-300"
                            : "max-w-full break-words rounded-md border border-amber-400/30 bg-amber-400/10 px-2 py-0.5 text-[10px] text-amber-200"
                        }
                      >
                        {formatFriendlyToolName(item.tool)} · {item.status}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ) : latestTools.length > 0 ? (
              <ul className="space-y-1.5">
                {latestTools.map((item, idx) => (
                  <li
                    key={`${item.tool}-${idx}`}
                    title={
                      item.error
                        ? `${item.tool}: ${item.status} (${item.error})`
                        : `${item.tool}: ${item.status}`
                    }
                    className={
                      item.status === "succeeded"
                        ? "nexa-inset break-words rounded-lg border-emerald-400/25 px-2.5 py-1.5 text-[11px] text-emerald-300"
                        : "nexa-inset break-words rounded-lg border-amber-400/30 px-2.5 py-1.5 text-[11px] text-amber-200"
                    }
                  >
                    {formatFriendlyToolName(item.tool)} · {item.status}
                  </li>
                ))}
              </ul>
            ) : latestAssistantMsg ? (
              <p className="text-[11px] leading-relaxed text-slate-400">
                The latest reply answered directly without requiring stored
                knowledge or rule inference.
              </p>
            ) : (
              <p className="text-[11px] leading-relaxed text-slate-400">
                Ask Nexa-AI a question to inspect its intent route, retrieved
                facts, deterministic rules, and read-only tool runs.
              </p>
            )}
          </section>
        </div>
      </aside>
    </>
  );
}
