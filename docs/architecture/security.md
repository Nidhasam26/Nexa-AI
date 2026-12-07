# Nexa-AI Security & Authentication Architecture

## Overview

`backend/src/nexa_ai/security/` owns baseline application security controls (Phase 1.5), identity, credential authentication, rotating refresh sessions, and RBAC (Phases 2.0–2.1), and Phase 2.5a runtime hardening (in-memory rate limiting, concurrency caps, session governance, expanded log redaction, and production startup enforcement).

> **Scope Note**: Distributed/Redis rate limiting (required for multi-worker deployments), OAuth/social login, email verification, password-reset email delivery, MFA, nonce-based strict CSP, and autonomous agent policy gates remain intentionally deferred.

---

## Implemented Controls

### 1. Secret Management & Startup Validation (`security/secrets.py`, `security/config.py`)

- **Strict Staging & Production Enforcement**: `validate_runtime_security()` executes during `create_app()` and refuses startup (`ConfigurationError`) in `staging` or `production` when:
  - `NEXA_SECRET_KEY` is missing, empty, shorter than 32 characters, contains placeholder/default markers (`change_me`, `password`, `dev_secret`, etc.), lacks character diversity (`< 10` unique characters), uses repetitive/periodic patterns, contains long sequential runs (`>= 8` ascending/descending ASCII characters), or has low Shannon entropy (`< 3.0` bits/char).
  - `NEXA_DEBUG` is `true` or `NEXA_DB_ECHO` is `true`.
  - `NEXA_ALLOWED_HOSTS` is empty or contains wildcard `*`.
  - `NEXA_CORS_ORIGINS` contains wildcard `*` (forbidden in all environments when `allow_credentials=True`) or non-HTTPS origins in `production`.
  - Auth cookies disable `Secure` in `staging`/`production`, configure `SameSite=none` without `Secure=true`, or configure cookie paths not starting with `/`.
  - `NEXA_DATABASE_URL` is missing or uses SQLite (`sqlite://` / `sqlite+...://`) in `staging`/`production` (PostgreSQL is strictly required).
  - `NEXA_SECURITY_HSTS_ENABLED` is `false` in `production` (required in `production`; optional in `staging`).
  - `NEXA_SECURITY_TRUSTED_PROXIES` or `NEXA_SECURITY_SHARED_BFF_PROXIES` contains invalid IP/CIDR entries.
- **Developer Convenience**: In `development` and `testing`, if `NEXA_SECRET_KEY` is omitted, `TokenService.from_settings()` generates a fresh cryptographically random per-instance signing key in memory (zero hardcoded defaults).
- **OpenAPI Docs Protection**: Interactive `/docs`, `/redoc`, and `/openapi.json` endpoints are automatically disabled when `NEXA_ENV=production` (unless explicitly overridden via `NEXA_DOCS_ENABLED=true`).

### 2. Credential Authentication, JWT Access Tokens & Rotating Sessions (`security/passwords.py`, `security/tokens.py`, `security/auth.py`, `api/v1/auth.py`)

- **Argon2id Password Hashing**: Passwords are validated (`12..128` characters) and hashed exclusively with Argon2id (`argon2-cffi`, `Type.ID`) into the isolated `auth_credentials` table (`users` never stores password hashes). Unknown-email login attempts execute dummy Argon2id verification and return the same generic `401 Invalid email or password.` response to prevent email-existence enumeration.
- **Short-Lived Signed JWT Access Tokens**: Signed with HS256 (`PyJWT`) using the application signing key with strict verification of signature, algorithm (`HS256` only), `iss`, `aud`, `exp`, `iat`, `jti`, `sub`, `role`, and `type="access"` (default 15-minute TTL via `NEXA_AUTH_ACCESS_TOKEN_TTL_SECONDS`).
- **Rotating Opaque Refresh Sessions with Reuse Detection**:
  - Refresh tokens are 256-bit random opaque values (`secrets.token_urlsafe(32)`) stored exclusively as 64-char HMAC-SHA256 hashes in `auth_sessions` and delivered in an `HttpOnly`, path-scoped (`/api/v1/auth`), `SameSite=lax` cookie (`Secure=true` in `staging`/`production`).
  - `POST /api/v1/auth/refresh` locks the matching `auth_sessions` row via `SELECT ... FOR UPDATE` on PostgreSQL, atomically rotates to a fresh session sharing `family_id`, and revokes the old session.
  - Any replay or concurrent reuse of an already rotated or revoked refresh token immediately revokes the **entire `family_id`** and commits that revocation before returning `401`.
