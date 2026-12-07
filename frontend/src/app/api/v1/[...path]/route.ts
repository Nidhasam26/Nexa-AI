import { NextRequest } from "next/server";
import {
  MAX_PROXY_BODY_BYTES,
  PayloadTooLargeError,
  readBoundedRequestBody,
} from "@/lib/proxyBody";
import {
  DEFAULT_PROXY_API_TIMEOUT_MS,
  DEFAULT_PROXY_CONNECT_TIMEOUT_MS,
  DEFAULT_PROXY_TURN_TIMEOUT_MS,
  classifyProxyRoute,
  computeProxyDeadlines,
  computeRemainingDeadlineMs,
  createProxyPassThroughStream,
  isAllowedApiNamespace,
  parsePositiveIntEnv,
  resolveProxyForwardedFor,
  resolveProxyRequestId,
} from "@/lib/proxyHelpers";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const DEFAULT_UPSTREAM_API_BASE_URL = "http://127.0.0.1:8000";

const FORWARDED_REQUEST_HEADERS = [
  "accept",
  "authorization",
  "content-type",
  "cookie",
  "origin",
  "referer",
  "sec-fetch-site",
  "user-agent",
  "x-csrf-token",
] as const;

const FORWARDED_RESPONSE_HEADERS = [
  "cache-control",
  "content-type",
  "retry-after",
  "www-authenticate",
  "x-accel-buffering",
  "x-request-id",
] as const;

const SAFE_SEGMENT_PATTERN = /^[A-Za-z0-9._~-]+$/;

function resolveUpstreamBaseUrl(): string {
  const raw =
    process.env.NEXA_INTERNAL_API_BASE_URL ||
    process.env.NEXT_PUBLIC_API_BASE_URL ||
    DEFAULT_UPSTREAM_API_BASE_URL;
  return raw.replace(/\/+$/, "");
}

function resolveTimeoutConfig() {
  return {
    connectTimeoutMs: parsePositiveIntEnv(
      process.env.NEXA_PROXY_UPSTREAM_CONNECT_TIMEOUT_MS,
      DEFAULT_PROXY_CONNECT_TIMEOUT_MS,
      1_000,
      120_000
    ),
    apiTimeoutMs: parsePositiveIntEnv(
      process.env.NEXA_PROXY_API_TIMEOUT_MS,
      DEFAULT_PROXY_API_TIMEOUT_MS,
      1_000,
      180_000
    ),
    turnTimeoutMs: parsePositiveIntEnv(
      process.env.NEXA_PROXY_TURN_TIMEOUT_MS,
      DEFAULT_PROXY_TURN_TIMEOUT_MS,
      5_000,
      300_000
    ),
  };
}

function validatePathSegments(segments: string[]): string[] | null {
  if (!segments.length || segments.length > 16) {
    return null;
  }
  for (const segment of segments) {
    if (
      !segment ||
      segment === "." ||
      segment === ".." ||
      !SAFE_SEGMENT_PATTERN.test(segment)
    ) {
      return null;
    }
  }
  return segments;
}

function buildErrorResponse(
  status: number,
  code: string,
  message: string,
  requestId: string,
  details: Record<string, unknown> = {}
): Response {
  const headers = new Headers({
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
    "x-request-id": requestId,
  });
  return new Response(
    JSON.stringify({
      error: {
        code,
        message,
        details,
      },
      request_id: requestId,
    }),
    { status, headers }
  );
}

interface RouteContext {
  params: Promise<{ path: string[] }>;
}

