# Nexa-AI Production Operations Runbook

> **Scope & Accuracy Notice**
>
> This runbook governs single-node, single-worker production deployments defined by [docker-compose.prod.yml](../../docker-compose.prod.yml), [backend.Dockerfile](../../infrastructure/docker/backend.Dockerfile), and [frontend.Dockerfile](../../infrastructure/docker/frontend.Dockerfile).
> Every command below was checked against the committed configuration. **Locally verified** procedures (isolated production Compose smoke test, PostgreSQL migrations, `read_only` filesystem enforcement, Nginx HTTP->HTTPS + HSTS termination with an ephemeral test certificate, Qdrant `--profile vector` container runtime with API-key authentication, live Gemini inference + 768d embeddings, graceful `SIGTERM` shutdown, and isolated encrypted `pg_dump` / `pg_restore` + Qdrant snapshot/PG-rebuild drills) are distinguished explicitly from **untested external hosting prerequisites** (registered public domain/DNS, CA-signed TLS certificates, off-host encrypted backup transport/scheduling, centralized log collection, and full bare-metal/cloud host-loss recovery).

---

## 1. Scope, Architecture, and Operational Boundaries

### 1.1 Hard Operational Constraints

- **Single Backend Replica & Single Uvicorn Worker Only**:
  - [docker-compose.prod.yml](../../docker-compose.prod.yml) pins `backend` (`nexa-prod-backend`) with `deploy.replicas: 1`.
  - [backend.Dockerfile](../../infrastructure/docker/backend.Dockerfile) pins Uvicorn CLI flags `--workers 1 --timeout-graceful-shutdown 10 --no-access-log --no-server-header --no-proxy-headers`.
  - Do **not** scale `backend` horizontally or raise worker count. `InMemoryRateLimiter`, `ActiveTurnGuard` (active SSE/turn cancellation), `BackgroundTaskManager`, and `OperationalMetrics` are strictly in-process.
- **External TLS Reverse Proxy Required**:
  - Only `frontend` (`nexa-prod-frontend`) publishes a host port (`127.0.0.1:${FRONTEND_PORT:-3000}:3000`).
  - Place an external TLS-terminating reverse proxy (see the reference Nginx config in [nexa-ai.conf](../../infrastructure/nginx/nexa-ai.conf), or Caddy/Traefik/ALB) in front of `127.0.0.1:3000`. Production backend startup enforces `https://` in `NEXA_CORS_ORIGINS` and `NEXA_SECURITY_HSTS_ENABLED=true`.
- **Migrations Are Explicit, Never Automatic**:
  - The `backend` web container does **not** run Alembic on boot. Schema upgrades run explicitly via the one-shot `migrate` service (`--profile migrate`).
- **Architecture Cross-References** (authoritative design references — not duplicated here):
  - System overview & module isolation: [Architecture Overview](../architecture/overview.md)
  - Auth, JWT/refresh rotation, CSRF, rate limiting, and audit privacy: [Security Architecture](../architecture/security.md)
  - SQLAlchemy 2.0 ORM conventions: [ORM & Database Architecture](../architecture/database-orm.md)
  - Alembic authoring & review checklist: [Alembic Migration Guide](../architecture/migrations.md)
  - Lifecycle, events, and background task semantics: [Communication Architecture](../architecture/communication.md)

### 1.2 Container Topology & Network Isolation

| Service | Container / Image | Host Ports | Networks Attached | Hardening Controls | Stop Grace |
|---|---|---|---|---|---|
| `postgres` | `nexa-prod-postgres` (`postgres:16-alpine`) | **None** | `database` (`internal: true`, `172.28.20.0/24`) | `init: true`, `read_only: true`, `tmpfs` (`/tmp`, `/var/run/postgresql`), `cap_drop: ALL` (+ entrypoint `cap_add`), `no-new-privileges`, `512m` RAM | `30s` |
| `migrate` | One-shot (`nexa-ai-backend:prod`, profile `migrate`) | **None** | `database` (`172.28.20.0/24`) | `init: true`, `read_only: true`, `tmpfs` (`/tmp`), `cap_drop: ALL`, `no-new-privileges`, `nexa` (`10001`), `256m` RAM | Docker default |
| `backend` | `nexa-prod-backend` (`nexa-ai-backend:prod`, `replicas: 1`) | **None** (`expose: 8000` only) | `frontend_app` (`172.28.10.0/24`), `database` (`172.28.20.0/24`), `egress` (`172.28.30.0/24`) | `init: true`, `read_only: true`, `tmpfs` (`/tmp`), `cap_drop: ALL`, `no-new-privileges`, `nexa` (`10001`), `512m` RAM | `75s` |
| `frontend` | `nexa-prod-frontend` (`nexa-ai-frontend:prod`, Next.js standalone) | `127.0.0.1:${FRONTEND_PORT:-3000}:3000` | `frontend_app` (`172.28.10.0/24`) | `init: true`, `read_only: true`, `tmpfs` (`/tmp`, `/app/.next/cache` uid/gid `10001`), `cap_drop: ALL`, `no-new-privileges`, `nexa` (`10001`), `512m` RAM | `20s` |
| `qdrant` (opt-in) | `nexa-prod-qdrant` (`nexa-ai-qdrant:prod`, profile `vector`) | **None** | `database` (`172.28.20.0/24`) | `init: true`, `read_only: true`, `tmpfs` (`/tmp`, `/qdrant/snapshots` uid/gid `10001`), `cap_drop: ALL`, `no-new-privileges`, `nexa` (`10001`), `512m` RAM, `QDRANT__SERVICE__API_KEY` | `20s` |

Persistent named volumes (distinct from local dev volumes in [docker-compose.yml](../../docker-compose.yml)):
- `nexa_prod_postgres_data` -> `/var/lib/postgresql/data`
- `nexa_prod_qdrant_data` -> `/qdrant/storage` (created only when `--profile vector` is used)

---

## 2. Pre-Deployment Checklist and Environment Configuration

### 2.1 Create the Untracked Production Environment File

Copy [.env.production.example](../../.env.production.example) to an untracked runtime file (for example `.env.production`, already ignored by [.gitignore](../../.gitignore)) and restrict host file permissions (`chmod 600 .env.production` on Linux; restricted ACL on Windows). Never commit `.env.production` or bake secrets into Docker images.

**Linux / macOS:**

```bash
cp .env.production.example .env.production
chmod 600 .env.production
```

**Windows PowerShell:**

```powershell
# Restrict permissions on .env.production before adding real secrets: remove inherited
# ACEs and grant Full Control only to the current operator, Administrators (S-1-5-32-544),
# and SYSTEM (S-1-5-18).
Copy-Item .env.production.example .env.production
$operator = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
icacls .env.production /inheritance:r /grant:r "${operator}:F" "*S-1-5-32-544:F" "*S-1-5-18:F"
if ($LASTEXITCODE -ne 0) { throw "icacls .env.production restriction failed" }

# Verify inherited ACEs are removed and only the expected principals appear
icacls .env.production
```

### 2.2 Generate Strong Secrets

Generate unique cryptographically random values for `NEXA_SECRET_KEY` and `POSTGRES_PASSWORD`:

