import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";

export const metadata: Metadata = {
  title: "Nexa-AI | Modular Autonomous Agent Platform",
  description:
    "Phase 0 foundation for Nexa-AI: modular monolith backend and Next.js web workspace.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-slate-950 text-slate-100 antialiased">
        <header className="border-b border-slate-800/80 bg-slate-950/90 backdrop-blur">
          <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 px-4 py-4 sm:px-6">
            <Link href="/" className="flex items-center gap-2.5">
              <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-sky-500/15 font-mono text-sm font-bold text-sky-400 ring-1 ring-sky-500/30">
                N
              </span>
              <span className="text-base font-semibold tracking-tight text-slate-100">
                Nexa-AI
              </span>
              <span className="hidden rounded-md bg-slate-800 px-2 py-0.5 text-xs font-medium text-slate-400 sm:inline-block">
                Phase 0 Foundation
              </span>
            </Link>
            <nav
              aria-label="Primary navigation"
              className="flex flex-wrap items-center gap-x-5 gap-y-2 text-sm"
            >
              <Link
                href="/"
                className="text-slate-300 transition hover:text-white"
              >
                Overview
              </Link>
              <Link
                href="/chat"
                className="text-slate-300 transition hover:text-white"
              >
                Chat Workspace
              </Link>
              <Link
                href="/admin"
                className="text-slate-300 transition hover:text-white"
              >
                Admin Dashboard
              </Link>
            </nav>
          </div>
        </header>
        <main className="mx-auto max-w-6xl px-6 py-10">{children}</main>
      </body>
    </html>
  );
}
