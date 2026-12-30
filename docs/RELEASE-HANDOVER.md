# NEXA-AI — Beyond Artificial Conversation: Release Sign-Off & Deployment Handover

> **Core Principle:** NEXA-AI should not merely know answers. It should know how to build understanding.
>
> **Release Status:** College Demonstration: `PASS / Ready` | Production Deployment: `CONDITIONAL PASS` — Application, production containers, security configuration, reverse-proxy behavior (tested locally with ephemeral TLS certificate), backup/restore drills, live Gemini + Qdrant + PostgreSQL integration, and end-to-end acceptance are locally verified. **Public production deployment has not occurred** and remains contingent on external hosting infrastructure (registered public domain, DNS, CA-signed TLS certificates, off-host backup transport/scheduling, centralized log collection, formal RPO/RTO targets, and `WEB_CONCURRENCY=1` single-worker deployment).

---

## 1. Product Overview

**NEXA-AI** is a unified, general-purpose **Knowledge-Based Intelligent AI Assistant** designed around a strict boundary between **authoritative knowledge storage & deterministic rule reasoning** and **LLM natural-language generation**.

- **Unified Assistant Identity:** Users interact with one cohesive NEXA-AI assistant in `/chat` rather than selecting or assembling multiple separate chatbots. Server-side routing classifies each request deterministically across conversation, fact lookup, graph traversal, document lookup, declarative rule reasoning, tool invocation, and grounded synthesis.
- **How NEXA-AI Differs from Conventional LLM Chatbots:**
  1. Stored facts in PostgreSQL carry structured verification status (`verified`, `unverified`, `disputed`), temporal validity bounds, and explicit source provenance (`KnowledgeSource` + excerpts).
  2. Business logic is modeled as **declarative range-restricted Datalog AST rules** evaluated deterministically — never left to LLM hallucination and never executing arbitrary code.
  3. Conflicts between stored or derived claims are surfaced openly rather than silently resolved by picking a guess.
  4. Capabilities beyond plain text generation use typed, authorization-gated read-only knowledge tools rather than unconstrained model function execution.
  5. Every grounded response preserves inspectable provenance metadata rendered in the **How it reasoned / Knowledge grounded** evidence UI.

---

## 2. Final Architecture Summary

NEXA-AI is structured as a modular monolith backend paired with a Next.js App Router frontend acting as a same-origin Backend-for-Frontend (BFF):

