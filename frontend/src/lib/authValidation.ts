import type { MascotMood } from "@/components/brand/NexaMascot";

export const MIN_PASSWORD_LENGTH = 12;
export const MAX_PASSWORD_LENGTH = 128;
const EMAIL_FORMAT_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export type AuthFormMode = "login" | "register";
export type ActiveAuthField = "none" | "name" | "email" | "password";

export interface PasswordGuidance {
  length: number;
  ready: boolean;
  fillPercent: number;
  message: string;
}

export function validateAuthSubmission(params: {
  mode: AuthFormMode;
  email: string;
  displayName: string;
  password: string;
}): { ok: true; email: string; displayName: string } | { ok: false; error: string } {
  const trimmedEmail = params.email.trim();
  const trimmedName = params.displayName.trim();

  if (!trimmedEmail) {
    return { ok: false, error: "Please enter your email address." };
  }
  if (!EMAIL_FORMAT_RE.test(trimmedEmail)) {
    return { ok: false, error: "Please enter a valid email address." };
  }

  if (params.mode === "register") {
    if (!trimmedName) {
      return { ok: false, error: "Please enter a display name." };
    }
    if (params.password.length < MIN_PASSWORD_LENGTH) {
      return {
        ok: false,
        error: `Password must be at least ${MIN_PASSWORD_LENGTH} characters long.`,
      };
    }
    if (params.password.length > MAX_PASSWORD_LENGTH) {
      return {
        ok: false,
        error: `Password must not exceed ${MAX_PASSWORD_LENGTH} characters.`,
      };
    }
  } else if (!params.password) {
    return { ok: false, error: "Please enter your password." };
  }

  return { ok: true, email: trimmedEmail, displayName: trimmedName };
}

export function evaluatePasswordGuidance(password: string): PasswordGuidance {
  const length = password.length;
  const ready = length >= MIN_PASSWORD_LENGTH && length <= MAX_PASSWORD_LENGTH;
  const fillPercent = Math.min(100, Math.round((length / MIN_PASSWORD_LENGTH) * 100));

  let message: string;
  if (length === 0) {
    message =
      "Use 12–128 characters. Passphrases with mixed words or symbols work best.";
  } else if (length > MAX_PASSWORD_LENGTH) {
    message = `Exceeds maximum length (${length}/${MAX_PASSWORD_LENGTH} characters).`;
  } else if (length >= MIN_PASSWORD_LENGTH) {
    message = `Ready (${length}/${MAX_PASSWORD_LENGTH} characters). Stored only as an Argon2id hash.`;
  } else {
    const remaining = MIN_PASSWORD_LENGTH - length;
    message = `${remaining} more character${
      remaining === 1 ? "" : "s"
    } needed to reach the ${MIN_PASSWORD_LENGTH}-character minimum.`;
  }

  return { length, ready, fillPercent, message };
}

export function deriveMascotMood(params: {
  submitting: boolean;
  hasError: boolean;
  activeField: ActiveAuthField;
  showPassword: boolean;
}): MascotMood {
  if (params.submitting) {
    return "submitting";
  }
  if (params.hasError) {
    return "error";
  }
  if (params.activeField === "password" && !params.showPassword) {
    return "typing_password";
  }
  if (params.activeField !== "none") {
    return "focused";
  }
  return "welcome";
}