async function proxyRequest(
  request: NextRequest,
  context: RouteContext
): Promise<Response> {
  const resolvedParams = await context.params;
  const segments = validatePathSegments(resolvedParams.path ?? []);
  const requestId = resolveProxyRequestId(request.headers.get("x-request-id"));

  if (!segments) {
    return buildErrorResponse(
      400,
      "invalid_api_path",
      "Requested API path is invalid.",
      requestId
    );
  }

  if (!isAllowedApiNamespace(segments[0])) {
    return buildErrorResponse(
      404,
      "not_found",
      "Requested API endpoint was not found.",
      requestId
    );
  }

  const upstreamUrl = new URL(
    `${resolveUpstreamBaseUrl()}/api/v1/${segments.map(encodeURIComponent).join("/")}`
  );
  upstreamUrl.search = request.nextUrl.search;

  const upstreamHeaders = new Headers();
  for (const headerName of FORWARDED_REQUEST_HEADERS) {
    const value = request.headers.get(headerName);
    if (value !== null) {
      upstreamHeaders.set(headerName, value);
    }
  }
  upstreamHeaders.set("x-request-id", requestId);

  // Only forward X-Forwarded-For when an outer trusted reverse proxy directly
  // overwrites/constructs the chain from the real client TCP socket.
  const trustIncomingXff =
    process.env.NEXA_PROXY_TRUST_INCOMING_FORWARDED_FOR === "true";
  const forwardedFor = resolveProxyForwardedFor(
    request.headers.get("x-forwarded-for"),
    trustIncomingXff
  );
  if (forwardedFor !== null) {
    upstreamHeaders.set("x-forwarded-for", forwardedFor);
  }

  const method = request.method.toUpperCase();
  const hasBody = method !== "GET" && method !== "HEAD" && method !== "OPTIONS";
  let body: BodyInit | undefined;
  if (hasBody) {
    try {
      const boundedBytes = await readBoundedRequestBody(
        request,
        MAX_PROXY_BODY_BYTES
      );
      if (boundedBytes && boundedBytes.byteLength > 0) {
        body = boundedBytes as BodyInit;
      }
    } catch (error) {
      if (error instanceof PayloadTooLargeError) {
        return buildErrorResponse(
          413,
          "payload_too_large",
          "Request body exceeds maximum permitted size.",
          requestId,
          { max_bytes: error.maxBytes }
        );
      }
      if (
        error instanceof Error &&
        (error.name === "AbortError" || request.signal.aborted)
      ) {
        return new Response(null, { status: 499 });
      }
      return buildErrorResponse(
        400,
        "invalid_request_body",
        "Request body could not be read.",
        requestId
      );
    }
  }

  const startedAt = Date.now();
  const routeKind = classifyProxyRoute(method, segments);
  const deadlinePlan = computeProxyDeadlines(
    routeKind,
    startedAt,
    resolveTimeoutConfig()
  );

  const upstreamController = new AbortController();
  let headerTimedOut = false;

  const onClientAbort = () => {
    if (!upstreamController.signal.aborted) {
      upstreamController.abort();
    }
  };
  if (request.signal.aborted) {
    upstreamController.abort();
  } else {
    request.signal.addEventListener("abort", onClientAbort, { once: true });
  }

  const detachClientAbort = () => {
    request.signal.removeEventListener("abort", onClientAbort);
  };

  // Stage A: Single header/connect timer started before upstream fetch.
  const headerTimer = setTimeout(() => {
    headerTimedOut = true;
    if (!upstreamController.signal.aborted) {
      upstreamController.abort();
    }
  }, deadlinePlan.headerWaitMs);

  let upstreamResponse: Response;
  try {
    upstreamResponse = await fetch(upstreamUrl, {
      method,
      headers: upstreamHeaders,
      body,
      redirect: "manual",
      cache: "no-store",
      signal: upstreamController.signal,
    });
  } catch (error) {
    clearTimeout(headerTimer);
    detachClientAbort();
    if (headerTimedOut) {
      return buildErrorResponse(
        504,
        "upstream_timeout",
        "Backend API timed out before responding.",
        requestId
      );
    }
    if (
      error instanceof Error &&
      (error.name === "AbortError" || request.signal.aborted)
    ) {
      return new Response(null, { status: 499 });
    }
    return buildErrorResponse(
      502,
      "upstream_unavailable",
      "Backend API is currently unreachable.",
      requestId
    );
  }
  clearTimeout(headerTimer);

  const contentType = upstreamResponse.headers.get("content-type") ?? "";
  const isSseResponse = contentType.includes("text/event-stream");

  // Stage A (edge): If non-SSE absolute deadline expired right at header arrival,
  // still return HTTP 504 cleanly before sending downstream headers.
  let bodyRemainingMs: number | null = null;
  if (!isSseResponse) {
    bodyRemainingMs = computeRemainingDeadlineMs(deadlinePlan.nonSseDeadlineAt);
    if (bodyRemainingMs <= 0) {
      if (!upstreamController.signal.aborted) {
        upstreamController.abort();
      }
      if (upstreamResponse.body) {
        void upstreamResponse.body.cancel().catch(() => undefined);
      }
      detachClientAbort();
      return buildErrorResponse(
        504,
        "upstream_timeout",
        "Backend API timed out before responding.",
        requestId
      );
    }
  }

  const responseHeaders = new Headers();
  for (const headerName of FORWARDED_RESPONSE_HEADERS) {
    const value = upstreamResponse.headers.get(headerName);
    if (value !== null) {
      responseHeaders.set(headerName, value);
    }
  }
  if (!responseHeaders.has("x-request-id")) {
    responseHeaders.set("x-request-id", requestId);
  }

  if (isSseResponse) {
    responseHeaders.set("cache-control", "no-cache, no-store, no-transform");
    responseHeaders.set("x-accel-buffering", "no");
  }

  const setCookies =
    typeof upstreamResponse.headers.getSetCookie === "function"
      ? upstreamResponse.headers.getSetCookie()
      : [];
  for (const cookieHeader of setCookies) {
    responseHeaders.append("set-cookie", cookieHeader);
  }

  if (
    upstreamResponse.status === 204 ||
    upstreamResponse.status === 304 ||
    !upstreamResponse.body
  ) {
    detachClientAbort();
    return new Response(null, {
      status: upstreamResponse.status,
      headers: responseHeaders,
    });
  }

  // Stage B: Unbuffered pass-through stream.
  // - SSE (`bodyRemainingMs === null`): no body timer; full abort/cancel propagation.
  // - Ordinary API & non-streaming turns: remaining absolute deadline only; on expiry
  //   aborts upstream, errors downstream stream, cleans resources, and logs sanitized event.
  const namespace = segments[0];
  const passThroughBody = createProxyPassThroughStream({
    upstreamBody: upstreamResponse.body,
    upstreamController,
    bodyRemainingMs,
    startedAt,
    onCleanup: detachClientAbort,
    onBodyTimeout: (elapsedMs) => {
      console.warn(
        JSON.stringify({
          event: "proxy_response_body_timeout",
          method,
          namespace,
          request_id: requestId,
          elapsed_ms: elapsedMs,
        })
      );
    },
  });

  return new Response(passThroughBody, {
    status: upstreamResponse.status,
    headers: responseHeaders,
  });
}

export async function GET(
  request: NextRequest,
  context: RouteContext
): Promise<Response> {
  return proxyRequest(request, context);
}

export async function POST(
  request: NextRequest,
  context: RouteContext
): Promise<Response> {
  return proxyRequest(request, context);
}

export async function PATCH(
  request: NextRequest,
  context: RouteContext
): Promise<Response> {
  return proxyRequest(request, context);
}

export async function DELETE(
  request: NextRequest,
  context: RouteContext
): Promise<Response> {
  return proxyRequest(request, context);
}

export async function OPTIONS(
  request: NextRequest,
  context: RouteContext
): Promise<Response> {
  return proxyRequest(request, context);
}
