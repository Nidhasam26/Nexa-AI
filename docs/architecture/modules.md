# Nexa-AI Architectural Module Registry

Every backend package under `backend/src/nexa_ai/` represents a real, implemented architectural boundary. This registry mirrors `GET /api/v1/system/modules` (`core/registry.py`).

Empty legacy placeholder packages (`perception`, `input_processing`, `reasoning`, `planning`, `decision`, `learning`) were consolidated into the owning active engines below rather than keeping empty stub directories.

## Consolidated Responsibility Map

| Previous Placeholder | Active Owning Module(s) |
| --- | --- |
| `perception` | `intelligence` (`extract_perception_terms`), `communication` (`Message`) |
| `input_processing` | `intelligence` (delimiter sanitization, `routing`), `api/v1/*` schemas, `research/safety.py` |
| `planning` | `intelligence` (`CognitiveExecutionPlan`, bounded `PLAN -> ACT -> OBSERVE -> VERIFY` loop) |
| `reasoning` | `knowledge` (`rules.py`, `inference.py`, `inference_service.py`, `graph.py`), `intelligence` (`grounding.py`) |
| `decision` | `intelligence` (`routing.py`, epistemic gates), `tools` (`ToolPolicyEvaluator`), `reflection` (`verification.py`) |
| `learning` | `memory` (`MemoryService`, `MemoryProposal`, explicit consent persistence) |

## Module Inventory (14 Active Modules)

| Module | Status | Responsibility | Primary Dependencies |
| --- | --- | --- | --- |
| `api` | `active` | Versioned FastAPI routers (`/api/v1`), request correlation middleware, CORS, validation schemas, and standardized JSON error envelopes. | `core`, `monitoring` |
| `core` | `active` | Environment-driven Pydantic settings, structured JSON/console logging, typed exceptions, SQLAlchemy 2.0 `Base`/`DatabaseManager`, `UnitOfWork`, and module registry. | Standard library, Pydantic, SQLAlchemy |
| `intelligence` | `active` | Cognitive intelligence, perception term extraction, intent routing, bounded internal `PLAN -> ACT -> OBSERVE -> VERIFY` loop, knowledge-first grounding, and turn orchestration (including LLM-independent deterministic synthesis when `NEXA_INFERENCE_PROVIDER=none`). | `core`, `knowledge`, `communication`, `inference`, `memory`, `reflection`, `research`, `tools`, `execution`, `agents` |
| `inference` | `active` | Provider-agnostic AI inference contracts (non-streaming & SSE delta streaming), typed provider errors, deterministic mock provider, and async HTTPX Google Gemini adapter. | `core` |
| `memory` | `active` | Short-term conversational continuity and owner-isolated persistent memory items with privacy filters and user consent proposals. | `core`, `intelligence` |
| `knowledge` | `active` | Knowledge Intelligence Engine: entities, relations, facts, provenance, JSON/CSV/document acquisition, bounded graph traversal, declarative AST rules, deterministic forward/backward inference, hybrid lexical+Qdrant search with RRF/reranking, and Qdrant outbox worker. | `core` (PostgreSQL, Qdrant) |
| `tools` | `active` | Tool contracts, schema registry, authorization policies, and MCP-compatible tool schema discovery (`tools/list`). | `core` |
| `execution` | `active` | Controlled tool invocation engine, human approval gates, timeouts, cancellation, and read-only knowledge/compute handlers. | `core`, `tools`, `security` |
| `reflection` | `active` | Synchronous verification of draft responses against retrieved facts, rule traces, tool outcomes, and conflicts with bounded self-correction. | `core`, `inference` |
| `research` | `active` | SSRF-safe public web research with off-loop DNS/IP pinning, host hygiene, cross-source discrepancy checks, and sanitized citations. | `core`, `inference`, `intelligence` |
| `communication` | `active` | Internal async event dispatcher, bounded background task manager, application lifecycle coordinator, and owner-scoped conversations & messages. | `core`, `security` |
| `agents` | `active` | Built-in unified assistant agent & legacy private agent specs, CRUD, policy resolution, and compatibility configuration. | `core`, `intelligence`, `security` |
| `security` | `active` | Secret validation, HTTP security headers, trusted hosts, payload limits, log redaction, Argon2id/JWT auth, rotating refresh sessions, CSRF guards, and RBAC. | `core` |
| `monitoring` | `active` | Process health/readiness probes, operational latency/outcome telemetry, security audit subscriber, and admin diagnostics with structured alerts. | `core`, `security`, `knowledge` |