```bash
# Linux / macOS (`python` on Windows): run twice for NEXA_SECRET_KEY and POSTGRES_PASSWORD
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

### 2.3 Mandatory Production Settings Verified at Startup

When `NEXA_ENV=production`, `validate_runtime_security()` in [security/config.py](../../backend/src/nexa_ai/security/config.py) and [secrets.py](../../backend/src/nexa_ai/security/secrets.py) aborts backend startup (`ConfigurationError`) unless **all** of the following hold:

| Variable | Production Requirement |
|---|---|
| `POSTGRES_PASSWORD`, `NEXA_SECRET_KEY`, `NEXA_DATABASE_URL`, `NEXA_CORS_ORIGINS` | Required by `docker-compose.prod.yml` (`:?` guards fail Compose immediately if unset or empty). |
| `NEXA_SECRET_KEY` | At least 32 chars, >= 10 unique chars, Shannon entropy >= 3.0 bits/char, no repetitive patterns, no >= 8-char ASCII sequences, and no placeholder/default words (`change_me`, `example`, `password`, etc.). |
| `NEXA_DATABASE_URL` | Valid PostgreSQL SQLAlchemy URL pointing to `postgres:5432` (for example `postgresql+psycopg://nexa:<url-encoded-password>@postgres:5432/nexa_ai`). SQLite is rejected. URL-encode special characters in passwords. |
| `NEXA_ALLOWED_HOSTS` | Must not be empty or `*`. Default `backend,127.0.0.1` allows internal Next.js BFF calls (`Host: backend:8000`) and the container healthcheck (`Host: 127.0.0.1:8000`). Add external hostnames only if traffic bypasses Next.js. |
| `NEXA_CORS_ORIGINS` | Comma-separated browser origins; wildcard `*` is forbidden and **every** entry must begin with `https://`. |
| `NEXA_SECURITY_HSTS_ENABLED` | Must be `true` when `NEXA_ENV=production`. Browser-facing HSTS is emitted by Next.js middleware (`NEXA_FRONTEND_HSTS_ENABLED=true`, `NEXA_FRONTEND_TRUST_PROXY_PROTO=true`), while `NEXA_SECURITY_HSTS_ENABLED=true` satisfies backend startup enforcement. |
| `NEXA_INFERENCE_PROVIDER` | Must be `none` or `gemini` (`mock` is forbidden). If `gemini`, `NEXA_GEMINI_API_KEY` must be non-empty/non-placeholder and `NEXA_GEMINI_BASE_URL` must use `https://`. (`NEXA_EMBEDDING_PROVIDER=mock` is similarly forbidden; `gemini` requires valid Gemini config.) |
| `NEXA_QDRANT_URL` / `NEXA_QDRANT_API_KEY` | When `NEXA_QDRANT_URL` is configured in staging/production, it must be a clean HTTP/HTTPS URL with no embedded credentials, query strings, or fragments; remote non-local hosts require `https://` in production (`localhost`, `127.0.0.1`, `::1`, `qdrant` internal DNS excepted); and `NEXA_QDRANT_API_KEY` must be a non-placeholder high-entropy secret (>= 32 chars). |
| `NEXA_RATE_LIMIT_ENABLED` / `NEXA_DOCS_ENABLED` | `NEXA_RATE_LIMIT_ENABLED` must be `true` and OpenAPI docs (`NEXA_DOCS_ENABLED`) must remain disabled (`false` / default in production). |
| `WEB_CONCURRENCY` | If set in staging/production, must equal `1` (single-worker invariant: rate limits, concurrency caps, and lifespan worker state are process-local). |
| Timeout cross-checks | `NEXA_DB_LOCK_TIMEOUT_MS <= NEXA_DB_STATEMENT_TIMEOUT_MS <= NEXA_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS`; `NEXA_DB_MIGRATION_LOCK_TIMEOUT_MS <= NEXA_DB_MIGRATION_STATEMENT_TIMEOUT_MS`; `NEXA_DB_HEALTH_CHECK_TIMEOUT_SECONDS <= NEXA_DB_POOL_TIMEOUT`; computed `max_lifespan_shutdown_budget_seconds <= 60.0`. |

### 2.4 Reverse Proxy & BFF IP Forwarding Modes

`frontend` proxies browser `/api/v1/*` calls to `http://backend:8000` over the `frontend_app` bridge (`172.28.10.0/24`). Because Uvicorn runs with `--no-proxy-headers`, FastAPI always sees `frontend`'s container IP inside `172.28.10.0/24` as the TCP peer and evaluates `X-Forwarded-For` via `resolve_client_ip()` ([rate_limit.py](../../backend/src/nexa_ai/security/rate_limit.py)):

1. **Behind an outer TLS reverse proxy that overwrites `X-Forwarded-For` from the real browser socket (recommended)**:
   - On `frontend`: set `NEXA_PROXY_TRUST_INCOMING_FORWARDED_FOR=true` and `NEXA_FRONTEND_TRUST_PROXY_PROTO=true`.
   - On `backend`: set `NEXA_SECURITY_TRUSTED_PROXIES=172.28.10.0/24` (plus any additional trusted proxy CIDRs if present in `X-Forwarded-For`) and `NEXA_SECURITY_TRUST_PROXY_PROTO=true`.
   - FastAPI strips trusted proxy hops right-to-left and applies rate limits per real client IP.
2. **Without a sanitized `X-Forwarded-For` chain (Shared-BFF fallback)**:
   - Keep `NEXA_PROXY_TRUST_INCOMING_FORWARDED_FOR=false` (Next.js strips incoming `X-Forwarded-For`), leave `NEXA_SECURITY_TRUSTED_PROXIES=` empty, and keep `NEXA_SECURITY_SHARED_BFF_PROXIES=172.28.10.0/24`.
   - FastAPI classifies traffic from `172.28.10.0/24` under aggregate shared-BFF IP limits (`NEXA_RATE_LIMIT_SHARED_BFF_*`) while enforcing strict per-account and per-refresh-family limits.

### 2.5 Self-Hosted Qdrant Security, Secrets & TLS Boundary (`--profile vector`)

When semantic indexing is enabled in production with self-hosted Docker Qdrant:

- **Shared Secret Contract**: Generate a high-entropy `NEXA_QDRANT_API_KEY` (`python3 -c "import secrets; print(secrets.token_urlsafe(48))"`) in `.env.production` (or external secret manager). [docker-compose.prod.yml](../../docker-compose.prod.yml) injects that identical secret into both `qdrant` (`QDRANT__SERVICE__API_KEY`) and `backend` (`NEXA_QDRANT_API_KEY`), and fails Compose startup immediately if `--profile vector` is used without it.
- **Unauthenticated Startup Prevention**: `backend` (`validate_runtime_security()`) aborts startup in `staging`/`production` unless `NEXA_QDRANT_API_KEY` is non-empty, free of placeholder markers, and passes entropy/length (>= 32 chars) checks, and rejects URLs containing embedded userinfo/query parameters.
- **Network & TLS Boundary**:
  - Within single-node Compose (`NEXA_QDRANT_URL=http://qdrant:6333`), `nexa-prod-qdrant` publishes **no** host ports (`6333`/`6334` stay closed to the host and public internet) and attaches exclusively to the `internal: true` `database` Docker bridge (`172.28.20.0/24`). Qdrant internal container TLS is intentionally omitted across that private internal bridge while public browser/client TLS is terminated at the outer reverse proxy boundary.
  - **Remote Qdrant Rule**: Any non-local Qdrant endpoint (`NEXA_QDRANT_URL` targeting a host outside `{localhost, 127.0.0.1, ::1, qdrant}`) **must** use `https://` in `production`; plain HTTP with an API key outside the private Docker network is rejected at startup.
