export const ALLOWED_API_V1_NAMESPACES: ReadonlySet<string> = new Set([
  "auth",
  "users",
  "agents",
  "conversations",
  "knowledge",
  "memory",
  "tools",
  "health",
  "system",
]);

export const DEFAULT_PROXY_CONNECT_TIMEOUT_MS = 15_000;
export const DEFAULT_PROXY_API_TIMEOUT_MS = 30_000;
export const DEFAULT_PROXY_TURN_TIMEOUT_MS = 125_000;
export const DEFAULT_HSTS_MAX_AGE = 31_536_000;

const VALID_REQUEST_ID_RE = /^[A-Za-z0-9._-]{1,128}$/;

export function generateCspNonce(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  let binary = "";
  for (const byte of bytes) {
    binary += String.fromCharCode(byte);
  }
  return btoa(binary);
}

export function buildContentSecurityPolicy(options: {
  isProduction: boolean;
  nonce: string;
}): string {
  const scriptSrc = options.isProduction
    ? `script-src 'self' 'nonce-${options.nonce}' 'strict-dynamic'`
    : `script-src 'self' 'nonce-${options.nonce}' 'unsafe-inline' 'unsafe-eval'`;
  return [
    "default-src 'self'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    "object-src 'none'",
    "img-src 'self' data: blob:",
    "font-src 'self' data:",
    "style-src 'self' 'unsafe-inline'",
    scriptSrc,
    "connect-src 'self'",
  ].join("; ");
}

export type ProxyRouteKind = "ordinary" | "turn" | "sse";

export interface ProxyTimeoutConfig {
  connectTimeoutMs: number;
  apiTimeoutMs: number;
  turnTimeoutMs: number;
}

export interface ProxyDeadlinePlan {
  routeKind: ProxyRouteKind;
  startedAt: number;
  headerWaitMs: number;
  /** Absolute epoch ms deadline for non-SSE responses; SSE uses apiTimeoutMs only if upstream returns a non-SSE error. */
  nonSseDeadlineAt: number;
}

export function isAllowedApiNamespace(firstSegment: string | undefined): boolean {
  return Boolean(firstSegment && ALLOWED_API_V1_NAMESPACES.has(firstSegment));
}

export function resolveProxyRequestId(rawHeader: string | null): string {
  if (rawHeader && VALID_REQUEST_ID_RE.test(rawHeader.trim())) {
    return rawHeader.trim();
  }
  return crypto.randomUUID();
}

/**
 * Only forward incoming X-Forwarded-For when an outer trusted reverse proxy
 * sits in front of Next.js and overwrites/constructs the chain from the real
 * client socket. Otherwise strip it completely to prevent client spoofing.
 */
export function resolveProxyForwardedFor(
  rawHeader: string | null,
  trustIncomingForwardedFor: boolean
): string | null {
  if (!trustIncomingForwardedFor || !rawHeader) {
    return null;
  }
  const trimmed = rawHeader.trim();
  return trimmed ? trimmed : null;
}

export function parsePositiveIntEnv(
  raw: string | undefined,
  fallback: number,
  minValue: number,
  maxValue: number
): number {
  if (!raw || !/^\d+$/.test(raw.trim())) {
    return fallback;
  }
  const parsed = Number(raw.trim());
  if (!Number.isSafeInteger(parsed)) {
    return fallback;
  }
  return Math.min(maxValue, Math.max(minValue, parsed));
}

export function classifyProxyRoute(
  method: string,
  segments: readonly string[]
): ProxyRouteKind {
  const upper = method.toUpperCase();
  if (upper === "POST" && segments[0] === "conversations") {
    if (
      segments.length === 4 &&
      segments[2] === "turns" &&
      segments[3] === "stream"
    ) {
      return "sse";
    }
    if (segments.length === 3 && segments[2] === "turns") {
      return "turn";
    }
  }
  return "ordinary";
}

export function computeProxyDeadlines(
  routeKind: ProxyRouteKind,
  startedAt: number,
  config: ProxyTimeoutConfig
): ProxyDeadlinePlan {
  if (routeKind === "turn") {
    return {
      routeKind,
      startedAt,
      headerWaitMs: config.turnTimeoutMs,
      nonSseDeadlineAt: startedAt + config.turnTimeoutMs,
    };
  }
  if (routeKind === "sse") {
    return {
      routeKind,
      startedAt,
      headerWaitMs: config.connectTimeoutMs,
      // Applied only if upstream returns a non-SSE error payload (e.g. 401/409/503).
      nonSseDeadlineAt: startedAt + config.apiTimeoutMs,
    };
  }
  return {
    routeKind,
    startedAt,
    headerWaitMs: Math.min(config.connectTimeoutMs, config.apiTimeoutMs),
    nonSseDeadlineAt: startedAt + config.apiTimeoutMs,
  };
}

