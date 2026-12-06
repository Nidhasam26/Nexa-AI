import Link from "next/link";

export default function HomePage() {
  return (
    <div className="space-y-10">
      <section className="rounded-2xl border border-slate-800/90 bg-slate-900/60 p-8">
        <p className="text-xs font-semibold uppercase tracking-widest text-sky-400">
          Phase 2.4 — Conversational AI Workspace
        </p>
        <h1 className="mt-3 text-3xl font-bold tracking-tight text-white sm:text-4xl">
          Nexa-AI System Workspace
        </h1>
        <p className="mt-4 max-w-3xl text-base leading-relaxed text-slate-300">
          Nexa-AI is an evolving modular, intelligent, and autonomous AI agent
          system. Connect to the live streaming conversational workspace backed
          by PostgreSQL persistence, Argon2id/JWT rotating sessions, and
          provider-agnostic SSE turn orchestration, or inspect runtime health in
          the Admin Dashboard.
        </p>
        <div className="mt-6 flex flex-wrap gap-3">
          <Link
            href="/chat"
            className="rounded-lg bg-sky-500 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-sky-400"
          >
            Open Chat Workspace
          </Link>
          <Link
            href="/admin"
            className="rounded-lg border border-slate-700 bg-slate-800/80 px-4 py-2.5 text-sm font-semibold text-slate-100 transition hover:bg-slate-800"
          >
            Open Admin Dashboard
          </Link>
        </div>
      </section>

      <section className="grid gap-6 md:grid-cols-3">
        <article className="rounded-xl border border-slate-800 bg-slate-900/50 p-6">
          <h2 className="text-base font-semibold text-white">
            Live SSE Streaming &amp; Cancellation
          </h2>
          <p className="mt-2 text-sm leading-relaxed text-slate-400">
            Progressive token streaming over Server-Sent Events with active turn
            cancellation, split database transactions, and automatic draft
            discard on abort or provider error.
          </p>
        </article>
        <article className="rounded-xl border border-slate-800 bg-slate-900/50 p-6">
          <h2 className="text-base font-semibold text-white">
            Hardened Session Security
          </h2>
          <p className="mt-2 text-sm leading-relaxed text-slate-400">
            In-memory Bearer JWTs paired with HttpOnly rotating refresh cookies,
            double-submit CSRF validation, and single-flight refresh protection
            through a same-origin proxy.
          </p>
        </article>
        <article className="rounded-xl border border-slate-800 bg-slate-900/50 p-6">
          <h2 className="text-base font-semibold text-white">
            Clean Modular Boundaries
          </h2>
          <p className="mt-2 text-sm leading-relaxed text-slate-400">
            19 structured backend modules with honest runtime health reporting
            and owner-scoped PostgreSQL persistence ready for upcoming agent
            phases.
          </p>
        </article>
      </section>
    </div>
  );
}
