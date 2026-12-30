"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { AuthForm, type AuthFormMode } from "@/components/auth/AuthForm";
import { NexaLogo } from "@/components/brand/NexaLogo";
import { type MascotMood, NexaMascot } from "@/components/brand/NexaMascot";
import { useAuth } from "@/context/AuthProvider";

interface AuthExperienceProps {
  initialMode: AuthFormMode;
}

const MOOD_STATUS_LABEL: Record<MascotMood, string> = {
  idle: "Ready · Unified Assistant",
  welcome: "Ready · Knowledge & Reasoning",
  typing: "Listening · Input active",
  focused: "Listening · Input active",
  typing_password: "Privacy Shield · Eye guard on",
  thinking: "Thinking · Processing request",
  retrieving: "Retrieving · Searching knowledge",
  reasoning: "Reasoning · Deterministic inference",
  generating: "Generating · Responding",
  success: "Verified · Session ready",
  cancelled: "Settled · Ready",
  submitting: "Verifying · Establishing session",
  error: "Attention · Check form details",
};

export function AuthExperience({ initialMode }: AuthExperienceProps) {
  const router = useRouter();
  const { status } = useAuth();
  const [mascotMood, setMascotMood] = useState<MascotMood>("welcome");

  useEffect(() => {
    if (status === "authenticated") {
      router.replace("/chat");
    }
  }, [status, router]);

  return (
    <div
      data-testid="auth-experience"
      className="nexa-fade-in grid min-h-[calc(100dvh-8.5rem)] content-center items-center gap-8 py-2 lg:grid-cols-12 lg:gap-10 xl:gap-14"
    >
      <h1 className="sr-only">
        {initialMode === "register"
          ? "Nexa-AI Registration"
          : "Nexa-AI Authentication"}
      </h1>

      {/* Mobile / Tablet Compact Brand Identity (directly on shared canvas, no outer card) */}
      <section
        aria-label="NEXA-AI introduction"
        data-testid="auth-mobile-showcase"
        className="relative mx-auto w-full max-w-[420px] pb-1 lg:hidden"
      >
        <div className="relative flex items-center gap-3.5">
          <div className="relative shrink-0">
            <div
              aria-hidden="true"
              className="pointer-events-none absolute -inset-3 rounded-full bg-[radial-gradient(circle_at_center,rgba(56,189,248,0.16)_0%,rgba(59,130,246,0.06)_48%,transparent_72%)]"
            />
            <NexaMascot
              mood={mascotMood}
              size="compact"
              className="relative"
            />
          </div>
          <div className="min-w-0">
            <NexaLogo size="sm" showTag={false} />
            <h2 className="mt-1.5 text-lg font-bold leading-snug tracking-tight text-[var(--nexa-text-heading)] sm:text-xl">
              Intelligence that goes beyond answers.
            </h2>
            <p className="mt-1 text-xs leading-relaxed text-[var(--nexa-text-secondary)]">
              Meet NEXA-AI — connects knowledge, reasons deterministically, and
              turns understanding into action.
            </p>
          </div>
        </div>
      </section>

      {/* Desktop Left Identity & Floating Mascot (no outer box, continuous background) */}
      <section
        aria-label="NEXA-AI identity showcase"
        data-testid="auth-desktop-showcase"
        className="relative hidden flex-col justify-center lg:col-span-7 lg:flex lg:pr-4 xl:pr-10"
      >
        <div className="mx-auto w-full max-w-xl">
          {/* Top identity & live status row */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <NexaLogo size="md" showTag={true} />
            <div className="inline-flex items-center gap-2 rounded-full border border-[var(--nexa-border)] bg-[var(--nexa-surface)]/80 px-3 py-1 font-mono text-[11px] text-[var(--nexa-text-secondary)] shadow-xs">
              <span
                className={`h-2 w-2 rounded-full transition-colors duration-300 ${
                  mascotMood === "error"
                    ? "bg-amber-400"
                    : mascotMood === "submitting" || mascotMood === "typing_password"
                      ? "bg-violet-400"
                      : "bg-sky-500 dark:bg-cyan-400"
                }`}
              />
              <span>{MOOD_STATUS_LABEL[mascotMood]}</span>
            </div>
          </div>

          {/* Centerpiece Interactive Mascot floating on ambient glow */}
          <div className="relative my-7 flex flex-col items-center justify-center py-2">
            <div
              aria-hidden="true"
              className="pointer-events-none absolute top-0 h-72 w-72 rounded-full bg-[radial-gradient(circle_at_center,rgba(14,165,233,0.14)_0%,rgba(37,99,235,0.06)_45%,transparent_72%)] dark:bg-[radial-gradient(circle_at_center,rgba(56,189,248,0.14)_0%,rgba(59,130,246,0.06)_45%,transparent_72%)]"
            />
            <NexaMascot
              mood={mascotMood}
              size="hero"
              floating={true}
              className="relative"
            />

            <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
              <span className="rounded-full border border-sky-500/25 bg-[var(--nexa-surface)]/85 px-3 py-1 text-[11px] font-medium text-sky-700 dark:border-cyan-400/20 dark:bg-slate-950/45 dark:text-cyan-200">
                Fact-Grounded Memory
              </span>
              <span className="rounded-full border border-blue-500/25 bg-[var(--nexa-surface)]/85 px-3 py-1 text-[11px] font-medium text-blue-700 dark:border-blue-400/20 dark:bg-slate-950/45 dark:text-blue-200">
                Deterministic Reasoning
              </span>
              <span className="rounded-full border border-violet-500/25 bg-[var(--nexa-surface)]/85 px-3 py-1 text-[11px] font-medium text-violet-700 dark:border-violet-400/20 dark:bg-slate-950/45 dark:text-violet-200">
                Source-Proven Answers
              </span>
            </div>
          </div>

          {/* Bottom Copy */}
          <div>
            <h2 className="text-3xl font-bold tracking-tight text-[var(--nexa-text-heading)] xl:text-4xl">
              Intelligence that goes beyond answers.
            </h2>
            <p className="mt-3 text-sm leading-relaxed text-[var(--nexa-text-secondary)] xl:text-base">
              Meet NEXA-AI — an intelligent system that connects knowledge, reasons
              through problems, discovers insights, and helps turn understanding into
              action.
            </p>
          </div>
        </div>
      </section>

      {/* Right Authentication Form Column */}
      <section
        aria-label="Authentication form"
        className="flex justify-center lg:col-span-5 lg:justify-center lg:pl-2 xl:pl-6"
      >
        <AuthForm
          key={initialMode}
          initialMode={initialMode}
          showRouteLink={true}
          onMoodChange={setMascotMood}
          onSuccess={() => router.replace("/chat")}
        />
      </section>
    </div>
  );
}
