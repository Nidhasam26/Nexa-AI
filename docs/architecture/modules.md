# Nexa-AI Architectural Module Registry

Every backend package under `backend/src/nexa_ai/` represents a distinct architectural boundary. This registry mirrors the runtime metadata exposed at `GET /api/v1/system/modules` and tracks the exact implementation state of each module.

> **Implementation Note:** In `core/registry.py` (`GET /api/v1/system/modules`), `knowledge`, `tools`, and `execution` retain `MODULE_STATUS = "scaffolded"` for Phase 0 registry compatibility tests (`agents` is `active`), even though their Phase 4.0–4.3 implementations (persistence, acquisition, graph, rules, inference, tool execution, and agent configuration) are active and integrated end-to-end.

## Status Legend

- **`active`**: Implemented in Phase 0 with verified behavior and automated tests.
- **`scaffolded`**: Directory and package boundary established; functional logic is intentionally deferred to future phases.

## Module Inventory (19 Modules)

| Module | Status | Responsibility | Primary Dependencies |
| --- | --- | --- | --- |
| `api` | `active` | Versioned FastAPI routers (`/api/v1`), request correlation middleware, CORS, and standardized JSON error envelopes. | `core`, `monitoring` |
| `core` | `active` | Environment-driven Pydantic settings, structured JSON/console logging, typed exception hierarchy, lazy SQLAlchemy 2.0 `Base`/`DatabaseManager`, and module registry. | Standard library, Pydantic, SQLAlchemy |
| `monitoring` | `active` | Honest service health reporting, uptime tracking, and future metrics/tracing integration. | `core` |
| `perception` | `scaffolded` | Multimodal sensory intake (text, files, audio, images) into canonical internal representations. | `core` |
| `input_processing` | `scaffolded` | Input normalization, validation, sanitization, and structural preprocessing. | `core`, `perception` |
| `intelligence` | `active` | Phase 2.2/2.3 conversational turn orchestration (`TurnOrchestrator` non-streaming & SSE streaming, in-process `ActiveTurnGuard` & cancellation — single-worker only) coordinating split-transaction persistence and provider-agnostic AI inference. | `core`, `communication`, `inference` |
| `reasoning` | `scaffolded` | Structured analytical reasoning, logical deduction, and multi-step problem decomposition. | `core`, `inference` |
| `inference` | `active` | Phase 2.2/2.3 provider-agnostic AI inference contracts (non-streaming & async delta streaming), typed provider error hierarchy, deterministic mock provider, and async HTTPX Google Gemini REST adapter. | `core` |
| `memory` | `scaffolded` | Short-term working context and long-term persistent episodic/semantic memory. | `core` (PostgreSQL) |
| `knowledge` | `scaffolded` | Structured knowledge persistence, JSON/CSV/document acquisition, graph traversal, declarative AST rules, deterministic inference, and optional Qdrant semantic outbox. | `core` (PostgreSQL, Qdrant) |
| `planning` | `scaffolded` | Goal decomposition, dependency-aware task graphs, and execution plans. | `core`, `reasoning` |
| `decision` | `scaffolded` | Candidate action scoring, risk evaluation, and autonomy-policy checks. | `core`, `security`, `planning` |
| `tools` | `scaffolded` | Tool contracts, typed schemas, registration, and capability discovery. | `core` |
| `execution` | `scaffolded` | Controlled execution of approved tools and autonomous tasks with retries, timeouts, and cancellation. | `core`, `tools`, `security` |
| `learning` | `scaffolded` | Capturing user feedback, tracking outcomes, and updating adaptation signals. | `core`, `memory` |
| `reflection` | `scaffolded` | Post-action self-evaluation, output critique, and goal verification. | `core`, `reasoning` |
| `communication` | `active` | Phase 1.6/2.0 internal async event dispatcher, bounded background task supervisor, application lifecycle coordinator, and owner-scoped conversations & messages (with live SSE turn streaming orchestrated by `intelligence`). | `core`, `security` |
| `agents` | `active` | Agent domain models, policy resolution, built-in system agents, and REST CRUD/admin lifecycle management (legacy UI `/agents` preserved for compatibility). | `core`, `intelligence`, `security` |
| `security` | `active` | Phase 1.5/2.0/2.1 security foundation (secret validation, HTTP security headers, trusted hosts, payload limits, log redaction), user identity, Argon2id/JWT auth, rotating refresh sessions, CSRF guards, and RBAC; autonomy gates planned later. | `core` |

## Adding Functionality to a Scaffolded Module

When promoting a module from `scaffolded` to `active`:

1. Define typed domain models and service protocols inside the module.
2. Expose only the stable public interface in `<module>/__init__.py`.
3. Update `MODULE_STATUS = "active"` in `<module>/__init__.py` and `backend/src/nexa_ai/core/registry.py`.
4. Add isolated unit tests under `backend/tests/unit/` and API tests under `backend/tests/api/` (if exposed over HTTP).
5. Document any database schema changes via an Alembic migration (`alembic revision --autogenerate`).
