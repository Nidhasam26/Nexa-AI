import type { HealthReport, SystemModulesReport } from "@/types/system";

const DEFAULT_API_BASE_URL = "http://127.0.0.1:8000";

export class ApiHttpError extends Error {
  readonly status: number;
  readonly code?: string;
  readonly requestId?: string | null;

  constructor(
    message: string,
    status: number,
    code?: string,
    requestId?: string | null
  ) {
    super(message);
    this.name = "ApiHttpError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }
}

export function getApiBaseUrl(): string {
  return (process.env.NEXT_PUBLIC_API_BASE_URL || DEFAULT_API_BASE_URL).replace(
    /\/+$/,
    ""
  );
}

interface StructuredErrorBody {
  error?: {
    code?: string;
    message?: string;
  };
  request_id?: string | null;
}

async function fetchJson<T>(path: string, timeoutMs = 4000): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const response = await fetch(`${getApiBaseUrl()}${path}`, {
      method: "GET",
      headers: { Accept: "application/json" },
      signal: controller.signal,
      cache: "no-store",
    });

    if (!response.ok) {
      let message = `Backend responded with HTTP ${response.status}`;
      let code: string | undefined;
      let requestId: string | null | undefined =
        response.headers.get("x-request-id");

      try {
        const body = (await response.json()) as StructuredErrorBody;
        if (body.error?.message) {
          message = body.error.message;
        }
        code = body.error?.code;
        requestId = body.request_id ?? requestId;
      } catch {
        // Fallback to HTTP status message if error body is not JSON.
      }

      throw new ApiHttpError(message, response.status, code, requestId);
    }

    return (await response.json()) as T;
  } finally {
    clearTimeout(timer);
  }
}

export function fetchHealthReport(): Promise<HealthReport> {
  return fetchJson<HealthReport>("/api/v1/health");
}

export function fetchSystemModules(): Promise<SystemModulesReport> {
  return fetchJson<SystemModulesReport>("/api/v1/system/modules");
}
