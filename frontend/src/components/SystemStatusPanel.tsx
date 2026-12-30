"use client";

import { useCallback, useEffect, useState } from "react";
import {
  ApiHttpError,
  fetchHealthReport,
  fetchSystemModules,
  getApiDisplayEndpoint,
} from "@/lib/api";
import type { HealthReport, SystemModulesReport } from "@/types/system";

type LoadState =
  | { kind: "loading" }
  | { kind: "connected"; health: HealthReport; modules: SystemModulesReport }
  | { kind: "api_error"; status: number; code?: string; message: string; requestId?: string | null }
  | { kind: "offline"; reason: string };

export function SystemStatusPanel() {
  const [state, setState] = useState<LoadState>({ kind: "loading" });

  const loadStatus = useCallback(async () => {
    setState({ kind: "loading" });
    try {
      const [health, modules] = await Promise.all([
        fetchHealthReport(),
        fetchSystemModules(),
      ]);
      setState({ kind: "connected", health, modules });
    } catch (error) {
      if (error instanceof ApiHttpError) {
        if (
          error.code === "upstream_unavailable" ||
          error.code === "upstream_timeout"
        ) {
          setState({ kind: "offline", reason: error.message });
          return;
        }
        setState({
          kind: "api_error",
          status: error.status,
          code: error.code,
          message: error.message,
          requestId: error.requestId,
        });
        return;
      }
      const isTimeout =
        error instanceof Error &&
        (error.name === "AbortError" ||
          error.message.toLowerCase().includes("abort"));
      const message = isTimeout
        ? "Health check timed out while waiting for backend/database readiness probes."
        : error instanceof Error
          ? error.message
          : "Unable to reach backend API.";
      setState({ kind: "offline", reason: message });
    }
  }, []);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  return (
    <section className="space-y-6">
      <div className="nexa-panel flex flex-wrap items-center justify-between gap-4 p-5">
        <div>
          <h2 className="text-lg font-semibold text-[var(--nexa-text-heading)]">
            Backend Connectivity
          </h2>
          <p className="text-sm text-[var(--nexa-text-muted)]">
            API Endpoint:{" "}
            <code className="rounded bg-[var(--nexa-inset)] px-1.5 py-0.5 text-[var(--nexa-accent-text)]">
              {getApiDisplayEndpoint()}
            </code>
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadStatus()}
          className="nexa-btn-secondary px-4 py-2 text-sm"
        >
          Refresh Status
        </button>
      </div>

      {state.kind === "loading" && (
        <div className="nexa-panel p-6 text-sm text-[var(--nexa-text-muted)]">
          Checking backend health and module registry...
        </div>
      )}

      {state.kind === "api_error" && (
        <div
          role="alert"
          className="rounded-xl border border-rose-500/30 bg-rose-50 p-6 dark:bg-rose-950/20"
        >
          <p className="font-medium text-rose-800 dark:text-rose-300">
            Backend API returned an error (HTTP {state.status})
          </p>
          <p className="mt-1 text-sm text-rose-700 dark:text-rose-200/80">{state.message}</p>
          {(state.code || state.requestId) && (
            <p className="mt-3 font-mono text-xs text-[var(--nexa-text-muted)]">
              {state.code ? `code=${state.code}` : ""}
              {state.code && state.requestId ? " | " : ""}
              {state.requestId ? `request_id=${state.requestId}` : ""}
            </p>
          )}
        </div>
      )}

      {state.kind === "offline" && (
        <div className="rounded-xl border border-amber-500/30 bg-amber-50 p-6 dark:bg-amber-950/20">
          <p className="font-medium text-amber-800 dark:text-amber-300">
            {state.reason.toLowerCase().includes("timed out")
              ? "Backend health check timed out"
              : "Backend API is currently unreachable"}
          </p>
          <p className="mt-1 text-sm text-amber-700 dark:text-amber-200/80">{state.reason}</p>
          <p className="mt-3 text-xs text-[var(--nexa-text-muted)]">
            Start the FastAPI backend locally with{" "}
            <code className="rounded bg-[var(--nexa-inset)] px-1.5 py-0.5 text-[var(--nexa-text)]">
              backend\.venv\Scripts\python.exe -m uvicorn nexa_ai.main:app --app-dir backend/src --host 127.0.0.1 --port 8000
            </code>{" "}
            from the repository root, then click Refresh Status.
          </p>
        </div>
      )}

      {state.kind === "connected" && (
        <div className="space-y-6">
          <div className="grid gap-4 sm:grid-cols-3">
            <div
              className={
                state.health.status === "ok"
                  ? "rounded-xl border border-emerald-500/30 bg-emerald-50 p-5 dark:bg-emerald-950/20"
                  : "rounded-xl border border-amber-500/30 bg-amber-50 p-5 dark:bg-amber-950/20"
              }
            >
              <p
                className={
                  state.health.status === "ok"
                    ? "text-xs uppercase tracking-wide text-emerald-700 dark:text-emerald-300"
                    : "text-xs uppercase tracking-wide text-amber-700 dark:text-amber-300"
                }
              >
                API Status
              </p>
              <p
                className={
                  state.health.status === "ok"
                    ? "mt-1 text-2xl font-semibold text-emerald-800 dark:text-emerald-200"
                    : "mt-1 text-2xl font-semibold text-amber-800 dark:text-amber-200"
                }
              >
                {state.health.status.toUpperCase()}
              </p>
              <p className="mt-1 text-xs text-[var(--nexa-text-muted)]">
                {state.health.service} v{state.health.version} ({state.health.environment})
              </p>
            </div>
            <div className="nexa-panel p-5">
              <p className="text-xs uppercase tracking-wide text-[var(--nexa-text-muted)]">
                Active Foundation Modules
              </p>
              <p className="nexa-tabular mt-1 text-2xl font-semibold text-[var(--nexa-text-heading)]">
                {state.modules.active_modules} / {state.modules.total_modules}
              </p>
              <p className="mt-1 text-xs text-[var(--nexa-text-muted)]">
                {state.modules.scaffolded_modules} scaffolded for upcoming phases
              </p>
            </div>
            <div className="nexa-panel p-5">
              <p className="text-xs uppercase tracking-wide text-[var(--nexa-text-muted)]">
                Uptime
              </p>
              <p className="nexa-tabular mt-1 text-2xl font-semibold text-[var(--nexa-text-heading)]">
                {state.health.uptime_seconds.toFixed(1)}s
              </p>
              <p className="mt-1 text-xs text-[var(--nexa-text-muted)]">
                Architecture: {state.modules.architecture}
              </p>
            </div>
          </div>

          <div className="nexa-panel p-5">
            <h3 className="text-base font-semibold text-[var(--nexa-text-heading)]">
              Backing Services
            </h3>
            <div className="mt-3 divide-y divide-[var(--nexa-border)]">
              {state.health.components.map((component) => (
                <div
                  key={component.name}
                  className="flex flex-wrap items-center justify-between gap-2 py-3 text-sm"
                >
                  <div>
                    <p className="font-medium capitalize text-[var(--nexa-text)]">
                      {component.name}
                    </p>
                    <p className="text-xs text-[var(--nexa-text-muted)]">{component.detail}</p>
                  </div>
                  <div className="flex items-center gap-2">
                    {typeof component.latency_ms === "number" && (
                      <span className="font-mono text-xs text-[var(--nexa-text-muted)]">
                        {component.latency_ms.toFixed(1)} ms
                      </span>
                    )}
                    <span
                      className={
                        component.state === "healthy"
                          ? "rounded-full border border-emerald-500/30 bg-emerald-500/15 px-2.5 py-0.5 text-xs text-emerald-700 dark:text-emerald-300"
                          : component.state === "unhealthy"
                            ? "rounded-full border border-rose-500/30 bg-rose-500/15 px-2.5 py-0.5 text-xs text-rose-700 dark:text-rose-300"
                            : "rounded-full border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-2.5 py-0.5 text-xs text-[var(--nexa-text-secondary)]"
                      }
                    >
                      {component.state}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="nexa-panel p-5">
            <h3 className="text-base font-semibold text-[var(--nexa-text-heading)]">
              Architectural Modules ({state.modules.total_modules})
            </h3>
            <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {state.modules.modules.map((mod) => (
                <div
                  key={mod.name}
                  className="nexa-inset p-3.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-sm font-medium text-[var(--nexa-text-heading)]">
                      {mod.name}
                    </span>
                    <span
                      className={
                        mod.status === "active"
                          ? "rounded-full bg-emerald-500/15 px-2 py-0.5 text-xs font-medium text-emerald-700 dark:text-emerald-300"
                          : "rounded-full bg-slate-200 px-2 py-0.5 text-xs font-medium text-slate-600 dark:bg-slate-800 dark:text-slate-400"
                      }
                    >
                      {mod.status}
                    </span>
                  </div>
                  <p className="mt-2 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                    {mod.responsibility}
                  </p>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
