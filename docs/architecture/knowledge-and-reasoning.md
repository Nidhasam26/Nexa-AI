# Knowledge, Reasoning, Grounding & Tool Architecture

This document details how NEXA-AI integrates its structured knowledge base, declarative rule engine, deterministic inference, controlled tool runtime, LLM generation, and evidence provenance UI.

---

## Core Design Principle: Deterministic Reasoning vs. LLM Language Generation

In NEXA-AI, **the LLM never acts as the source of truth or logic engine**:

| Responsibility | Handled By | Guarantee |
| --- | --- | --- |
| Fact storage & provenance | PostgreSQL + `KnowledgeService` | Owner-isolated, versioned SPO facts linked to `KnowledgeSource` evidence |
| Rule evaluation & derivation | `KnowledgeInferenceService` (Datalog engine) | Deterministic, range-restricted, stratified forward/backward chaining (`eval`/`exec` impossible) |
| Graph traversal | `KnowledgeGraphService` | Bounded BFS / shortest path (`depth <= 6`, `nodes <= 500`, `edges <= 1000`) |
| Safe tool execution | `ToolRegistry` + `ToolExecutionEngine` | Fail-closed policy enforcement (`standard_user`), schema validation, timeouts |
| Natural-language synthesis | `InferenceProvider` (`mock` / `gemini`) | Receives sanitized, untrusted-data-fenced grounding + tool context; cannot write KB state |

During chat turns, `KnowledgeGroundingService` enforces `persist_derived=False` server-side so hypothetical or derived facts never silently mutate stored PostgreSQL knowledge.

---

## Architectural Subsystems

### 1. Knowledge Acquisition (`backend/src/nexa_ai/knowledge/acquisition.py`)

`KnowledgeAcquisitionService` ingests knowledge atomically within a PostgreSQL transaction using canonical advisory/row lock ordering:
- **Structured JSON Bundle** (`/api/v1/knowledge/acquire/json-bundle`): Validates strict JSON schemas, rejects unknown keys, resolves or creates entities and relations, creates reified SPO facts with evidence links, and deduplicates active sources by content hash.
- **Strict CSV SPO Triples** (`/api/v1/knowledge/acquire/csv-triples`): Validates headers and cell values before DB writes; reuses active user or system entities/relations with user-overrides-system precedence.
- **Document Segmentation** (`/api/v1/knowledge/acquire/document`): Deterministically chunks Markdown (preserving `heading_path`) and plain-text documents into `KnowledgeDocumentSegment` rows.

### 2. Structured Knowledge Representation (`backend/src/nexa_ai/knowledge/models.py`, `contracts.py`, `services.py`)

Core domain tables (Alembic head `e1f2a3b4c5d6`):
- `knowledge_sources`: Provenance metadata, `source_type` (`document`, `manual`, `system_seed`, `import`, `rule_derived`), lifecycle status (`active`, `archived`, `deleted`), and partial unique active content hashes.
- `knowledge_entities`: Typed entities (`slug`, `name`, `entity_type`, `aliases`, `scope`, `version`).
- `knowledge_relations`: Typed relationships with semantic flags (`is_symmetric`, `is_transitive`, `is_functional`, `allows_cycles`, `allows_self_loop`).
- `knowledge_facts` & `knowledge_fact_evidence`: Reified SPO triples (`subject_entity_id`, `relation_id`, nullable `object_entity_id` or typed literal `object_value` + `object_datatype`, `polarity`, `confidence`, `verification_status`, optional temporal validity `valid_from`/`valid_until`), each requiring backing provenance evidence.

Every user resource enforces `owner_id` + `scope` (`"user"` vs `"system"`), with cross-user access returning `404` for anti-enumeration.

### 3. Knowledge Graph & Optional Semantic Index (`knowledge/graph.py`, `knowledge/semantic.py`)

- **Knowledge Graph & PostgreSQL Segment Retrieval:** `KnowledgeGraphService` performs bounded BFS subgraph traversal (`outgoing`, `incoming`, `both`) and shortest-path search directly against indexed PostgreSQL fact edges, distinguishing definitive unreachability from limit truncation (`truncated: true`). Additionally, `KnowledgeDocumentSegmentRepository.search_visible_segments` performs owner-isolated SQL lexical search (with escaped `LIKE` patterns) across active `KnowledgeDocumentSegment` rows so document Q&A works deterministically without requiring Qdrant.
- **Optional Qdrant Semantic Search:** A transactional PostgreSQL outbox (`KnowledgeSemanticOutbox`) records upsert/delete indexing jobs atomically alongside source changes. A background worker embeds segments via a provider-independent `EmbeddingProvider` and indexes vectors in Qdrant when configured (`NEXA_QDRANT_URL`). Every semantic hit returned by Qdrant is revalidated against PostgreSQL ownership and active status before exposure. When `NEXA_QDRANT_URL` is unset, semantic retrieval degrades honestly (`semantic_available=False`, `not_configured`).

### 4. Declarative Rules (`backend/src/nexa_ai/knowledge/rules.py`, `rule_service.py`)

Rules are stored in `knowledge_rules` as versioned schema v1 declarative JSON ASTs (`ast_schema_version = 1`):
- **Condition nodes:** `fact_pattern`, `entity_type`, `comparison` (`eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains`, `starts_with`), `and`, `or`, and `not`.
- **Conclusion nodes:** `assert_fact` and `emit_flag` (`info`, `warning`, `critical` with checked `?var` message templates).
- **Safety guarantees:** Strict Datalog range restriction (negated and conclusion variables must be bound by positive premises), bounded depth/clauses, strict finite JSON numbers, and zero `eval`/`exec`/Python code execution.

