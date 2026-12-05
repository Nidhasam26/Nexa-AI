import Link from "next/link";

export default function HomePage() {
  return (
    <div className="space-y-10">
      <section className="rounded-2xl border border-slate-800 bg-slate-900/60 p-8">
        <p className="text-xs font-semibold uppercase tracking-widest text-sky-400">
          Modular Monolith Foundation
        </p>
        <h1 className="mt-3 text-3xl font-bold tracking-tight text-white sm:text-4xl">
          Nexa-AI System Workspace
        </h1>
        <p className="mt-4 max-w-3xl text-base leading-relaxed text-slate-300">
          Nexa-AI is an evolving modular, intelligent, and autonomous AI agent
          system. This workspace currently provides the verified Phase 0
          foundation: FastAPI backend core, 19 structured module boundaries,
          environment-driven configuration, and a typed Next.js frontend shell.
        </p>
        <div className="mt-6 flex flex-wrap gap-3">
          <Link
            href="/admin"
            className="rounded-lg bg-sky-500 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-sky-400"
          >
            Open Admin Dashboard
          </Link>
          <Link
            href="/chat"
            className="rounded-lg border border-slate-700 bg-slate-800/80 px-4 py-2.5 text-sm font-semibold text-slate-100 transition hover:bg-slate-800"
          >
            Inspect Chat Workspace Shell
          </Link>
        </div>
      </section>

      <section className="grid gap-6 md:grid-cols-3">
        <article className="rounded-xl border border-slate-800 bg-slate-900/50 p-6">
          <h2 className="text-base font-semibold text-white">
            Clean Modular Boundaries
          </h2>
          <p className="mt-2 text-sm leading-relaxed text-slate-400">
            19 independent backend packages cover perception, reasoning, memory,
            knowledge, planning, tools, security, and monitoring within a single
            maintainable monolith.
          </p>
        </article>
        <article className="rounded-xl border border-slate-800 bg-slate-900/50 p-6">
          <h2 className="text-base font-semibold text-white">
            Honest Incremental Delivery
          </h2>
          <p className="mt-2 text-sm leading-relaxed text-slate-400">
            Only active foundation components claim operational readiness.
            External AI providers and autonomous agent loops are intentionally
            deferred to later phases.
          </p>
        </article>
        <article className="rounded-xl border border-slate-800 bg-slate-900/50 p-6">
          <h2 className="text-base font-semibold text-white">
            Resource-Conscious Infrastructure
          </h2>
          <p className="mt-2 text-sm leading-relaxed text-slate-400">
            Docker Compose profiles isolate PostgreSQL and Qdrant with strict
            memory limits tailored for local development machines with limited
            container RAM.
          </p>
        </article>
      </section>
    </div>
  );
}