- **Least-Privilege Runtime**: `infrastructure/docker/qdrant.Dockerfile` runs Qdrant v1.13.4 as non-root `nexa` (`10001:10001`) with `read_only: true`, `cap_drop: ALL`, `no-new-privileges: true`, writable `tmpfs` only on `/tmp` (`QDRANT_INIT_FILE_PATH=/tmp/.qdrant-initialized`) and `/qdrant/snapshots`, and persistent named volume `nexa_prod_qdrant_data:/qdrant/storage`. If upgrading an older root-owned `nexa_prod_qdrant_data` volume, adjust ownership once (`docker compose -f docker-compose.prod.yml --env-file .env.production --profile vector run --rm --user root qdrant chown -R 10001:10001 /qdrant/storage`).

---

## 3. Initial Production Deployment

All commands below assume `.env.production` is in the repository root. On memory-constrained Docker hosts (~3.77 GiB Docker RAM), build the backend and frontend images **sequentially**, not in parallel.

### Step 1: Validate the Resolved Compose Configuration

```bash
docker compose -f docker-compose.prod.yml --env-file .env.production config --quiet
```

*(Linux/bash and Windows PowerShell use the same `docker compose` CLI syntax unless explicitly split below.)*

### Step 2: Build Production Images Sequentially

```bash
docker compose -f docker-compose.prod.yml --env-file .env.production build backend
docker compose -f docker-compose.prod.yml --env-file .env.production build frontend
```

### Step 3: Start PostgreSQL and Wait for Health

```bash
docker compose -f docker-compose.prod.yml --env-file .env.production up -d postgres
docker compose -f docker-compose.prod.yml --env-file .env.production ps postgres
```

Wait until `postgres` reports `(healthy)` before running migrations.

### Step 4: Run Explicit Alembic Migrations

```bash
docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate
```

Verify the database is at head with zero schema drift:

```bash
docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate alembic -c /app/alembic.ini current
docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate alembic -c /app/alembic.ini check
```

### Step 5: Start Application Services (and Optional Qdrant)

Start `backend` and `frontend` (`--no-build` reuses the already-built images):

```bash
docker compose -f docker-compose.prod.yml --env-file .env.production up -d --no-build backend frontend
```

If using the optional Qdrant vector service (also set `NEXA_QDRANT_URL=http://qdrant:6333`, `NEXA_QDRANT_API_KEY`, and `NEXA_EMBEDDING_PROVIDER=gemini` with `NEXA_EMBEDDING_DIMENSIONS=768` in `.env.production` before starting `backend`):

```bash
docker compose -f docker-compose.prod.yml --env-file .env.production build qdrant
docker compose -f docker-compose.prod.yml --env-file .env.production --profile vector up -d --no-build qdrant
```

### Step 6: Post-Deployment Verification

1. Confirm all core services are `(healthy)` and only `frontend` publishes `127.0.0.1:<FRONTEND_PORT>->3000/tcp`:

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production ps
   ```

2. Verify frontend SSR and BFF-to-backend-to-PostgreSQL readiness locally on the host (use your configured `FRONTEND_PORT`, default `3000`):

   **Linux / macOS:**

   ```bash
   curl -fsS http://127.0.0.1:3000/ >/dev/null && echo "frontend ok"
   curl -fsS http://127.0.0.1:3000/api/v1/health/ready
   ```

   **Windows PowerShell:**

   ```powershell
   (Invoke-WebRequest -Uri "http://127.0.0.1:3000/" -UseBasicParsing).StatusCode
   (Invoke-WebRequest -Uri "http://127.0.0.1:3000/api/v1/health/ready" -UseBasicParsing).Content
   ```

3. Verify external HTTPS routing, HSTS headers, and Secure cookie delivery through your external reverse proxy (`https://<your-domain>/api/v1/health/ready`). *(Untested locally — requires production TLS proxy.)*

---

## 4. Updates, Upgrades, and Rollbacks

### 4.1 Safe Release & Upgrade Sequence

1. **Take a verified PostgreSQL backup first** (Section 8) whenever updating schema or application images.
2. Pull/checkout the target release revision and rebuild images sequentially:

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production build backend
   docker compose -f docker-compose.prod.yml --env-file .env.production build frontend
   ```

3. **If the release contains new Alembic migrations**, review [the Alembic guide](../architecture/migrations.md#3-mandatory-migration-review-checklist) and preview the SQL dry-run before applying:

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate alembic -c /app/alembic.ini upgrade head --sql
   docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate
   ```

   For breaking schema changes (column drops, incompatible constraints), stop `backend` before running `migrate`:

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production stop backend
   docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate
   ```

4. Recreate `backend` cleanly (so graceful `SIGTERM` drains active turns and disposes the DB pool before the new container starts), then recreate `frontend`:

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production up -d --no-build --force-recreate backend frontend
   ```

5. Confirm `(healthy)` status in `docker compose ... ps` and verify `/api/v1/health/ready`.

### 4.2 Rollback Procedures

- **Code-only rollback (no schema change):** Checkout the prior Git commit, rebuild `backend` and `frontend` sequentially, and run `up -d --no-build --force-recreate backend frontend`.
- **Schema rollback:**
  - Never run `alembic downgrade` against production data without first assessing whether the downgrade executes destructive DDL (`drop_table`, `drop_column`).
  - If the migration is non-destructive and verified safe, stop `backend`, run:

    ```bash
    docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate alembic -c /app/alembic.ini downgrade -1
    ```

    then deploy the previous code images.
  - If data loss occurred or the migration is non-reversible, restore from the pre-upgrade `pg_dump` backup (Section 8.3) rather than downgrading a mutated schema.

---

## 5. Day-2 Service Operations and Graceful Shutdown

### 5.1 Routine Service Controls

```bash
# Start core stack (using existing built images)
docker compose -f docker-compose.prod.yml --env-file .env.production up -d --no-build backend frontend

# Gracefully stop backend only (waits up to stop_grace_period: 75s)
docker compose -f docker-compose.prod.yml --env-file .env.production stop backend

# Gracefully stop all running services (include --profile vector if Qdrant is running)
docker compose -f docker-compose.prod.yml --env-file .env.production --profile vector down
```

*(Never pass `-v` to `down` in production — `down -v` permanently deletes the `nexa_prod_postgres_data` and `nexa_prod_qdrant_data` volumes.)*

### 5.2 Graceful Shutdown Mechanics & Timing (`stop_grace_period: 75s`)

In Uvicorn (`uvicorn/server.py`), HTTP request/SSE task draining and ASGI lifespan shutdown run **sequentially**:

| Shutdown Stage | Default Timing | Max Validated Production Timing | Governing Configuration |
|---|---|---|---|
| 1. Signal detection & socket close | `~0.2–1.0s` | `~1.0s` | Uvicorn `main_loop` + connection close (`tini` forwards `SIGTERM` cleanly) |
| 2. Uvicorn HTTP/SSE connection & task drain | Up to `10.0s` | `10.0s` | `--timeout-graceful-shutdown 10` in [backend.Dockerfile](../../infrastructure/docker/backend.Dockerfile) |
| 3. `ApplicationLifecycle.shutdown()` (Phase 2.5c-1) | `21.5s` (`4.5s` active turns + `10.0s` background tasks + `4.0s` provider cleanup + `3.0s` DB quiescence/disposal) | `60.0s` (`max_lifespan_shutdown_budget_seconds` ceiling enforced by [security/config.py](../../backend/src/nexa_ai/security/config.py)) | `NEXA_ACTIVE_TURN_SHUTDOWN_TIMEOUT_SECONDS`, `NEXA_TASK_SHUTDOWN_TIMEOUT_SECONDS`, `NEXA_PROVIDER_SHUTDOWN_TIMEOUT_SECONDS`, `NEXA_DB_HEALTH_CHECK_TIMEOUT_SECONDS` |
| **Total backend worst-case shutdown** | **`~32.5s`** | **`~71.0s`** (+ `4s` exit margin) | `stop_grace_period: 75s` in [docker-compose.prod.yml](../../docker-compose.prod.yml) |