- **Frontend (`frontend/`):** Next.js App Router (`/, /login, /register, /chat, /knowledge, /rules, /activity, /account, /admin`, plus `/agents` legacy compatibility). Keeps short-lived Bearer access tokens strictly in memory (`AuthProvider`), proxies `/api/v1/*` HTTP and SSE traffic through a streaming route handler with `1 MiB` request body caps, strips untrusted forwarding headers unless enabled behind a trusted outer proxy, and emits runtime `Strict-Transport-Security` when `NEXA_FRONTEND_HSTS_ENABLED=true` and `X-Forwarded-Proto: https` are present.
- **Backend Modular Monolith (`backend/src/nexa_ai/`):**
  - **Transport & Controls (`api/`, `monitoring/`, `core/`):** Versioned `/api/v1` REST + SSE endpoints, request-ID correlation, structured JSON logs with automatic `SecretRedactionFilter`, trusted-host & strict CORS guards, request-size limits, process liveness (`/api/v1/health/live`), DB/Qdrant health (`/api/v1/health`), PostgreSQL readiness (`/api/v1/health/ready`), and admin-only diagnostics (`/api/v1/system/diagnostics`, including `http_latency_p50_ms`/`http_latency_p95_ms` metrics and deterministic operational alerts).
  - **Authentication & Authorization (`security/`):** Argon2id password hashing in `auth_credentials`, HS256 JWT access tokens (`15 min` default), rotating 256-bit `HttpOnly` refresh cookies stored as HMAC-SHA256 hashes in `auth_sessions` with session-family replay revocation, triple-layer CSRF protection on cookie routes, fail-closed `InMemoryRateLimiter`, strict `owner_id` / `scope` isolation, and anti-enumeration `404` responses.
  - **PostgreSQL Persistence & Knowledge Domain (`knowledge/`):** SQLAlchemy 2.0 + Alembic migrations (`head: f2a3b4c5d6e7`) storing `knowledge_sources`, `knowledge_document_segments`, `knowledge_entities`, `knowledge_relations`, `knowledge_facts`, `knowledge_fact_evidence`, `knowledge_rules`, `knowledge_semantic_outbox`, and `knowledge_acquisition_proposals`.
  - **Knowledge Acquisition & Graph (`knowledge/acquisition.py`, `graph.py`):** Transactional ingestion of structured JSON bundles, strict CSV SPO triples, and Markdown/plain-text segmented documents; bounded BFS and shortest-path PostgreSQL graph traversal (`depth <= 6`, `nodes <= 500`, `edges <= 1000`).
  - **Declarative Rules & Deterministic Inference (`knowledge/rules.py`, `rule_service.py`, `inference.py`, `inference_service.py`):** Range-restricted Datalog ASTs (`ast_schema_version = 1`) with `fact_pattern`, `entity_type`, typed `comparison`, `and`, `or`, `not`, `assert_fact`, and `emit_flag`. Evaluated deterministically via stratified forward chaining and bounded backward chaining with full premise/rule provenance and completeness reporting. **Deterministic reasoning operates completely independently of any LLM provider (`NEXA_INFERENCE_PROVIDER=none` safe).**
  - **Optional Qdrant Semantic Retrieval (`knowledge/qdrant.py`, `embeddings.py`, `semantic.py`):** `knowledge_semantic_outbox` atomically enqueues upsert/delete work with source mutations; a supervised background worker embeds chunks (`gemini-embedding-001`, 768 dimensions) and syncs vectors to API-key-protected self-hosted Qdrant (`NEXA_QDRANT_URL`). All vector search hits are re-verified against live PostgreSQL ownership and active source status before disclosure, and semantic unavailability degrades cleanly to PostgreSQL lexical/structured retrieval.
  - **Gemini LLM Integration (`inference/`):** Provider-agnostic `InferenceProvider` contract backed by deterministic `MockInferenceProvider` (tests/offline) and async HTTPX `GeminiInferenceProvider` (`gemini-3.5-flash-lite` validated live) supporting non-streaming and SSE delta streaming.
  - **Memory, Grounding, Controlled Tools & Verification (`intelligence/`, `memory/`, `planning/`, `reflection/`, `research/`, `tools/`, `execution/`):** Turn orchestration splits DB transactions cleanly (never holding DB connections across inference or external I/O), sanitizes retrieved facts and tool observations inside untrusted data fences, enforces `persist_derived=False` on chat turns, gates `standard_user` read-only tools via `ToolRegistry` and `ToolExecutionEngine`, manages owner-isolated memory items (`user_memory_items`) with approval workflows, and records bounded provenance (`counts`, `fact_ids`, `source_ids`, `derived_summaries`, `flag_summaries`, `conflict_summaries`, `tool_executions`, `intent_route`) on persisted assistant messages.

Deep-dive design references:
- [Architecture Overview](architecture/overview.md) & [Module Registry](architecture/modules.md)
- [Knowledge, Reasoning & Tool Architecture](architecture/knowledge-and-reasoning.md)
- [Security & Authentication Architecture](architecture/security.md)
- [ORM & Database Architecture](architecture/database-orm.md) & [Alembic Migrations](architecture/migrations.md)
- [Communication & Lifecycle](architecture/communication.md)

---

## 3. Actual Verified Technology Stack

Exact versions verified from the repository virtual environment, Node dependencies, and Docker definitions:

- **Backend Runtime:** Python `3.12.6`, FastAPI `0.165.1`, Uvicorn `0.55.0`, Pydantic `2.14.4`, Pydantic Settings `2.16.4`, SQLAlchemy `2.1.9`, Alembic `1.20.1`, Psycopg `3.3.9`, HTTPX `0.29.0`, PyJWT `2.15.1`, Argon2id (`argon2-cffi` `25.1.0`)
- **Frontend Runtime:** Next.js `16.5.1` (App Router, Turbopack, standalone output), React / React DOM `19.3.1`, TypeScript `5.9.3`, Tailwind CSS `4.3.5`
- **Databases & Vector Index:** PostgreSQL `16` (`postgres:16-alpine`), self-hosted Qdrant `v1.13.4` (`qdrant/qdrant:v1.13.4`)
- **Reverse Proxy & TLS Reference:** Nginx (`nginx:1.27-alpine` validated locally) with TLSv1.2/TLSv1.3
- **Quality & Testing Tooling:** Pytest `8.4.2`, Ruff `0.17.6`, Mypy `1.20.2` strict, Node built-in test runner (`node --test`), ESLint `9.39.5`, Playwright `1.65.2`

