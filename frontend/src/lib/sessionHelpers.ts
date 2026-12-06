export const CSRF_COOKIE_NAME = "nexa_csrf_token";
export const CSRF_HEADER_NAME = "X-CSRF-Token";

/**
 * Read a non-HttpOnly cookie by name (used strictly for double-submit CSRF).
 */
export function readCookieValue(
  name: string,
  cookieSource?: string
): string | null {
  const raw =
    cookieSource ??
    (typeof document !== "undefined" ? document.cookie : "");
  if (!raw) {
    return null;
  }
  const pairs = raw.split(";");
  for (const pair of pairs) {
    const eqIndex = pair.indexOf("=");
    if (eqIndex === -1) {
      continue;
    }
    const key = pair.slice(0, eqIndex).trim();
    if (key === name) {
      const value = pair.slice(eqIndex + 1).trim();
      if (!value) {
        return null;
      }
      try {
        return decodeURIComponent(value);
      } catch {
        return value;
      }
    }
  }
  return null;
}

export function readCsrfToken(cookieSource?: string): string | null {
  return readCookieValue(CSRF_COOKIE_NAME, cookieSource);
}

/**
 * Single-flight coordinator: coalesces concurrent refresh attempts into a single
 * in-flight promise to avoid refresh-token reuse detection on rotating cookies.
 */
export function createSingleFlightRunner<ResultT>(
  operation: () => Promise<ResultT>
): () => Promise<ResultT> {
  let inFlight: Promise<ResultT> | null = null;

  return () => {
    if (inFlight !== null) {
      return inFlight;
    }
    const current = operation().finally(() => {
      if (inFlight === current) {
        inFlight = null;
      }
    });
    inFlight = current;
    return current;
  };
}
