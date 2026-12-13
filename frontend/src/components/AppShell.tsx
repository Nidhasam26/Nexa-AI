"use client";

import { usePathname } from "next/navigation";
import { AppHeader } from "@/components/AppHeader";
import { AuthProvider } from "@/context/AuthProvider";

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const isWorkspaceRoute = pathname.startsWith("/chat");

  return (
    <AuthProvider>
      <div
        className={
          isWorkspaceRoute
            ? "flex h-dvh flex-col overflow-hidden bg-slate-950 text-slate-100"
            : "flex min-h-dvh flex-col bg-slate-950 text-slate-100"
        }
      >
        <AppHeader />
        {isWorkspaceRoute ? (
          <main className="flex min-h-0 flex-1 flex-col overflow-hidden">
            {children}
          </main>
        ) : (
          <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-8 sm:px-6 sm:py-10">
            {children}
          </main>
        )}
      </div>
    </AuthProvider>
  );
}