---

## 4. Development & Verification Setup

Full local setup and demo instructions live in [README.md](../README.md), [Final Demonstration Guide](../FINAL-DEMO-GUIDE.md), and the supplementary [Company Departments UI Walkthrough](company-departments-demo.md). Core workflow:

1. **Prerequisites:** Python `3.12+`, Node.js `22+`, Docker Engine + Compose v2.
2. **Environment Configuration:** Copy [`.env.example`](../.env.example) to `.env`. Replace placeholder `NEXA_SECRET_KEY`, `POSTGRES_PASSWORD`, and `NEXA_DATABASE_URL`; set `NEXA_INFERENCE_PROVIDER=gemini` with `NEXA_GEMINI_API_KEY` (or `mock` for deterministic offline demos); set `NEXA_SECURITY_SHARED_BFF_PROXIES=127.0.0.1,::1` for localhost Next.js proxy requests; leave `NEXA_QDRANT_URL=` blank unless starting Qdrant.
3. **Start Backing Stores & Migrate:**
   ```powershell
   docker compose --profile db up -d
   # Optional local Qdrant: docker compose --profile vector up -d
   Set-Location backend
   .\.venv\Scripts\python.exe -m alembic upgrade head
   .\.venv\Scripts\python.exe -m alembic current   # expect f2a3b4c5d6e7 (head)
   ```
4. **Run Backend & Frontend:**
   - Backend (from repo root so `.env` loads):
     `backend\.venv\Scripts\python.exe -m uvicorn nexa_ai.main:app --app-dir backend/src --host 127.0.0.1 --port 8000`
   - Frontend (inside `frontend/`): `npm install && npm run dev` (or `npm run build && npm run start`).
5. **Run Verification Suites:**
   - Backend checks (in `backend/`): `ruff check src tests`, `mypy src`, `pytest tests/unit tests/api -q`, and (with live PostgreSQL) `pytest tests/integration -q` (plus `NEXA_QDRANT_URL=http://127.0.0.1:6333` for live Qdrant tests).
   - Frontend checks (in `frontend/`): `npm run test:unit`, `npm run typecheck`, `npm run lint`, `npm run build`, and `npx playwright test`.

---

## 5. Production Deployment Summary & Operations Reference

Authoritative step-by-step commands reside in [Production Operations Runbook](operations/production-runbook.md) and [docker-compose.prod.yml](../docker-compose.prod.yml):

- **Production Env (`.env.production`):** Copy [`.env.production.example`](../.env.production.example) to an untracked `.env.production` with strict host file permissions (`chmod 600` / restricted NTFS ACL). `validate_runtime_security()` aborts startup on weak secrets, `mock` providers, SQLite URLs, `NEXA_DEBUG=true`, enabled `/docs`, disabled rate limits/HSTS, `WEB_CONCURRENCY != 1`, wildcard hosts/CORS, non-HTTPS CORS origins, or missing/weak `NEXA_QDRANT_API_KEY`.
- **Builds & Compose Lifecycle:** Build `backend`, `frontend`, and optional `qdrant` cleanly from Dockerfiles (zero source mounts, non-root UID/GID `10001`, `read_only: true`, `cap_drop: ALL`, internal `database` network). Apply explicit schema upgrades via `docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate` before starting `backend` and `frontend`. Never run `down -v` on production volumes.
- **Reverse Proxy & TLS:** Place [nexa-ai.conf](../infrastructure/nginx/nexa-ai.conf) (or equivalent TLS proxy) in front of `127.0.0.1:${FRONTEND_PORT:-3000}`. Replace `app.example.com` everywhere, mount CA-signed certificates at `/etc/nginx/certs/fullchain.pem` and `/etc/nginx/certs/privkey.pem`, keep `proxy_buffering off` on `/api/v1/conversations/[^/]+/turns/stream`, overwrite `X-Forwarded-For` with `$remote_addr` and `X-Forwarded-Proto` with `https`, and keep `:5432`, `:6333/:6334`, and `:8000` unexposed to the host/internet.
- **Backup, Recovery & Troubleshooting:** Follow Section 8 (automated encrypted PostgreSQL & Qdrant backup/restore scripts under [`infrastructure/scripts/`](../infrastructure/scripts/) using AES-256-CBC PBKDF2, SHA-256 digests, 14-day local retention pruning, and authoritative PostgreSQL `/api/v1/knowledge/system/semantic/reindex`) and Section 10 of [Production Operations Runbook](operations/production-runbook.md) (startup failures, DB connectivity, Gemini errors, Qdrant auth, worker recovery, streaming errors, session expiration, backup restoration, and restarts).

