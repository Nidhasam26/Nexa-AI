import type { Metadata } from "next";
import { cookies, headers } from "next/headers";
import { AppShell } from "@/components/AppShell";
import {
  parseThemePreference,
  THEME_COOKIE_NAME,
  THEME_INIT_SCRIPT,
} from "@/lib/theme";
import "./globals.css";

export const metadata: Metadata = {
  title: "NEXA-AI | Beyond Artificial Conversation",
  description:
    "NEXA-AI should not merely know answers — it builds understanding through structured knowledge, deterministic rules, memory, and verifiable provenance.",
};

export default async function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  // Opt into per-request SSR rendering so Next.js attaches the middleware CSP nonce.
  const requestHeaders = await headers();
  const nonce = requestHeaders.get("x-nonce") ?? undefined;
  const cookieStore = await cookies();
  const initialPreference = parseThemePreference(
    cookieStore.get(THEME_COOKIE_NAME)?.value
  );

  const explicitResolved =
    initialPreference === "dark"
      ? "dark"
      : initialPreference === "light"
        ? "light"
        : undefined;

  return (
    <html
      lang="en"
      data-theme-preference={initialPreference}
      data-theme={explicitResolved}
      className={explicitResolved}
      style={explicitResolved ? { colorScheme: explicitResolved } : undefined}
      suppressHydrationWarning
    >
      <head>
        <script nonce={nonce}>{THEME_INIT_SCRIPT}</script>
      </head>
      <body className="min-h-dvh bg-[var(--nexa-canvas)] text-[var(--nexa-text)] antialiased selection:bg-sky-500/20 selection:text-sky-900 dark:selection:bg-cyan-400/25 dark:selection:text-cyan-100">
        <AppShell initialThemePreference={initialPreference}>
          {children}
        </AppShell>
      </body>
    </html>
  );
}