Other services set `stop_grace_period: 20s` (`frontend`, `qdrant`) and `stop_grace_period: 30s` (`postgres`).

### 5.3 Interpreting Backend Exit Codes and Shutdown Logs

Check exit code and trailing logs after stopping or restarting `backend`:

```bash
docker inspect nexa-prod-backend --format "State={{.State.Status}} ExitCode={{.State.ExitCode}} OOMKilled={{.State.OOMKilled}}"
docker compose -f docker-compose.prod.yml --env-file .env.production logs --tail=50 backend
```

- **Exit code `143` (with `"Application shutdown complete."` in logs):** Normal clean `SIGTERM` shutdown. Uvicorn finishes `ApplicationLifecycle.shutdown()`, logs `"Finished server process"`, and re-raises captured `SIGTERM` (`128 + 15 = 143`) under `tini` (`init: true`).
- **Exit code `137`:** Forced `SIGKILL` (either Docker killed the container after `stop_grace_period: 75s`, or `OOMKilled=true`). Check `OOMKilled`, active turn/background task timeouts, or DB lock stalls.
- **Exit code `0`:** Uvicorn can also exit `0` **even when `ApplicationLifecycle.shutdown()` failed** (Uvicorn logs `ERROR: "Application shutdown failed. Exiting."`). Always alert on structured `CRITICAL` / `ERROR` shutdown logs rather than relying on exit code alone.

---

## 6. Monitoring, Health, Diagnostics, and Logging

### 6.1 Health & Readiness Endpoints

| Endpoint | Auth | HTTP Status | Purpose |
|---|---|---|---|
| `GET /api/v1/health/live` | Public | Always `200` | Zero-dependency process liveness probe (`status: "alive"` without DB or Qdrant I/O). |
| `GET /api/v1/health` | Public | Always `200` | Component health report (`status: "ok" \| "degraded"`, live PostgreSQL probe bounded by `NEXA_DB_HEALTH_CHECK_TIMEOUT_SECONDS`, live Qdrant `/readyz` probe when `NEXA_QDRANT_URL` is configured, else `"not_configured"`). |
| `GET /api/v1/health/ready` | Public | `200` (`ready`) or `503` (`not_ready`) | Used by `backend` Docker `HEALTHCHECK` (`timeout=5s` urllib probe inside `--timeout=8s`). Returns `503` if PostgreSQL `SELECT 1` fails or times out. |
| `GET /api/v1/system/modules` | Public | `200` | Inventory of all 19 architectural modules (`active` vs `scaffolded`). |
| `GET /api/v1/system/diagnostics` | Admin Bearer JWT (`require_admin`) | `200`, `401`, `403`, or `503` | Non-blocking aggregate diagnostics ([diagnostics.py](../../backend/src/nexa_ai/monitoring/diagnostics.py)): lifecycle state, DB probe + SQLAlchemy pool counts (`checked_in`, `checked_out`, `overflow`), `BackgroundTaskManager` counts + sanitized error types, `ActiveTurnGuard` counts, rate-limiter capacity, aggregate `auth_sessions` counts, inference provider metadata, `OperationalMetricsSnapshot` (including `http_latency_p50_ms` / `http_latency_p95_ms`), and deterministic `alerts` (`database_unhealthy`, `lifecycle_degraded`, `background_task_failures`, `semantic_outbox_dead_letter`, `rate_limiter_pressure`, `http_latency_p95_high`). |

*Note:* The `frontend` container `HEALTHCHECK` probes `http://127.0.0.1:3000/` with `AbortSignal.timeout(3000)` (`--timeout=5s`), intentionally decoupled from `backend` and PostgreSQL so a temporary database hiccup does not mark `frontend` unhealthy.

### 6.2 Inspecting Admin Diagnostics

Obtain a short-lived admin JWT from `POST /api/v1/auth/login` (avoid pasting raw tokens into shell history or logs):

```bash
# Example querying through the local loopback frontend BFF
curl -fsS -H "Authorization: Bearer <ADMIN_ACCESS_TOKEN>" \
  http://127.0.0.1:3000/api/v1/system/diagnostics
```

### 6.3 Logging Behavior, External Log Shipping & Alert Conditions

- Backend logs emit single-line JSON on `stdout` (`NEXA_LOG_FORMAT=json`) scrubbed by `SecretRedactionFilter`; structured `extra` metadata keys (`audit_action`, `audit_reason`, `active_sessions`, etc.) are nested under `"context": { ... }` (`JsonLogFormatter` in [logging.py](../../backend/src/nexa_ai/core/logging.py)).
- View live container logs:

  ```bash
  docker compose -f docker-compose.prod.yml --env-file .env.production logs -f --tail=100 backend frontend
  ```

- **Durability Boundaries**:
  - `OperationalMetrics` counters reset whenever `backend` restarts.
  - Security audit events (`logger: "nexa_ai.security.audit"`) are **in-process, log-backed** records written to `stdout` — there is no database audit table or built-in SIEM. Production deployments must configure Docker/host log shipping (e.g., `journald`, Fluent Bit, Vector, or cloud log agent) with restricted access and retention.
- **Alertable High-Severity Log Messages**:
  - `"Database disposal deferred: active work did not settle within shutdown waiting budget"` (`CRITICAL`) — Active DB session, checked-out connection, unresponsive background task, or persisting turn blocked clean pool disposal during shutdown.
  - `"Application shutdown failed. Exiting."` (`ERROR`, `uvicorn.error`) — Shutdown hook or lifecycle cleanup threw during shutdown.
  - `audit_action: "auth.refresh_reuse_detected"` (`ERROR`, `nexa_ai.security.audit`) — Refresh-token replay detected; entire session family was revoked.
  - `audit_reason: "rate_limiter_saturated"` (`WARNING`, `nexa_ai.security.audit`) — In-memory `RateLimiter` hit `NEXA_RATE_LIMIT_MAX_KEYS` or `NEXA_RATE_LIMIT_MAX_TOTAL_ENTRIES` and is failing closed with `429`.
  - `"Background tasks did not terminate within shutdown cancellation timeout"` or `"Lifecycle shutdown hook did not terminate after cancellation"` (`ERROR`) — Hung background task or provider cleanup.
- **Known Observation (`uvicorn.access` log propagation)**:
  - Even with `--no-access-log` in [backend.Dockerfile](../../infrastructure/docker/backend.Dockerfile), `attach_filters_to_uvicorn_loggers()` in [logging.py](../../backend/src/nexa_ai/core/logging.py) sets `propagate = True` when a Uvicorn logger has empty handlers (`--no-access-log` clears `uvicorn.access` handlers and sets `propagate = False`). As a result, `uvicorn.access` records still emit to root `stdout` alongside `nexa_ai.api.access` normalized access logs. Treat `nexa_ai.api.access` (`path` normalized via `normalize_logged_path()`) as authoritative for route analytics.

---

## 7. Secret Rotation Procedures

