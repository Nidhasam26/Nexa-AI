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
        <div className="h-8 w-48 animate-pulse rounded-lg bg-slate-800/80" />
        <div className="h-48 animate-pulse rounded-2xl border border-slate-800 bg-slate-900/50" />
      </div>
    );
  }

  if (authStatus === "unauthenticated") {
    return (
      <div className="mx-auto max-w-md py-6">
        <div className="mb-5 text-center">
          <h1 className="text-2xl font-bold text-white">Agents</h1>
          <p className="mt-1 text-sm text-slate-400">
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
          <h1 className="text-2xl font-bold tracking-tight text-white">
            Agent Management
          </h1>
          <p className="mt-1 text-sm text-slate-400">
            Configure your private AI agents, instructions, Knowledge Grounding,
            and read-only Knowledge Tools.
          </p>
        </div>
        <Link
          href="/chat"
          className="rounded-lg bg-sky-500 px-3.5 py-2 text-xs font-semibold text-slate-950 transition hover:bg-sky-400"
        >
          Use Agent in Chat
        </Link>
      </div>

      <PrivateAgentManager key={user?.id ?? "anon"} open={true} inline={true} />

      {systemAgents.length > 0 && (
        <section className="space-y-3 rounded-2xl border border-slate-800 bg-slate-900/50 p-5">
          <h2 className="text-sm font-semibold text-white">
            Built-in System Agents (read-only)
          </h2>
          <ul className="grid gap-3 sm:grid-cols-2">
            {systemAgents.map((agent) => (
              <li
                key={agent.id}
                className="rounded-xl border border-slate-800 bg-slate-950/60 p-3.5"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold text-white">
                    {agent.name}
                  </span>
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                    {agent.slug}
                  </span>
                  <span className="rounded-full border border-slate-700 px-2 py-0.5 text-[10px] text-slate-300">
                    {agent.status}
                  </span>
                </div>
                {agent.description && (
                  <p className="mt-1 text-xs text-slate-400">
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