- **Session Revocation, Active-Session Caps & Family-Safe Pruning**:
  - `POST /api/v1/auth/logout` revokes the current refresh session; `POST /api/v1/auth/logout-all` revokes every active session for the authenticated user; suspending or soft-deleting a user atomically revokes all active sessions in the same `UnitOfWork`.
  - `AuthService.login()` enforces `NEXA_AUTH_MAX_ACTIVE_SESSIONS_PER_USER` (default `10`) under the canonical `users -> auth_sessions` row-locking order (`SELECT ... FOR UPDATE` on `users` first) after Argon2id verification completes, revoking the oldest active sessions (`created_at ASC, id ASC`) when over the cap.
  - `AuthSessionRepository.prune_stale_sessions()` / `AuthService.prune_expired_sessions()` removes expired or revoked sessions older than `NEXA_AUTH_SESSION_PRUNE_RETENTION_SECONDS` (default 24 hours / `86400` seconds) **only when the session's `family_id` has zero active unexpired sessions remaining**. This invariant applies across every deletion branch so rotated historical tokens remain available for refresh-token reuse detection for the entire lifetime of any active family.
- **Cookie CSRF Protection (`verify_refresh_csrf`)**: Cookie-authenticated routes (`POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout`) enforce three layers:
  1. Fetch Metadata rejection of `Sec-Fetch-Site: cross-site`.
  2. `Origin` / `Referer` origin allowlist verification when present.
  3. Constant-time double-submit validation matching the `X-CSRF-Token` header against the `nexa_csrf_token` cookie.

### 3. Role-Based Authorization & Data Isolation (`api/dependencies.py`, `api/v1/users.py`)

- **Universal Authentication**: `get_actor_context()` requires a valid `Authorization: Bearer <token>` JWT in **every** environment (`development`, `testing`, `staging`, `production`) and verifies live user status and role against the database (so suspended users, soft-deleted users, and demoted admins take effect immediately without waiting for JWT expiry).
- **Least-Privilege Roles**: `users.role` defaults to `'user'` (`CHECK (role IN ('user', 'admin'))`). Public registration (`POST /api/v1/auth/register`) forbids `role` or `status` fields (`extra="forbid"`). Privileged routes (`POST /api/v1/users/{id}/suspend`, `POST /api/v1/users/{id}/reactivate`) require `Depends(require_admin)`.
- **Anti-Enumeration Ownership Isolation**: All conversation and message operations scope strictly by `owner_id == actor.user_id`, returning `404 NotFoundError` for missing, soft-deleted, or other users' resources.

### 4. In-Memory Rate Limiting, Proxy IP Resolution & Inference Concurrency (`security/rate_limit.py`, `api/dependencies.py`, `api/v1/auth.py`, `intelligence/orchestration.py`)

