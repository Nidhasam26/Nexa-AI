"use client";

import Link from "next/link";
import { FormEvent, useEffect, useState } from "react";
import { AuthForm } from "@/components/auth/AuthForm";
import { MemorySettingsPanel } from "@/components/memory/MemorySettingsPanel";
import { ThemeSwitcher } from "@/components/ui/ThemeSwitcher";
import { useAuth } from "@/context/AuthProvider";
import { ApiHttpError } from "@/lib/api";

export default function AccountPage() {
  const { status: authStatus, user, updateDisplayName, logout, logoutAll } =
    useAuth();
  const [displayName, setDisplayName] = useState("");
  const [saving, setSaving] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const userId = user?.id ?? null;
  useEffect(() => {
    setDisplayName(user?.display_name ?? "");
  }, [user?.display_name]);

  useEffect(() => {
    setStatusMessage(null);
    setErrorMessage(null);
  }, [userId]);

  if (authStatus === "loading") {
    return (
      <div className="space-y-4">
        <div className="h-8 w-48 animate-pulse rounded-lg bg-slate-200 dark:bg-slate-800/80" />
        <div className="h-44 animate-pulse rounded-2xl border border-[var(--nexa-border)] bg-[var(--nexa-surface)]" />
      </div>
    );
  }

  if (authStatus === "unauthenticated" || !user) {
    return (
      <div className="mx-auto max-w-md py-6">
        <div className="mb-5 text-center">
          <h1 className="text-2xl font-bold text-[var(--nexa-text-heading)]">
            Account &amp; Settings
          </h1>
          <p className="mt-1 text-sm text-[var(--nexa-text-muted)]">
            Sign in to view or update your Nexa-AI account and workspace settings.
          </p>
        </div>
        <AuthForm />
      </div>
    );
  }

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (saving) {
      return;
    }
    const trimmed = displayName.trim();
    if (!trimmed) {
      setErrorMessage("Display name cannot be empty.");
      return;
    }
    setSaving(true);
    setStatusMessage(null);
    setErrorMessage(null);
    try {
      const updated = await updateDisplayName(trimmed);
      setStatusMessage(`Updated display name to "${updated.display_name}".`);
    } catch (error) {
      if (error instanceof ApiHttpError) {
        setErrorMessage(error.message);
      } else {
        setErrorMessage("Unable to update display name.");
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mx-auto max-w-2xl space-y-6" data-testid="account-page">
      <div className="nexa-panel p-5 sm:p-6">
        <span className="inline-flex items-center rounded-full border border-sky-500/25 bg-sky-500/10 px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-[0.12em] text-sky-700 dark:border-cyan-400/30 dark:bg-cyan-500/10 dark:text-cyan-200">
          Identity &amp; Settings
        </span>
        <h1 className="mt-2 text-2xl font-semibold tracking-tight text-[var(--nexa-text-heading)]">
          Account &amp; Settings
        </h1>
        <p className="mt-1 text-sm text-[var(--nexa-text-secondary)]">
          Manage your profile identity, appearance, session security, and assistant configuration.
        </p>
      </div>

      {statusMessage && (
        <div
          role="status"
          className="rounded-xl border border-emerald-500/35 bg-emerald-50 px-4 py-3 text-xs text-emerald-800 dark:bg-emerald-950/30 dark:text-emerald-200"
        >
          {statusMessage}
        </div>
      )}

      {errorMessage && (
        <div
          role="alert"
          className="rounded-xl border border-rose-500/35 bg-rose-50 px-4 py-3 text-xs text-rose-800 dark:bg-rose-950/35 dark:text-rose-200"
        >
          {errorMessage}
        </div>
      )}

      <section
        className="nexa-panel space-y-3 p-6"
        data-testid="settings-appearance-section"
      >
        <div>
          <h2 className="text-base font-semibold text-[var(--nexa-text-heading)]">
            Appearance
          </h2>
          <p className="mt-1 text-xs text-[var(--nexa-text-muted)]">
            Choose how NEXA-AI looks across conversations, knowledge management, and dialogs.
          </p>
        </div>
        <ThemeSwitcher variant="panel" />
      </section>

      <section className="nexa-panel space-y-4 p-6">
        <h2 className="text-base font-semibold text-[var(--nexa-text-heading)]">Identity</h2>
        <dl className="grid gap-3 text-xs sm:grid-cols-2">
          <div className="nexa-inset p-3.5">
            <dt className="text-[var(--nexa-text-muted)]">Email</dt>
            <dd className="mt-1 font-medium text-[var(--nexa-text-heading)]">{user.email}</dd>
          </div>
          <div className="nexa-inset p-3.5">
            <dt className="text-[var(--nexa-text-muted)]">Role &amp; Status</dt>
            <dd className="mt-1 font-medium text-[var(--nexa-text-heading)]">
              {user.role} · {user.status}
            </dd>
          </div>
        </dl>

        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-3">
          <div>
            <label
              htmlFor="account-display-name"
              className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
            >
              Display Name
            </label>
            <input
              id="account-display-name"
              type="text"
              disabled={saving}
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              className="mt-1 w-full rounded-xl border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs text-[var(--nexa-text)] focus:border-[var(--nexa-accent)] focus:outline-none"
            />
          </div>
          <button
            type="submit"
            disabled={saving}
            className="nexa-btn-primary px-4 py-2 text-xs"
          >
            {saving ? "Saving..." : "Save Profile"}
          </button>
        </form>
      </section>

      {authStatus === "authenticated" && user.status === "active" && (
        <section
          className="nexa-panel space-y-4 p-6"
          data-testid="settings-workspace-section"
        >
          <div>
            <h2 className="text-base font-semibold text-[var(--nexa-text-heading)]">
              Knowledge &amp; Reasoning Settings
            </h2>
            <p className="mt-1 text-xs text-[var(--nexa-text-muted)]">
              Manage the structured knowledge, declarative rules, and activity logs behind Nexa-AI.
            </p>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <Link
              href="/knowledge"
              data-testid="settings-knowledge-link"
              className="nexa-inset group block rounded-xl border border-[var(--nexa-border)] p-4 transition hover:border-[var(--nexa-border-accent)] hover:bg-[var(--nexa-surface-hover)]"
            >
              <p className="text-sm font-semibold text-[var(--nexa-text-heading)] group-hover:text-[var(--nexa-accent-text)]">
                Knowledge Management
              </p>
              <p className="mt-1 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                Browse sources, entities, relationships, and verified facts.
              </p>
            </Link>
            <Link
              href="/rules"
              data-testid="settings-rules-link"
              className="nexa-inset group block rounded-xl border border-[var(--nexa-border)] p-4 transition hover:border-[var(--nexa-border-accent)] hover:bg-[var(--nexa-surface-hover)]"
            >
              <p className="text-sm font-semibold text-[var(--nexa-text-heading)] group-hover:text-[var(--nexa-accent-text)]">
                Rules &amp; Reasoning
              </p>
              <p className="mt-1 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                Author IF/THEN rules and run forward or goal-proof checks.
              </p>
            </Link>
            <Link
              href="/activity"
              data-testid="settings-activity-link"
              className="nexa-inset group block rounded-xl border border-[var(--nexa-border)] p-4 transition hover:border-[var(--nexa-border-accent)] hover:bg-[var(--nexa-surface-hover)]"
            >
              <p className="text-sm font-semibold text-[var(--nexa-text-heading)] group-hover:text-[var(--nexa-accent-text)]">
                Activity &amp; History
              </p>
              <p className="mt-1 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                Review recent conversations, knowledge updates, and rule runs.
              </p>
            </Link>
            <Link
              href="/"
              data-testid="settings-overview-link"
              className="nexa-inset group block rounded-xl border border-[var(--nexa-border)] p-4 transition hover:border-[var(--nexa-border-accent)] hover:bg-[var(--nexa-surface-hover)]"
            >
              <p className="text-sm font-semibold text-[var(--nexa-text-heading)] group-hover:text-[var(--nexa-accent-text)]">
                Workspace Overview
              </p>
              <p className="mt-1 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                View capability status and assistant workspace metrics.
              </p>
            </Link>
          </div>
        </section>
      )}

      {authStatus === "authenticated" && user.status === "active" && (
        <MemorySettingsPanel />
      )}

      {user.role === "admin" && (
        <section
          className="nexa-panel space-y-3 border-amber-500/25 p-6"
          data-testid="settings-admin-section"
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-base font-semibold text-[var(--nexa-text-heading)]">
                Administration
              </h2>
              <p className="mt-1 text-xs text-[var(--nexa-text-muted)]">
                Inspect system-wide health telemetry, module availability, and
                backing services readiness.
              </p>
            </div>
            <Link
              href="/admin"
              data-testid="settings-admin-link"
              className="rounded-xl border border-amber-500/35 bg-amber-500/15 px-3.5 py-2 text-xs font-medium text-amber-800 transition hover:bg-amber-500/25 dark:text-amber-200"
            >
              Open Admin Console
            </Link>
          </div>
        </section>
      )}

      <section className="nexa-panel flex flex-wrap items-center justify-between gap-3 p-5">
        <div className="flex flex-wrap gap-2">
          <Link
            href="/chat"
            className="nexa-btn-secondary px-3 py-1.5 text-xs"
          >
            Back to Chat
          </Link>
        </div>
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => void logout()}
            className="nexa-btn-secondary px-3 py-1.5 text-xs"
          >
            Sign out
          </button>
          <button
            type="button"
            onClick={() => void logoutAll()}
            className="rounded-xl border border-rose-500/35 bg-rose-50 px-3 py-1.5 text-xs font-medium text-rose-700 transition hover:bg-rose-100 dark:bg-rose-950/35 dark:text-rose-200 dark:hover:bg-rose-950/60"
          >
            Sign out all devices
          </button>
        </div>
      </section>
    </div>
  );
}
