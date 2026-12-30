"use client";

import { useEffect, useRef, useState } from "react";
import { copyTextToClipboard } from "@/lib/messageActions";

interface ShareDialogProps {
  open: boolean;
  title: string;
  markdownContent: string;
  fileNameBase?: string;
  onClose: () => void;
}

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function toSafeSlug(value: string): string {
  const cleaned = value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 60);
  return cleaned || "nexa-ai-export";
}

export function ShareDialog({
  open,
  title,
  markdownContent,
  fileNameBase = "nexa-ai-export",
  onClose,
}: ShareDialogProps) {
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const [copyStatus, setCopyStatus] = useState<"idle" | "copied" | "error">(
    "idle"
  );
  const [downloaded, setDownloaded] = useState(false);
  const [canWebShare, setCanWebShare] = useState(false);

  useEffect(() => {
    setCanWebShare(
      typeof navigator !== "undefined" && typeof navigator.share === "function"
    );
  }, []);

  useEffect(() => {
    if (!open) {
      setCopyStatus("idle");
      setDownloaded(false);
      return;
    }
    previousFocusRef.current = document.activeElement as HTMLElement | null;
    closeButtonRef.current?.focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onClose();
        return;
      }
      if (event.key === "Tab" && dialogRef.current) {
        const focusables = Array.from(
          dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)
        );
        if (focusables.length === 0) {
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener("keydown", handleKeyDown, true);
    return () => {
      window.removeEventListener("keydown", handleKeyDown, true);
      previousFocusRef.current?.focus?.();
    };
  }, [open, onClose]);

  if (!open) {
    return null;
  }

  const handleCopy = async () => {
    const ok = await copyTextToClipboard(markdownContent);
    setCopyStatus(ok ? "copied" : "error");
    if (ok) {
      setTimeout(() => setCopyStatus("idle"), 2000);
    }
  };

  const handleDownloadMarkdown = () => {
    try {
      const blob = new Blob([markdownContent], {
        type: "text/markdown;charset=utf-8",
      });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${toSafeSlug(fileNameBase)}.md`;
      document.body.appendChild(anchor);
      anchor.click();
      document.body.removeChild(anchor);
      URL.revokeObjectURL(url);
      setDownloaded(true);
      setTimeout(() => setDownloaded(false), 2000);
    } catch {
      setCopyStatus("error");
    }
  };

  const handleNativeShare = async () => {
    if (!canWebShare) {
      return;
    }
    try {
      await navigator.share({
        title,
        text: markdownContent,
      });
    } catch {
      // User dismissed native share sheet.
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4 backdrop-blur-xs"
      role="presentation"
      onClick={onClose}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="share-dialog-title"
        data-testid="share-dialog"
        onClick={(event) => event.stopPropagation()}
        className="flex max-h-[85vh] w-full max-w-lg flex-col rounded-2xl border border-[var(--nexa-border-strong)] bg-[var(--nexa-surface-elevated)] text-[var(--nexa-text)] shadow-2xl"
      >
        <div className="flex items-center justify-between border-b border-[var(--nexa-border)] px-5 py-3.5">
          <div>
            <h2
              id="share-dialog-title"
              className="text-sm font-semibold text-[var(--nexa-text-heading)]"
            >
              {title}
            </h2>
            <p className="text-[11px] text-[var(--nexa-text-muted)]">
              Export portable Markdown cleanly with no account identifiers.
            </p>
          </div>
          <button
            ref={closeButtonRef}
            type="button"
            onClick={onClose}
            aria-label="Close share dialog"
            className="rounded-lg p-1.5 text-[var(--nexa-text-muted)] transition hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text-heading)]"
          >
            <svg
              className="h-4 w-4"
              viewBox="0 0 20 20"
              fill="currentColor"
              aria-hidden="true"
            >
              <path d="M6.28 5.22a.75.75 0 00-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 101.06 1.06L10 11.06l3.72 3.72a.75.75 0 101.06-1.06L11.06 10l3.72-3.72a.75.75 0 00-1.06-1.06L10 8.94 6.28 5.22z" />
            </svg>
          </button>
        </div>

        <div className="nexa-scroll flex-1 overflow-y-auto px-5 py-4">
          <pre
            data-testid="share-preview-content"
            className="max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-[var(--nexa-border)] bg-[var(--nexa-inset)] p-3.5 font-mono text-xs leading-relaxed text-[var(--nexa-text-secondary)]"
          >
            {markdownContent}
          </pre>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--nexa-border)] px-5 py-3.5">
          <span
            role="status"
            aria-live="polite"
            className="text-xs text-[var(--nexa-text-muted)]"
          >
            {copyStatus === "copied"
              ? "Copied Markdown to clipboard."
              : copyStatus === "error"
                ? "Clipboard unavailable — try Download .md."
                : downloaded
                  ? "Downloaded Markdown file."
                  : `${markdownContent.length.toLocaleString()} characters`}
          </span>
          <div className="flex flex-wrap items-center gap-2">
            {canWebShare && (
              <button
                type="button"
                onClick={() => void handleNativeShare()}
                className="nexa-btn-secondary rounded-lg px-3 py-1.5 text-xs"
              >
                Share...
              </button>
            )}
            <button
              type="button"
              data-testid="share-download-button"
              onClick={handleDownloadMarkdown}
              className="nexa-btn-secondary rounded-lg px-3 py-1.5 text-xs"
            >
              {downloaded ? "Downloaded" : "Download .md"}
            </button>
            <button
              type="button"
              data-testid="share-copy-button"
              onClick={() => void handleCopy()}
              className="nexa-btn-primary rounded-lg px-3.5 py-1.5 text-xs"
            >
              {copyStatus === "copied" ? "Copied" : "Copy Markdown"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
