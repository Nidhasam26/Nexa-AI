# NEXA-AI — Release Readiness Checklist

Use this checklist before a live demonstration or single-node production deployment. All verification items reflect the final audited codebase ([`FINAL-PRODUCT-ACCEPTANCE-REPORT.md`](FINAL-PRODUCT-ACCEPTANCE-REPORT.md)).

---

## 1. Environment & Database Readiness
- [x] **PostgreSQL Running & Migrated:** `nexa-postgres` (dev port `127.0.0.1:5433`, prod internal network) healthy at migration head `f2a3b4c5d6e7`; `alembic -c backend/alembic.ini check` reports `"No new upgrade operations detected"`.
- [x] **Qdrant Running & Authenticated:** `nexa-qdrant` (`127.0.0.1:6333` in local dev, internal Docker network in `docker-compose.prod.yml`) healthy; unauthenticated REST/gRPC access rejected (`401`/`403`) when `NEXA_QDRANT_API_KEY` / `QDRANT__SERVICE__API_KEY` is configured.
- [x] **Production Env Guard:** `.env.production` provides distinct secrets (database password, JWT signing secrets, `NEXA_GEMINI_API_KEY`, `NEXA_QDRANT_API_KEY`); `.env.production.example` documents `none`, `public_web`, `tavily`, `brave` search options.
- [ ] **Operator Action (Production):** Confirm `.env.production` is never committed and has restrictive host filesystem permissions (`chmod 600` on Linux hosts).

## 2. Build & Code Quality Gates
- [x] **Backend Lint & Static Types:** `ruff check` clean and `mypy` clean (`124` source files).
- [x] **Backend Unit & API Suite:** `400 passed, 0 failed` (`pytest backend/tests/unit backend/tests/api -q`).
- [x] **Backend Integration & Live Gemini:** `83 passed, 1 skipped` without `NEXA_QDRANT_URL` + `3 passed, 0 failed` with `NEXA_QDRANT_URL=http://127.0.0.1:6333` + `1 passed` isolated `test_research_live_integration.py` (`86` integration tests passing cleanly with `0` failures).
- [x] **Frontend Checks & Production Build:** TypeScript (`tsc --noEmit`), ESLint, `67` Node test runner (`node --test`) unit tests, and `next build` (`13/13` routes) all pass.
- [x] **End-to-End Browser Verification:** `27/27` mock/PostgreSQL Playwright tests + `5/5` live Gemini/PostgreSQL/Qdrant/Web-Research Playwright tests pass.

## 3. Security & Privacy Controls
- [x] **No Exposed Secrets:** Backend/frontend source trees and infrastructure configs contain zero hardcoded API keys or private keys; live backup logs do not print secret values.
- [x] **XSS & CSP Protection:** No `dangerouslySetInnerHTML`, `innerHTML`, or non-HTTP(S) Markdown links; per-request CSP nonces active without `unsafe-eval`.
- [x] **HSTS Header Coverage:** `infrastructure/nginx/nexa-ai.conf` includes `Strict-Transport-Security "max-age=31536000; includeSubDomains" always;` at the HTTPS server block covering static `/_next/static/*` assets.
- [x] **SSRF & Document Guards:** External web research validates DNS-resolved targets against private/loopback IP ranges; file acquisition enforces ZIP/XML/PDF safety guards.
- [x] **Pre-Persistence PII/Secret Filtering:** Autonomous knowledge acquisition and memory creation block sensitive patterns (e.g., SSNs, API tokens) before storage.

## 4. Docker, Nginx & Operational Conditions (CONDITIONAL PASS)
- [x] **Compose Files Validated:** `docker-compose.yml config -q` and `docker compose -f docker-compose.prod.yml --env-file .env.production config -q` pass cleanly; local `:prod` images (`nexa-ai-backend:prod`, `nexa-ai-frontend:prod`, `nexa-ai-qdrant:prod`) verified.
- [ ] **Operator Condition 1 (`WEB_CONCURRENCY=1`):** Keep backend scaled at a single worker (`WEB_CONCURRENCY=1`) because rate limits, single-flight turn guards, and outbox processing use process-local state.
- [ ] **Operator Condition 2 (TLS Certificates & Domain):** Place valid `fullchain.pem` / `privkey.pem` and configure the production server hostname in `infrastructure/nginx/nexa-ai.conf` before exposing HTTPS port `443`.
- [ ] **Operator Condition 3 (External Web Research Key):** If deploying external web research beyond `public_web` (Wikimedia/arXiv), configure `NEXA_RESEARCH_SEARCH_PROVIDER=tavily` or `brave` with `NEXA_RESEARCH_SEARCH_API_KEY`.
- [ ] **Operator Condition 4 (Admin Console Scope):** Note that `/admin` renders health/readiness telemetry only; user role administration uses backend/database tooling.

## 5. Backup & Disaster Recovery
- [x] **PostgreSQL Encrypted Backup & Isolated Restore:** Verified via `infrastructure/scripts/backup_postgres.ps1` / `restore_postgres.ps1` (and `.sh` equivalents including `--restart-backend`): AES-256-CBC PBKDF2 600k + SHA-256 checksum + clean row-count match on isolated Postgres 16 restore.
- [x] **Qdrant Encrypted Backup & Isolated Restore:** Verified via `infrastructure/scripts/backup_qdrant.ps1` / `restore_qdrant.ps1` (and `.sh` equivalents): scoped `NEXA_QDRANT_API_KEY` env passthrough + validated collection names + clean point-count match on isolated Qdrant restore.
- [ ] **Operator Condition 5 (Backup Schedule & Off-Host Storage):** Configure host cron / Task Scheduler to run backup scripts on schedule and copy encrypted `.enc` and `.sha256` files to off-host storage.

---

**Decision:** **CONDITIONAL PASS** for production release (once Operator Conditions 1–5 are configured on the target host); **READY** for college project demonstration immediately.
