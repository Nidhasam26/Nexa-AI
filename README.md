# NEXA-AI — Beyond Artificial Conversation

A **Knowledge-Based Intelligent AI Assistant** that combines structured knowledge representation, deterministic reasoning, contextual understanding, hybrid retrieval, persistent memory, source-grounded web research, and controlled tool execution inside one unified conversational experience.

> **Release Status:** Overall & Production Release Verdict: **CONDITIONAL PASS** | College Demonstration: **PASS / Ready** — see [`FINAL-PRODUCT-ACCEPTANCE-REPORT.md`](FINAL-PRODUCT-ACCEPTANCE-REPORT.md) and [`KNOWN-LIMITATIONS.md`](KNOWN-LIMITATIONS.md) for verified deployment conditions.

---

## Table of Contents

1. [Project Introduction](#1-project-introduction)
2. [Problem Statement](#2-problem-statement)
3. [Project Objectives](#3-project-objectives)
4. [What Makes NEXA-AI Different](#4-what-makes-nexa-ai-different)
5. [Core Capabilities](#5-core-capabilities)
6. [Knowledge Intelligence Engine](#6-knowledge-intelligence-engine)
7. [Cognitive Intelligence Engine](#7-cognitive-intelligence-engine)
8. [System Architecture Overview](#8-system-architecture-overview)
9. [Technology Stack](#9-technology-stack)
10. [How Knowledge Is Acquired and Updated](#10-how-knowledge-is-acquired-and-updated)
11. [How Reasoning and Evidence Grounding Work](#11-how-reasoning-and-evidence-grounding-work)
12. [Natural-Language Interaction Examples](#12-natural-language-interaction-examples)
13. [Installation and Configuration](#13-installation-and-configuration)
14. [How to Run the Application Locally](#14-how-to-run-the-application-locally)
15. [Demo Scenarios](#15-demo-scenarios)
16. [Testing and Verification Summary](#16-testing-and-verification-summary)
17. [Security Considerations](#17-security-considerations)
18. [Known Limitations](#18-known-limitations)
19. [Future Improvements](#19-future-improvements)
20. [Repository Structure](#20-repository-structure)
21. [Contribution and Licensing Information](#21-contribution-and-licensing-information)

---

## 1. Project Introduction

**NEXA-AI** is built around a simple guiding principle: *an intelligent assistant should not merely generate plausible sentences — it should build, verify, reason over, and explain structured understanding.*

Rather than exposing fragmented chatbots or raw LLM wrappers, NEXA-AI presents **one unified intelligent assistant** centered on a modern conversational workspace (`/chat`). Beneath that unified interface, every turn coordinates two complementary subsystems — a **Knowledge Intelligence Engine** (authoritative structured knowledge, knowledge graphs, declarative rules, and deterministic inference) and a **Cognitive Intelligence Engine** (intent routing, planning, memory, controlled tools, external research, and draft verification).

---

## 2. Problem Statement

Conventional LLM-powered chatbots suffer from systemic weaknesses in domains where correctness, traceability, and safety matter:

1. **Unverified Hallucinations:** Free-form language models frequently invent confident claims without distinguishing verified records from model priors or flagging missing evidence.
2. **Non-Deterministic Rule & Policy Logic:** Threshold decisions (such as academic eligibility rules, numerical boundaries, or policy checks) are unreliable when delegated to probabilistic text completion instead of deterministic inference.
3. **Unsafe Tool Invocation:** Giving language models unrestricted shell or write access introduces security, SSRF, and data-corruption risks.
4. **Lack of Structured Evolution & Provenance:** Plain conversation history cannot systematically supersede outdated facts, track conflicts across sources, or cite which exact rule and premise produced an answer.
5. **Weak Tenant & Privacy Controls:** Production AI assistants require strict per-user isolation, secret/PII screening prior to persistence, and protection of system-level rules from accidental user overwrite.

---

## 3. Project Objectives

- Build **one unified Knowledge-Based Intelligent AI Assistant** without cluttered multi-agent builder interfaces.
- Persist structured entities, typed relations, facts, epistemic states (`verified`, `unverified`, `derived`), and source provenance in PostgreSQL.
- Support both manual structured management (`/knowledge`, `/rules`) and explicit **Autonomous Conversational Knowledge Acquisition** (`"Remember that ..."`, `"Update ..."`, `"Forget ..."`) while leaving casual statements isolated from the knowledge base.
- Evaluate declarative `IF / THEN` rules deterministically via stratified forward chaining and bounded backward chaining, independent of any external LLM provider.
- Ground conversational turns in hybrid retrieval (PostgreSQL graph + lexical segments + optional Qdrant vectors), safe read-only tool execution, SSRF-guarded external web research, and draft verification.
- Deliver clear explainability (`Knowledge Evidence` disclosure, epistemic badges, conflict alerts, citations, and honest `"Verification Warning"` / insufficient-evidence reporting).
- Enforce strong authentication, CSP nonces, XSS/SSRF defenses, owner isolation, encrypted backup/restore drills, and single-node Docker production hardening.

---

## 4. What Makes NEXA-AI Different

| Dimension | Conventional Chatbot / RAG Wrapper | NEXA-AI Unified Assistant |
| --- | --- | --- |
| **Core Identity** | Prompt wrapper over an LLM | Dual-engine **Knowledge + Cognitive** architecture |
| **Knowledge Storage** | Unstructured text chunks only | Typed entities, relations, SPO facts, provenance, epistemic state & document segments |
| **Policy & Threshold Logic** | Probabilistic LLM guessing | Deterministic Datalog-style `IF / THEN` rule evaluation (`persist_derived=False` during turns) |
| **Conversational Learning** | No distinction between casual chat and durable facts | Explicit opt-in intents (`Remember` / `Update` / `Forget`) vs. casual statement isolation |
| **Contradictions & Gaps** | Often smoothed over silently | Explicit conflict badges, superseded archival, and `Insufficient Evidence` honesty |
| **Verification** | Unchecked output text | Post-draft verification + qualification checks (`Verification Warning` when qualified without full repair) |
| **Tools & Research** | Unbounded or simulated tools | Typed tool registry, `standard_user` authorization policies, math/code tools, SSRF IP-pinned research |

---

## 5. Core Capabilities

- **Unified Conversational Workspace (`/chat`):** Real-time SSE token streaming and turn cancellation, conversation search and persistent PostgreSQL history, file attachments, starter prompts, and the reactive `NexaMascot` tied directly to idle, thinking, retrieving, reasoning, and completion states.
- **Autonomous & Manual Knowledge Management (`/knowledge`, `/chat`):** Acquire knowledge from natural-language teaching instructions or uploaded JSON bundles, CSV SPO triples, Markdown, plain text, PDF, DOCX, and XLSX files.
- **Declarative Rules & Deterministic Reasoning (`/rules`):** Guided visual builder and AST JSON rule editor with versioned updates, enable/disable toggles, and interactive forward-reasoning preview.
- **Explainable Evidence & Verification Panels:** Collapsible `Knowledge Evidence` and `Tool Activity` disclosures showing fact counts, inferred conclusions, emitted flags, unresolved conflicts, web citations, and qualification warnings.
- **Consent-Based Persistent Memory:** Recognizes durable user preferences (e.g., `"Remember that I prefer concise bullet summaries."`), asks for explicit approval before persisting, and surfaces saved memories under `/account`.
- **Cognitive Problem Solving:** Handles spreadsheet anomaly analysis, `math.evaluate_expression` calculations, `code.analyze_snippet` static reviews, structured comparisons, and multi-step planning.
- **SSRF-Guarded External Web Research (Configurable):** Searches Wikimedia and arXiv via keyless `public_web` (or commercial Tavily / Brave when configured), synthesizes cross-source findings with clickable citations, and blocks loopback/private URLs.
- **Workspace Activity & System Telemetry (`/activity`, `/account`, `/admin`):** Timeline of conversations, sources, and rules; account security settings; and backend health/readiness telemetry at `/admin`.

---

## 6. Knowledge Intelligence Engine

Located primarily under `backend/src/nexa_ai/knowledge/`, this engine serves as NEXA-AI's authoritative memory of structured domain knowledge and deterministic logic:

- **Knowledge Graph & Epistemic Model:** Normalizes entities, typed relations, reified Subject–Relation–Object facts, document sources, and chunk segments in PostgreSQL (Alembic head `f2a3b4c5d6e7`). Each fact tracks verification status (`verified` vs. user-provided `unverified` vs. `derived`), scope (`system` vs. private owner), and lifecycle (`active`, `superseded`, `archived`).
- **Declarative Rules & Deterministic Inference (`rules.py`, `inference.py`):** Evaluates range-restricted `IF / THEN` AST rules using stratified forward chaining and bounded backward chaining with numeric normalization and safe comparisons — **zero `eval()` or arbitrary code execution**.
- **Conflict & Provenance Tracking:** Preserves links back to source documents, excerpts, premises, and rule identifiers so conclusions remain auditable and conflicting claims are surfaced rather than overwritten silently.
- **Optional Qdrant Vector Index (`semantic.py`):** Uses a transactional outbox worker to embed document segments (`gemini-embedding-001`, 768 dimensions) into Qdrant collections with strict tenant filtering. When Qdrant is not configured, retrieval falls back cleanly to PostgreSQL graph and lexical search.

---

## 7. Cognitive Intelligence Engine

Located under `backend/src/nexa_ai/intelligence/`, `reflection/`, `memory/`, `research/`, `tools/`, and `execution/`, this engine governs how NEXA-AI understands requests and assembles grounded responses:

- **Turn Orchestrator (`orchestration.py`):** Executes a coordinated pipeline for both streaming SSE and non-streaming turns while enforcing read-only grounding (`persist_derived=False` on ordinary turns so chat cannot pollute authoritative storage with temporary inferences).
- **Intent Classification & Routing (`routing.py`):** Distinguishes casual conversation, `knowledge_acquisition` (`Remember` / `Update` / `Forget`), deterministic rule evaluation, graph lookup, document analysis, math/coding tasks, research requests, and persistent memory proposals.
- **Controlled Tool Execution (`tools/`, `execution/`):** Typed tool contracts (`knowledge.*`, `math.evaluate_expression`, `code.analyze_snippet`) authorized per role and executed inside fail-closed wrappers with bounded context injection (`<untrusted_knowledge_data>`, `<untrusted_tool_observations>`).
- **Draft Verification & Qualification (`reflection/verification.py`):** Checks generated answers against retrieved evidence and constraints, marking ungrounded claims for qualification (`status="warnings"`, amber `"Verification Warning"` badge) without mislabeling unrepaired outputs as verified.

---

## 8. System Architecture Overview

```text
Browser (Next.js 16 App Router on http://127.0.0.1:3000)
  │
  ├── Pages: /, /login, /register, /chat, /knowledge, /rules, /activity, /account, /admin
  └── Server-side BFF Proxy (/api/v1/* -> http://127.0.0.1:8000)
        │
        ▼
FastAPI Modular Monolith (backend/src/nexa_ai, 14 active modules)
  ├── Security & Sessions: Argon2id, HS256 JWT, rotating HttpOnly cookies, CSRF
  ├── Cognitive Intelligence Engine
  │     ├── Intent Routing & Planning
  │     ├── Memory Service (user-approved preferences)
  │     ├── Controlled Tools (knowledge.*, math.evaluate_expression, code.analyze_snippet)
  │     ├── SSRF-Guarded Web Research (public_web / Tavily / Brave)
  │     └── Response Verification & Qualification
  ├── Knowledge Intelligence Engine
  │     ├── Knowledge Acquisition (JSON, CSV, MD/TXT, PDF, DOCX, XLSX + chat learning)
  │     ├── Knowledge Grounding Service (Graph + Lexical + Optional Qdrant, persist_derived=False)
  │     └── Deterministic Inference Engine (Stratified Forward & Bounded Backward Chaining)
  └── Inference Provider Layer
        ├── GeminiInferenceProvider (live streaming & embeddings)
        ├── MockInferenceProvider (deterministic offline testing)
        └── None (deterministic rules, KG & insufficient-knowledge diagnostics without LLM)
        │
        ├──► PostgreSQL 16 (Authoritative relational store, knowledge graph, rules, history)
        └──► Qdrant v1.13.4 (Optional secondary semantic vector index)
```

All **14 backend packages** (`agents`, `api`, `communication`, `core`, `execution`, `inference`, `intelligence`, `knowledge`, `memory`, `monitoring`, `reflection`, `research`, `security`, `tools`) are active modules inside the modular monolith. Backend agent APIs and the unlinked `/agents` route remain intact for compatibility, while user-facing navigation exposes one unified assistant experience.

---

## 9. Technology Stack

| Layer | Verified Tools & Versions |
| --- | --- |
| **Backend Runtime & API** | Python `3.12.6`, FastAPI `0.165.1`, Pydantic `2.14.4` (`pydantic-settings`), Uvicorn `0.55.0`, HTTPX `0.29.0` |
| **Database & Migrations** | PostgreSQL 16 (`postgres:16-alpine`), SQLAlchemy `2.1.9`, Alembic `1.20.1` (`psycopg 3.3.9`), head `f2a3b4c5d6e7` |
| **Auth & Security** | `argon2-cffi 25.1.0`, `PyJWT 2.15.1`, rotating HttpOnly cookies, double-submit CSRF, per-request CSP nonces |
| **Semantic Store (Optional)** | Qdrant `v1.13.4` (`qdrant/qdrant:v1.13.4`), `gemini-embedding-001` (`768` dimensions) via transactional outbox |
| **LLM Inference (Configurable)** | Google Gemini (`gemini-3.5-flash-lite` default when `NEXA_INFERENCE_PROVIDER=gemini`), `mock`, or `none` |
| **Frontend** | Node.js `v24.18.1` (`npm 11.16.0`), Next.js `16.5.1` (App Router, `output: "standalone"`), React `19`, TypeScript `5.x`, Tailwind CSS `4.x` |
| **Testing & Static Analysis** | Pytest `8.4.2`, Ruff `0.17.6`, Mypy `1.20.2` (strict); Node native test runner (`node --test`), `tsc --noEmit`, ESLint, Playwright |
| **Containers & Proxy** | Docker Compose (`docker-compose.yml`, `docker-compose.prod.yml`), Nginx reverse proxy (`infrastructure/nginx/nexa-ai.conf`), AES-256 encrypted backup/restore scripts |

---

## 10. How Knowledge Is Acquired and Updated

NEXA-AI separates explicit knowledge management from ordinary chat so stray remarks never silently corrupt stored knowledge:

1. **Structured File & API Acquisition:** Users can import structured JSON bundles, CSV Subject–Relation–Object triples, Markdown, plain text, PDF, DOCX, and XLSX spreadsheets from `/knowledge` or directly inside `/chat` attachments. Upload parsers enforce streaming size limits, ZIP-bomb decompression bounds, XML DTD/XXE rejection, and encrypted-PDF checks.
2. **Casual Statements Stay Conversational:** Typing `"Zorvan has 68% attendance."` without an explicit instruction is treated as conversational context and is **not** automatically persisted to the knowledge base.
3. **Explicit Conversational Teaching (`Remember that ...`):** Typing `"Remember that Zorvan has 68% attendance."` triggers `knowledge_acquisition` routing, extracts structured facts after PII/secret validation, and saves them as **user-provided, `unverified` knowledge** linked to conversation provenance without falsely claiming independent verification.
4. **Updates Supersede Prior Values (`Update ...`):** Typing `"Update Zorvan's attendance to 82%."` archives superseded active facts (`archived`) rather than leaving stale contradictory values active during reasoning.
5. **Topic-Scoped Removal (`Forget ...`):** Explicitly forgetting a topic archives matching user facts/rules scoped strictly to that owner, while leaving unrelated records and `system`-scope rules untouched.

---

## 11. How Reasoning and Evidence Grounding Work

1. **Hybrid Retrieval:** Given a question, NEXA-AI identifies candidate entities/topics, queries PostgreSQL active facts and graph neighbors, searches accessible document segments, and (if Qdrant is configured) performs tenant-filtered vector similarity search.
2. **Deterministic Forward & Backward Chaining:** Matching declarative `IF / THEN` rules execute deterministically over active facts (for example, `attendance < 75 -> examination-eligibility = ineligible`). Numeric comparisons normalize percentage/numeric strings consistently, and chat-turn inference enforces `persist_derived=False`.
3. **Conflict Detection:** If active facts disagree across sources or turns, NEXA-AI surfaces unresolved conflicts prominently inside `Knowledge Evidence` instead of guessing silently.
4. **Epistemic Transparency & Verification:** Assistant bubbles distinguish **Stored Fact**, **Inferred Conclusion**, **Rule Activated**, **Conflicting Knowledge**, **Insufficient Evidence**, external **Web Sources**, and **Verification Warning** when draft verification requires qualification.

---

## 12. Natural-Language Interaction Examples

The following interactions are drawn directly from verified end-to-end tests:

- **Teach vs. Casual Statement:**
  - Casual: `"Zorvan has 68% attendance."` -> Responds conversationally without persisting a KB record.
  - Explicit: `"Remember that Zorvan has 68% attendance."` -> Routed to **Knowledge Acquisition**, persists `unverified` user fact with provenance.
- **Deterministic Eligibility Evaluation:**
  - With rule `attendance < 75 -> ineligible` stored: asking about Zorvan's examination eligibility at `68%` derives `ineligible`, citing the premise fact and rule; updating attendance to `82%` removes the `ineligible` derivation.
- **Calculation & Code Review Beyond Fact Lookup:**
  - `"Calculate the monthly expenses and identify where most money is spent: Rent: 1800, Food: 650, Travel: 420, Utilities: 280."` -> Executes `math.evaluate_expression` (`3,150`, identifies Rent as highest).
  - `"Review this Python code, identify bugs, and suggest corrections."` (with a Python snippet) -> Executes `code.analyze_snippet` and reports mutable default arguments, `== None`, and bare `except:`.
- **Source-Grounded Web Research:**
  - When `NEXA_RESEARCH_ENABLED=true` (`public_web`): `"Research retrieval-augmented generation and prepare a concise report with source citations."` -> Returns synthesized findings with verified clickable Wikimedia/arXiv links. When disabled, NEXA-AI reports honestly that live web search is unavailable/disabled.

---

## 13. Installation and Configuration

### Prerequisites

- **Python** `>=3.12` (verified on `3.12.6`)
- **Node.js** `>=22` / `npm` (verified on Node `v24.18.1`, npm `11.16.0`)
- **Docker** with Docker Compose (for local PostgreSQL and optional Qdrant containers)

### Step 1 — Configure Environment Variables

Copy `.env.example` to `.env` in the repository root and replace placeholder secrets (`NEXA_SECRET_KEY`, `POSTGRES_PASSWORD`, `NEXA_DATABASE_URL`):

```powershell
cd NEXA-AI
Copy-Item .env.example .env
```

Recommended local development settings in `.env`:
- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_PORT=5432` (or your mapped host port; update `NEXA_DATABASE_URL` to match).
- `NEXA_SECRET_KEY` — Generate a strong random secret (`python -c "import secrets; print(secrets.token_urlsafe(48))"`).
- `NEXA_INFERENCE_PROVIDER` — Defaults to `none` in `.env.example`. Use `mock` for deterministic offline demos, or `gemini` together with `NEXA_GEMINI_API_KEY` (and `NEXA_EMBEDDING_PROVIDER=gemini` if enabling vector embeddings) for live Gemini responses.
- `NEXA_SECURITY_SHARED_BFF_PROXIES=127.0.0.1,::1` — Recommended locally when browser traffic goes through the Next.js `/api/v1` BFF proxy.
- `NEXA_QDRANT_URL=` — Leave blank unless running Qdrant; set `http://127.0.0.1:6333` when starting the optional Qdrant container.
- `NEXA_RESEARCH_ENABLED=false` / `NEXA_RESEARCH_SEARCH_PROVIDER=none` — Set `true` and `public_web` (keyless Wikimedia/arXiv) or `tavily` / `brave` (with `NEXA_RESEARCH_SEARCH_API_KEY`) to enable external web research.

> **Never commit `.env`, `.env.production`, API keys, database passwords, or TLS private keys.**

### Step 2 — Start Backing Services (PostgreSQL & Optional Qdrant)

```powershell
# Required: PostgreSQL 16
docker compose --profile db up -d

# Optional: Qdrant semantic vector database
docker compose --profile vector up -d
```

*(Note: `docker-compose.yml` binds PostgreSQL to `127.0.0.1:${POSTGRES_PORT:-5432}` and Qdrant to `127.0.0.1:${QDRANT_HTTP_PORT:-6333}`.)*

### Step 3 — Backend Virtual Environment & Database Migrations

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# Apply schema migrations and verify schema state
.\.venv\Scripts\python.exe -m alembic -c alembic.ini upgrade head
.\.venv\Scripts\python.exe -m alembic -c alembic.ini check
```

Expected check output: `No new upgrade operations detected.` (`f2a3b4c5d6e7`).

### Step 4 — Frontend Dependencies

```powershell
cd frontend
npm install
```

---

## 14. How to Run the Application Locally

Run the backend and frontend from two terminals:

**Terminal 1 — FastAPI Backend (`http://127.0.0.1:8000`):**

```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn nexa_ai.main:app --app-dir src --host 127.0.0.1 --port 8000
```

Verify backend health and readiness:
- Liveness: `http://127.0.0.1:8000/api/v1/health` (or `/api/v1/health/live`)
- Readiness: `http://127.0.0.1:8000/api/v1/health/ready` -> expects HTTP `200` with `"status": "ready"`

**Terminal 2 — Next.js Frontend (`http://127.0.0.1:3000`):**

```powershell
cd frontend
npm run dev
```

*(Note: `frontend/next.config.ts` sets `output: "standalone"`. After running `npm run build`, standalone production output is generated at `frontend/.next/standalone/server.js`, or use `npm run dev` during local interactive demos.)*

Open **`http://127.0.0.1:3000/login`** in your browser to register an account and enter `/chat`.

---

## 15. Demo Scenarios

See **[`FINAL-DEMO-GUIDE.md`](FINAL-DEMO-GUIDE.md)** for the full step-by-step live demonstration script (**Scenarios A–J**), expected system behavior, and what each scenario proves:

- **Scenario A:** Unified product & authentication introduction (`/login`, `/register`, `/chat`, `NexaMascot`)
- **Scenario B:** Ordinary chat vs. casual statements (confirming non-persisted casual text)
- **Scenario C:** Explicit conversational teaching (`"Remember that ..."`)
- **Scenario D:** Cross-conversation recall persistence (`New Chat` lookup)
- **Scenario E:** Fact updates & superseded archival (`"Update ..."`) + topic forget
- **Scenario F:** Deterministic `IF / THEN` rule-based reasoning (`68%` ineligible vs `82%` eligible)
- **Scenario G:** Evidence provenance, epistemic badges & conflict disclosure
- **Scenario H:** Document & spreadsheet upload acquisition + trend/anomaly Q&A
- **Scenario I:** SSRF-guarded external web research & clickable citations (plus honest unavailability when disabled)
- **Scenario J:** Cognitive tasks beyond fact lookup (math calculation, Python bug review, persistent user memory)

---

## 16. Testing and Verification Summary

All figures below reflect **strictly post-final-edit runs** documented in [`FINAL-PRODUCT-ACCEPTANCE-REPORT.md`](FINAL-PRODUCT-ACCEPTANCE-REPORT.md):

| Check / Suite | Result (Post-Final-Edit) | Notes |
| --- | --- | --- |
| Backend Lint & Strict Mypy (`ruff check`, `mypy`) | **PASS** (`0` errors) | Covers `124` source files + test suites |
| Backend Unit & API (`pytest tests/unit tests/api -q`) | **400 passed, 0 failed** | Knowledge, rules, acquisition, routing, tools, verification, research, auth, security |
| Alembic Schema Consistency (`alembic -c alembic.ini check`) | **PASS** | `f2a3b4c5d6e7` matches SQLAlchemy models cleanly |
| PostgreSQL + Backend + Live Gemini Integration | **83 passed, 1 skipped** | Runs with `NEXA_QDRANT_URL` unset (1 optional Qdrant test skipped); includes all `6` `test_gemini_live_integration.py` tests |
| Live Qdrant Integration (`NEXA_QDRANT_URL=http://127.0.0.1:6333`) | **3 passed, 0 failed** | `test_qdrant_live_integration.py` (`2`) + `test_knowledge_postgres.py -k qdrant` (`1`) |
| Isolated Live Research (`test_research_live_integration.py`) | **1 passed, 0 failed** | Real Wikimedia/arXiv search + SSRF validation (`5.36s`) |
| Frontend Typecheck, Lint, Unit & Production Build | **PASS — 67 passed, 0 failed** | `tsc --noEmit`, `eslint .`, `node --test tests/unit/*.test.ts`, `next build` (`13/13` routes) |
| Mock / PostgreSQL Playwright E2E (`11` specs) | **27 passed, 0 failed** | Standalone `server.js` + `MockInferenceProvider` + PostgreSQL |
| Live Chromium E2E Acceptance (`5` specs) | **5 passed, 0 failed** | `live-gemini-acceptance`, `live-conversational-learning-acceptance`, `live-natural-knowledge-building`, `live-real-web-research`, `live-cognitive-scenarios` |
| Production Docker Compose & Backup/Restore Drills | **PASS** | Validated `docker-compose.prod.yml` + isolated encrypted PG & Qdrant backup/restore drills (`PG_BACKUP_RESTORE_OK`, `QDRANT_BACKUP_RESTORE_OK`) |

---

## 17. Security Considerations

- **Authentication & Session Protection:** Argon2id password hashing, short-lived HS256 JWT access tokens held in browser memory, rotating `HttpOnly` refresh cookies (`SameSite=lax`), double-submit CSRF tokens, bounded concurrent sessions (`10`), and single/all-session revocation.
- **Tenant & System Boundaries:** Server-side ownership checks isolate private conversations, facts, rules, sources, memories, proposals, and tool executions, using anti-enumeration `404` responses and protecting `system`-scoped records from user edits.
- **Browser & Transport Hardening:** Per-request cryptographic CSP nonces without `unsafe-eval`, zero `dangerouslySetInnerHTML`/`innerHTML`, HTTP(S)-only Markdown link allowlist, `X-Frame-Options: DENY`, `nosniff`, and server-level HSTS in `infrastructure/nginx/nexa-ai.conf`.
- **SSRF, Upload & Privacy Guards:** Web research pins resolved public IPs and blocks loopback/private network addresses; file uploads enforce streaming size limits, ZIP-bomb caps, XML DTD/XXE rejection, and encrypted-PDF blocking; autonomous acquisition and memory creation screen PII/secret patterns prior to persistence; backup scripts avoid leaking credentials via container CLI arguments or logs.

---

## 18. Known Limitations

NEXA-AI carries a **CONDITIONAL PASS** verdict for public production deployment due to explicit single-node architectural boundaries and external operator prerequisites documented in [`KNOWN-LIMITATIONS.md`](KNOWN-LIMITATIONS.md) and [`RELEASE-READINESS-CHECKLIST.md`](RELEASE-READINESS-CHECKLIST.md):

1. **Single-Worker Deployment (`WEB_CONCURRENCY=1`):** In-memory rate limiters, single-flight turn guards, and the semantic outbox worker are process-local; horizontal multi-worker scaling requires adding shared external coordination (not part of the current architecture).
2. **External TLS Certificates & Domain Setup:** Operators must provide valid certificates (`fullchain.pem`, `privkey.pem`) and update domain placeholders in `infrastructure/nginx/nexa-ai.conf` before exposing HTTPS externally.
3. **Optional Qdrant & Inference/Search Providers:** Full conversational synthesis needs `mock` or `gemini` (`NEXA_GEMINI_API_KEY`); keyless `public_web` web research relies on public Wikimedia/arXiv rate limits unless a commercial provider key (`NEXA_RESEARCH_SEARCH_API_KEY` for Tavily/Brave) is supplied.
4. **Backup Scheduling & Off-Host Replication:** Encrypted PostgreSQL and Qdrant backup/restore scripts exist and are restore-tested, but scheduled execution and off-host storage remain operator responsibilities.
5. **Telemetry-Only Admin Console (`/admin`):** Displays health and readiness telemetry rather than user-role management UI.

---

## 19. Future Improvements

- Multi-worker rate limiting, distributed turn locking, and queue coordination (e.g., external shared state) to relax `WEB_CONCURRENCY=1`.
- Extended user/role management workflows inside `/admin` alongside audit log filtering.
- Expanded enterprise connectors and richer multi-hop knowledge-graph visualizations directly inside `/knowledge`.
- Automated CI scheduling for off-host encrypted backup verification drills.

---

## 20. Repository Structure

```text
NEXA-AI/
├── backend/
│   ├── alembic/                      # Database migrations (head: f2a3b4c5d6e7)
│   ├── pyproject.toml                # Backend package metadata, Ruff/Mypy/Pytest settings
│   ├── src/nexa_ai/                  # 14 modular monolith packages:
│   │   ├── agents/                   # Internal agent specs & compatibility policies
│   │   ├── api/                      # FastAPI routers, schemas, auth/rate-limit deps
│   │   ├── communication/            # Conversations, messages, SSE lifecycle & event bus
│   │   ├── core/                     # Settings, structured logging, exceptions, DB/Alembic
│   │   ├── execution/                # Sandboxed tool execution & read-only handlers
│   │   ├── inference/                # Provider protocol, Gemini & Mock inference providers
│   │   ├── intelligence/             # TurnOrchestrator, KnowledgeGroundingService, routing
│   │   ├── knowledge/                # Entities, relations, facts, acquisition, rules, inference, semantic outbox
│   │   ├── memory/                   # Consent-based persistent user memory
│   │   ├── monitoring/               # Health, readiness & telemetry diagnostics
│   │   ├── reflection/               # Answer verification & qualification checks
│   │   ├── research/                 # SSRF-guarded external search & citations
│   │   ├── security/                 # Users, Argon2id/JWT auth, sessions, CSRF, audit events
│   │   └── tools/                    # Typed tool contracts & authorization registry
│   └── tests/                        # unit/, api/, integration/
├── frontend/
│   ├── next.config.ts                # Standalone Next.js config + security headers
│   ├── package.json                  # Frontend scripts & dependencies
│   ├── src/
│   │   ├── app/                      # Pages (/, /login, /register, /chat, /knowledge, /rules, /activity, /account, /admin, legacy /agents) + /api BFF
│   │   ├── components/               # activity, agents, auth, brand, chat, dashboard, knowledge, memory, ui
│   │   ├── lib/                      # API clients, SSE parser, metadata guards, AST helpers
│   │   └── types/                    # TypeScript API & grounding contracts
│   └── tests/                        # unit/ (node --test) and e2e/ (16 Playwright specs)
├── infrastructure/
│   ├── docker/                       # backend.Dockerfile, frontend.Dockerfile, qdrant.Dockerfile
│   ├── nginx/                        # nexa-ai.conf (TLS + HSTS reverse proxy)
│   └── scripts/                      # backup/restore_postgres.(ps1|sh) & backup/restore_qdrant.(ps1|sh)
├── docs/                             # Handover, user guide, architecture ADRs, operations runbook, reports/
│   └── reports/                      # Historical milestone, audit & review reports
├── FINAL-PRODUCT-ACCEPTANCE-REPORT.md
├── RELEASE-READINESS-CHECKLIST.md
├── FINAL-DEMO-GUIDE.md
├── KNOWN-LIMITATIONS.md
├── docker-compose.yml                # Profile-gated local Postgres & Qdrant
├── docker-compose.prod.yml           # Hardened single-node production stack
├── .env.example                      # Secret-free local env template
└── .env.production.example           # Secret-free production env template
```

---

## 21. Contribution and Licensing Information

- **Contributions:** External contributions, issue reports, and review feedback for **NEXA-AI** are welcome once coordinated with the repository maintainer ([github.com/Nidhasam26/Nexa-AI](https://github.com/Nidhasam26/Nexa-AI)). Never include credentials, `.env` files, database dumps, or private keys in issues or pull requests.
- **Licensing:** No open-source license file has been added to this repository at this time. All rights remain with the repository author until an explicit license is chosen and added.

---

### Additional Documentation & Reports

- [Final Product-Wide Acceptance Report](FINAL-PRODUCT-ACCEPTANCE-REPORT.md)
- [Release Readiness Checklist](RELEASE-READINESS-CHECKLIST.md)
- [Final Demonstration Guide (Scenarios A–J)](FINAL-DEMO-GUIDE.md)
- [Known Limitations & Release Conditions](KNOWN-LIMITATIONS.md)
- [Release Handover & Operations Overview](docs/RELEASE-HANDOVER.md)
- [Architecture & Knowledge/Reasoning Deep Dive](docs/architecture/knowledge-and-reasoning.md)
- [Production Operations Runbook](docs/operations/production-runbook.md)