- **Bounded Sliding-Window Rate Limiter (`InMemoryRateLimiter`)**:
  - Single-process, single-worker in-memory limiter with `threading.Lock` and `time.monotonic()` timestamps. (Multi-worker / multi-replica deployments must replace this with a shared distributed store such as Redis.)
  - **Expired-Only Eviction & Fail-Closed Capacity**: Active rate-limit buckets are never evicted via LRU. Sweeping evicts strictly expired buckets only; if `NEXA_RATE_LIMIT_MAX_KEYS` or `NEXA_RATE_LIMIT_MAX_TOTAL_ENTRIES` remains exhausted under load, new keys fail closed with HTTP `429` + `Retry-After`.
  - **Atomic Dual-Key Enforcement (`check_many`)**: `POST /api/v1/auth/login` and `POST /api/v1/auth/register` evaluate both client-IP and hashed normalized-email buckets atomically so a denied account check never consumes IP quota (and vice versa). Raw emails and tokens are never stored in rate-limit keys or logs.
  - **Two-Layer Refresh Rate Limiting**:
    1. **Layer 1 (pre-DB)**: Client-IP (or shared-BFF aggregate) limit runs at the route boundary before touching PostgreSQL.
    2. **Layer 2 (post-validation, family-scoped)**: Inside `AuthService.refresh()`, **after** HMAC hash lookup, reuse detection (which always revokes the entire family and returns `401` immediately), expiry check, and active-user verification—and **before** rotating the session—a family-scoped limit (`refresh:family:<family_id>`) caps continuous rotating refresh storms without breaking token reuse detection or exposing raw tokens.
- **Trusted Proxy Chain & Shared-BFF Mode (`resolve_client_ip`)**:
  - Untrusted direct peers ignore `X-Forwarded-For` completely.
  - Trusted proxies (`NEXA_SECURITY_TRUSTED_PROXIES`) are walked strictly right-to-left; any malformed IP token anywhere in `X-Forwarded-For` rejects the entire header and falls back to the direct peer address.
  - **With a trusted outer reverse proxy**: Configure the outer proxy to overwrite `X-Forwarded-For`, enable `NEXA_PROXY_TRUST_INCOMING_FORWARDED_FOR=true` on Next.js, and list the proxy + Next.js CIDRs in `NEXA_SECURITY_TRUSTED_PROXIES` so FastAPI enforces per-browser IP limits.
  - **Without a trusted outer reverse proxy (shared-BFF mode)**: Keep `NEXA_PROXY_TRUST_INCOMING_FORWARDED_FOR=false` (default), add Next.js's IP/CIDR to `NEXA_SECURITY_SHARED_BFF_PROXIES`, and FastAPI switches IP buckets to aggregate shared-BFF ceilings (`NEXA_RATE_LIMIT_SHARED_BFF_*`) while keeping strict per-account and per-family limits intact so one shared BFF address cannot lock out legitimate users.
- **Per-User & Global Turn Limits (`ActiveTurnGuard`, `enforce_turn_rate_limit`)**:
  - Both `POST /api/v1/conversations/{id}/turns` and `/turns/stream` enforce per-user sliding-window turn rate limits (`429` + `Retry-After`) plus per-user (`NEXA_INFERENCE_MAX_CONCURRENT_TURNS_PER_USER=2`) and global (`NEXA_INFERENCE_MAX_CONCURRENT_TURNS_GLOBAL=20`) concurrent inference caps (`429` + `Retry-After: 5`).
  - Same-conversation concurrent turn overlap continues returning `409 Conflict`, and upstream Gemini `429` responses continue mapping to `503 Service Unavailable`.

### 5. Defense-in-Depth Redaction, HTTP Middleware & Frontend BFF Hardening (`security/redaction.py`, `core/logging.py`, `security/middleware.py`, `frontend/`)

- **`SecretRedactionFilter` & Uvicorn Coverage**:
  - Recursively scrubs `SecretStr`, sensitive keys (`secret`, `password`, `token`, `api_key`, `authorization`, `cookie`, `set-cookie`, `csrf`, `credential`, `private_key`, `database_url`), embedded URL credentials, `Bearer`/`Basic` tokens, bare 3-segment JWTs, `Cookie:`/`Set-Cookie:` inline headers, and `nexa_refresh_token`/`nexa_csrf_token`/`x-csrf-token` patterns across messages, args, extras, and exception tracebacks.
  - `configure_logging()` attaches redaction and request-context filters to the root logger **and directly onto every emitting handler** of `uvicorn`, `uvicorn.error`, and `uvicorn.access` (preventing unredacted bypasses on non-propagating Uvicorn loggers).
