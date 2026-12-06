import { NextRequest } from "next/server";
import {
  MAX_PROXY_BODY_BYTES,
  PayloadTooLargeError,
  readBoundedRequestBody,
} from "@/lib/proxyBody";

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
  "x-request-id",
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
  requestId: string | null,
  details: Record<string, unknown> = {}
): Response {
  const headers = new Headers({
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
  });
  if (requestId) {
    headers.set("x-request-id", requestId);
  }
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
  const requestId = request.headers.get("x-request-id");

  if (!segments) {
    return buildErrorResponse(
      400,
      "invalid_api_path",
      "Requested API path is invalid.",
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

  let upstreamResponse: Response;
  try {
    upstreamResponse = await fetch(upstreamUrl, {
      method,
      headers: upstreamHeaders,
      body,
      redirect: "manual",
      cache: "no-store",
      signal: request.signal,
    });
  } catch (error) {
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

  const responseHeaders = new Headers();
  for (const headerName of FORWARDED_RESPONSE_HEADERS) {
    const value = upstreamResponse.headers.get(headerName);
    if (value !== null) {
      responseHeaders.set(headerName, value);
    }
  }

  const contentType = upstreamResponse.headers.get("content-type") ?? "";
  if (contentType.includes("text/event-stream")) {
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

  if (upstreamResponse.status === 204 || upstreamResponse.status === 304) {
    return new Response(null, {
      status: upstreamResponse.status,
      headers: responseHeaders,
    });
  }

  return new Response(upstreamResponse.body, {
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

export async function PUT(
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
