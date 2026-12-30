"use client";

import { useTheme } from "@/context/ThemeProvider";
import type { ThemePreference } from "@/lib/theme";

interface ThemeOption {
  value: ThemePreference;
  label: string;
  description: string;
}

const THEME_OPTIONS: readonly ThemeOption[] = [
  {
    value: "dark",
    label: "Dark",
    description: "Deep midnight slate with low-glare cyan accents.",
  },
  {
    value: "light",
    label: "Light",
    description: "Clean neutral paper surface with crisp dark slate ink.",
  },
  {
    value: "system",
    label: "System",
    description: "Automatically matches your device appearance preference.",
  },
];

function SunIcon({ className = "h-3.5 w-3.5" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={className}
    >
      <circle cx="10" cy="10" r="3.5" />
      <path d="M10 2.5v1.75M10 15.75v1.75M4.7 4.7l1.25 1.25M14.05 14.05l1.25 1.25M2.5 10h1.75M15.75 10h1.75M4.7 15.3l1.25-1.25M14.05 5.95l1.25-1.25" />
    </svg>
  );
}

function MoonIcon({ className = "h-3.5 w-3.5" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={className}
    >
      <path d="M16.2 12.1A6.5 6.5 0 0 1 7.9 3.8a6.75 6.75 0 1 0 8.3 8.3Z" />
    </svg>
  );
}

function SystemIcon({ className = "h-3.5 w-3.5" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={className}
    >
      <rect x="2.75" y="3.5" width="14.5" height="10" rx="2" />
      <path d="M7.5 16.5h5M10 13.5v3" />
    </svg>
  );
}

function renderIcon(value: ThemePreference, className?: string) {
  if (value === "dark") {
    return <MoonIcon className={className} />;
  }
  if (value === "light") {
    return <SunIcon className={className} />;
  }
  return <SystemIcon className={className} />;
}

interface ThemeSwitcherProps {
  variant?: "compact" | "menu" | "panel";
  className?: string;
}

export function ThemeSwitcher({
  variant = "compact",
  className = "",
}: ThemeSwitcherProps) {
  const { theme, resolvedTheme, setTheme } = useTheme();

  if (variant === "panel") {
    return (
      <div
        role="group"
        aria-label="Appearance theme"
        data-testid="theme-switcher-panel"
        className={`grid gap-3 sm:grid-cols-3 ${className}`}
      >
        {THEME_OPTIONS.map((option) => {
          const active = theme === option.value;
          return (
            <button
              key={option.value}
              type="button"
              onClick={() => setTheme(option.value)}
              aria-pressed={active}
              data-testid={`theme-panel-option-${option.value}`}
              className={`flex flex-col items-start gap-1.5 rounded-xl border p-3.5 text-left transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--nexa-accent)] ${
                active
                  ? "border-[var(--nexa-accent)] bg-[var(--nexa-accent-soft)] shadow-sm"
                  : "border-[var(--nexa-border)] bg-[var(--nexa-inset)] hover:border-[var(--nexa-border-strong)] hover:bg-[var(--nexa-surface-hover)]"
              }`}
            >
              <div className="flex w-full items-center justify-between gap-2">
                <span
                  className={`inline-flex items-center gap-2 text-xs font-semibold ${
                    active ? "text-[var(--nexa-accent-text)]" : "text-[var(--nexa-text-heading)]"
                  }`}
                >
                  {renderIcon(option.value, "h-4 w-4")}
                  {option.label}
                </span>
                {active && (
                  <span className="rounded-full bg-[var(--nexa-accent-soft)] px-2 py-0.5 text-[10px] font-medium text-[var(--nexa-accent-text)]">
                    Active
                  </span>
                )}
              </div>
              <p className="text-[11px] leading-relaxed text-[var(--nexa-text-muted)]">
                {option.description}
              </p>
              {option.value === "system" && active && (
                <span className="mt-0.5 text-[10px] font-medium text-[var(--nexa-accent-text)]">
                  Using {resolvedTheme === "dark" ? "Dark" : "Light"} now
                </span>
              )}
            </button>
          );
        })}
      </div>
    );
  }

  if (variant === "menu") {
    return (
      <div
        role="group"
        aria-label="Theme"
        data-testid="theme-switcher-menu"
        className={`grid grid-cols-3 gap-1 rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-inset)] p-1 ${className}`}
      >
        {THEME_OPTIONS.map((option) => {
          const active = theme === option.value;
          return (
            <button
              key={option.value}
              type="button"
              onClick={() => setTheme(option.value)}
              aria-pressed={active}
              data-testid={`theme-menu-option-${option.value}`}
              className={`inline-flex items-center justify-center gap-1.5 rounded-md px-2 py-1.5 text-[11px] font-medium transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--nexa-accent)] ${
                active
                  ? "bg-[var(--nexa-surface-elevated)] text-[var(--nexa-text-heading)] shadow-xs"
                  : "text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text)]"
              }`}
            >
              {renderIcon(option.value, "h-3.5 w-3.5")}
              <span>{option.label}</span>
            </button>
          );
        })}
      </div>
    );
  }

  return (
    <div
      role="group"
      aria-label="Theme"
      data-testid="theme-switcher"
      className={`inline-flex items-center rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] p-0.5 ${className}`}
    >
      {THEME_OPTIONS.map((option) => {
        const active = theme === option.value;
        return (
          <button
            key={option.value}
            type="button"
            onClick={() => setTheme(option.value)}
            aria-label={`${option.label} theme`}
            aria-pressed={active}
            title={`${option.label} theme${option.value === "system" ? ` (${resolvedTheme})` : ""}`}
            data-testid={`theme-option-${option.value}`}
            className={`inline-flex h-7 items-center gap-1 rounded-md px-2 text-[11px] font-medium transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--nexa-accent)] ${
              active
                ? "bg-[var(--nexa-accent-soft)] text-[var(--nexa-accent-text)]"
                : "text-[var(--nexa-text-muted)] hover:bg-[var(--nexa-surface-hover)] hover:text-[var(--nexa-text)]"
            }`}
          >
            {renderIcon(option.value, "h-3.5 w-3.5")}
            <span className="hidden md:inline">{option.label}</span>
          </button>
        );
      })}
    </div>
  );
}
