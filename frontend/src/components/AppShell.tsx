"use client";

import { usePathname } from "next/navigation";
import { AppHeader } from "@/components/AppHeader";
import { AuthProvider } from "@/context/AuthProvider";
import { ThemeProvider } from "@/context/ThemeProvider";
import { DEFAULT_THEME_PREFERENCE, type ThemePreference } from "@/lib/theme";

export function AppShell({
  initialThemePreference = DEFAULT_THEME_PREFERENCE,
  children,
}: {
  initialThemePreference?: ThemePreference;
  children: React.ReactNode;
}) {
  const pathname = usePathname();
  const isWorkspaceRoute = pathname.startsWith("/chat");

  return (
    <ThemeProvider initialPreference={initialThemePreference}>
      <AuthProvider>
        <div
          className={
            isWorkspaceRoute
              ? "flex h-dvh flex-col overflow-hidden text-[var(--nexa-text)]"
              : "flex min-h-dvh flex-col text-[var(--nexa-text)]"
          }
        >
          <AppHeader />
          {isWorkspaceRoute ? (
            <main className="flex min-h-0 flex-1 flex-col overflow-hidden">
              {children}
            </main>
          ) : (
            <main className="mx-auto w-full max-w-[1360px] flex-1 px-4 py-8 sm:px-6 sm:py-10">
              {children}
            </main>
          )}
        </div>
      </AuthProvider>
    </ThemeProvider>
  );
}