| Secret | User Impact on Rotation | Requires DB Change? |
|---|---|---|
| `NEXA_SECRET_KEY` | **Immediate logout for all users**: the same single key signs HS256 JWTs and hashes refresh tokens (`HMAC-SHA256`) in [tokens.py](../../backend/src/nexa_ai/security/tokens.py); no dual-key keyring exists. | No (`auth_sessions` hashes fail cleanly until re-login; prune cleans expired rows naturally) |
| `POSTGRES_PASSWORD` + `NEXA_DATABASE_URL` | Brief maintenance window while updating DB password and recreating `backend`. | **Yes**: `postgres:16-alpine` ignores `POSTGRES_PASSWORD` once `nexa_prod_postgres_data` already exists (`initdb` only). Must run `ALTER USER`. |
| `NEXA_GEMINI_API_KEY` | Zero session impact; brief `backend` restart (`10s` drain). | No |
| `NEXA_QDRANT_API_KEY` | Brief restart of `qdrant` and `backend` (`--profile vector` only). | No |

### 7.1 Rotating `NEXA_SECRET_KEY` (Planned Maintenance or Compromise Response)

1. Generate a new key (`python3` on Linux/macOS, `python` on Windows): `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
2. Update `NEXA_SECRET_KEY` in `.env.production`.
3. Recreate `backend` cleanly (drains active turns before shutting down):

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production up -d --no-build --force-recreate backend
   ```

4. Verify `nexa-prod-backend` becomes `(healthy)`. All previously issued access tokens and refresh cookies are immediately rejected (`401`); users must sign in again.

### 7.2 Rotating `POSTGRES_PASSWORD` and `NEXA_DATABASE_URL`

1. Generate a new strong DB password (use URL-safe characters or URL-encode special characters in `NEXA_DATABASE_URL`).
2. Open an interactive `psql` session inside the live PostgreSQL container (never echo the password in shell arguments or SQL history):

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production exec postgres \
     sh -c 'set -eu; : "${POSTGRES_USER:?POSTGRES_USER missing}"; : "${POSTGRES_DB:?POSTGRES_DB missing}"; exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
   ```

   At the `psql` prompt, run `\password`, enter and confirm the new password, then exit with `\q`.
3. Update both `POSTGRES_PASSWORD` and `NEXA_DATABASE_URL` in `.env.production`.
4. Recreate `backend` (and `postgres` if you want its container env aligned, though `postgres` already uses the updated DB catalog password):

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production up -d --no-build --force-recreate backend
   ```

5. Confirm `backend` reaches `(healthy)` and `/api/v1/health/ready` returns `200`.

### 7.3 Rotating `NEXA_GEMINI_API_KEY` / `NEXA_QDRANT_API_KEY`

1. Generate a new high-entropy secret (`python3 -c "import secrets; print(secrets.token_urlsafe(48))"`) and update `NEXA_GEMINI_API_KEY` or `NEXA_QDRANT_API_KEY` in `.env.production` (never log or print the key).
2. Recreate affected service(s):

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production up -d --no-build --force-recreate backend
   # If rotating Qdrant key as well (recreates both qdrant and backend cleanly from the same secret):
   docker compose -f docker-compose.prod.yml --env-file .env.production --profile vector up -d --no-build --force-recreate qdrant backend
   ```

3. Verify `/api/v1/health` reports Qdrant `healthy` and semantic queries return `semantic_available: true` (a brief window of `401`/`semantic_index_auth_error` occurs only while the two containers swap keys). For zero-window `NEXA_GEMINI_API_KEY` rotation, verify healthchecks recover before revoking the old key at the provider console.

---

## 8. PostgreSQL Backup and Restoration

### 8.1 Binary Safety, Confidentiality & Verification Scope Warning

- `postgres:16-alpine` runs with `read_only: true` and a small `/tmp` `tmpfs` (`64m`), so dumps **must stream to the host** over `docker compose ... exec -T postgres` rather than being written inside the container.
- **Unencrypted Dump Warning & Off-Host Encryption Requirement**: `pg_dump -Fc` compresses the archive by default but **does not encrypt** the backup. Dump files contain sensitive `users`, `auth_credentials`, `auth_sessions` HMAC hashes, `conversations`, and `messages` data in recoverable form. Restrict backup directory and file permissions on the host to the intended operator (and authorized administrators on Windows), and **always encrypt the dump archive (for example with `age`, `gpg`, or client-side KMS encryption) before transferring or storing it in off-host storage**. SHA-256 checksums verify **file integrity** only and provide **no confidentiality**.
- **CRITICAL Windows PowerShell Warning**: Never use PowerShell's `>`, `Out-File`, `Set-Content`, or `Get-Content |` pipelines on custom-format `pg_dump -Fc` files. Windows PowerShell text redirection and pipelines transcode bytes/line-endings as text and **silently corrupt binary PostgreSQL dumps**. On Windows, always execute binary redirection through **`cmd /c "..."`**.
- **Tested vs. Untested Boundary**:
  - **Implemented & locally tested & verified**: Automated encrypted backup and restore scripts ([`backup_postgres.ps1`](../../infrastructure/scripts/backup_postgres.ps1), [`restore_postgres.ps1`](../../infrastructure/scripts/restore_postgres.ps1), [`backup_qdrant.ps1`](../../infrastructure/scripts/backup_qdrant.ps1), plus Linux bash parity [`backup_postgres.sh`](../../infrastructure/scripts/backup_postgres.sh), [`restore_postgres.sh`](../../infrastructure/scripts/restore_postgres.sh), and [`backup_qdrant.sh`](../../infrastructure/scripts/backup_qdrant.sh) validated with `bash -n`) running AES-256-CBC PBKDF2 (`600,000` iterations) encryption, mandatory `.sha256` + `.enc.sha256` integrity digests, `pg_restore --list` validation, 14-day local retention pruning, simulated total volume loss, full `pg_restore`, post-restore Alembic `current` verification, backend API health, Qdrant snapshot backup/restore, and authoritative PostgreSQL reindex recovery. Linux `.sh` host execution should be verified directly on the target Linux host during initial provisioning.
  - **External operator tasks (not runnable inside repository)**: Host cron / systemd timer / Windows Task Scheduler registration, off-host encrypted backup upload (`s3`, `rclone`, or external vault), and WAL archiving / point-in-time recovery (PITR).
  - **Host/Volume Loss Warning**: A backup file saved only on the same Docker host does **not** protect against host disk failure, ransomware, or accidental host deletion. Operators must encrypt and copy backups to independent off-host storage.

#### Automated Encrypted Backup Execution

- **Linux (`cron` / systemd timer example):**
  ```bash
  # Daily 02:00 UTC encrypted PostgreSQL & Qdrant backup (supply NEXA_BACKUP_ENCRYPTION_KEY via root-only env file)
  0 2 * * * . /etc/nexa-ai/backup.env && /opt/nexa-ai/infrastructure/scripts/backup_postgres.sh --backup-dir /var/backups/nexa-ai --retention-days 14 && /opt/nexa-ai/infrastructure/scripts/backup_qdrant.sh --network nexa-ai_database --backup-dir /var/backups/nexa-ai/qdrant --retention-days 14
  ```
- **Windows (`cmd /c` binary-safe PowerShell wrappers):**
  ```powershell
  .\infrastructure\scripts\backup_postgres.ps1 -BackupDir C:\backups\nexa-ai -RetentionDays 14
  .\infrastructure\scripts\restore_postgres.ps1 -EncryptedDumpPath C:\backups\nexa-ai\nexa_ai_<ts>.dump.enc -RestartBackend
  .\infrastructure\scripts\backup_qdrant.ps1 -ComposeNetwork <project>_database -BackupDir C:\backups\nexa-ai\qdrant
  ```

### 8.2 Creating and Verifying a Custom-Format Backup (`pg_dump -Fc`)

Set a timestamped filename (never store backups inside the Git working tree), restrict host directory permissions **before** writing sensitive dump data, and stream a binary custom-format dump (`pg_dump` 16.x bundled in `postgres:16-alpine`):

**Linux / macOS (`bash`/`sh`):**

```bash
umask 077
BACKUP_DIR="/var/backups/nexa-ai"
mkdir -p -m 700 "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
DUMP_FILE="$BACKUP_DIR/nexa_ai_$(date -u +%Y%m%dT%H%M%SZ).dump"

