"use client";

import Link from "next/link";
import { FormEvent, useEffect, useRef, useState } from "react";
import type { MascotMood } from "@/components/brand/NexaMascot";
import { NexaMark } from "@/components/ui/NexaIcons";
import { useAuth } from "@/context/AuthProvider";
import { ApiHttpError } from "@/lib/api";
import {
  type ActiveAuthField,
  type AuthFormMode,
  deriveMascotMood,
  evaluatePasswordGuidance,
  MAX_PASSWORD_LENGTH,
  MIN_PASSWORD_LENGTH,
  validateAuthSubmission,
} from "@/lib/authValidation";

export type { AuthFormMode };

interface AuthFormProps {
  initialMode?: AuthFormMode;
  onSuccess?: () => void;
  heading?: string;
  subtitle?: string;
  onMoodChange?: (mood: MascotMood) => void;
  showRouteLink?: boolean;
}

function IconEye({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.65}
      aria-hidden="true"
      className={className}
    >
      <path
        d="M2.25 10s2.9-5.25 7.75-5.25S17.75 10 17.75 10s-2.9 5.25-7.75 5.25S2.25 10 2.25 10Z"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="10" cy="10" r="2.5" />
    </svg>
  );
}

function IconEyeOff({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.65}
      aria-hidden="true"
      className={className}
    >
      <path d="M3 3l14 14" strokeLinecap="round" />
      <path
        d="M8.3 4.95A8.2 8.2 0 0 1 10 4.75c4.85 0 7.75 5.25 7.75 5.25a13.3 13.3 0 0 1-2.55 3.25M6.1 6.35C3.85 7.78 2.25 10 2.25 10s2.9 5.25 7.75 5.25c1.38 0 2.6-.36 3.66-.92"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M8.45 8.45a2.5 2.5 0 0 0 3.1 3.1"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function IconSpinner({ className = "h-4 w-4 animate-spin" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 20 20"
      fill="none"
      aria-hidden="true"
      className={className}
    >
      <circle
        cx="10"
        cy="10"
        r="7.5"
        stroke="currentColor"
        strokeOpacity="0.25"
        strokeWidth="2.2"
      />
      <path
        d="M17.5 10a7.5 7.5 0 0 0-7.5-7.5"
        stroke="currentColor"
        strokeWidth="2.2"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function AuthForm({
  initialMode = "login",
  onSuccess,
  heading,
  subtitle,
  onMoodChange,
  showRouteLink = false,
}: AuthFormProps) {
  const { login, register } = useAuth();
  const [mode, setMode] = useState<AuthFormMode>(initialMode);
  const [email, setEmail] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [activeField, setActiveField] = useState<ActiveAuthField>("none");
  const [submitting, setSubmitting] = useState(false);
  const submitLockRef = useRef(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [errorRequestId, setErrorRequestId] = useState<string | null>(null);

  const clearError = () => {
    setErrorMessage(null);
    setErrorRequestId(null);
  };

  useEffect(() => {
    if (!onMoodChange) {
      return;
    }
    onMoodChange(
      deriveMascotMood({
        submitting,
        hasError: Boolean(errorMessage),
        activeField,
        showPassword,
      })
    );
  }, [activeField, errorMessage, onMoodChange, showPassword, submitting]);

  const switchMode = (nextMode: AuthFormMode) => {
    if (submitting || submitLockRef.current) {
      return;
    }
    setMode(nextMode);
    setPassword("");
    setShowPassword(false);
    clearError();
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting || submitLockRef.current) {
      return;
    }

    const check = validateAuthSubmission({
      mode,
      email,
      displayName,
      password,
    });
    if (!check.ok) {
      setErrorRequestId(null);
      setErrorMessage(check.error);
      return;
    }

    submitLockRef.current = true;
    setSubmitting(true);
    clearError();

    try {
      if (mode === "login") {
        await login({ email: check.email, password });
      } else {
        await register({
          email: check.email,
          display_name: check.displayName,
          password,
        });
      }
      setPassword("");
      setShowPassword(false);
      onSuccess?.();
    } catch (error) {
      if (error instanceof ApiHttpError) {
        setErrorMessage(error.message);
        setErrorRequestId(error.requestId ?? null);
      } else {
        setErrorMessage(
          "Unable to reach the authentication service. Please check backend connectivity."
        );
      }
    } finally {
      submitLockRef.current = false;
      setSubmitting(false);
    }
  };

  const passwordGuidance = evaluatePasswordGuidance(password);

  return (
    <div
      data-testid="auth-form-card"
      className="w-full max-w-[420px] px-1 py-2 sm:px-2"
    >
      <div className="mb-6">
        <div className="flex items-center justify-between gap-3">
          <div className="inline-flex items-center gap-2 rounded-full border border-sky-500/25 bg-sky-500/10 px-2.5 py-1 font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-sky-700 dark:border-cyan-400/25 dark:bg-cyan-400/10 dark:text-cyan-200">
            <span className="h-1.5 w-1.5 rounded-full bg-sky-500 dark:bg-cyan-400" />
            {mode === "login" ? "Welcome back" : "Create account"}
          </div>
          <NexaMark className="h-7 w-7 shrink-0 opacity-90" />
        </div>

        <h2 className="mt-4 text-xl font-semibold tracking-tight text-[var(--nexa-text-heading)] sm:text-2xl">
          {heading ??
            (mode === "login"
              ? "Sign in to Nexa-AI"
              : "Create your Nexa-AI account")}
        </h2>
        <p className="mt-1.5 text-sm leading-relaxed text-[var(--nexa-text-muted)]">
          {subtitle ??
            (mode === "login"
              ? "Access your knowledge base, reasoning rules, and unified conversations."
              : "Register with an email address and a password of at least 12 characters.")}
        </p>
      </div>

      <div
        role="tablist"
        aria-label="Authentication mode"
        className="nexa-inset mb-6 grid grid-cols-2 rounded-xl p-1"
      >
        <button
          type="button"
          role="tab"
          aria-selected={mode === "login"}
          disabled={submitting}
          onClick={() => switchMode("login")}
          className={
            mode === "login"
              ? "rounded-lg border border-sky-500/30 bg-[var(--nexa-surface)] py-2 text-xs font-semibold text-[var(--nexa-text-heading)] shadow-xs transition dark:border-cyan-400/30 dark:bg-blue-500/20"
              : "rounded-lg py-2 text-xs font-medium text-[var(--nexa-text-muted)] transition hover:text-[var(--nexa-text)]"
          }
        >
          Sign in
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === "register"}
          disabled={submitting}
          onClick={() => switchMode("register")}
          className={
            mode === "register"
              ? "rounded-lg border border-sky-500/30 bg-[var(--nexa-surface)] py-2 text-xs font-semibold text-[var(--nexa-text-heading)] shadow-xs transition dark:border-cyan-400/30 dark:bg-blue-500/20"
              : "rounded-lg py-2 text-xs font-medium text-[var(--nexa-text-muted)] transition hover:text-[var(--nexa-text)]"
          }
        >
          Create account
        </button>
      </div>

      {errorMessage && (
        <div
          role="alert"
          aria-live="assertive"
          data-testid="auth-error-alert"
          className="mb-5 rounded-xl border border-rose-300 bg-rose-50 px-4 py-3 text-sm text-rose-900 dark:border-rose-500/40 dark:bg-rose-950/40 dark:text-rose-100"
        >
          <p className="font-medium leading-snug">{errorMessage}</p>
          {errorRequestId && (
            <p className="mt-1 font-mono text-[11px] text-rose-700 dark:text-rose-300/80">
              request_id={errorRequestId}
            </p>
          )}
        </div>
      )}

      <form
        noValidate
        onSubmit={(event) => void handleSubmit(event)}
        className="space-y-4"
      >
        {mode === "register" && (
          <div>
            <label
              htmlFor="auth-display-name"
              className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
            >
              Display name
            </label>
            <input
              id="auth-display-name"
              name="displayName"
              type="text"
              autoComplete="name"
              required
              maxLength={120}
              disabled={submitting}
              value={displayName}
              onFocus={() => setActiveField("name")}
              onBlur={() => setActiveField((prev) => (prev === "name" ? "none" : prev))}
              onChange={(event) => {
                setDisplayName(event.target.value);
                if (errorMessage || errorRequestId) clearError();
              }}
              placeholder="Alex Rivera"
              className="mt-1.5 w-full rounded-xl border border-[var(--nexa-border-strong)] bg-[var(--nexa-surface)] px-3.5 py-2.5 text-sm text-[var(--nexa-text)] placeholder:text-[var(--nexa-text-muted)] transition-[border-color,box-shadow] focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/20 disabled:opacity-60 dark:bg-[#070b18]/90 dark:focus:border-cyan-400/75 dark:focus:ring-cyan-400/25"
            />
          </div>
        )}

        <div>
          <label
            htmlFor="auth-email"
            className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
          >
            Email address
          </label>
          <input
            id="auth-email"
            name="email"
            type="email"
            autoComplete="email"
            required
            maxLength={320}
            disabled={submitting}
            value={email}
            onFocus={() => setActiveField("email")}
            onBlur={() => setActiveField((prev) => (prev === "email" ? "none" : prev))}
            onChange={(event) => {
              setEmail(event.target.value);
              if (errorMessage || errorRequestId) clearError();
            }}
            placeholder="you@example.com"
            className="mt-1.5 w-full rounded-xl border border-[var(--nexa-border-strong)] bg-[var(--nexa-surface)] px-3.5 py-2.5 text-sm text-[var(--nexa-text)] placeholder:text-[var(--nexa-text-muted)] transition-[border-color,box-shadow] focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/20 disabled:opacity-60 dark:bg-[#070b18]/90 dark:focus:border-cyan-400/75 dark:focus:ring-cyan-400/25"
          />
        </div>

        <div>
          <div className="flex items-center justify-between gap-2">
            <label
              htmlFor="auth-password"
              className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
            >
              Password
            </label>
            {mode === "register" && (
              <span className="font-mono text-[11px] text-[var(--nexa-text-muted)] nexa-tabular">
                {passwordGuidance.length}/{MIN_PASSWORD_LENGTH}+ chars
              </span>
            )}
          </div>

          <div className="relative mt-1.5">
            <input
              id="auth-password"
              name="password"
              type={showPassword ? "text" : "password"}
              autoComplete={
                mode === "login" ? "current-password" : "new-password"
              }
              required
              minLength={mode === "register" ? MIN_PASSWORD_LENGTH : 1}
              maxLength={MAX_PASSWORD_LENGTH}
              aria-describedby={
                mode === "register" ? "auth-password-guidance" : undefined
              }
              disabled={submitting}
              value={password}
              onFocus={() => setActiveField("password")}
              onBlur={() =>
                setActiveField((prev) => (prev === "password" ? "none" : prev))
              }
              onChange={(event) => {
                setPassword(event.target.value);
                if (errorMessage || errorRequestId) clearError();
              }}
              placeholder={
                mode === "register"
                  ? "At least 12 characters"
                  : "Enter your password"
              }
              className="w-full rounded-xl border border-[var(--nexa-border-strong)] bg-[var(--nexa-surface)] py-2.5 pl-3.5 pr-11 text-sm text-[var(--nexa-text)] placeholder:text-[var(--nexa-text-muted)] transition-[border-color,box-shadow] focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/20 disabled:opacity-60 dark:bg-[#070b18]/90 dark:focus:border-cyan-400/75 dark:focus:ring-cyan-400/25"
            />
            <button
              type="button"
              data-testid="toggle-password-visibility"
              aria-label={showPassword ? "Hide characters" : "Reveal characters"}
              title={showPassword ? "Hide characters" : "Reveal characters"}
              aria-pressed={showPassword}
              disabled={submitting}
              onClick={() => setShowPassword((prev) => !prev)}
              className="absolute right-2 top-1/2 -translate-y-1/2 rounded-lg p-1.5 text-[var(--nexa-text-muted)] transition hover:bg-[var(--nexa-surface-hover)] hover:text-sky-600 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/60 disabled:opacity-50 dark:hover:text-cyan-300 dark:focus-visible:ring-cyan-400/60"
            >
              {showPassword ? (
                <IconEyeOff className="h-4 w-4" />
              ) : (
                <IconEye className="h-4 w-4" />
              )}
            </button>
          </div>

          {mode === "register" && (
            <div
              id="auth-password-guidance"
              data-testid="auth-password-guidance"
              className="mt-2 space-y-1.5"
            >
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800/90">
                <div
                  className={`h-full rounded-full transition-all duration-200 ${
                    passwordGuidance.ready
                      ? "bg-gradient-to-r from-sky-500 to-emerald-500 dark:from-cyan-400 dark:to-emerald-400"
                      : "bg-gradient-to-r from-amber-500 to-sky-500 dark:from-amber-400 dark:to-cyan-400"
                  }`}
                  style={{ width: `${passwordGuidance.fillPercent}%` }}
                />
              </div>
              <p
                className={`text-[11px] leading-snug ${
                  passwordGuidance.ready
                    ? "text-emerald-700 dark:text-emerald-300"
                    : "text-[var(--nexa-text-muted)]"
                }`}
              >
                {passwordGuidance.message}
              </p>
            </div>
          )}
        </div>

        <button
          type="submit"
          data-testid="auth-submit-button"
          disabled={submitting}
          aria-busy={submitting}
          className="nexa-btn-primary mt-2 flex w-full items-center justify-center gap-2 rounded-xl px-4 py-2.5 text-sm disabled:cursor-not-allowed disabled:opacity-65"
        >
          {submitting && (
            <IconSpinner className="h-4 w-4 animate-spin motion-reduce:animate-none" />
          )}
          <span>
            {submitting
              ? mode === "login"
                ? "Signing in..."
                : "Creating account..."
              : mode === "login"
                ? "Sign in"
                : "Create account"}
          </span>
        </button>
      </form>

      <div className="mt-5 border-t border-[var(--nexa-border)] pt-4 text-center text-xs text-[var(--nexa-text-muted)]">
        {showRouteLink ? (
          mode === "login" ? (
            <p>
              New to NEXA-AI?{" "}
              <Link
                href="/register"
                data-testid="auth-switch-route-link"
                className="font-semibold text-sky-600 transition hover:text-sky-700 hover:underline dark:text-cyan-300 dark:hover:text-cyan-200"
              >
                Create an account
              </Link>
            </p>
          ) : (
            <p>
              Already have an account?{" "}
              <Link
                href="/login"
                data-testid="auth-switch-route-link"
                className="font-semibold text-sky-600 transition hover:text-sky-700 hover:underline dark:text-cyan-300 dark:hover:text-cyan-200"
              >
                Sign in instead
              </Link>
            </p>
          )
        ) : (
          <p className="text-[11px] text-[var(--nexa-text-muted)]">
            HttpOnly refresh session · CSRF double-submit protected
          </p>
        )}
      </div>
    </div>
  );
}
