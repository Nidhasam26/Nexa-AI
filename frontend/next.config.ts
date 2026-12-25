import type { NextConfig } from "next";

/**
 * Non-CSP baseline security headers applied globally.
 * Per-request nonce-based `Content-Security-Policy` is emitted dynamically in
 * `src/middleware.ts` so every SSR HTML response uses a fresh cryptographic
 * script nonce (`script-src 'self' 'nonce-...' 'strict-dynamic'`) in production
 * without `'unsafe-inline'`.
 */
const securityHeaders = [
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
  devIndicators: false,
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
