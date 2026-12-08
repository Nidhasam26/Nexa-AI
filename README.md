# Nexa-AI

Nexa-AI is a modular, intelligent, and autonomous AI agent system designed from the ground up with clean architecture, strict separation of concerns, and user-controlled autonomy.

> **Current Phase: Phase 2.4 — Frontend Chat Workspace & Streaming Integration**
>
> This repository implements the verified Phase 0–1.7 infrastructure foundations, Phase 2.0 core domain architecture (`users`, `conversations`, `messages` models, repositories, services, domain events, and REST v1 endpoints), Phase 2.1 authentication & authorization (Argon2id password hashing, short-lived HS256 JWT access tokens, rotating HttpOnly refresh sessions with family-wide reuse detection, CSRF protection, and RBAC), Phase 2.2 provider-agnostic AI inference & turn orchestration (`inference` contracts, error hierarchy, deterministic mock provider, async HTTPX Google Gemini adapter, and `intelligence` split-transaction `TurnOrchestrator`), Phase 2.3 SSE streaming & cancellation (`POST .../turns/stream`, `POST .../turns/cancel`, Gemini `:streamGenerateContent?alt=sse`, keep-alive heartbeats, disconnect/shutdown cancellation, and safe draft discard), and Phase 2.4 frontend chat workspace & streaming integration (same-origin Next.js `/api/v1/[...path]` streaming proxy, in-memory JWT + single-flight refresh auth flow, responsive conversation sidebar, live SSE delta streaming, stop/cancellation controls, and Playwright E2E coverage).
>
> Note: The in-process per-conversation active-turn guard and `/turns/cancel` operate within a single worker process and do not provide cross-worker serialization or cross-worker cancellation; PostgreSQL `FOR UPDATE` row locking and unique message sequencing preserve database consistency across workers.
>
> OAuth/SSO, email verification, MFA, vector indexing, tool execution, and distributed brokers/workers are **intentionally deferred to upcoming phases**. See [docs/architecture/modules.md](docs/architecture/modules.md) for the exact status of every module.

---

## Technology Stack

| Layer | Technologies |
| --- | --- |
| **Backend** | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, Uvicorn |
| **Frontend** | Next.js (App Router), React, TypeScript, Tailwind CSS |
| **Infrastructure** | PostgreSQL 16, Qdrant, Docker, Docker Compose |
| **Testing & Quality** | Pytest, Ruff, Mypy (backend); ESLint, TypeScript, Playwright (frontend) |

---

## Project Structure

```text
NEXA-AI/
├── backend/
│   ├── .venv/                    # Local Python 3.12 virtual environment (gitignored)
│   ├── alembic/                  # Alembic database migration scripts & env
│   ├── alembic.ini               # Alembic configuration
│   ├── pyproject.toml            # PEP 621 dependency & tool configuration
│   ├── src/nexa_ai/
│   │   ├── main.py               # FastAPI application factory & lifespan
│   │   ├── api/                  # [Active] HTTP transport, routers, middleware, error handlers
│   │   ├── core/                 # [Active] Config, structured logging, exceptions, DB foundation
│   │   ├── monitoring/           # [Active] Health & configuration status reporting
│   │   ├── perception/           # [Scaffolded] Multimodal sensory intake
│   │   ├── input_processing/     # [Scaffolded] Normalization, validation, sanitization
│   │   ├── intelligence/         # [Active] Split-transaction conversational turn orchestration
│   │   ├── reasoning/            # [Scaffolded] Structured reasoning & deduction
│   │   ├── inference/            # [Active] Provider-agnostic AI inference contracts, mock & Gemini adapters
│   │   ├── memory/               # [Scaffolded] Short-term & long-term memory
│   │   ├── knowledge/            # [Scaffolded] Knowledge ingestion & Qdrant retrieval
│   │   ├── planning/             # [Scaffolded] Goal decomposition & task planning
│   │   ├── decision/             # [Scaffolded] Policy evaluation & action selection
│   │   ├── tools/                # [Scaffolded] Tool contracts & capability registry
│   │   ├── execution/            # [Scaffolded] Controlled tool & task runtime
│   │   ├── learning/             # [Scaffolded] User feedback & adaptation
│   │   ├── reflection/           # [Scaffolded] Self-critique & output verification
│   │   ├── communication/        # [Active] Events, background tasks, lifecycle, conversations & messages
│   │   ├── agents/               # [Scaffolded] Multi-agent coordination
│   │   └── security/             # [Active] Security controls, identity, Argon2id/JWT auth, sessions & RBAC
│   └── tests/                    # Unit & API tests (Pytest)
├── frontend/
│   ├── src/
│   │   ├── app/                  # Next.js App Router pages (/, /login, /chat, /admin) & /api/v1 proxy
│   │   ├── components/           # Reusable UI, auth, and responsive chat workspace components
│   │   ├── context/              # In-memory AuthProvider with single-flight silent refresh
│   │   ├── lib/                  # Typed API client, auth/chat wrappers, and incremental SSE parser
│   │   └── types/                # Shared TypeScript contracts (API, auth, chat, SSE, system)
│   ├── tests/
│   │   ├── unit/                 # Node built-in unit tests for SSE parser & single-flight refresh
│   │   └── e2e/                  # Playwright end-to-end tests
│   ├── package.json
│   └── playwright.config.ts
├── infrastructure/
│   └── docker/                   # Multi-stage Dockerfiles for backend & frontend
├── docs/
│   ├── architecture/             # System architecture, module matrix, and ADRs
│   └── operations/               # Production deployment & operations runbook
├── docker-compose.yml            # Profile-gated, memory-capped local backing stores
├── docker-compose.prod.yml       # Hardened single-worker production Compose stack
├── .env.example                  # Secret-free local environment variable template
├── .env.production.example       # Secret-free production environment template
└── .gitignore
```

