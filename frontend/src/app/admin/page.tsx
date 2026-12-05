import { SystemStatusPanel } from "@/components/SystemStatusPanel";

export default function AdminDashboardPage() {
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight text-white">
          Administrative Dashboard
        </h1>
        <p className="mt-1 text-sm text-slate-400">
          Live inspection of backend health, backing service configuration, and
          architectural module readiness.
        </p>
      </div>

      <SystemStatusPanel />
    </div>
  );
}
