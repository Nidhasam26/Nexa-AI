# NEXA-AI

**NEXA-AI** is a Knowledge-Based Intelligent AI Agent system built with a strict separation between **structured knowledge & deterministic reasoning** and **LLM natural-language generation**.

Instead of relying purely on unconstrained LLM prompts, NEXA-AI stores verified subject-predicate-object facts with source provenance in PostgreSQL, evaluates declarative range-restricted Datalog rules deterministically, runs fail-closed controlled knowledge tools, and attaches inspectable evidence and tool-execution provenance to persistent conversations.

---

## Problem Statement

Conventional LLM chatbots suffer from four core limitations in knowledge-intensive domains:
1. **Hallucination & unverified claims** without traceable source provenance.
2. **Non-deterministic logic** when classification thresholds or policy rules are left to probabilistic text generation.
3. **Unsafe tool invocation** when raw model output can trigger arbitrary side effects without authorization or validation.
4. **Poor auditability & tenant isolation** when mixing multi-user conversations, private knowledge, and system defaults.

## Project Objectives

- Store structured entities, typed relations, reified facts, and source evidence in PostgreSQL (`knowledge`).
- Acquire knowledge deterministically from JSON bundles, CSV SPO triples, and Markdown/plain-text documents.
- Evaluate declarative rules (`knowledge/rules.py`, `knowledge/inference.py`) deterministically via stratified forward chaining and bounded backward chaining — **never executing arbitrary Python or eval code**.
- Orchestrate knowledge-grounded agent turns (`intelligence/orchestration.py`) with bounded, tag-sanitized context, fail-closed controlled read-only tools (`tools` + `execution`), and explicit UI evidence panels.
- Enforce strict per-user tenant isolation, Argon2id/HS256 JWT + rotating refresh session cookies, CSRF protection, and anti-enumeration (`404` for unauthorized resources).

---

## Main Features

- **Authentication & Multi-User Isolation:** Email/password registration and login (`/login`), in-memory access tokens paired with rotating HttpOnly refresh cookies, double-submit CSRF tokens, single-flight refresh, single/all-device logout, and profile management (`/account`).
- **Unified Intelligent Assistant (`/chat`):** A single cohesive Nexa-AI assistant powered by deterministic server-side intent routing (`routing.py` — clarifying, greeting/chat, rule reasoning, graph relationship lookup, document query, tool task, fact lookup, and knowledge synthesis). Includes real-time SSE token streaming and turn cancellation, contextual starter prompts, **`Intent: <Category>`** pills, collapsible **`Intelligence & Evidence`** drawer (active system capabilities, private KB snapshot, latest turn trace), **`Knowledge grounded`** / **`How it reasoned`** toggle (`derived`, `flags`, `conflicts`, **`Partial grounding`** alert) with a factual **`What Nexa-AI did on this turn`** trace, controlled `tool_executions` pills, and persistent PostgreSQL history.
- **Knowledge Management UI (`/knowledge`):**
  - Acquire structured JSON bundles (`/api/v1/knowledge/acquire/json-bundle`), CSV SPO triples (`/api/v1/knowledge/acquire/csv-triples`), and Markdown/plain-text documents (`/api/v1/knowledge/acquire/document`).
  - Browse sources, inspect stored document segments, and archive/delete private sources.
  - Browse facts with visual Subject-Relation-Object triple cards, verification status/scope filters, backing source excerpts, manual creation, and verification state updates.
  - Search entities (`?query=...`) and inspect/create/delete private entities and relations.
- **Declarative Rule Management UI (`/rules`):**
  - Author range-restricted rules using the **Guided Builder** (`IF` condition / `THEN` consequence blocks) or **Declarative AST JSON** editor (no arbitrary code allowed).
  - View `IF` / `THEN` logic blocks, inspect raw AST JSON, toggle enable/disable, edit with `expected_version`, archive, delete, and run **Test Rules (Forward Preview)**.
