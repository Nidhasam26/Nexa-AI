import type { NextConfig } from "next";

const isProduction = process.env.NODE_ENV === "production";

/**
 * Transitional baseline Content-Security-Policy for Next.js 15 App Router.
 *
 * Security limitation:
 *   `script-src 'self' 'unsafe-inline'` is required while pages remain
 *   statically prerendered because Next.js emits inline RSC hydration scripts.
 *   This policy is NOT complete inline-XSS protection on its own; React text
 *   escaping (zero `dangerouslySetInnerHTML`) remains the primary XSS barrier,
 *   while this CSP blocks third-party scripts, cross-origin exfiltration
 *   (`connect-src 'self'`), framing, plugins, and base-tag hijacking.
 *   Nonce-based CSP (`script-src 'self' 'nonce-...' 'strict-dynamic'`) via
 *   dynamic SSR middleware is documented as a future hardening option.
 */
const contentSecurityPolicy = [
  "default-src 'self'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'",
  "object-src 'none'",
  "img-src 'self' data: blob:",
  "font-src 'self' data:",
  "style-src 'self' 'unsafe-inline'",
  isProduction
    ? "script-src 'self' 'unsafe-inline'"
    : "script-src 'self' 'unsafe-inline' 'unsafe-eval'",
  "connect-src 'self'",
].join("; ");

const securityHeaders = [
  { key: "Content-Security-Policy", value: contentSecurityPolicy },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  {
    key: "Permissions-Policy",
    value: "camera=(), microphone=(), geolocation=()",
  },
];

const nextConfig: NextConfig = {
  output: "standalone",
  reactStrictMode: true,
  poweredByHeader: false,
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: securityHeaders,
      },
    ];
  },
};

export default nextConfig;