- **Sanitized 422 Validation Errors**: Strips Pydantic's raw `input` and `ctx` so passwords or tokens are never echoed back.
- **Deterministic Middleware Order (outermost → innermost)**:
  1. `RequestContextMiddleware` (`X-Request-ID` validation/correlation + structured access logs)
  2. `SecurityHeadersMiddleware` (`nosniff`, `DENY`, `Referrer-Policy`, `Permissions-Policy`, `Cache-Control: no-store`, HTTPS-only conditional HSTS)
  3. `TrustedHostMiddleware`
  4. `CORSMiddleware` (explicit origins, methods, headers including `Authorization` & `X-CSRF-Token`, `expose_headers=["X-Request-ID"]`)
  5. `UnhandledExceptionMiddleware` (standardized 500 JSON envelope flowing back through CORS/security/request-ID middleware)
  6. `RequestSizeLimitMiddleware` (`Content-Length` & streaming body caps)
- **Frontend BFF & Browser Hardening (`frontend/next.config.ts`, `frontend/src/middleware.ts`, `frontend/src/app/api/v1/[...path]/route.ts`, `frontend/src/lib/proxyHelpers.ts`)**:
  - **Transitional Baseline CSP (`next.config.ts`)**: Emits `Content-Security-Policy` restricting `default-src 'self'`, `object-src 'none'`, `frame-ancestors 'none'`, `base-uri 'self'`, `form-action 'self'`, and `connect-src 'self'`. Development adds `'unsafe-eval'` for Next.js HMR only; production omits `'unsafe-eval'`. **Known transitional limitation**: `script-src` retains `'unsafe-inline'` for Next.js App Router hydration scripts until per-request nonce-based CSP is introduced.
  - **Runtime HTTPS-Conditional HSTS (`middleware.ts`)**: Emits `Strict-Transport-Security` only when `NEXA_FRONTEND_HSTS_ENABLED=true` and the live request is HTTPS (or `X-Forwarded-Proto: https` when `NEXA_FRONTEND_TRUST_PROXY_PROTO=true`), never over local plain HTTP.
  - **Same-Origin Proxy Allowlist & Absolute Deadlines (`route.ts`, `proxyHelpers.ts`)**:
    - Restricts `/api/v1/*` forwarding to approved top-level namespaces (`auth`, `users`, `conversations`, `health`, `system`, returning `404` otherwise) and removes unused `PUT` (`405`).
    - Validates/forwards safe `X-Request-ID` or generates a fallback UUID, and strips/forwards `X-Forwarded-For` strictly according to `NEXA_PROXY_TRUST_INCOMING_FORWARDED_FOR`.
    - Enforces a single absolute deadline per ordinary API request (`30s`) and non-streaming AI turn (`125s`): Stage A aborts before upstream headers arrive and returns `504 Gateway Timeout`; Stage B uses the remaining budget (`deadline - now`, never restarted) to abort stalled upstream response bodies, error the downstream stream, and log a sanitized timeout event (`event`, `method`, `namespace`, `request_id`, `elapsed_ms`).
    - SSE endpoints (`/turns/stream`) are exempted from ordinary buffered response deadlines and stream unbuffered with full client-disconnect cancellation propagation.

### 6. Observability, Security Audit Events & Admin Diagnostics (`monitoring/`, `security/events.py`, `api/v1/health.py`)

