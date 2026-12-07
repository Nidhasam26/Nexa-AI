import { NextRequest, NextResponse } from "next/server";
import {
  DEFAULT_HSTS_MAX_AGE,
  buildFrontendHstsHeader,
  parsePositiveIntEnv,
  shouldEmitFrontendHsts,
} from "@/lib/proxyHelpers";

/**
 * Runtime HTTP security middleware for HTTPS-conditional HSTS.
 *
 * Unlike `next.config.ts` `headers()` (which is baked at `next build` time),
 * middleware evaluates `NEXA_FRONTEND_HSTS_ENABLED` and request protocol at
 * runtime so one production build works cleanly on both local HTTP and HTTPS
 * deployments without ever emitting HSTS over plain HTTP.
 */
export function middleware(request: NextRequest): NextResponse {
  const response = NextResponse.next();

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
