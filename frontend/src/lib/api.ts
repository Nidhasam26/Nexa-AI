import {
  CSRF_COOKIE_NAME,
  CSRF_HEADER_NAME,
  createSingleFlightRunner,
  readCookieValue,
  readCsrfToken,
} from "@/lib/sessionHelpers";
import type { StructuredErrorBody } from "@/types/api";
import type { AuthTokenResponse } from "@/types/auth";
import type { HealthReport, SystemModulesReport } from "@/types/system";

export {
  CSRF_COOKIE_NAME,
  CSRF_HEADER_NAME,
  createSingleFlightRunner,
  readCookieValue,
  readCsrfToken,
};

export class ApiHttpError extends Error {
  readonly status: number;
  readonly code?: string;
  readonly requestId?: string | null;
  readonly details?: Record<string, unknown> | unknown[];

  constructor(
    message: string,
    status: number,
    code?: string,
    requestId?: string | null,
    details?: Record<string, unknown> | unknown[]
  ) {
    super(message);
    this.name = "ApiHttpError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
  }
}

/**
 * Browser traffic routes through the same-origin Next.js `/api/v1/*` proxy so
 * cookies, CSRF headers, and SSE streams remain strictly same-origin.
 */
export function getApiBaseUrl(): string {
  return "";
}

export function getApiDisplayEndpoint(): string {
  return "/api/v1 (same-origin Next.js proxy)";
}

export async function parseApiErrorResponse(
  response: Response
): Promise<ApiHttpError> {
  let message = `Backend responded with HTTP ${response.status}`;
  let code: string | undefined;
  let requestId: string | null | undefined =
    response.headers.get("x-request-id");
  let details: Record<string, unknown> | unknown[] | undefined;

  try {
    const body = (await response.json()) as StructuredErrorBody;
    if (body.error?.message) {
      message = body.error.message;
    }
    code = body.error?.code;
    details = body.error?.details;
    requestId = body.request_id ?? requestId;
  } catch {
    // Fallback to HTTP status message if error body is not JSON.
  }

  return new ApiHttpError(message, response.status, code, requestId, details);
}

// Strict in-memory access-token store (never written to localStorage/sessionStorage).
let memoryAccessToken: string | null = null;

type SessionSyncListener = (session: AuthTokenResponse | null) => void;
const sessionSyncListeners = new Set<SessionSyncListener>();

export function getInMemoryAccessToken(): string | null {
  return memoryAccessToken;
}

export function setInMemoryAccessToken(token: string | null): void {
  memoryAccessToken = token;
}

export function clearInMemoryAccessToken(): void {
  memoryAccessToken = null;
}

export function subscribeSessionSync(listener: SessionSyncListener): () => void {
  sessionSyncListeners.add(listener);
  return () => {
    sessionSyncListeners.delete(listener);
  };
}

function notifySessionSync(session: AuthTokenResponse | null): void {
  for (const listener of sessionSyncListeners) {
    listener(session);
  }
}

export function applyAuthSession(session: AuthTokenResponse | null): void {
  memoryAccessToken = session ? session.access_token : null;
  notifySessionSync(session);
}

async function performCookieRefresh(): Promise<AuthTokenResponse | null> {
  const csrfToken = readCsrfToken();
  if (!csrfToken) {
    applyAuthSession(null);
    return null;
  }

  let response: Response;
  try {
    response = await fetch(`${getApiBaseUrl()}/api/v1/auth/refresh`, {
      method: "POST",
      credentials: "include",
      cache: "no-store",
      headers: {
        Accept: "application/json",
        [CSRF_HEADER_NAME]: csrfToken,
      },
    });
  } catch {
    return null;
  }

  if (!response.ok) {
    if (response.status === 401 || response.status === 403) {
      applyAuthSession(null);
    }
    return null;
  }

  const session = (await response.json()) as AuthTokenResponse;
  applyAuthSession(session);
  return session;
}

export const refreshSessionSingleFlight = createSingleFlightRunner(
  performCookieRefresh
);

export interface ApiRequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  auth?: boolean;
  csrf?: boolean;
  includeCredentials?: boolean;
  timeoutMs?: number;
  signal?: AbortSignal;
  retryOnUnauthorized?: boolean;
  keepalive?: boolean;
}

export async function apiRequest<T>(
  path: string,
  options: ApiRequestOptions = {}
): Promise<T> {
  const {
    method = "GET",
    body,
    auth = false,
    csrf = false,
    includeCredentials = false,
    timeoutMs = 15000,
    signal,
    retryOnUnauthorized = auth,
    keepalive = false,
  } = options;

  const execute = async (allowRetry: boolean): Promise<T> => {
    const controller = new AbortController();
    const timer =
      timeoutMs > 0 ? setTimeout(() => controller.abort(), timeoutMs) : null;

    const onExternalAbort = () => controller.abort();
    if (signal) {
      if (signal.aborted) {
        controller.abort();
      } else {
        signal.addEventListener("abort", onExternalAbort, { once: true });
      }
    }

    try {
      const headers = new Headers({ Accept: "application/json" });
      if (body !== undefined) {
        headers.set("Content-Type", "application/json");
      }
      if (auth) {
        const token = getInMemoryAccessToken();
        if (token) {
          headers.set("Authorization", `Bearer ${token}`);
        }
      }
      if (csrf) {
        const csrfToken = readCsrfToken();
        if (csrfToken) {
          headers.set(CSRF_HEADER_NAME, csrfToken);
        }
      }

      const response = await fetch(`${getApiBaseUrl()}${path}`, {
        method,
        headers,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        credentials:
          includeCredentials || csrf ? "include" : "same-origin",
        cache: "no-store",
        signal: controller.signal,
        keepalive,
      });

      if (response.status === 401 && auth && allowRetry) {
        const refreshed = await refreshSessionSingleFlight();
        if (refreshed) {
          return execute(false);
        }
      }

      if (!response.ok) {
        throw await parseApiErrorResponse(response);
      }

      if (response.status === 204) {
        return undefined as T;
      }

      return (await response.json()) as T;
    } finally {
      if (timer !== null) {
        clearTimeout(timer);
      }
      if (signal) {
        signal.removeEventListener("abort", onExternalAbort);
      }
    }
  };

  return execute(retryOnUnauthorized);
}

export function fetchHealthReport(): Promise<HealthReport> {
  return apiRequest<HealthReport>("/api/v1/health", { timeoutMs: 10000 });
}

export function fetchSystemModules(): Promise<SystemModulesReport> {
  return apiRequest<SystemModulesReport>("/api/v1/system/modules", {
    timeoutMs: 10000,
  });
}
