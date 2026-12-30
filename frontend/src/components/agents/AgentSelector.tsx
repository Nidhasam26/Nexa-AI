"use client";

import type { AgentResponse, ConversationAgentSummary } from "@/types/agent";

export const STANDARD_CHAT_OPTION_VALUE = "__standard_chat__";

export function resolveDefaultAgentId(
  agents: readonly AgentResponse[]
): string | null {
  const defaultSystemAgent = agents.find(
    (agent) =>
      agent.status === "active" &&
      agent.scope === "system" &&
      agent.is_default
  );
  return defaultSystemAgent ? defaultSystemAgent.id : null;
}

export function shouldCommitAsyncLoad(
  requestSeq: number,
  currentSeq: number,
  aborted: boolean
): boolean {
  return !aborted && requestSeq === currentSeq;
}

export function resolvePreservedConversationSelection(
  items: readonly { id: string }[],
  currentId: string | null,
  preserveNullSelection: boolean
): string | null {
  if (preserveNullSelection && currentId === null) {
    return null;
  }
  if (currentId && items.some((item) => item.id === currentId)) {
    return currentId;
  }
  return items[0]?.id ?? null;
}

export function shouldAwaitAgentLoadOnSubmit(options: {
  hasUserSelected: boolean;
  agentsLoaded: boolean;
  hasInFlightLoad: boolean;
}): boolean {
  return (
    !options.hasUserSelected &&
    (!options.agentsLoaded || options.hasInFlightLoad)
  );
}

export function resolveNewConversationAgentId(options: {
  draftAgentId: string | null;
  hasUserSelected: boolean;
  resolvedAgents: readonly AgentResponse[] | null;
}): string | null {
  if (!options.hasUserSelected && options.resolvedAgents !== null) {
    return resolveDefaultAgentId(options.resolvedAgents);
  }
  return options.draftAgentId;
}

export function formatAgentOptionLabel(
  agent: Pick<AgentResponse, "name" | "scope" | "is_default" | "status">
): string {
  const tags: string[] = [];
  if (agent.is_default) {
    tags.push("Default");
  }
  if (agent.status !== "active") {
    tags.push(agent.status);
  }
  return tags.length > 0 ? `${agent.name} (${tags.join(", ")})` : agent.name;
}

interface AgentSelectorProps {
  id?: string;
  ariaLabel?: string;
  dataTestId?: string;
  agents: readonly AgentResponse[];
  selectedAgentId: string | null;
  boundAgentSummary?: ConversationAgentSummary | null;
  disabled?: boolean;
  loading?: boolean;
  error?: string | null;
  compact?: boolean;
  onChange: (nextAgentId: string | null) => void;
  onRetryLoad?: () => void;
}

export function AgentSelector({
  id,
  ariaLabel = "Select AI agent",
  dataTestId = "agent-selector",
  agents,
  selectedAgentId,
  boundAgentSummary = null,
  disabled = false,
  loading = false,
  error = null,
  compact = false,
  onChange,
  onRetryLoad,
}: AgentSelectorProps) {
  const activeAgents = agents.filter((agent) => agent.status === "active");
  const systemAgents = activeAgents.filter((agent) => agent.scope === "system");
  const privateAgents = activeAgents.filter((agent) => agent.scope === "user");

  const selectedInActiveList =
    selectedAgentId !== null &&
    activeAgents.some((agent) => agent.id === selectedAgentId);

  const selectValue =
    selectedAgentId === null ? STANDARD_CHAT_OPTION_VALUE : selectedAgentId;

  const unavailableLabel = (() => {
    if (selectedAgentId === null || selectedInActiveList) {
      return null;
    }
    if (boundAgentSummary && boundAgentSummary.id === selectedAgentId) {
      return `${boundAgentSummary.name} (${boundAgentSummary.status})`;
    }
    return "Unavailable agent";
  })();

  return (
    <div className="flex min-w-0 items-center gap-2">
      <select
        id={id}
        data-testid={dataTestId}
        aria-label={ariaLabel}
        value={selectValue}
        disabled={disabled || (loading && activeAgents.length === 0)}
        onChange={(event) => {
          const raw = event.target.value;
          onChange(raw === STANDARD_CHAT_OPTION_VALUE ? null : raw);
        }}
        className={
          compact
            ? "max-w-[190px] truncate rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-surface)] px-2.5 py-1 text-xs font-medium text-[var(--nexa-text)] transition hover:border-[var(--nexa-border-accent)] focus:border-[var(--nexa-accent)] focus:outline-none disabled:cursor-not-allowed disabled:opacity-55 sm:max-w-[230px]"
            : "min-w-0 flex-1 rounded-xl border border-[var(--nexa-border-strong)] bg-[var(--nexa-surface)] px-3 py-2 text-sm font-medium text-[var(--nexa-text)] transition hover:border-[var(--nexa-border-accent)] focus:border-[var(--nexa-accent)] focus:outline-none disabled:cursor-not-allowed disabled:opacity-55"
        }
      >
        {unavailableLabel && selectedAgentId && (
          <option value={selectedAgentId} disabled>
            {unavailableLabel}
          </option>
        )}

        <option value={STANDARD_CHAT_OPTION_VALUE}>
          Standard Chat (No Agent)
        </option>

        {systemAgents.length > 0 && (
          <optgroup label="System Agents">
            {systemAgents.map((agent) => (
              <option key={agent.id} value={agent.id}>
                {formatAgentOptionLabel(agent)}
              </option>
            ))}
          </optgroup>
        )}

        {privateAgents.length > 0 && (
          <optgroup label="My Private Agents">
            {privateAgents.map((agent) => (
              <option key={agent.id} value={agent.id}>
                {formatAgentOptionLabel(agent)}
              </option>
            ))}
          </optgroup>
        )}
      </select>

      {loading && (
        <span
          className="shrink-0 text-[11px] text-[var(--nexa-text-muted)]"
          aria-live="polite"
        >
          Loading...
        </span>
      )}

      {error && onRetryLoad && (
        <button
          type="button"
          onClick={onRetryLoad}
          className="shrink-0 rounded-md border border-rose-500/40 bg-rose-50 px-2 py-1 text-[11px] font-medium text-rose-800 transition hover:bg-rose-100 dark:bg-rose-950/30 dark:text-rose-200 dark:hover:bg-rose-950/60"
        >
          Retry
        </button>
      )}
    </div>
  );
}
