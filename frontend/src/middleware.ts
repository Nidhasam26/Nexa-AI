import { NextRequest, NextResponse } from "next/server";
import {
  DEFAULT_HSTS_MAX_AGE,
  buildContentSecurityPolicy,
  buildFrontendHstsHeader,
  generateCspNonce,
  parsePositiveIntEnv,
  shouldEmitFrontendHsts,
} from "@/lib/proxyHelpers";

/**
 * Runtime HTTP security middleware for per-request CSP nonces and HTTPS-conditional HSTS.
 *
 * Unlike static `next.config.ts` `headers()` (which cannot generate per-request nonces),
 * middleware generates a cryptographic nonce on each request and propagates it to Next.js
 * App Router rendering via `content-security-policy` / `x-nonce`, while also evaluating
 * `NEXA_FRONTEND_HSTS_ENABLED` and request protocol at runtime.
 */
export function middleware(request: NextRequest): NextResponse {
  const nonce = generateCspNonce();
  const csp = buildContentSecurityPolicy({
    isProduction: process.env.NODE_ENV === "production",
    nonce,
  });

  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-nonce", nonce);
  requestHeaders.set("content-security-policy", csp);

  const response = NextResponse.next({
    request: {
      headers: requestHeaders,
    },
  });
  response.headers.set("Content-Security-Policy", csp);

  const hstsEnabled = process.env.NEXA_FRONTEND_HSTS_ENABLED === "true";
  const trustProxyProto =
    process.env.NEXA_FRONTEND_TRUST_PROXY_PROTO === "true";

  if (
    shouldEmitFrontendHsts({
      enabled: hstsEnabled,
      protocol: request.nextUrl.protocol,
      trustProxyProto,
      forwardedProto: request.headers.get("x-forwarded-proto"),
    })
  ) {
    const maxAge = parsePositiveIntEnv(
      process.env.NEXA_FRONTEND_HSTS_MAX_AGE,
      DEFAULT_HSTS_MAX_AGE,
      0,
      63_072_000
    );
    response.headers.set(
      "Strict-Transport-Security",
      buildFrontendHstsHeader(maxAge)
    );
  }

  return response;
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
