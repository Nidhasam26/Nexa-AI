"use client";

import { FormEvent, useState } from "react";
import { useAuth } from "@/context/AuthProvider";
import { ApiHttpError } from "@/lib/api";

export type AuthFormMode = "login" | "register";

interface AuthFormProps {
  initialMode?: AuthFormMode;
  onSuccess?: () => void;
  heading?: string;
  subtitle?: string;
}

const MIN_PASSWORD_LENGTH = 12;

export function AuthForm({
  initialMode = "login",
  onSuccess,
  heading,
  subtitle,
}: AuthFormProps) {
  const { login, register } = useAuth();
  const [mode, setMode] = useState<AuthFormMode>(initialMode);
  const [email, setEmail] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [errorRequestId, setErrorRequestId] = useState<string | null>(null);

  const switchMode = (nextMode: AuthFormMode) => {
    setMode(nextMode);
    setErrorMessage(null);
    setErrorRequestId(null);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) {
      return;
    }

    const trimmedEmail = email.trim();
    const trimmedName = displayName.trim();

    if (!trimmedEmail) {
      setErrorMessage("Please enter your email address.");
      return;
    }

    if (mode === "register") {
      if (!trimmedName) {
        setErrorMessage("Please enter a display name.");
        return;
      }
      if (password.length < MIN_PASSWORD_LENGTH) {
        setErrorMessage(
          `Password must be at least ${MIN_PASSWORD_LENGTH} characters long.`
        );
        return;
      }
    } else if (!password) {
      setErrorMessage("Please enter your password.");
      return;
    }

    setSubmitting(true);
    setErrorMessage(null);
    setErrorRequestId(null);

    try {
      if (mode === "login") {
        await login({ email: trimmedEmail, password });
      } else {
        await register({
          email: trimmedEmail,
          display_name: trimmedName,
          password,
        });
      }
      setPassword("");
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
      setSubmitting(false);
    }
  };

  return (
    <div className="w-full max-w-md rounded-2xl border border-slate-800/90 bg-slate-900/80 p-6 shadow-2xl shadow-black/40 backdrop-blur sm:p-8">
      <div className="mb-6">
        <div className="inline-flex h-10 w-10 items-center justify-center rounded-xl bg-sky-500/15 font-mono text-base font-bold text-sky-400 ring-1 ring-sky-500/30">
          N
        </div>
        <h2 className="mt-4 text-xl font-semibold tracking-tight text-white">
          {heading ??
            (mode === "login"
              ? "Sign in to Nexa-AI"
              : "Create your Nexa-AI account")}
        </h2>
        <p className="mt-1.5 text-sm text-slate-400">
          {subtitle ??
            (mode === "login"
              ? "Access your conversations and live streaming AI workspace."
              : "Register with an email address and a password of at least 12 characters.")}
        </p>
      </div>

      <div
        role="tablist"
        aria-label="Authentication mode"
        className="mb-6 grid grid-cols-2 rounded-xl border border-slate-800 bg-slate-950/80 p-1"
      >
        <button
          type="button"
          role="tab"
          aria-selected={mode === "login"}
          onClick={() => switchMode("login")}
          className={
            mode === "login"
              ? "rounded-lg bg-slate-800 py-2 text-xs font-semibold text-white shadow-sm"
              : "rounded-lg py-2 text-xs font-medium text-slate-400 transition hover:text-slate-200"
          }
        >
          Sign in
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === "register"}
          onClick={() => switchMode("register")}
          className={
            mode === "register"
              ? "rounded-lg bg-slate-800 py-2 text-xs font-semibold text-white shadow-sm"
              : "rounded-lg py-2 text-xs font-medium text-slate-400 transition hover:text-slate-200"
          }
        >
          Create account
        </button>
      </div>

      {errorMessage && (
        <div
          role="alert"
          className="mb-5 rounded-xl border border-rose-500/35 bg-rose-950/35 px-4 py-3 text-sm text-rose-200"
        >
          <p>{errorMessage}</p>
          {errorRequestId && (
            <p className="mt-1 font-mono text-[11px] text-rose-300/75">
              request_id={errorRequestId}
            </p>
          )}
        </div>
      )}

      <form onSubmit={(event) => void handleSubmit(event)} className="space-y-4">
        {mode === "register" && (
          <div>
            <label
              htmlFor="auth-display-name"
              className="block text-xs font-medium text-slate-300"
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
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
              placeholder="Alex Rivera"
              className="mt-1.5 w-full rounded-xl border border-slate-700/80 bg-slate-950 px-3.5 py-2.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/25"
            />
          </div>
        )}

        <div>
          <label
            htmlFor="auth-email"
            className="block text-xs font-medium text-slate-300"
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
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            placeholder="you@example.com"
            className="mt-1.5 w-full rounded-xl border border-slate-700/80 bg-slate-950 px-3.5 py-2.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/25"
          />
        </div>

        <div>
          <div className="flex items-center justify-between">
            <label
              htmlFor="auth-password"
              className="block text-xs font-medium text-slate-300"
            >
              Password
            </label>
            {mode === "register" && (
              <span className="text-[11px] text-slate-500">
                12–128 characters
              </span>
            )}
          </div>
          <input
            id="auth-password"
            name="password"
            type="password"
            autoComplete={
              mode === "login" ? "current-password" : "new-password"
            }
            required
            minLength={mode === "register" ? MIN_PASSWORD_LENGTH : 1}
            maxLength={128}
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            placeholder={
              mode === "register"
                ? "At least 12 characters"
                : "Enter your password"
            }
            className="mt-1.5 w-full rounded-xl border border-slate-700/80 bg-slate-950 px-3.5 py-2.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/25"
          />
        </div>

        <button
          type="submit"
          disabled={submitting}
          className="mt-2 flex w-full items-center justify-center gap-2 rounded-xl bg-sky-500 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-sky-400 disabled:cursor-not-allowed disabled:opacity-60"
        >
          {submitting
            ? mode === "login"
              ? "Signing in..."
              : "Creating account..."
            : mode === "login"
              ? "Sign in"
              : "Create account"}
        </button>
      </form>
    </div>
  );
}