- **Activity & History (`/activity`):** Chronological workspace feed of real conversations, ingested knowledge sources, and declarative rules with category filters.
- **Dashboard (`/`) & Admin Health (`/admin`):** Unauthenticated product showcase landing page; authenticated dashboard with real **Knowledge Sources**, **Structured Facts**, **Reasoning Rules**, and **Conversations** metrics, the **Unified Intelligent Workflow** (`Add Knowledge` -> `Define Rules` -> `Ask Nexa-AI`), recent conversations/knowledge, and deep links; backend connectivity and module readiness on `/admin` (hidden from ordinary signed-in users). Note: underlying `agents` backend APIs and legacy compatibility routes (`/agents`) remain preserved cleanly without cluttering the primary user workspace.

---

## Technology Stack

| Layer | Technologies (Verified Installed Versions) |
| --- | --- |
| **Backend** | Python 3.12.6, FastAPI 0.165.1, Pydantic 2.14.4 (`pydantic-settings 2.16.4`), SQLAlchemy 2.1.9, Alembic 1.20.1, Uvicorn 0.55.0, HTTPX 0.29.0, Argon2id (`argon2-cffi 25.1.0`), PyJWT 2.15.1 |
| **Frontend** | Next.js 16.5.1 (App Router, Turbopack), React 19.3.1, TypeScript 5.9.3, Tailwind CSS 4.3.5 |
| **Data & Vector Store** | PostgreSQL 16 (`postgres:16-alpine`, `psycopg 3.3.9`), Qdrant v1.13.4 (`qdrant/qdrant:v1.13.4`, optional secondary semantic index via transactional outbox) |
| **Testing & Quality** | Pytest 8.4.2, Ruff 0.17.6, Mypy 1.20.2 strict (backend); Node `--test`, `tsc --noEmit`, ESLint 9.39.5, Playwright 1.65.2 (frontend) |

---

## Architecture Overview

NEXA-AI separates **authoritative storage & deterministic reasoning** from **probabilistic language generation**:

```text
User Prompt (/chat)
  ├──► TurnOrchestrator (backend/src/nexa_ai/intelligence/orchestration.py)
  │     ├──► 1. KnowledgeGroundingService (retrieval + stratified Datalog forward inference, persist_derived=False)
  │     ├──► 2. Controlled Tool Execution (ToolRegistry + ToolExecutionEngine, read-only standard_user policy)
  │     ├──► 3. Context Assembly (sanitized <untrusted_knowledge_data> & <untrusted_tool_observations> fences)
  │     └──► 4. InferenceProvider (MockInferenceProvider or Google Gemini SSE stream)
  └──► Assistant Message Persistence (grounding + tool_executions metadata) ──► KnowledgeEvidencePanel UI
```

See [docs/architecture/knowledge-and-reasoning.md](docs/architecture/knowledge-and-reasoning.md) for the detailed component architecture and [docs/architecture/overview.md](docs/architecture/overview.md) for the modular monolith boundaries. Note: `/api/v1/system/modules` reports `core`, `api`, `monitoring`, `security`, `communication`, `inference`, `intelligence`, `agents`, `tools`, and `execution` as `active`, while `knowledge` keeps `MODULE_STATUS = "scaffolded"` in `core/registry.py` alongside its active integrated implementation.

---

## Project Structure