docker compose -f docker-compose.prod.yml --env-file .env.production \
  exec -T postgres sh -c 'set -eu; : "${POSTGRES_USER:?POSTGRES_USER missing}"; : "${POSTGRES_DB:?POSTGRES_DB missing}"; exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$DUMP_FILE"

if command -v sha256sum >/dev/null 2>&1; then
  sha256sum "$DUMP_FILE" > "${DUMP_FILE}.sha256"
else
  shasum -a 256 "$DUMP_FILE" > "${DUMP_FILE}.sha256"
fi
chmod 600 "$DUMP_FILE" "${DUMP_FILE}.sha256"

# Verify restrictive ownership/permissions (expect drwx------ and -rw-------)
ls -ld "$BACKUP_DIR" "$DUMP_FILE" "${DUMP_FILE}.sha256"

docker compose -f docker-compose.prod.yml --env-file .env.production \
  exec -T postgres pg_restore --list < "$DUMP_FILE" | head -n 30
```

**Windows PowerShell (`cmd /c` binary-safe redirection — backup/restore tested locally):**

```powershell
$backupDir = "C:\backups\nexa-ai"
New-Item -ItemType Directory -Force -Path $backupDir | Out-Null

# Restrict backup directory ACL to the current operator, Administrators (S-1-5-32-544),
# and SYSTEM (S-1-5-18) with object/container inheritance so newly created dump and
# checksum files inherit the restricted permissions automatically.
$operator = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
icacls $backupDir /inheritance:r /grant:r "${operator}:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F"
if ($LASTEXITCODE -ne 0) { throw "icacls directory restriction failed" }

$ts = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$dumpFile = "$backupDir\nexa_ai_$ts.dump"

$pgUser = (docker compose -f docker-compose.prod.yml --env-file .env.production exec -T postgres printenv POSTGRES_USER).Trim()
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($pgUser)) { throw "Failed to resolve POSTGRES_USER from postgres container" }
$pgDb = (docker compose -f docker-compose.prod.yml --env-file .env.production exec -T postgres printenv POSTGRES_DB).Trim()
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($pgDb)) { throw "Failed to resolve POSTGRES_DB from postgres container" }

cmd /c "docker compose -f docker-compose.prod.yml --env-file .env.production exec -T postgres pg_dump -U $pgUser -d $pgDb -Fc > `"$dumpFile`""
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed" }

(Get-FileHash $dumpFile -Algorithm SHA256).Hash | Set-Content "$dumpFile.sha256"

# Inspect resulting directory and file ACLs before off-host encryption/transfer
icacls $backupDir
icacls $dumpFile
icacls "$dumpFile.sha256"

cmd /c "docker compose -f docker-compose.prod.yml --env-file .env.production exec -T postgres pg_restore --list < `"$dumpFile`""
if ($LASTEXITCODE -ne 0) { throw "pg_restore --list verification failed" }
```

Confirm:
1. Backup directory and files are restricted (`drwx------` / `-rw-------` on Linux; only intended operator, `Administrators`, and `SYSTEM` in `icacls` on Windows).
2. Dump file size is non-zero and `sha256` checksum is recorded (integrity only, not encryption).
3. `pg_restore --list` exits `0` and lists schema/table/data TOC entries (`users`, `auth_credentials`, `auth_sessions`, `conversations`, `messages`, `alembic_version`).
4. Encrypt the `.dump` archive before transferring it (along with its checksum) to off-host storage, and protect or shred any unencrypted local staging copy according to retention policy.

### 8.3 Restoring From Backup (`pg_restore`)

> **Before restoring into a live stack**: Always verify the backup checksum and `pg_restore --list` first, and stop `backend` so zero active pool connections or locks block DDL cleanup.

1. Verify checksum and archive TOC before stopping services:
   - Linux: `sha256sum -c "${DUMP_FILE}.sha256"`
   - macOS: `shasum -a 256 -c "${DUMP_FILE}.sha256"`
   - Windows: `(Get-FileHash $dumpFile -Algorithm SHA256).Hash -eq (Get-Content "$dumpFile.sha256").Split()[0]`
2. Stop `backend` cleanly (leaving `postgres` healthy):

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production stop backend
   ```

3. Stream restore into PostgreSQL (`--clean --if-exists --no-owner --no-privileges --exit-on-error`):

   **Linux / macOS (`bash`/`sh`):**

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production \
     exec -T postgres sh -c 'set -eu; : "${POSTGRES_USER:?POSTGRES_USER missing}"; : "${POSTGRES_DB:?POSTGRES_DB missing}"; exec pg_restore --clean --if-exists --no-owner --no-privileges --exit-on-error -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < "$DUMP_FILE"
   ```

   **Windows PowerShell (`cmd /c` binary-safe input — tested locally):**

   ```powershell
   $pgUser = (docker compose -f docker-compose.prod.yml --env-file .env.production exec -T postgres printenv POSTGRES_USER).Trim()
   if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($pgUser)) { throw "Failed to resolve POSTGRES_USER from postgres container" }
   $pgDb = (docker compose -f docker-compose.prod.yml --env-file .env.production exec -T postgres printenv POSTGRES_DB).Trim()
   if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($pgDb)) { throw "Failed to resolve POSTGRES_DB from postgres container" }
   cmd /c "docker compose -f docker-compose.prod.yml --env-file .env.production exec -T postgres pg_restore --clean --if-exists --no-owner --no-privileges --exit-on-error -U $pgUser -d $pgDb < `"$dumpFile`""
   if ($LASTEXITCODE -ne 0) { throw "pg_restore failed" }
   ```

   *(If restoring an older dump into a schema with newer extra tables that did not exist in the dump, recreate an empty database or run against a fresh volume rather than leaving orphaned newer tables behind.)*

4. Verify schema version and row counts:

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate alembic -c /app/alembic.ini current
   docker compose -f docker-compose.prod.yml --env-file .env.production exec -T postgres \
     sh -c 'set -eu; : "${POSTGRES_USER:?POSTGRES_USER missing}"; : "${POSTGRES_DB:?POSTGRES_DB missing}"; exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT (SELECT count(*) FROM users) AS users, (SELECT count(*) FROM conversations) AS convs, (SELECT count(*) FROM messages) AS msgs;"'
   ```

5. Restart `backend` (and `frontend` if stopped) and verify readiness:

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production up -d --no-build backend frontend
   ```

   Confirm `/api/v1/health/ready` returns HTTP `200` (`"status":"ready"`). *(Note: if the restored `auth_sessions` were created under a different `NEXA_SECRET_KEY`, existing refresh tokens fail HMAC lookup cleanly and users re-authenticate.)*

### 8.3b Encrypting, Retaining, and Decrypting PostgreSQL Backups

