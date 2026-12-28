import type { Metadata } from "next";
import { headers } from "next/headers";
import { AppShell } from "@/components/AppShell";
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
  void requestHeaders.get("x-nonce");

  return (
    <html lang="en">
      <body className="min-h-dvh bg-[#060a16] text-slate-100 antialiased selection:bg-cyan-400/25 selection:text-cyan-100">
        <AppShell>{children}</AppShell>
      </body>
    </html>
  );
}