- **In-Process, Log-Backed Security Audit Events (`SecurityAuditEvent`, `monitoring/audit.py`)**:
  - Dispatched through the existing `EventDispatcher` to `SecurityAuditSubscriber`, which emits canonical structured JSON records on the dedicated `nexa_ai.security.audit` logger (automatically scrubbed by `SecretRedactionFilter` and correlated via `request_id`) and updates bounded counters.
  - **Durability Boundary**: This is an **in-process, log-backed audit mechanism**, not a durable database audit table or tamper-proof SIEM. Long-term retention and tamper-evident storage depend on external log shipping/aggregation.
  - **Failure Isolation**: `publish_audit_event()` and `SecurityAuditSubscriber.handle()` isolate all logging, subscriber, and metrics errors so an audit failure can never break authentication, authorization, or already-committed database writes.
  - **Transaction Correctness**: State-changing operations (`auth.register`, `auth.login`, `auth.password_rehash`, `auth.session_evicted`, `auth.refresh`, `auth.logout`, `auth.logout_all`, `auth.sessions_pruned`, `admin.user_suspended`, `admin.user_reactivated`, `admin.user_deleted`, `admin.user_role_changed`) emit `"success"` audit events strictly **after** `uow.commit()`. Failed or rolled-back transactions never emit false `"success"` events. Pre-DB/non-transactional security rejections (`security.authentication`, `security.rbac`, `security.csrf`, `security.rate_limit`, `security.concurrency_limit`, `auth.login` invalid credentials) emit rejection-time events.
  - **Privacy & Pseudonymous Identifiers**: `actor_user_id`, `target_user_id`, `session_id`, and `family_id` are **pseudonymous internal identifiers** (linkable to individuals via the identity store) retained in audit logs solely for administrative accountability, security triage, and refresh-family correlation under restricted operator log access. Audit events and logs strictly exclude raw email addresses, deterministic email hashes (`acct_hash`), IP addresses, passwords, JWTs, refresh tokens, CSRF tokens, token hashes, prompts, completions, and request bodies. Unknown-email and incorrect-password login failures produce identical security-relevant audit payloads (`action="auth.login"`, `outcome="failure"`, `reason="invalid_credentials"`, `actor_user_id=None`, `metadata=()`).
- **Bounded Low-Cardinality Metrics (`monitoring/metrics.py`)**:
  - Instance-scoped, `threading.Lock`-protected counters covering HTTP route groups (capped at 64 matched templates; unmatched 404 paths collapse to `"unmatched"`), finite `(action, outcome)` audit pairs, finite throttle reasons, turn/stream outcomes, and `413`/`400`/`422` rejections. Never accepts user IDs, session IDs, family IDs, IP addresses, IP-derived values, or request IDs as labels.
- **Non-Blocking Health, Readiness & Admin Diagnostics (`api/v1/health.py`, `monitoring/diagnostics.py`)**:
  - Public `/api/v1/health` and `/api/v1/health/ready` offload database probes via `asyncio.to_thread()` and omit internal environment-variable names from public detail strings.
  - `GET /api/v1/system/diagnostics` is strictly protected by `Depends(require_admin)` (reusing the BFF `system` namespace), executes both its live DB connectivity probe and aggregate `auth_sessions` count query off the event loop via `asyncio.to_thread()`, and exposes strictly aggregate runtime telemetry (lifecycle state, DB health + read-only pool metrics, background task counts & sanitized failure types, active turn counts & caps, rate-limiter capacity snapshot, aggregate session counts, inference availability, and bounded metrics) with zero secrets, emails, IPs, or user/session identifiers.

---

## Deferred Security Roadmap

- Distributed (Redis-backed) rate limiting for multi-worker / multi-replica deployments.
- Durable/tamper-evident external SIEM or database audit ledger (subscribing to `SecurityAuditEvent`).
- Strict Content-Security-Policy (CSP) with per-request nonces removing `script-src 'unsafe-inline'`.
- OAuth/SSO, email verification, password-reset workflows, and MFA.
- User-controlled agent autonomy gates and tool execution sandboxing.