---

## 6. Deployment Handover Checklist

### Already Verified Locally
- [x] **Production Images:** Clean PyPI/npm builds (`nexa-ai-backend:prod`, `nexa-ai-frontend:prod`, `nexa-ai-qdrant:prod`), non-root `10001`, read-only filesystem enforcement.
- [x] **Isolated Production Compose Stack:** 5-service startup (`postgres`, `migrate`, `qdrant`, `backend`, `frontend`), Alembic head `f2a3b4c5d6e7`, zero exposed PG/Qdrant/Backend ports, restart recovery & clean `SIGTERM` shutdown (`ExitCode=143`, `Application shutdown complete`).
- [x] **Live Gemini Connectivity:** Real `gemini-3.5-flash-lite` inference & SSE streaming plus `gemini-embedding-001` (768d) embeddings.
- [x] **Live Qdrant Connectivity:** Self-hosted Qdrant `--profile vector` with API-key enforcement on the internal `database` network.
- [x] **PostgreSQL Persistence & Failure Handling:** Transactions, rollbacks, `FOR UPDATE SKIP LOCKED` lease recovery, and graceful degradation checks under Gemini/Qdrant/PG failure modes.
- [x] **HTTPS Proxy Behavior (Local Ephemeral Test Cert):** `301` HTTP→HTTPS redirect, TLSv1.2/TLSv1.3, `Strict-Transport-Security`, `/api/v1/health` `200`, `/api/v1/docs` `404`, SSE streaming, and Nginx config `nginx -t`.
- [x] **Encrypted Local Backup & Restoration:** Checked-in scripts ([`backup_postgres.ps1`](../infrastructure/scripts/backup_postgres.ps1), [`restore_postgres.ps1`](../infrastructure/scripts/restore_postgres.ps1), [`backup_qdrant.ps1`](../infrastructure/scripts/backup_qdrant.ps1), plus Linux bash parity `.sh` validated via `bash -n`) verified locally with AES-256-CBC PBKDF2 dump/retention/total-volume-wipe restore (`SHA256` match + row/head recovery) plus Qdrant snapshot backup/restore and PostgreSQL-authoritative rebuild.
- [x] **Live End-to-End Acceptance:** Complete 20-step browser acceptance journey (`live-gemini-acceptance.spec.ts`) over HTTPS Nginx → Production Stack → Live Gemini + Qdrant + PostgreSQL.