---

## Resource-Conscious Local Development (~3.77 GB Docker RAM)

Because this development machine has approximately **3.77 GB RAM available to Docker**, avoid running all services inside containers simultaneously:

1. **Run the FastAPI backend and Next.js frontend natively** on the host machine.
2. **Start Docker services only when needed** using explicit Compose profiles (`docker-compose.yml` enforces a `512m` memory cap per service and conservative PostgreSQL memory settings):

```powershell
# Start PostgreSQL only
docker compose --profile db up -d

# Start Qdrant only
docker compose --profile vector up -d

# Stop running containers when done
docker compose down
```

---

## Local Setup

### 1. Environment Configuration

Copy the template and replace all `CHANGE_ME` values locally (never commit `.env`):

```powershell
Copy-Item .env.example .env
```

### 2. Backend Setup (Python 3.12)

Create/use the local virtual environment inside `backend/.venv`:

```powershell
# Create virtual environment (already created in this workspace)
C:\Python312\python.exe -m venv backend\.venv

# Install backend package and development tools into backend/.venv
backend\.venv\Scripts\python.exe -m pip install -e "backend[dev]"

# Run the API server locally
backend\.venv\Scripts\uvicorn.exe nexa_ai.main:app --app-dir backend/src --reload --host 127.0.0.1 --port 8000
```

Available endpoints:
- `GET /api/v1/health` — liveness check, uptime, and live backing-service health (`healthy` / `unhealthy` / `not_configured`)
- `GET /api/v1/health/ready` — live PostgreSQL readiness probe (`200` when connected, `503` otherwise)
- `GET /api/v1/system/modules` — transparent inventory of all 19 architectural modules (`active` vs `scaffolded`)
- `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, `POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout`, `POST /api/v1/auth/logout-all` — Argon2id credential authentication and rotating HttpOnly refresh sessions
- `GET /api/v1/users/me`, `PATCH /api/v1/users/me`, `POST /api/v1/users/{user_id}/suspend`, `POST /api/v1/users/{user_id}/reactivate` — authenticated self-profile and admin-only lifecycle endpoints
- `POST/GET /api/v1/conversations`, `GET/PATCH/DELETE /api/v1/conversations/{conversation_id}`, `POST .../archive`, `POST .../unarchive`, `GET/POST /api/v1/conversations/{conversation_id}/messages`, `POST /api/v1/conversations/{conversation_id}/turns`, `POST /api/v1/conversations/{conversation_id}/turns/stream`, `POST /api/v1/conversations/{conversation_id}/turns/cancel` — owner-scoped conversations, user messages, non-streaming and SSE-streaming AI turns with cancellation
- `GET /docs` — interactive OpenAPI documentation (disabled in `production` by default)

### 3. Frontend Setup (Next.js + TypeScript)

```powershell
Set-Location frontend
npm install
npm run dev
```

Open `http://127.0.0.1:3000` in your browser.

---

## Testing & Code Quality

### Backend

```powershell
# Run Pytest test suite
backend\.venv\Scripts\pytest.exe backend/tests

# Lint and format check (Ruff)
backend\.venv\Scripts\ruff.exe check backend/src backend/tests

# Static type checking (Mypy)
backend\.venv\Scripts\mypy.exe --config-file backend/pyproject.toml
```

### Frontend

```powershell
Set-Location frontend
npm run typecheck
npm run lint
npm run test:unit
npm run build
# Run Playwright E2E tests (requires running FastAPI + PostgreSQL + Next.js servers)
npm run test:e2e
```

---

## Documentation

- [Architecture Overview](docs/architecture/overview.md)
- [Module Registry & Responsibilities](docs/architecture/modules.md)
- [SQLAlchemy ORM & Database Architecture](docs/architecture/database-orm.md)
- [Alembic Migration Architecture & Operations Guide](docs/architecture/migrations.md)
- [Repository Layer & Transaction Architecture](docs/architecture/repository.md)
- [Security Foundation Architecture](docs/architecture/security.md)
- [Communication Foundation Architecture](docs/architecture/communication.md)
- [Production Operations Runbook](docs/operations/production-runbook.md)
- [ADR-0001: Modular Monolith & Resource-Conscious Infrastructure](docs/architecture/adr-0001-modular-monolith.md)
