"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { PrivateAgentManager } from "@/components/agents/PrivateAgentManager";
import { AuthForm } from "@/components/auth/AuthForm";
import { useAuth } from "@/context/AuthProvider";
import { listAgents } from "@/lib/agentApi";
import type { AgentResponse } from "@/types/agent";

export default function AgentsPage() {
  const { status: authStatus, user } = useAuth();
  const [systemAgents, setSystemAgents] = useState<AgentResponse[]>([]);

  useEffect(() => {
    if (authStatus !== "authenticated") {
      setSystemAgents([]);
      return;
    }
    const controller = new AbortController();
    void listAgents({ scope: "system", limit: 20 }, controller.signal)
      .then((page) => setSystemAgents(page.items))
      .catch(() => {
        // Ignore abort / non-critical system agent preview error
      });
    return () => controller.abort();
  }, [authStatus, user?.id]);

  if (authStatus === "loading") {
    return (
      <div className="space-y-4">
        <div className="h-8 w-48 animate-pulse rounded-lg bg-slate-200 dark:bg-slate-800/80" />
        <div className="h-48 animate-pulse rounded-2xl border border-[var(--nexa-border)] bg-[var(--nexa-surface)]" />
      </div>
    );
  }

  if (authStatus === "unauthenticated") {
    return (
      <div className="mx-auto max-w-md py-6">
        <div className="mb-5 text-center">
          <h1 className="text-2xl font-bold text-[var(--nexa-text-heading)]">Agents</h1>
          <p className="mt-1 text-sm text-[var(--nexa-text-muted)]">
            Sign in to create and configure private AI agents with knowledge
            grounding.
          </p>
        </div>
        <AuthForm />
      </div>
    );
  }

  return (
    <div className="space-y-6" data-testid="agents-page">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-[var(--nexa-text-heading)]">
            Agent Management
          </h1>
          <p className="mt-1 text-sm text-[var(--nexa-text-muted)]">
            Configure your private AI agents, instructions, Knowledge Grounding,
            and read-only Knowledge Tools.
          </p>
        </div>
        <Link
          href="/chat"
          className="nexa-btn-primary px-3.5 py-2 text-xs"
        >
          Use Agent in Chat
        </Link>
      </div>

      <PrivateAgentManager key={user?.id ?? "anon"} open={true} inline={true} />

      {systemAgents.length > 0 && (
        <section className="nexa-panel space-y-3 p-5">
          <h2 className="text-sm font-semibold text-[var(--nexa-text-heading)]">
            Built-in System Agents (read-only)
          </h2>
          <ul className="grid gap-3 sm:grid-cols-2">
            {systemAgents.map((agent) => (
              <li
                key={agent.id}
                className="nexa-inset p-3.5"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold text-[var(--nexa-text-heading)]">
                    {agent.name}
                  </span>
                  <span className="rounded bg-[var(--nexa-surface)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--nexa-text-secondary)] border border-[var(--nexa-border)]">
                    {agent.slug}
                  </span>
                  <span className="rounded-full border border-[var(--nexa-border-strong)] px-2 py-0.5 text-[10px] text-[var(--nexa-text-muted)]">
                    {agent.status}
                  </span>
                </div>
                {agent.description && (
                  <p className="mt-1 text-xs text-[var(--nexa-text-muted)]">
                    {agent.description}
                  </p>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
