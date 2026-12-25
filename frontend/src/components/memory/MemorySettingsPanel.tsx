"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiHttpError } from "@/lib/api";
import {
  clearAllMemories,
  createMemory,
  deleteMemory,
  listMemories,
  type MemoryCategory,
  type MemoryItem,
} from "@/lib/memoryApi";

const CATEGORY_OPTIONS: readonly { value: MemoryCategory; label: string }[] = [
  { value: "preference", label: "Preference" },
  { value: "project_context", label: "Project Context" },
  { value: "fact", label: "User Fact" },
  { value: "goal", label: "Goal" },
  { value: "constraint", label: "Constraint" },
];

export function MemorySettingsPanel() {
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const [category, setCategory] = useState<MemoryCategory>("preference");
  const [memoryKey, setMemoryKey] = useState("");
  const [content, setContent] = useState("");

  const loadItems = useCallback(async () => {
    setLoading(true);
    setErrorMessage(null);
    try {
      const res = await listMemories();
      setItems(res.items);
    } catch (error) {
      setErrorMessage(
        error instanceof ApiHttpError
          ? error.message
          : "Unable to load saved assistant memories."
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadItems();
  }, [loadItems]);

  const handleAddMemory = async (event: FormEvent) => {
    event.preventDefault();
    if (saving) return;
    const trimmedKey = memoryKey.trim();
    const trimmedContent = content.trim();
    if (!trimmedKey || !trimmedContent) {
      setErrorMessage("Both a memory key and content are required.");
      return;
    }
    setSaving(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      await createMemory({
        category,
        memory_key: trimmedKey,
        content: trimmedContent,
        overwrite_existing: true,
      });
      setMemoryKey("");
      setContent("");
      setStatusMessage("Memory saved securely to your private profile.");
      await loadItems();
    } catch (error) {
      setErrorMessage(
        error instanceof ApiHttpError ? error.message : "Failed to save memory."
      );
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteOne = async (id: string) => {
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      await deleteMemory(id);
      setItems((prev) => prev.filter((item) => item.id !== id));
      setStatusMessage("Memory entry removed.");
    } catch (error) {
      setErrorMessage(
        error instanceof ApiHttpError ? error.message : "Failed to delete memory."
      );
    }
  };

  const handleClearAll = async () => {
    if (items.length === 0) return;
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const res = await clearAllMemories();
      setItems([]);
      setStatusMessage(`Cleared ${res.cleared_count} saved memory item(s).`);
    } catch (error) {
      setErrorMessage(
        error instanceof ApiHttpError ? error.message : "Failed to clear memories."
      );
    }
  };

  return (
    <section
      className="nexa-panel space-y-4 p-6"
      data-testid="memory-settings-section"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-white">
            Assistant Memory Controls
          </h2>
          <p className="mt-1 text-xs text-slate-400">
            Explicitly approved preferences and context remembered across your conversations.
            Secrets and credentials are automatically blocked.
          </p>
        </div>
        {items.length > 0 && (
          <button
            type="button"
            data-testid="clear-all-memories-btn"
            onClick={() => void handleClearAll()}
            className="rounded-xl border border-rose-500/35 bg-rose-950/30 px-3 py-1.5 text-xs font-medium text-rose-200 transition hover:bg-rose-950/55"
          >
            Clear All Memories
          </button>
        )}
      </div>

      {statusMessage && (
        <div
          role="status"
          className="rounded-xl border border-emerald-500/35 bg-emerald-950/30 px-3.5 py-2.5 text-xs text-emerald-200"
        >
          {statusMessage}
        </div>
      )}
      {errorMessage && (
        <div
          role="alert"
          className="rounded-xl border border-rose-500/35 bg-rose-950/35 px-3.5 py-2.5 text-xs text-rose-200"
        >
          {errorMessage}
        </div>
      )}

      <form onSubmit={(e) => void handleAddMemory(e)} className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <label
              htmlFor="memory-category-select"
              className="block text-xs font-medium text-slate-300"
            >
              Category
            </label>
            <select
              id="memory-category-select"
              value={category}
              disabled={saving}
              onChange={(e) => setCategory(e.target.value as MemoryCategory)}
              className="mt-1 w-full rounded-xl border border-slate-700/90 bg-[#070c1b] px-3 py-2 text-xs text-white focus:border-cyan-400 focus:outline-none"
            >
              {CATEGORY_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label
              htmlFor="memory-key-input"
              className="block text-xs font-medium text-slate-300"
            >
              Memory Key
            </label>
            <input
              id="memory-key-input"
              type="text"
              placeholder="e.g. response_format"
              value={memoryKey}
              disabled={saving}
              onChange={(e) => setMemoryKey(e.target.value)}
              className="mt-1 w-full rounded-xl border border-slate-700/90 bg-[#070c1b] px-3 py-2 text-xs text-white focus:border-cyan-400 focus:outline-none"
            />
          </div>
        </div>
        <div>
          <label
            htmlFor="memory-content-input"
            className="block text-xs font-medium text-slate-300"
          >
            Remembered Preference or Context
          </label>
          <input
            id="memory-content-input"
            type="text"
            placeholder="e.g. Prefer concise Python examples with type hints"
            value={content}
            disabled={saving}
            onChange={(e) => setContent(e.target.value)}
            className="mt-1 w-full rounded-xl border border-slate-700/90 bg-[#070c1b] px-3 py-2 text-xs text-white focus:border-cyan-400 focus:outline-none"
          />
        </div>
        <button
          type="submit"
          disabled={saving}
          data-testid="save-memory-btn"
          className="nexa-btn-primary px-4 py-2 text-xs"
        >
          {saving ? "Saving..." : "Save Memory"}
        </button>
      </form>

      <div className="space-y-2 pt-2">
        {loading ? (
          <p className="text-xs text-slate-400">Loading saved memories...</p>
        ) : items.length === 0 ? (
          <p className="rounded-xl border border-slate-800 bg-slate-900/40 px-3.5 py-3 text-xs text-slate-400">
            No saved memories yet. You can add preferences above or approve memory suggestions in chat.
          </p>
        ) : (
          <ul className="space-y-2" data-testid="memory-items-list">
            {items.map((item) => (
              <li
                key={item.id}
                className="flex flex-wrap items-start justify-between gap-3 rounded-xl border border-slate-700/60 bg-slate-900/55 px-3.5 py-3 text-xs"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded-md border border-cyan-400/30 bg-cyan-500/10 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200">
                      {item.category}
                    </span>
                    <span className="font-mono font-semibold text-slate-200">
                      {item.memory_key}
                    </span>
                  </div>
                  <p className="break-words text-slate-300">{item.content}</p>
                </div>
                <button
                  type="button"
                  onClick={() => void handleDeleteOne(item.id)}
                  aria-label={`Forget ${item.memory_key}`}
                  className="rounded-lg border border-slate-700 px-2.5 py-1 text-[11px] text-slate-300 transition hover:border-rose-400/50 hover:text-rose-200"
                >
                  Forget
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
