"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { shouldCommitAsyncLoad } from "@/components/agents/AgentSelector";
import {
  createPrivateAgent,
  deletePrivateAgent,
  getAgent,
  listAgents,
  updatePrivateAgent,
} from "@/lib/agentApi";
import { ApiHttpError } from "@/lib/api";
import type {
  AgentResponse,
  CreatePrivateAgentRequest,
  ListableAgentStatus,
  UpdatePrivateAgentRequest,
} from "@/types/agent";

const PRIVATE_AGENT_PAGE_SIZE = 50;

interface PrivateAgentManagerProps {
  open: boolean;
  onClose: () => void;
  onAgentsChanged: () => Promise<void> | void;
}

interface AgentFormState {
  slug: string;
  name: string;
  description: string;
  system_instructions: string;
  temperature: string;
  max_output_tokens: string;
  top_p: string;
  status: ListableAgentStatus;
}

const EMPTY_FORM: AgentFormState = {
  slug: "",
  name: "",
  description: "",
  system_instructions: "",
  temperature: "",
  max_output_tokens: "",
  top_p: "",
  status: "active",
};

function formFromAgent(agent: AgentResponse): AgentFormState {
  return {
    slug: agent.slug,
    name: agent.name,
    description: agent.description,
    system_instructions: agent.system_instructions,
    temperature: agent.temperature !== null ? String(agent.temperature) : "",
    max_output_tokens:
      agent.max_output_tokens !== null ? String(agent.max_output_tokens) : "",
    top_p: agent.top_p !== null ? String(agent.top_p) : "",
    status: agent.status === "disabled" ? "disabled" : "active",
  };
}

function formatAgentApiError(error: unknown, fallback: string): string {
  if (error instanceof ApiHttpError) {
    return error.requestId
      ? `${error.message} (request_id=${error.requestId})`
      : error.message;
  }
  return fallback;
}

function parseOptionalFloat(
  raw: string,
  fieldLabel: string
): { ok: true; value: number | null } | { ok: false; error: string } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { ok: true, value: null };
  }
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) {
    return { ok: false, error: `${fieldLabel} must be a finite number.` };
  }
  return { ok: true, value: parsed };
}

function parseOptionalInt(
  raw: string,
  fieldLabel: string
): { ok: true; value: number | null } | { ok: false; error: string } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { ok: true, value: null };
  }
  if (!/^\d+$/.test(trimmed)) {
    return { ok: false, error: `${fieldLabel} must be a positive integer.` };
  }
  const parsed = Number(trimmed);
  if (!Number.isSafeInteger(parsed) || parsed < 1) {
    return { ok: false, error: `${fieldLabel} must be an integer >= 1.` };
  }
  return { ok: true, value: parsed };
}

