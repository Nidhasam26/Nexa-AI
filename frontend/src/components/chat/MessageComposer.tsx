"use client";

import { FormEvent, KeyboardEvent, useEffect, useRef } from "react";

const MAX_MESSAGE_LENGTH = 32_768;

interface MessageComposerProps {
  value: string;
  onChange: (nextValue: string) => void;
  onSubmit: () => void;
  onStop: () => void;
  isStreaming: boolean;
  isStopping: boolean;
  isSubmitting: boolean;
  isArchived: boolean;
  unarchiving: boolean;
  onUnarchive: () => void;
}

export function MessageComposer({
  value,
  onChange,
  onSubmit,
  onStop,
  isStreaming,
  isStopping,
  isSubmitting,
  isArchived,
  unarchiving,
  onUnarchive,
}: MessageComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) {
      return;
    }
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 176)}px`;
  }, [value]);

  const trimmedLength = value.trim().length;
  const overLimit = value.length > MAX_MESSAGE_LENGTH;
  const canSend =
    !isArchived &&
    !isStreaming &&
    !isSubmitting &&
    trimmedLength > 0 &&
    !overLimit;

  const handleFormSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (canSend) {
      onSubmit();
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (canSend) {
        onSubmit();
      }
    }
  };

  if (isArchived) {
    return (
      <div className="border-t border-slate-800/80 bg-slate-950/90 px-4 py-4 sm:px-6">
        <div className="mx-auto flex max-w-3xl flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/30 bg-amber-950/20 px-4 py-3">
          <p className="text-xs text-amber-200 sm:text-sm">
            This conversation is archived and read-only. Unarchive it to send
            new messages.
          </p>
          <button
            type="button"
            onClick={onUnarchive}
            disabled={unarchiving}
            className="rounded-lg bg-amber-400/90 px-3.5 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-amber-300 disabled:opacity-60"
          >
            {unarchiving ? "Unarchiving..." : "Unarchive conversation"}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="border-t border-slate-800/80 bg-slate-950/95 px-4 py-3.5 sm:px-6">
      <form
        onSubmit={handleFormSubmit}
        className="mx-auto max-w-3xl"
      >
        <div className="flex items-end gap-2 rounded-2xl border border-slate-700/80 bg-slate-900/90 p-2 shadow-inner shadow-black/20 focus-within:border-sky-500/70 focus-within:ring-2 focus-within:ring-sky-500/20">
          <label htmlFor="nexa-message-input" className="sr-only">
            Message Nexa-AI
          </label>
          <textarea
            ref={textareaRef}
            id="nexa-message-input"
            rows={1}
            value={value}
            onChange={(event) => onChange(event.target.value)}
            onKeyDown={handleKeyDown}
            disabled={isSubmitting}
            placeholder={
              isStreaming
                ? "Streaming response... press Stop to cancel"
                : "Message Nexa-AI..."
            }
            className="nexa-scroll max-h-44 min-h-[40px] flex-1 resize-none bg-transparent px-2.5 py-2 text-sm leading-relaxed text-slate-100 placeholder:text-slate-500 focus:outline-none disabled:opacity-60"
          />

          {isStreaming ? (
            <button
              type="button"
              onClick={onStop}
              disabled={isStopping}
              aria-label="Stop generation"
              className="inline-flex h-10 shrink-0 items-center gap-1.5 rounded-xl border border-rose-500/40 bg-rose-500/15 px-3.5 text-xs font-semibold text-rose-200 transition hover:bg-rose-500/25 disabled:cursor-not-allowed disabled:opacity-60"
            >
              <span className="h-2.5 w-2.5 rounded-xs bg-rose-400" />
              <span>{isStopping ? "Stopping..." : "Stop"}</span>
            </button>
          ) : (
            <button
              type="submit"
              disabled={!canSend}
              aria-label="Send message"
              className="inline-flex h-10 shrink-0 items-center gap-1.5 rounded-xl bg-sky-500 px-4 text-xs font-semibold text-slate-950 transition hover:bg-sky-400 disabled:cursor-not-allowed disabled:bg-slate-800 disabled:text-slate-500"
            >
              <span>{isSubmitting ? "Sending..." : "Send"}</span>
              <svg
                className="h-3.5 w-3.5"
                viewBox="0 0 20 20"
                fill="currentColor"
                aria-hidden="true"
              >
                <path d="M3.105 2.289a.75.75 0 00-.826.95l1.414 4.925A1.5 1.5 0 005.135 9.25h6.115a.75.75 0 010 1.5H5.135a1.5 1.5 0 00-1.442 1.086l-1.414 4.926a.75.75 0 00.826.95 28.896 28.896 0 0015.293-7.154.75.75 0 000-1.115A28.897 28.897 0 003.105 2.289z" />
              </svg>
            </button>
          )}
        </div>

        <div className="mt-1.5 flex items-center justify-between px-1 text-[11px] text-slate-500">
          <span>Enter to send · Shift+Enter for new line</span>
          {(value.length > 28_000 || overLimit) && (
            <span className={overLimit ? "font-medium text-rose-400" : ""}>
              {value.length.toLocaleString()} /{" "}
              {MAX_MESSAGE_LENGTH.toLocaleString()}
            </span>
          )}
        </div>
      </form>
    </div>
  );
}