### Still Requiring External Infrastructure (Not Performed)
- [ ] **Registered Public Domain & DNS Configuration:** Purchase/assign public domain replacing `app.example.com` in [nexa-ai.conf](../infrastructure/nginx/nexa-ai.conf) and `.env.production` (`NEXA_CORS_ORIGINS`).
- [ ] **CA-Signed TLS Certificates:** Provision trusted TLS certificates (`fullchain.pem` / `privkey.pem`, e.g., Let's Encrypt or enterprise CA) and automated renewal on the public proxy.
- [ ] **Production Hosting Server:** Provision target host with Docker Engine, host firewall blocking ports `3000`/`5432`/`6333`/`8000` externally, and real `.env.production` secrets stored outside version control.
- [ ] **Off-Host Encrypted Backup Destination & Schedule:** Provision off-host encrypted storage (and automated cron/systemd/job scheduler with `.sha256` / `.enc.sha256` verification and pruning).
- [ ] **Centralized Monitoring & Log Collection:** Forward container JSON `stdout` logs (`nexa_ai.security.audit`, `CRITICAL` shutdown alerts, `refresh_reuse_detected`) to centralized log/alert infrastructure.
- [ ] **Formal RPO / RTO Targets:** Define organizational recovery objectives and test bare-metal/cloud host-loss recovery in the live hosting environment.

---

## 7. Release-Handover Baseline (Pre-Refinement Snapshot)

The table below preserves the verified baseline from the initial production-release sign-off milestone. For the latest post-final-edit verification results (`400` backend unit/API tests, `83 passed, 1 skipped` PG/live-Gemini integration with `NEXA_QDRANT_URL` unset + `3 passed` Qdrant integration + `1 passed` isolated live research, `67` frontend `node --test` unit tests with `13/13` production Next.js routes built, `27` non-live Playwright E2E tests across `11` specs, and `5` live Playwright E2E tests across `5` specs), see [`FINAL-PRODUCT-ACCEPTANCE-REPORT.md`](../FINAL-PRODUCT-ACCEPTANCE-REPORT.md).

All counts below are reported individually without combining overlapping suites, explicitly separating mocked checks from live service runs:

| Suite / Verification | Dependency Scope | Exact Verified Result |
| --- | --- | --- |
| **Backend Unit & API (`pytest tests/unit tests/api`)** | Mocked DB / HTTP / inference & embedding providers | **368 passed** (`0` failed, `0` skipped) |
| **Backend Live API, Security, Qdrant & Gemini Integration (`test_api_contracts_integration.py`, `test_security_integration.py`, `test_qdrant_live_integration.py`, `test_gemini_live_integration.py`)** | Live PostgreSQL (`16`) + Live Qdrant + Live Gemini API (`NEXA_QDRANT_URL` unset for config isolation) | **8 passed** (API/Security/Qdrant) + **6 passed** (Live Gemini solo run) |
| **Frontend Unit (`npm run test:unit`)** | Pure Node test suite + mocked fetch | **57 passed** (`13` suites) |
| **Mock Playwright E2E (`8` specs)** | Live FastAPI + Live PostgreSQL + `mock` LLM & 16d mock embeddings + per-request nonce CSP | **23 passed** |
| **Live Production HTTPS E2E (`live-gemini-acceptance.spec.ts`)** | Isolated 5-service prod Compose + Nginx HTTPS (ephemeral test cert, gzip, HSTS, nonce CSP) + Live Gemini + Live 768d Qdrant + PostgreSQL | **1 passed** (complete 20-step acceptance journey) |

*(Static checks also verified: backend `ruff check src tests` clean, `mypy src` 122 source files clean, `bash -n` clean on `.sh` backup scripts, frontend `tsc --noEmit` & `eslint .` & `next build` clean across dynamic SSR routes, and repository secret scan clean.)*

---

## 8. Security and Operational Warnings

- **Never commit actual API keys or production secrets** (`NEXA_GEMINI_API_KEY`, `NEXA_SECRET_KEY`, `POSTGRES_PASSWORD`, `NEXA_QDRANT_API_KEY`) to version control.
- **Keep `.env.production` private** on the host (`chmod 600` on Linux or restricted NTFS ACLs on Windows).
- **Use cryptographically strong production secrets** (`>= 32` random high-entropy characters); `NEXA_QDRANT_API_KEY=` in `.env.production.example` stays empty so `--profile vector` fails closed unless configured.
- **Keep PostgreSQL and Qdrant inaccessible from public host ports** (bind exclusively inside the `internal: true` `database` Docker bridge).
- **Use CA-signed TLS certificates in real production** — never serve public traffic with the ephemeral self-signed certificate used for local Nginx testing, and replace `app.example.com`.
- **Keep PostgreSQL as the authoritative knowledge store** — never store canonical facts/ownership state solely in Qdrant.
- **Treat Qdrant as a rebuildable secondary index** — verify PostgreSQL backup/restore and `/api/v1/knowledge/system/semantic/reindex` rather than relying solely on vector snapshots.
- **Preserve `WEB_CONCURRENCY=1` and a single backend replica** (`deploy.replicas: 1`) until in-process rate limiting, `ActiveTurnGuard`, background task supervision, and metrics are moved to external shared infrastructure (such as Redis).
- **Preserve per-request nonce CSP in SSR mode:** [`frontend/src/middleware.ts`](../frontend/src/middleware.ts) and [`frontend/src/app/layout.tsx`](../frontend/src/app/layout.tsx) emit a fresh cryptographic `script-src` nonce per request (`'self' 'nonce-...' 'strict-dynamic'`) in production without `'unsafe-inline'`; `style-src 'self' 'unsafe-inline'` remains scoped strictly to styles.
- **Schedule and regularly test off-host encrypted backups** (and adjust Qdrant `/qdrant/snapshots` `64m` `tmpfs` sizing in `docker-compose.prod.yml` before using REST snapshots as collections grow).