```text
NEXA-AI/
├── backend/
│   ├── src/nexa_ai/
│   │   ├── api/            # FastAPI routers, schemas, auth/rate-limit dependencies
│   │   ├── core/           # Config, logging, exceptions, DB & Alembic helpers
│   │   ├── security/       # Users, Argon2id/JWT auth, rotating sessions, CSRF, audit events
│   │   ├── agents/         # System & private agent specs, CRUD, metadata policies
│   │   ├── knowledge/      # Entities, relations, facts, acquisition, graph, rules, inference, semantic outbox
│   │   ├── tools/          # Typed tool contracts, registry & authorization policies
│   │   ├── execution/      # Sandboxed tool execution engine & read-only knowledge handlers
│   │   ├── intelligence/   # TurnOrchestrator, KnowledgeGroundingService, tool_integration
│   │   ├── inference/      # Provider protocol, MockInferenceProvider, GeminiInferenceProvider
│   │   ├── planning/       # Cognitive task decomposition & capability planning
│   │   ├── memory/         # Owner-isolated persistent memory items & consent proposals
│   │   ├── reflection/     # Draft verification, epistemic checks & conflict disclosure
│   │   ├── research/       # Controlled research citations & scheme safety
│   │   ├── communication/  # Conversations, messages, SSE lifecycle, event bus
│   │   └── monitoring/     # Health, readiness & admin diagnostics
│   ├── alembic/            # Database migrations (head: e1f2a3b4c5d6)
│   └── tests/              # unit/, api/, and integration/ (live PostgreSQL, Gemini, Qdrant)
├── frontend/
│   ├── src/app/            # App Router pages (/, /login, /chat, /knowledge, /rules, /activity, /account, /admin, legacy /agents) + /api/v1 BFF proxy
│   ├── src/components/     # UI workspaces (ChatWorkspace, KnowledgeWorkspace, RulesWorkspace, ActivityWorkspace, DashboardOverview)
│   ├── src/lib/            # Typed API clients, SSE parser, evidence cache, AST helpers
│   └── tests/              # unit/ (Node test runner) and e2e/ (Playwright)
├── infrastructure/
│   ├── docker/             # Non-root, read-only production Dockerfiles (backend, frontend, qdrant)
│   └── nginx/              # Reference HTTPS reverse proxy config (nexa-ai.conf)
├── docs/
│   ├── RELEASE-HANDOVER.md # Consolidated architecture, deployment handover & verification baseline
│   ├── user-guide.md       # End-to-end UI usage guide
│   ├── demo-guide.md       # Reproducible Company Departments demonstration script
│   └── architecture/       # Deep-dive architecture, security, DB, migrations & runbook docs
├── docker-compose.yml      # Profile-gated local backing stores (postgres, qdrant)
├── docker-compose.prod.yml # Hardened production Compose configuration
├── .env.example            # Secret-free local environment template
└── .env.production.example # Secret-free fail-closed production environment template
```

---

## Installation & Local Startup

### 1. Environment Configuration

Copy `.env.example` to `.env` at the repository root, replace placeholder secrets (`NEXA_SECRET_KEY`, `POSTGRES_PASSWORD`, and `NEXA_DATABASE_URL`), set `NEXA_INFERENCE_PROVIDER` (`mock` for deterministic offline demos or `gemini` with `NEXA_GEMINI_API_KEY` for live answers; `.env.example` defaults to `none`), set `NEXA_SECURITY_SHARED_BFF_PROXIES=127.0.0.1,::1` for localhost multi-user BFF requests, and leave `NEXA_QDRANT_URL=` blank unless starting Qdrant. Never commit `.env` or API keys.

```powershell
Copy-Item .env.example .env
```

Key environment variables:
- `NEXA_DATABASE_URL` — SQLAlchemy PostgreSQL connection string (`postgresql+psycopg://...`).
- `NEXA_SECRET_KEY` — Signing key for JWTs (random strong secret, required in staging/production).
- `NEXA_INFERENCE_PROVIDER` — Use `mock` for reliable offline/demo determinism (`nexa-mock-v1`), or `gemini` with `NEXA_GEMINI_API_KEY` set for live Google Gemini streaming.
- `NEXA_SECURITY_SHARED_BFF_PROXIES` — Set `127.0.0.1,::1` locally when multiple demo/test users register via the Next.js loopback BFF proxy so aggregate BFF rate limits apply cleanly.
- `NEXA_QDRANT_URL` (optional) — Secondary semantic vector store URL; leave blank (`NEXA_QDRANT_URL=`) if not starting Qdrant so `/api/v1/health` and `/admin` stay `ok` rather than reporting optional Qdrant as `degraded`. Core knowledge operations, rules, and chat work without Qdrant.

### 2. Start Database & Apply Migrations

```powershell
# Start PostgreSQL container via Docker profile
docker compose --profile db up -d

# Apply Alembic schema migrations (current head: e1f2a3b4c5d6)
Set-Location backend
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic current
```

*(Optional Qdrant semantic store: `docker compose --profile vector up -d`)*

### 3. Start Backend API (from Repository Root so `.env` loads)

```powershell
Set-Location c:\Users\nihall\Desktop\NEXA-AI
backend\.venv\Scripts\python.exe -m uvicorn nexa_ai.main:app --app-dir backend/src --host 127.0.0.1 --port 8000
```