export function PrivateAgentManager({
  open,
  onClose,
  onAgentsChanged,
}: PrivateAgentManagerProps) {
  const [agents, setAgents] = useState<AgentResponse[]>([]);
  const [totalAgents, setTotalAgents] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [listError, setListError] = useState<string | null>(null);

  const [mode, setMode] = useState<"list" | "create" | "edit">("list");
  const [editingAgent, setEditingAgent] = useState<AgentResponse | null>(null);
  const [form, setForm] = useState<AgentFormState>(EMPTY_FORM);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [versionConflict, setVersionConflict] = useState(false);
  const [reloadingLatest, setReloadingLatest] = useState(false);

  const [busyAgentId, setBusyAgentId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [actionMessage, setActionMessage] = useState<string | null>(null);

  const dialogRef = useRef<HTMLDivElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const loadSeqRef = useRef(0);
  const loadAbortRef = useRef<AbortController | null>(null);

  const loadPrivateAgents = useCallback(async (append = false, offset = 0) => {
    const seq = ++loadSeqRef.current;
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    if (append) {
      setLoadingMore(true);
    } else {
      setLoading(true);
      setListError(null);
    }
    try {
      const page = await listAgents(
        {
          scope: "user",
          limit: PRIVATE_AGENT_PAGE_SIZE,
          offset,
        },
        controller.signal
      );
      if (!shouldCommitAsyncLoad(seq, loadSeqRef.current, controller.signal.aborted)) {
        return;
      }
      setAgents((prev) => (append ? [...prev, ...page.items] : page.items));
      setTotalAgents(page.total);
      setHasMore(page.has_more);
    } catch (error) {
      if (!shouldCommitAsyncLoad(seq, loadSeqRef.current, controller.signal.aborted)) {
        return;
      }
      setListError(
        formatAgentApiError(error, "Unable to load your private agents.")
      );
    } finally {
      if (seq === loadSeqRef.current) {
        setLoading(false);
        setLoadingMore(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!open) {
      loadSeqRef.current += 1;
      loadAbortRef.current?.abort();
      return;
    }
    previousFocusRef.current =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    setMode("list");
    setEditingAgent(null);
    setForm(EMPTY_FORM);
    setFormError(null);
    setVersionConflict(false);
    setConfirmDeleteId(null);
    setActionMessage(null);
    void loadPrivateAgents(false, 0);

    const focusTimer = setTimeout(() => {
      closeButtonRef.current?.focus();
    }, 0);

    return () => {
      clearTimeout(focusTimer);
      loadSeqRef.current += 1;
      loadAbortRef.current?.abort();
      previousFocusRef.current?.focus();
    };
  }, [open, loadPrivateAgents]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key === "Tab" && dialogRef.current) {
        const focusable = dialogRef.current.querySelectorAll<HTMLElement>(
          'button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'
        );
        if (focusable.length === 0) {
          return;
        }
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open, onClose]);

  if (!open) {
    return null;
  }

  const startCreate = () => {
    setMode("create");
    setEditingAgent(null);
    setForm(EMPTY_FORM);
    setFormError(null);
    setVersionConflict(false);
    setActionMessage(null);
  };

  const startEdit = (agent: AgentResponse) => {
    setMode("edit");
    setEditingAgent(agent);
    setForm(formFromAgent(agent));
    setFormError(null);
    setVersionConflict(false);
    setActionMessage(null);
  };

  const handleReloadLatest = async () => {
    if (!editingAgent || reloadingLatest) {
      return;
    }
    setReloadingLatest(true);
    setFormError(null);
    try {
      const fresh = await getAgent(editingAgent.id);
      setEditingAgent(fresh);
      setForm(formFromAgent(fresh));
      setVersionConflict(false);
      setAgents((prev) =>
        prev.map((item) => (item.id === fresh.id ? fresh : item))
      );
      setActionMessage(`Loaded latest version (v${fresh.version}).`);
    } catch (error) {
      setFormError(
        formatAgentApiError(error, "Unable to reload the latest agent state.")
      );
    } finally {
      setReloadingLatest(false);
    }
  };

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (submitting) {
      return;
    }
    setFormError(null);
    setVersionConflict(false);
    setActionMessage(null);

    const parsedTemp = parseOptionalFloat(form.temperature, "Temperature");
    if (!parsedTemp.ok) {
      setFormError(parsedTemp.error);
      return;
    }
    const parsedMaxTokens = parseOptionalInt(
      form.max_output_tokens,
      "Max output tokens"
    );
    if (!parsedMaxTokens.ok) {
      setFormError(parsedMaxTokens.error);
      return;
    }
    const parsedTopP = parseOptionalFloat(form.top_p, "Top-p");
    if (!parsedTopP.ok) {
      setFormError(parsedTopP.error);
      return;
    }

    setSubmitting(true);
    try {
      if (mode === "create") {
        const payload: CreatePrivateAgentRequest = {
          slug: form.slug.trim(),
          name: form.name.trim(),
          description: form.description.trim(),
          system_instructions: form.system_instructions,
          temperature: parsedTemp.value,
          max_output_tokens: parsedMaxTokens.value,
          top_p: parsedTopP.value,
        };
        const created = await createPrivateAgent(payload);
        await loadPrivateAgents(false, 0);
        await onAgentsChanged();
        setMode("list");
        setActionMessage(`Created private agent "${created.name}".`);
      } else if (mode === "edit" && editingAgent) {
        const payload: UpdatePrivateAgentRequest = {
          expected_version: editingAgent.version,
          name: form.name.trim(),
          description: form.description.trim(),
          system_instructions: form.system_instructions,
          temperature: parsedTemp.value,
          max_output_tokens: parsedMaxTokens.value,
          top_p: parsedTopP.value,
          status: form.status,
        };
        const updated = await updatePrivateAgent(editingAgent.id, payload);
        await loadPrivateAgents(false, 0);
        await onAgentsChanged();
        setMode("list");
        setEditingAgent(null);
        setActionMessage(
          `Updated "${updated.name}" (v${updated.version}).`
        );
      }
    } catch (error) {
      if (
        error instanceof ApiHttpError &&
        error.status === 409 &&
        error.code === "agent_version_conflict"
      ) {
        setVersionConflict(true);
      }
      setFormError(
        formatAgentApiError(error, "Unable to save private agent changes.")
      );
    } finally {
      setSubmitting(false);
    }
  };

  const handleToggleStatus = async (agent: AgentResponse) => {
    if (busyAgentId) {
      return;
    }
    const nextStatus: ListableAgentStatus =
      agent.status === "active" ? "disabled" : "active";
    setBusyAgentId(agent.id);
    setListError(null);
    setActionMessage(null);
    try {
      const updated = await updatePrivateAgent(agent.id, {
        expected_version: agent.version,
        status: nextStatus,
      });
      await loadPrivateAgents(false, 0);
      await onAgentsChanged();
      setActionMessage(
        `${updated.name} is now ${updated.status} (v${updated.version}).`
      );
    } catch (error) {
      setListError(
        formatAgentApiError(error, "Unable to update private agent status.")
      );
      if (
        error instanceof ApiHttpError &&
        error.status === 409 &&
        error.code === "agent_version_conflict"
      ) {
        await loadPrivateAgents(false, 0);
      }
    } finally {
      setBusyAgentId(null);
    }
  };

  const handleConfirmDelete = async (agent: AgentResponse) => {
    if (busyAgentId) {
      return;
    }
    setBusyAgentId(agent.id);
    setListError(null);
    setActionMessage(null);
    try {
      await deletePrivateAgent(agent.id);
      setConfirmDeleteId(null);
      await loadPrivateAgents(false, 0);
      await onAgentsChanged();
      setActionMessage(`Deleted private agent "${agent.name}".`);
    } catch (error) {
      setListError(
        formatAgentApiError(error, "Unable to delete private agent.")
      );
    } finally {
      setBusyAgentId(null);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="private-agent-manager-title"
      data-testid="private-agent-manager-dialog"
    >
      <div
        className="fixed inset-0 bg-black/75 backdrop-blur-xs"
        onClick={onClose}
      />

      <div
        ref={dialogRef}
        className="relative z-10 flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-slate-800 bg-slate-950 shadow-2xl shadow-black/70"
      >
        <div className="flex items-center justify-between gap-3 border-b border-slate-800 px-5 py-4">
          <div>
            <h2
              id="private-agent-manager-title"
              className="text-base font-semibold text-white"
            >
              My Private Agents
            </h2>
            <p className="mt-0.5 text-xs text-slate-400">
              Create and manage your personal AI agent configurations.
            </p>
          </div>
          <div className="flex items-center gap-2">
            {mode === "list" && (
              <button
                type="button"
                onClick={startCreate}
                className="rounded-lg bg-sky-500 px-3 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-sky-400"
              >
                New Private Agent
              </button>
            )}
            <button
              ref={closeButtonRef}
              type="button"
              onClick={onClose}
              aria-label="Close private agent manager"
              className="rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-300 transition hover:bg-slate-800 hover:text-white"
            >
              Close
            </button>
          </div>
        </div>

        <div className="nexa-scroll flex-1 overflow-y-auto p-5">
          {actionMessage && (
            <div
              role="status"
              className="mb-4 rounded-xl border border-emerald-500/35 bg-emerald-950/25 px-3.5 py-2.5 text-xs text-emerald-200"
            >
              {actionMessage}
            </div>
          )}

          {mode === "list" ? (
            <div className="space-y-3">
              {listError && (
                <div
                  role="alert"
                  className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-500/35 bg-rose-950/30 px-3.5 py-2.5 text-xs text-rose-200"
                >
                  <span>{listError}</span>
                  <button
                    type="button"
                    onClick={() => void loadPrivateAgents(false, 0)}
                    className="font-semibold text-rose-300 underline-offset-2 hover:underline"
                  >
                    Retry
                  </button>
                </div>
              )}

              {loading && (
                <div className="py-8 text-center text-xs text-slate-400">
                  Loading your private agents...
                </div>
              )}

              {!loading && agents.length === 0 && !listError && (
                <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-6 text-center">
                  <p className="text-sm font-medium text-slate-200">
                    No private agents yet
                  </p>
                  <p className="mt-1 text-xs text-slate-400">
                    Create a private agent to customize instructions and
                    sampling parameters for your conversations.
                  </p>
                  <button
                    type="button"
                    onClick={startCreate}
                    className="mt-4 rounded-lg bg-sky-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-sky-400"
                  >
                    Create private agent
                  </button>
                </div>
              )}

              {!loading && agents.length > 0 && (
                <div className="space-y-2.5">
                  <p className="text-[11px] text-slate-400">
                    Showing {agents.length} of {totalAgents} private agent
                    {totalAgents === 1 ? "" : "s"}
                  </p>
                  <ul className="space-y-2.5">
                    {agents.map((agent) => {
                      const isBusy = busyAgentId === agent.id;
                      const isConfirmingDelete = confirmDeleteId === agent.id;
                      return (
                        <li
                          key={agent.id}
                          data-testid={`private-agent-item-${agent.slug}`}
                          className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5"
                        >
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <div className="min-w-0 flex-1">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="truncate text-sm font-semibold text-white">
                                  {agent.name}
                                </span>
                                <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[11px] text-slate-300">
                                  {agent.slug}
                                </span>
                                <span
                                  className={
                                    agent.status === "active"
                                      ? "rounded-full border border-emerald-500/35 bg-emerald-500/15 px-2 py-0.5 text-[10px] font-medium text-emerald-300"
                                      : "rounded-full border border-amber-500/35 bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-300"
                                  }
                                >
                                  {agent.status}
                                </span>
                                <span className="font-mono text-[11px] text-slate-500">
                                  v{agent.version}
                                </span>
                              </div>
                              {agent.description && (
                                <p className="mt-1 text-xs text-slate-400">
                                  {agent.description}
                                </p>
                              )}
                            </div>

                            {isConfirmingDelete ? (
                              <div className="flex items-center gap-1.5">
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() =>
                                    void handleConfirmDelete(agent)
                                  }
                                  className="rounded-lg bg-rose-500 px-2.5 py-1 text-xs font-semibold text-white transition hover:bg-rose-400 disabled:opacity-50"
                                >
                                  {isBusy ? "Deleting..." : "Confirm delete"}
                                </button>
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() => setConfirmDeleteId(null)}
                                  className="rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-800"
                                >
                                  Cancel
                                </button>
                              </div>
                            ) : (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() => startEdit(agent)}
                                  className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 transition hover:bg-slate-800 disabled:opacity-50"
                                >
                                  Edit
                                </button>
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() => void handleToggleStatus(agent)}
                                  className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 transition hover:bg-slate-800 disabled:opacity-50"
                                >
                                  {agent.status === "active"
                                    ? "Disable"
                                    : "Enable"}
                                </button>
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() => setConfirmDeleteId(agent.id)}
                                  className="rounded-lg border border-rose-500/35 bg-rose-950/20 px-2.5 py-1 text-xs font-medium text-rose-300 transition hover:bg-rose-950/50 disabled:opacity-50"
                                >
                                  Delete
                                </button>
                              </div>
                            )}
                          </div>
                        </li>
                      );
                    })}
                  </ul>

                  {hasMore && (
                    <button
                      type="button"
                      disabled={loadingMore}
                      onClick={() =>
                        void loadPrivateAgents(true, agents.length)
                      }
                      className="w-full rounded-lg border border-slate-800 bg-slate-900/70 py-2 text-xs font-medium text-slate-300 transition hover:bg-slate-800 disabled:opacity-50"
                    >
                      {loadingMore ? "Loading..." : "Load more private agents"}
                    </button>
                  )}
                </div>
              )}
            </div>
          ) : (
            <form
              onSubmit={(event) => void handleSubmit(event)}
              className="space-y-4"
            >
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-semibold text-white">
                  {mode === "create"
                    ? "Create Private Agent"
                    : `Edit Private Agent (v${editingAgent?.version ?? 1})`}
                </h3>
                <button
                  type="button"
                  onClick={() => {
                    setMode("list");
                    setEditingAgent(null);
                    setFormError(null);
                    setVersionConflict(false);
                  }}
                  className="text-xs text-slate-400 hover:text-slate-200"
                >
                  Back to list
                </button>
              </div>

              {formError && (
                <div
                  role="alert"
                  className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-500/35 bg-rose-950/30 px-3.5 py-2.5 text-xs text-rose-200"
                >
                  <span>{formError}</span>
                  {versionConflict && editingAgent && (
                    <button
                      type="button"
                      disabled={reloadingLatest}
                      onClick={() => void handleReloadLatest()}
                      className="rounded-md border border-rose-400/50 bg-rose-500/20 px-2.5 py-1 font-semibold text-rose-100 hover:bg-rose-500/30 disabled:opacity-50"
                    >
                      {reloadingLatest ? "Reloading..." : "Reload latest"}
                    </button>
                  )}
                </div>
              )}

              <div className="grid gap-4 sm:grid-cols-2">
                <div>
                  <label
                    htmlFor="agent-form-slug"
                    className="block text-xs font-medium text-slate-300"
                  >
                    Slug {mode === "edit" ? "(immutable)" : ""}
                  </label>
                  <input
                    id="agent-form-slug"
                    type="text"
                    required
                    disabled={mode === "edit" || submitting}
                    value={form.slug}
                    onChange={(event) =>
                      setForm((prev) => ({
                        ...prev,
                        slug: event.target.value,
                      }))
                    }
                    placeholder="e.g. code-helper"
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 font-mono text-xs text-white placeholder:text-slate-500 focus:border-sky-500 focus:outline-none disabled:opacity-60"
                  />
                </div>

                <div>
                  <label
                    htmlFor="agent-form-name"
                    className="block text-xs font-medium text-slate-300"
                  >
                    Name
                  </label>
                  <input
                    id="agent-form-name"
                    type="text"
                    required
                    disabled={submitting}
                    value={form.name}
                    onChange={(event) =>
                      setForm((prev) => ({
                        ...prev,
                        name: event.target.value,
                      }))
                    }
                    placeholder="Code Helper"
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white placeholder:text-slate-500 focus:border-sky-500 focus:outline-none disabled:opacity-60"
                  />
                </div>
              </div>

              <div>
                <label
                  htmlFor="agent-form-description"
                  className="block text-xs font-medium text-slate-300"
                >
                  Description
                </label>
                <input
                  id="agent-form-description"
                  type="text"
                  disabled={submitting}
                  value={form.description}
                  onChange={(event) =>
                    setForm((prev) => ({
                      ...prev,
                      description: event.target.value,
                    }))
                  }
                  placeholder="Short summary of this agent's role"
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white placeholder:text-slate-500 focus:border-sky-500 focus:outline-none disabled:opacity-60"
                />
              </div>

              <div>
                <label
                  htmlFor="agent-form-instructions"
                  className="block text-xs font-medium text-slate-300"
                >
                  System Instructions
                </label>
                <textarea
                  id="agent-form-instructions"
                  rows={4}
                  disabled={submitting}
                  value={form.system_instructions}
                  onChange={(event) =>
                    setForm((prev) => ({
                      ...prev,
                      system_instructions: event.target.value,
                    }))
                  }
                  placeholder="Optional behavior guidance applied beneath server baseline policy"
                  className="nexa-scroll mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white placeholder:text-slate-500 focus:border-sky-500 focus:outline-none disabled:opacity-60"
                />
              </div>

              <div className="grid gap-3 sm:grid-cols-3">
                <div>
                  <label
                    htmlFor="agent-form-temperature"
                    className="block text-xs font-medium text-slate-300"
                  >
                    Temperature (0–2)
                  </label>
                  <input
                    id="agent-form-temperature"
                    type="text"
                    inputMode="decimal"
                    disabled={submitting}
                    value={form.temperature}
                    onChange={(event) =>
                      setForm((prev) => ({
                        ...prev,
                        temperature: event.target.value,
                      }))
                    }
                    placeholder="Default"
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
                  />
                </div>

                <div>
                  <label
                    htmlFor="agent-form-max-tokens"
                    className="block text-xs font-medium text-slate-300"
                  >
                    Max Output Tokens
                  </label>
                  <input
                    id="agent-form-max-tokens"
                    type="text"
                    inputMode="numeric"
                    disabled={submitting}
                    value={form.max_output_tokens}
                    onChange={(event) =>
                      setForm((prev) => ({
                        ...prev,
                        max_output_tokens: event.target.value,
                      }))
                    }
                    placeholder="Server default"
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
                  />
                </div>

                <div>
                  <label
                    htmlFor="agent-form-top-p"
                    className="block text-xs font-medium text-slate-300"
                  >
                    Top-p (0–1)
                  </label>
                  <input
                    id="agent-form-top-p"
                    type="text"
                    inputMode="decimal"
                    disabled={submitting}
                    value={form.top_p}
                    onChange={(event) =>
                      setForm((prev) => ({
                        ...prev,
                        top_p: event.target.value,
                      }))
                    }
                    placeholder="Default"
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
                  />
                </div>
              </div>

              {mode === "edit" && (
                <div>
                  <label
                    htmlFor="agent-form-status"
                    className="block text-xs font-medium text-slate-300"
                  >
                    Status
                  </label>
                  <select
                    id="agent-form-status"
                    disabled={submitting}
                    value={form.status}
                    onChange={(event) =>
                      setForm((prev) => ({
                        ...prev,
                        status:
                          event.target.value === "disabled"
                            ? "disabled"
                            : "active",
                      }))
                    }
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white focus:border-sky-500 focus:outline-none"
                  >
                    <option value="active">Active</option>
                    <option value="disabled">Disabled</option>
                  </select>
                </div>
              )}

              <div className="flex items-center justify-end gap-2 pt-2">
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() => {
                    setMode("list");
                    setEditingAgent(null);
                    setFormError(null);
                    setVersionConflict(false);
                  }}
                  className="rounded-lg border border-slate-700 px-3.5 py-2 text-xs font-medium text-slate-300 hover:bg-slate-800"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={
                    submitting || !form.name.trim() || !form.slug.trim()
                  }
                  className="rounded-lg bg-sky-500 px-4 py-2 text-xs font-semibold text-slate-950 transition hover:bg-sky-400 disabled:opacity-50"
                >
                  {submitting
                    ? "Saving..."
                    : mode === "create"
                      ? "Create Agent"
                      : "Save Changes"}
                </button>
              </div>
            </form>
          )}
        </div>
      </div>
    </div>
  );
}
