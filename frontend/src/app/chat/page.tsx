export default function ChatWorkspacePage() {
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight text-white">
          Conversational Workspace
        </h1>
        <p className="mt-1 text-sm text-slate-400">
          Reserved shell for the future ChatGPT-style conversational interface.
        </p>
      </div>

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-6">
        <p className="text-sm font-medium text-amber-300">
          Status: Planned (Not Yet Implemented)
        </p>
        <p className="mt-2 text-sm leading-relaxed text-slate-300">
          Per Phase 0 architectural boundaries, no external AI provider or
          inference pipeline is connected yet. Once the{" "}
          <code className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-200">
            communication
          </code>
          ,{" "}
          <code className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-200">
            intelligence
          </code>
          , and{" "}
          <code className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-200">
            inference
          </code>{" "}
          modules are implemented, streaming multi-turn sessions and permission
          prompts will mount here.
        </p>
      </section>
    </div>
  );
}