Verify health: `GET http://127.0.0.1:8000/api/v1/health` and `GET http://127.0.0.1:8000/api/v1/health/ready`.

### 4. Start Frontend Web App

```powershell
Set-Location c:\Users\nihall\Desktop\NEXA-AI\frontend
npm install
npm run build
npm run start
```

Open `http://127.0.0.1:3000`. *(Note: `frontend/next.config.ts` uses `output: "standalone"`; `npm run dev` runs cleanly for development and `npm run start` works locally with a standalone warning, or `node .next/standalone/server.js` can be used in packaged standalone deployments.)*

### Known Limitations & Design Boundaries

- **Optional Qdrant Vector Search:** Qdrant (`NEXA_QDRANT_URL`) is strictly optional. Without Qdrant, `KnowledgeGroundingService` uses PostgreSQL entity/graph lookup plus lexical document-segment search (`search_visible_segments`) and honestly reports `semantic_available=false` (`not_configured`).
- **LLM Independence vs. Chat Synthesis:** Deterministic forward/backward rule reasoning (`/api/v1/knowledge/reasoning/*`) and `KnowledgeGroundingService` operate with zero LLM dependency (`NEXA_INFERENCE_PROVIDER=none`), whereas `/chat` turn prose requires `mock` (offline demo) or `gemini` with a valid key (otherwise turns return HTTP `503`).
- **Read-Only Chat Tool Boundary:** Chat turns execute only read-only `knowledge.*` lookups/inference under `standard_user` authorization and force `persist_derived=false`; chat never silently writes or mutates KB records.
- **Registry Status Labels:** `/api/v1/system/modules` preserves `core/registry.py` labels (`knowledge` listed as `scaffolded` while `tools`, `execution`, and `agents` are `active`) even though integrated knowledge capabilities are active and covered by tests.

---

## Testing & Verification Commands

### Backend

```powershell
Set-Location c:\Users\nihall\Desktop\NEXA-AI\backend

# Lint, strict typecheck, and dependency consistency
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m mypy src
.\.venv\Scripts\python.exe -m pip check

# Unit & API tests (no live DB required)
.\.venv\Scripts\python.exe -m pytest tests/unit tests/api -q

# Live PostgreSQL integration & migration drift tests (requires running PostgreSQL)
.\.venv\Scripts\python.exe -m alembic check
.\.venv\Scripts\python.exe -m pytest tests/integration -q
```

### Frontend & Full-Stack E2E

```powershell
Set-Location c:\Users\nihall\Desktop\NEXA-AI\frontend

npm run test:unit
npm run typecheck
npm run lint
npm run build

# Playwright E2E (requires PostgreSQL + FastAPI backend with NEXA_INFERENCE_PROVIDER=mock & NEXA_SECURITY_SHARED_BFF_PROXIES=127.0.0.1,::1 + Next.js on 127.0.0.1:3000)
npx playwright test --reporter=list
```

---

## Documentation Index

- **[Release Sign-Off & Deployment Handover](docs/RELEASE-HANDOVER.md)** — Consolidated overview, verified tech stack, setup/production guide, acceptance baseline, handover checklist, and operational warnings.
- **[User Guide](docs/user-guide.md)** — Step-by-step walkthrough for every screen (`/`, `/chat`, `/knowledge`, `/rules`, `/activity`, `/account`).
- **[College Demonstration Guide](docs/demo-guide.md)** — Reproducible Company Departments live demo script & expected outcomes.
- **[Knowledge, Reasoning & Tool Architecture](docs/architecture/knowledge-and-reasoning.md)** — Deep dive into acquisition, rules, deterministic inference, controlled tools, grounding, and evidence provenance.
- [System Architecture Overview](docs/architecture/overview.md) & [Module Registry](docs/architecture/modules.md)
- [Database ORM](docs/architecture/database-orm.md), [Migrations](docs/architecture/migrations.md) & [Repository Architecture](docs/architecture/repository.md)
- [Security Foundation](docs/architecture/security.md), [Communication](docs/architecture/communication.md) & [Production Operations Runbook](docs/operations/production-runbook.md)
