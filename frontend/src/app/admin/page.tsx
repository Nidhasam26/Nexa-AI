"use client";

import { SystemStatusPanel } from "@/components/SystemStatusPanel";
import { IconAdmin } from "@/components/ui/NexaIcons";
import { useAuth } from "@/context/AuthProvider";

export default function AdminPage() {
  const { status: authStatus, user } = useAuth();
  const isAdmin =
    authStatus === "authenticated" &&
    user !== null &&
    user.role === "admin";

  return (
    <div className="space-y-6">
      <div className="nexa-panel p-5 sm:p-6">
        <span className="inline-flex items-center gap-1.5 rounded-full border border-sky-500/25 bg-sky-500/10 px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-[0.12em] text-sky-700 dark:border-cyan-400/30 dark:bg-cyan-500/10 dark:text-cyan-200">
          <IconAdmin className="h-3.5 w-3.5" />
          System Administration
        </span>
        <h1 className="mt-2 text-2xl font-semibold tracking-tight text-[var(--nexa-text-heading)]">
          Administrative Dashboard
        </h1>
        <p className="mt-1 text-sm text-[var(--nexa-text-secondary)]">
          System-wide health telemetry, module availability, and backing
          services readiness for operators.
        </p>
      </div>

      {authStatus === "authenticated" && !isAdmin && (
        <div
          data-testid="admin-access-denied"
          role="alert"
          className="rounded-xl border border-amber-500/35 bg-amber-50 px-4 py-3 text-sm text-amber-800 dark:bg-amber-950/30 dark:text-amber-200"
        >
          Administrator privileges are required to view administrative controls.
        </div>
      )}

      {isAdmin && <SystemStatusPanel />}
    </div>
  );
}
