# Nexa-AI Security Foundation Architecture

## Overview

Phase 1.5 establishes Nexa-AI's baseline application security posture inside `backend/src/nexa_ai/security/` with zero external dependencies beyond the existing FastAPI/Starlette/Pydantic stack.

> **Scope Note**: Phase 1.5 covers secret management, startup policy enforcement, HTTP security headers, trusted hosts, request size limits, and log/error redaction. Authentication, user accounts, JWT, RBAC, autonomy policy enforcement, and distributed rate limiting are intentionally deferred to upcoming domain phases.

---

## Implemented Controls

### 1. Secret Management & Startup Validation (`security/secrets.py`, `security/config.py`)

- **Strict Staging & Production Enforcement**: `validate_runtime_security()` executes during `create_app()` and refuses startup (`ConfigurationError`) in `staging` or `production` when:
  - `NEXA_SECRET_KEY` is missing, empty, shorter than 32 characters, contains placeholder/default markers (`change_me`, `password`, `dev_secret`, etc.), lacks character diversity (`< 10` unique characters), uses repetitive/periodic patterns, contains long sequential runs (`>= 8` ascending/descending ASCII characters), or has low Shannon entropy (`< 3.0` bits/char).
  - `NEXA_DEBUG` is `true`.
  - `NEXA_DB_ECHO` is `true` (prevents SQL parameter leakage into logs).
  - `NEXA_ALLOWED_HOSTS` is empty or contains wildcard `*`.
  - `NEXA_CORS_ORIGINS` contains wildcard `*` (forbidden in all environments when `allow_credentials=True`) or non-HTTPS origins in `production`.
- **Developer Convenience**: In `development` and `testing`, `NEXA_SECRET_KEY` may be omitted; weak local keys log a non-fatal warning without printing the secret value.
- **OpenAPI Docs Protection**: Interactive `/docs`, `/redoc`, and `/openapi.json` endpoints are automatically disabled when `NEXA_ENV=production` (unless explicitly overridden via `NEXA_DOCS_ENABLED=true`).

### 2. Defense-in-Depth Redaction (`security/redaction.py`, `api/error_handlers.py`)

- **`SecretRedactionFilter`**: Attached to the root logging handler in `create_app()`, automatically replacing `SecretStr` values, sensitive context keys (`secret`, `password`, `token`, `api_key`, `authorization`, `cookie`, `credential`, `private_key`, `database_url`), embedded URL credentials (`scheme://user:pass@host`), `Bearer`/`Basic` tokens, and inline `key=value` secret patterns across log messages, interpolated arguments, structured extras, and exception tracebacks with `[REDACTED]` (with depth/cycle guards so redaction never breaks logging).
- **Sanitized 422 Validation Errors**: `handle_validation_error` strips Pydantic's raw `input` and `ctx` fields, returning only `loc`, `msg`, and `type` so invalid sensitive payloads are never echoed back.

### 3. HTTP Middleware Stack (`security/middleware.py`, `api/error_handlers.py`, `main.py`)

Middleware executes in deterministic outermost-to-innermost order:

1. `RequestContextMiddleware` — Validates/generates `X-Request-ID` (`^[A-Za-z0-9._-]{1,128}$`) and logs structured request telemetry.
2. `SecurityHeadersMiddleware` — Sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy: camera=(), microphone=(), geolocation=()`, `Cache-Control: no-store` on `/api/*`, and conditional `Strict-Transport-Security` **only** when `NEXA_SECURITY_HSTS_ENABLED=true` AND the request is HTTPS (native TLS scheme, or `X-Forwarded-Proto: https` when `NEXA_SECURITY_TRUST_PROXY_PROTO=true`). Plain HTTP requests never receive HSTS, and no blind HTTPS redirects are performed.
3. `TrustedHostMiddleware` — Rejects spoofed `Host` headers outside `NEXA_ALLOWED_HOSTS` with HTTP `400`.
4. `CORSMiddleware` — Explicit origins, explicit methods (`GET, POST, PUT, PATCH, DELETE, OPTIONS`), explicit headers (`Accept, Authorization, Content-Type, X-Request-ID`), and `expose_headers=["X-Request-ID"]`.
5. `UnhandledExceptionMiddleware` — Catches unhandled route exceptions when `debug=False` while `request_id_var` is still active, logs the redacted traceback, and returns a standardized `500` JSON envelope that flows back out through `CORSMiddleware`, `SecurityHeadersMiddleware`, and `RequestContextMiddleware`.
6. `RequestSizeLimitMiddleware` — Enforces `NEXA_MAX_REQUEST_BODY_BYTES` (default 1 MiB) on both `Content-Length` headers (rejecting malformed values with `400` and oversized requests with `413`) and streamed/chunked request bodies.

### 4. Frontend Baseline Hardening (`frontend/next.config.ts`)

- Disables `X-Powered-By` (`poweredByHeader: false`).
- Adds `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, and `Permissions-Policy` across all Next.js routes.

---

## Deferred Security Roadmap

- Authentication, user accounts, password hashing, and session/JWT issuance.
- Role-based access control (RBAC) and user-controlled agent autonomy gates.
- Distributed rate limiting and brute-force protection (requires dedicated state store / Redis or reverse-proxy tier).
- Strict Content-Security-Policy (CSP) with per-request nonces once frontend scripts and streaming UI stabilize.