### 5. Deterministic Reasoning (`backend/src/nexa_ai/knowledge/inference.py`, `inference_service.py`)

- **Forward Chaining:** Evaluates enabled rules across stratified strata so `NOT` premises only inspect stabilized lower strata (avoiding unsound conclusions from incomplete passes), tracks rule/premise provenance (`derived_by_rule_slug`, `premise_fact_ids`), resolves conflicts deterministically (`mark_disputed` default), and terminates cleanly with explicit completeness/truncation metadata (`complete`, `truncated`, `termination_reason`).
- **Backward Chaining:** Bounded goal-directed proof tree search (`POST /api/v1/knowledge/reasoning/backward`).

### 6. Agent Orchestration & Grounding (`backend/src/nexa_ai/intelligence/grounding.py`, `orchestration.py`)

```mermaid
flowchart LR
    U[User Message] --> T1[Split Tx 1: Validate Agent & Persist User Message]
    T1 --> G[KnowledgeGroundingService: Retrieve Facts & Run Forward Inference]
    G --> CT[Tool Integration: Server-Controlled Read-Only Tools]
    CT --> S[Sanitize & Fence Context Tags]
    S --> LLM[InferenceProvider Stream / Non-Stream]
    LLM --> T2[Split Tx 2: Persist Assistant Message + Grounding/Tool Metadata]
    LLM -.->|Client Disconnect / Stop| C[Abort Turn & Discard Draft]
```

- **Unified Intent Routing & Opt-In Agent Grounding:** `routing.py` (`classify_turn_intent`, `build_unified_assistant_snapshot`) routes unified assistant conversations (`conversation.metadata["unified_assistant"] === true` or `/chat` unified mode) across 8 deterministic `TurnIntentKind` categories (`clarification`, `general_chat`, `rule_reasoning`, `relationship_query`, `document_query`, `tool_task`, `fact_lookup`, `knowledge_query`), setting `max_graph_depth=2` for `relationship_query` (`1` otherwise). Opt-in agent grounding (`agent.metadata["knowledge"]["enabled"] === true`) and legacy ungrounded Standard Chat remain backward-compatible.
- **Split Transactions & Cancellation:** Database sessions are never held open across reasoning, tool execution, or LLM HTTP calls. Disconnect watchers cancel in-flight grounding, tools, and streaming inference together.
- **Prompt-Injection Neutralization:** Knowledge records and tool observations pass through `_sanitize_text()`, which strips control characters and neutralizes `<untrusted_knowledge_data>`, `<untrusted_tool_observations>`, `<system>`, `<|im_start|>`, and framing-header injection patterns before injection into system context.

### 7. Controlled Tool Execution (`tools/`, `execution/`, `intelligence/tool_integration.py`)

- `ToolRegistry` defines strictly typed tool schemas, risk tiers, and execution classifications (`READ_ONLY`, `SIDE_EFFECT`, `REQUIRES_APPROVAL`).
- `ToolExecutionEngine` validates inputs and outputs via Pydantic, checks `ToolAuthorizationPolicy` immediately before execution, enforces timeouts and concurrency caps, and redacts sensitive error internals.
- During chat turns, `resolve_agent_tool_policy()` inspects `agent.metadata["tools"]`. Only server-controlled policies (`auto_knowledge_tools` or validated `tool_invocations`) running read-only knowledge tools under `standard_user` permissions execute; raw LLM output can never invoke arbitrary functions, and approval/side-effect tools fail closed.

### 8. LLM Integration (`backend/src/nexa_ai/inference/`)

- `InferenceProvider` defines unified async `generate()` and `stream()` contracts.
- `MockInferenceProvider` provides offline deterministic responses (`NEXA_INFERENCE_PROVIDER=mock`).
- `GeminiInferenceProvider` streams real responses via async HTTPX against Google Gemini (`NEXA_INFERENCE_PROVIDER=gemini`).

### 9. Evidence & Provenance Metadata

- `to_message_metadata()` packages bounded depth-<=4 grounding summaries (`counts`, `fact_ids`, `source_ids`, `derived_summaries`, `flag_summaries`, `conflict_summaries`) alongside `intent_route` and `tool_executions`, trimmed safely within `TurnOrchestrator`'s 76-key grounding budget (`max_keys_budget = 76`) under `MAX_METADATA_KEYS` (`80`) and `MAX_METADATA_BYTES` (`8192`).
- In the chat UI, [KnowledgeEvidencePanel.tsx](../../frontend/src/components/chat/KnowledgeEvidencePanel.tsx) renders badges and lazily resolves visible verified/unverified facts and backing sources through `/api/v1/knowledge/facts/{id}` and `/api/v1/knowledge/sources/{id}` using session-scoped caches cleared immediately on logout or account switch.

### 10. Frontend / Backend BFF Communication (`frontend/src/app/api/v1/[...path]/route.ts`, `frontend/src/lib/api.ts`)

- The browser keeps Bearer access tokens strictly in JavaScript memory (`AuthProvider`); refresh tokens reside in HttpOnly `SameSite=Lax` cookies scoped to `/api/v1/auth`.
- State-changing auth operations enforce double-submit CSRF tokens (`nexa_csrf_token` + `X-CSRF-Token`).
- Next.js proxies all `/api/v1/*` API and SSE streaming requests same-origin with strict namespace allowlists, bounded body limits (1 MiB), request timeouts, and zero exposure of internal backend URLs or secrets.