Before copying `.dump` archives off-host, encrypt them with a separately stored passphrase/key (`NEXA_BACKUP_ENCRYPTION_KEY`) and enforce retention on both local staging and off-host storage (preferring AEAD tools such as `age` or `gpg` when available; if using `openssl enc`, record and verify an additional checksum over `${DUMP_FILE}.enc` prior to decryption):

```bash
# Encrypt custom-format dump with AES-256-CBC + PBKDF2 (600,000 iterations)
openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt \
  -pass env:NEXA_BACKUP_ENCRYPTION_KEY \
  -in "$DUMP_FILE" -out "${DUMP_FILE}.enc"
chmod 600 "${DUMP_FILE}.enc"
sha256sum "${DUMP_FILE}.enc" > "${DUMP_FILE}.enc.sha256"
chmod 600 "${DUMP_FILE}.enc.sha256"
shred -u "$DUMP_FILE" 2>/dev/null || rm -f "$DUMP_FILE"

# Prune encrypted archives and companion checksums older than 14 days (adjust retention window per policy)
find "$BACKUP_DIR" -maxdepth 1 \( -name 'nexa_ai_*.dump.enc*' -o -name 'nexa_ai_*.dump.sha256' \) -mtime +14 -delete

# Verify ciphertext integrity, decrypt, and verify plaintext dump checksum prior to restore
sha256sum -c "${DUMP_FILE}.enc.sha256"
openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 \
  -pass env:NEXA_BACKUP_ENCRYPTION_KEY \
  -in "${DUMP_FILE}.enc" -out "$DUMP_FILE"
sha256sum -c "${DUMP_FILE}.sha256"
```

### 8.4 Qdrant Vector Index Backup, Recovery & PostgreSQL Authority

- PostgreSQL (`nexa_prod_postgres_data`) is the **sole authoritative store** for knowledge sources, segments, ownership, entities, facts, and rules; Qdrant (`nexa_prod_qdrant_data`) is a derived secondary semantic index.
- **Snapshot or persistent-volume backup (fast recovery without re-embedding)**:
  - *Per-collection REST snapshot* (authenticated with `-H "api-key: ${NEXA_QDRANT_API_KEY}"` inside the private `database` network): `POST /collections/<collection_name>/snapshots` writes a point-in-time snapshot into `/qdrant/snapshots` (note: `docker-compose.prod.yml` mounts `/qdrant/snapshots` as a `64m` `tmpfs`, so increase `tmpfs` size before using REST snapshots once collections approach 64 MiB), downloadable over the private network (`GET /collections/<collection_name>/snapshots/<snapshot_name>`), encrypted at rest, and retained under the same 14-day schedule. Restore a downloaded `.snapshot` archive into a matching collection name (`<prefix>_<model>_<dims>d`) using `POST /collections/<collection_name>/snapshots/upload` (multipart form `snapshot=@...`), or `PUT /collections/<collection_name>/snapshots/recover` when recovering from a `location` URI, and verify vector dimensionality (`size == 768` for `gemini-embedding-001`) matches PostgreSQL segments.
  - *Persistent-volume backup*: Briefly stop `qdrant` (`docker compose -f docker-compose.prod.yml --env-file .env.production --profile vector stop qdrant`), archive/encrypt `nexa_prod_qdrant_data`, then restart `qdrant` (`up -d --no-build qdrant`).
- **Authoritative rebuild after Qdrant loss**: Even if `nexa_prod_qdrant_data` and snapshots are completely lost, start a clean `qdrant` volume and enqueue full reindexing from PostgreSQL via the admin endpoint (`POST /api/v1/knowledge/system/semantic/reindex` with JSON body `{}`, iterating `after_id` cursor while `has_more == true` when more than `max_sources` — default `500`, max `5000` — sources exist) so all active user/system segments re-embed via `gemini-embedding-001` (768d) and sync cleanly through `knowledge_semantic_outbox`.

---

## 9. Disaster Recovery

### 9.1 Undefined Targets & Verification Status

- **RPO / RTO Status**: Formal **Recovery Point Objective (RPO)** and **Recovery Time Objective (RTO)** targets are **not yet defined** by infrastructure policy and depend on operator backup cadence (not automated in this repository).
- **Testing Status**: Recovery from simulated local volume deletion (`docker compose ... down -v` followed by fresh `postgres` + encrypted `pg_dump`/`pg_restore` + `backend` API verification), Qdrant REST snapshot recovery, and Qdrant volume rebuild from PostgreSQL reindexing **were all tested locally** on isolated production Compose stacks (`-p nexa-release-ops`). Full bare-metal/cloud host-loss recovery — including public DNS cutover, CA-signed TLS certificate provisioning, off-host secret retrieval, and off-host encrypted backup retrieval — **cannot be tested locally** and remains **unverified against external hosting infrastructure**.

### 9.2 Full Host or Volume Loss Recovery Sequence

1. Provision replacement Docker host (Docker Engine + Compose v2/v5+, external TLS reverse proxy, firewall allowing HTTPS `443` externally and blocking host ports `3000`/`5432`/`6333`/`8000` publicly).
2. Checkout exact target application Git commit (matching the Alembic schema revision of your latest verified off-host backup, or prepare to run `migrate` after restore).
3. Restore `.env.production` from your external secret manager (verify `NEXA_SECRET_KEY` and `POSTGRES_PASSWORD` / `NEXA_DATABASE_URL` match expectations) and download/decrypt the latest off-host `.dump` + `.sha256` backup. Verify checksum before touching volumes.
4. Build images sequentially:
   `docker compose -f docker-compose.prod.yml --env-file .env.production build backend` then `build frontend`.
5. Start `postgres` only (`up -d postgres`) and wait until `(healthy)`.
6. Restore the verified backup into the fresh `postgres` container using Section 8.3 step 3 (skip initial `migrate` before restore so `pg_restore` loads exact backed-up schema and `alembic_version`).
7. Run `migrate` check/upgrade if restoring an older dump beneath newer code:
   `docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate` and confirm `alembic -c /app/alembic.ini current`.
8. If Qdrant was in use, restore `nexa_prod_qdrant_data` or re-index vector collections after bringing up `--profile vector` (`qdrant` uses internal volume `nexa_prod_qdrant_data`, separate from PostgreSQL backups).
9. Start `backend` and `frontend` (`up -d --no-build backend frontend`), wait for both to reach `(healthy)`, and verify end-to-end login, `/api/v1/health/ready`, and reverse-proxy HTTPS + HSTS delivery.

---

## 10. Troubleshooting Matrix

