# Nexa-AI Security & Authentication Architecture

## Overview

`backend/src/nexa_ai/security/` owns both baseline application security controls (Phase 1.5) and core identity, credential authentication, rotating refresh sessions, and role-based authorization (Phases 2.0–2.1).

> **Scope Note**: OAuth/social login, email verification, password-reset email delivery, MFA, distributed rate limiting, and autonomous agent policy gates are intentionally deferred to upcoming phases.

---

## Implemented Controls

### 1. Secret Management & Startup Validation (`security/secrets.py`, `security/config.py`)

- **Strict Staging & Production Enforcement**: `validate_runtime_security()` executes during `create_app()` and refuses startup (`ConfigurationError`) in `staging` or `production` when:
  - `NEXA_SECRET_KEY` is missing, empty, shorter than 32 characters, contains placeholder/default markers (`change_me`, `password`, `dev_secret`, etc.), lacks character diversity (`< 10` unique characters), uses repetitive/periodic patterns, contains long sequential runs (`>= 8` ascending/descending ASCII characters), or has low Shannon entropy (`< 3.0` bits/char).
  - `NEXA_DEBUG` is `true` or `NEXA_DB_ECHO` is `true`.
  - `NEXA_ALLOWED_HOSTS` is empty or contains wildcard `*`.
  - `NEXA_CORS_ORIGINS` contains wildcard `*` (forbidden in all environments when `allow_credentials=True`) or non-HTTPS origins in `production`.
  - Auth cookies disable `Secure` in `staging`/`production`, or configure `SameSite=none` without `Secure=true`.
- **Developer Convenience**: In `development` and `testing`, if `NEXA_SECRET_KEY` is omitted, `TokenService.from_settings()` generates a fresh cryptographically random per-instance signing key in memory (zero hardcoded defaults).
- **OpenAPI Docs Protection**: Interactive `/docs`, `/redoc`, and `/openapi.json` endpoints are automatically disabled when `NEXA_ENV=production` (unless explicitly overridden via `NEXA_DOCS_ENABLED=true`).

### 2. Credential Authentication, JWT Access Tokens & Rotating Sessions (`security/passwords.py`, `security/tokens.py`, `security/auth.py`, `api/v1/auth.py`)

- **Argon2id Password Hashing**: Passwords are validated (`12..128` characters) and hashed exclusively with Argon2id (`argon2-cffi`, `Type.ID`) into the isolated `auth_credentials` table (`users` never stores password hashes). Unknown-email login attempts execute dummy Argon2id verification and return the same generic `401 Invalid email or password.` response to prevent email-existence enumeration.
- **Short-Lived Signed JWT Access Tokens**: Signed with HS256 (`PyJWT`) using the application signing key with strict verification of signature, algorithm (`HS256` only), `iss`, `aud`, `exp`, `iat`, `jti`, `sub`, `role`, and `type="access"` (default 15-minute TTL via `NEXA_AUTH_ACCESS_TOKEN_TTL_SECONDS`).
- **Rotating Opaque Refresh Sessions with Reuse Detection**:
  - Refresh tokens are 256-bit random opaque values (`secrets.token_urlsafe(32)`) stored exclusively as 64-char HMAC-SHA256 hashes in `auth_sessions` and delivered in an `HttpOnly`, path-scoped (`/api/v1/auth`), `SameSite=lax` cookie (`Secure=true` in `staging`/`production`).
  - `POST /api/v1/auth/refresh` locks the matching `auth_sessions` row via `SELECT ... FOR UPDATE` on PostgreSQL, atomically rotates to a fresh session sharing `family_id`, and revokes the old session.
  - Any replay or concurrent reuse of an already rotated or revoked refresh token immediately revokes the **entire `family_id`** and commits that revocation before returning `401`.
- **Session Revocation**: `POST /api/v1/auth/logout` revokes the current refresh session; `POST /api/v1/auth/logout-all` revokes every active session for the authenticated user; suspending or soft-deleting a user atomically revokes all active sessions in the same `UnitOfWork`.
- **Cookie CSRF Protection (`verify_refresh_csrf`)**: Cookie-authenticated routes (`POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout`) enforce three layers:
  1. Fetch Metadata rejection of `Sec-Fetch-Site: cross-site`.
  2. `Origin` / `Referer` origin allowlist verification when present.
  3. Constant-time double-submit validation matching the `X-CSRF-Token` header against the `nexa_csrf_token` cookie.

### 3. Role-Based Authorization & Data Isolation (`api/dependencies.py`, `api/v1/users.py`)

- **Universal Authentication**: `get_actor_context()` requires a valid `Authorization: Bearer <token>` JWT in **every** environment (`development`, `testing`, `staging`, `production`) and verifies live user status and role against the database (so suspended users, soft-deleted users, and demoted admins take effect immediately without waiting for JWT expiry).
- **Least-Privilege Roles**: `users.role` defaults to `'user'` (`CHECK (role IN ('user', 'admin'))`). Public registration (`POST /api/v1/auth/register`) forbids `role` or `status` fields (`extra="forbid"`). Privileged routes (`POST /api/v1/users/{id}/suspend`, `POST /api/v1/users/{id}/reactivate`) require `Depends(require_admin)`.
- **Anti-Enumeration Ownership Isolation**: All conversation and message operations scope strictly by `owner_id == actor.user_id`, returning `404 NotFoundError` for missing, soft-deleted, or other users' resources.

### 4. Defense-in-Depth Redaction & HTTP Middleware (`security/redaction.py`, `security/middleware.py`, `api/error_handlers.py`, `main.py`)

- **`SecretRedactionFilter`**: Recursively scrubs `SecretStr`, sensitive keys (`secret`, `password`, `token`, `api_key`, `authorization`, `cookie`, `credential`, `private_key`, `database_url`), embedded URL credentials, `Bearer`/`Basic` tokens, and inline secret patterns across messages, args, extras, and exception tracebacks.
- **Sanitized 422 Validation Errors**: Strips Pydantic's raw `input` and `ctx` so passwords or tokens are never echoed back.
- **Deterministic Middleware Order (outermost → innermost)**:
  1. `RequestContextMiddleware` (`X-Request-ID` validation/correlation + structured access logs)
  2. `SecurityHeadersMiddleware` (`nosniff`, `DENY`, `Referrer-Policy`, `Permissions-Policy`, `Cache-Control: no-store`, HTTPS-only conditional HSTS)
  3. `TrustedHostMiddleware`
  4. `CORSMiddleware` (explicit origins, methods, headers including `Authorization` & `X-CSRF-Token`, `expose_headers=["X-Request-ID"]`)
  5. `UnhandledExceptionMiddleware` (standardized 500 JSON envelope flowing back through CORS/security/request-ID middleware)
  6. `RequestSizeLimitMiddleware` (`Content-Length` & streaming body caps)
- **Frontend Baseline Hardening (`frontend/next.config.ts`)**: Disables `X-Powered-By` and sets baseline browser security headers.

---

## Deferred Security Roadmap

- Rate limiting and brute-force throttling on auth and inference endpoints.
- OAuth/SSO, email verification, password-reset workflows, and MFA.
- User-controlled agent autonomy gates and tool execution sandboxing.
- Strict Content-Security-Policy (CSP) with per-request nonces once frontend scripts stabilize.