export function computeRemainingDeadlineMs(
  absoluteDeadlineAt: number,
  nowMs: number = Date.now()
): number {
  return absoluteDeadlineAt - nowMs;
}

export interface FrontendHstsEvaluationInput {
  enabled: boolean;
  protocol: string;
  trustProxyProto: boolean;
  forwardedProto: string | null;
}

export function shouldEmitFrontendHsts(
  input: FrontendHstsEvaluationInput
): boolean {
  if (!input.enabled) {
    return false;
  }
  if (input.protocol.toLowerCase() === "https:") {
    return true;
  }
  if (input.trustProxyProto && input.forwardedProto) {
    const firstHop = input.forwardedProto.split(",")[0]?.trim().toLowerCase();
    return firstHop === "https";
  }
  return false;
}

export function buildFrontendHstsHeader(maxAge: number): string {
  const safeMaxAge = Math.max(0, Math.min(63_072_000, Math.floor(maxAge)));
  return `max-age=${safeMaxAge}; includeSubDomains`;
}

export interface PassThroughStreamOptions {
  upstreamBody: ReadableStream<Uint8Array>;
  upstreamController: AbortController;
  /** Remaining deadline ms for non-SSE bodies, or null for unbuffered SSE streams. */
  bodyRemainingMs: number | null;
  startedAt: number;
  onCleanup?: () => void;
  onBodyTimeout?: (elapsedMs: number) => void;
  nowFn?: () => number;
}

/**
 * Zero-buffering pass-through stream wrapper for proxied responses.
 *
 * - For SSE (`bodyRemainingMs === null`): forwards chunks directly with no body
 *   timer while propagating downstream cancel/abort directly to upstream.
 * - For ordinary API & non-streaming AI turns (`bodyRemainingMs !== null`):
 *   arms a single timer for the remaining absolute deadline budget. If the body
 *   stalls past the deadline after headers were sent, aborts upstream, errors
 *   the downstream stream (so callers never mistake truncation for success),
 *   cleans up all resources, and invokes ``onBodyTimeout`` for sanitized logging.
 */
export function createProxyPassThroughStream(
  options: PassThroughStreamOptions
): ReadableStream<Uint8Array> {
  const {
    upstreamBody,
    upstreamController,
    bodyRemainingMs,
    startedAt,
    onCleanup,
    onBodyTimeout,
    nowFn = Date.now,
  } = options;

  const reader = upstreamBody.getReader();
  let bodyTimer: ReturnType<typeof setTimeout> | null = null;
  let cleanedUp = false;
  let timedOut = false;

  const cleanup = (): void => {
    if (cleanedUp) {
      return;
    }
    cleanedUp = true;
    if (bodyTimer !== null) {
      clearTimeout(bodyTimer);
      bodyTimer = null;
    }
    try {
      reader.releaseLock();
    } catch {
      // Reader lock may already be released.
    }
    onCleanup?.();
  };

  return new ReadableStream<Uint8Array>({
    start(controller) {
      if (bodyRemainingMs !== null) {
        const delayMs = Math.max(0, bodyRemainingMs);
        bodyTimer = setTimeout(() => {
          timedOut = true;
          const elapsedMs = Math.max(0, nowFn() - startedAt);
          onBodyTimeout?.(elapsedMs);
          if (!upstreamController.signal.aborted) {
            upstreamController.abort();
          }
          void reader.cancel().catch(() => undefined);
          try {
            controller.error(new Error("Upstream response body timed out."));
          } catch {
            // Downstream controller may already be closed/errored.
          }
          cleanup();
        }, delayMs);
      }
    },
    async pull(controller) {
      if (timedOut) {
        return;
      }
      try {
        const { value, done } = await reader.read();
        if (timedOut) {
          return;
        }
        if (done) {
          cleanup();
          controller.close();
          return;
        }
        if (value && value.byteLength > 0) {
          controller.enqueue(value);
        }
      } catch (err) {
        cleanup();
        if (!timedOut) {
          controller.error(err);
        }
      }
    },
    async cancel() {
      if (!upstreamController.signal.aborted) {
        upstreamController.abort();
      }
      try {
        await reader.cancel();
      } catch {
        // Ignore cancellation errors on already-closed upstream streams.
      } finally {
        cleanup();
      }
    },
  });
}