| Symptom | Likely Cause | Diagnostic / Verification | Resolution |
|---|---|---|---|
| `backend` exits immediately with `ConfigurationError` | Missing/weak `NEXA_SECRET_KEY`, `mock` provider, HTTP origin in `NEXA_CORS_ORIGINS`, `NEXA_SECURITY_HSTS_ENABLED!=true`, wildcard `*` in `NEXA_ALLOWED_HOSTS`, or invalid timeout ordering (`security/config.py`). | `docker compose -f docker-compose.prod.yml --env-file .env.production logs backend` | Fix `.env.production` against Section 2.3 rules and recreate `backend`. Never bake secrets into Dockerfiles. |
| `400 Invalid host header` from `backend` | `Host` header rejected by `TrustedHostMiddleware` (e.g., `NEXA_ALLOWED_HOSTS` missing `backend` or `127.0.0.1`). | Check `NEXA_ALLOWED_HOSTS` in container env and `nexa-prod-backend` logs. | Keep `backend,127.0.0.1` in `NEXA_ALLOWED_HOSTS` (comma-separated, no wildcard `*`). |
| `403 Untrusted request origin` or `Missing or invalid CSRF token` | Browser `Origin`/`Referer` does not match `NEXA_CORS_ORIGINS` (e.g., missing `https://`, wrong port/domain, or outer proxy strips/rewrites `Origin`). | Inspect `nexa_ai.security.audit` logs (`audit_action: "security.csrf"`, `audit_reason`). | Align `NEXA_CORS_ORIGINS` with exact public `https://` origin and ensure external TLS proxy preserves `Origin` and `Host`/`X-Forwarded-Proto`. |
| Unexpected `429 Too Many Requests` across multiple users | Outer proxy forwarding is misconfigured: `backend` sees all users under `frontend`'s `172.28.10.x` IP without matching `NEXA_SECURITY_SHARED_BFF_PROXIES` or `NEXA_SECURITY_TRUSTED_PROXIES`. | Inspect `audit_reason` (`login_rate_limited`, `register_rate_limited`, `refresh_ip_rate_limited`, `rate_limiter_saturated`) and network subnet (`docker network inspect`). | Verify `frontend_app` subnet (`172.28.10.0/24`) matches `NEXA_SECURITY_SHARED_BFF_PROXIES` (or enable trusted outer-proxy `X-Forwarded-For` per Section 2.4). |
| `503 Database is currently unavailable` or `/api/v1/health/ready` returns `503` | `postgres` down/restarting, bad `POSTGRES_PASSWORD` / `NEXA_DATABASE_URL`, connection/pool stall, or query exceeding `NEXA_DB_STATEMENT_TIMEOUT_MS` / `NEXA_DB_LOCK_TIMEOUT_MS`. | Check `docker compose ... ps postgres`, `postgres` logs, `backend` logs (`error_type`), and `/api/v1/system/diagnostics` pool counts. | Verify PostgreSQL health and credentials; check long-running locks in `pg_stat_activity`. |
| AI turn errors (`502` / `503` / `504` or SSE `turn.error`) | `502` (`inference_provider_auth_error`): invalid `NEXA_GEMINI_API_KEY`. `503`: `NEXA_INFERENCE_PROVIDER=none`, upstream Gemini `429` (`inference_provider_rate_limited`), or blocked `egress` / transient 5xx (`inference_unavailable`). `504` (`inference_timeout`): upstream Gemini timeout (`NEXA_INFERENCE_TIMEOUT_SECONDS`). Streaming endpoints emit SSE `turn.error` after stream headers open. | Check `backend` `egress` network attachment (`docker network inspect`) and `backend` logs (`provider`, `error_code`). | Set valid Gemini credentials/provider and confirm host firewall permits outbound `443` from the `egress` bridge. |
| Next.js BFF `504` (`upstream_timeout`) or Stage-B mid-stream error | **Stage A (pre-headers -> HTTP `504` `upstream_timeout`)**: backend failed to send headers before `NEXA_PROXY_UPSTREAM_CONNECT_TIMEOUT_MS` (`15s`), `NEXA_PROXY_API_TIMEOUT_MS` (`30s`), or `NEXA_PROXY_TURN_TIMEOUT_MS` (`125s`). **Stage B (post-headers -> aborted stream)**: non-SSE response body stalled past remaining deadline. | Stage B logs JSON `event: "proxy_response_body_timeout"` on `frontend`; correlate `request_id` (`X-Request-ID`) with `backend` logs. | For slow non-streaming turns, check Gemini latency or tune `NEXA_PROXY_TURN_TIMEOUT_MS` / `NEXA_INFERENCE_TIMEOUT_SECONDS`; prefer SSE `/turns/stream` for long generations. |
| `OSError 30` / `EROFS: read-only file system` | Process attempted to write outside mounted `tmpfs` or named data volumes. | Check failing path in container logs. | Write ephemeral runtime data only to `/tmp` (or `/app/.next/cache` on `frontend`). Do not remove `read_only: true` broadly. |
| `Database disposal deferred...` (`CRITICAL`) during shutdown | An active DB session, hung health-probe thread, unresponsive background task, or persisting Phase 3 turn did not settle within shutdown waiting budget. | Inspect trailing `nexa-prod-backend` logs (`active_sessions`, `active_probes`, `checked_out`, `unresponsive_tasks`, `unfinished_persisting_turns`). | Investigate blocking PG queries or hung async hooks; verify `NEXA_DB_STATEMENT_TIMEOUT_MS` and `stop_grace_period: 75s` are set appropriately. |
| `qdrant` shows `unhealthy` or `configured_unverified` in `/api/v1/health` | When `NEXA_QDRANT_URL` is configured, [health.py](../../backend/src/nexa_ai/monitoring/health.py) probes `/readyz` live (reporting `healthy` or `unhealthy`). `configured_unverified` appears only if no live Qdrant client is attached; check Qdrant connectivity and `NEXA_QDRANT_API_KEY`. Use `/api/v1/health/live` for zero-dependency process liveness and `/api/v1/health/ready` for PostgreSQL readiness. | Run `docker compose -f docker-compose.prod.yml --env-file .env.production --profile vector ps qdrant` and inspect `/api/v1/health`. | Confirm `qdrant` is healthy, `NEXA_QDRANT_URL` points to `http://qdrant:6333` (or HTTPS remotely), and `NEXA_QDRANT_API_KEY` matches `QDRANT__SERVICE__API_KEY`. |
| Semantic search degrades (`semantic_available: false`) or outbox jobs dead-letter with `semantic_index_auth_error` | `NEXA_QDRANT_API_KEY` in `backend` does not match `QDRANT__SERVICE__API_KEY` on `nexa-prod-qdrant` (`401`/`403`), or Qdrant is unreachable. (`/readyz` remains unauthenticated so `/health` still reports Qdrant reachable while collection calls fail auth.) | Inspect `backend` logs (`error_code: "semantic_index_auth_error"`) and check admin diagnostics; never print keys. | Align `NEXA_QDRANT_API_KEY` in `.env.production`, run `--profile vector up -d --no-build --force-recreate qdrant backend`, and re-enqueue failed sources via `/api/v1/knowledge/system/semantic/reindex`. |
| `qdrant` exits on startup with `/qdrant/storage` `Permission denied` | Existing `nexa_prod_qdrant_data` volume was created under UID `0` before non-root UID `10001` (`nexa`) hardening. | Inspect `docker compose ... --profile vector logs qdrant`. | Chown the volume once (`docker compose -f docker-compose.prod.yml --env-file .env.production --profile vector run --rm --user root qdrant chown -R 10001:10001 /qdrant/storage`) and restart `qdrant`. |
| `401 Unauthorized` on API calls or refresh rejected | Access token (`900s` default) expired cleanly, refresh session rotated/expired/revoked, or `NEXA_SECRET_KEY` changed. | Inspect `nexa_ai.security.audit` logs (`audit_action`, `audit_reason`) and verify client calls `POST /api/v1/auth/refresh` with valid CSRF header + cookie. | Client BFF/browser triggers single-flight refresh automatically; if refresh session is revoked/expired, sign in again via `/login`. |
| Semantic outbox jobs stuck or `dead_letter` | Transient Gemini/Qdrant outage exhausted retries (`max_attempts`), or non-retryable auth/config error occurred. | Inspect `knowledge_semantic_outbox` counts in `/api/v1/system/diagnostics` or PostgreSQL and container logs (`last_error_code`). | Fix underlying Qdrant/Gemini credentials or connectivity, restart `backend` if worker loop was interrupted, and run paginated `POST /api/v1/knowledge/system/semantic/reindex`. |
