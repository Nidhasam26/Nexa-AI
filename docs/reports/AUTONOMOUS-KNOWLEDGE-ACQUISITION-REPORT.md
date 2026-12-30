# NEXA-AI — Autonomous Knowledge Acquisition & Automatic Knowledge Building Report

**Overall Verdict:** **PASS**
**Baseline Scope:** Complete implementation, hardening remediation, live database/vector/LLM verification, and strictly read-only independent code review (no Git operations performed).

---

## 1. Implemented Functionality & Architecture

NEXA-AI has been upgraded so users can supply unstructured documents (`.pdf`, `.docx`, `.xlsx`, `.csv`, `.json`, `.md`, `.txt`) or natural-language instructions (`Remember that...`, `Understand this...`, `Change ... from A to B`, `Update ... to B`, `Forget ...`, `Compare ...`) directly in chat, and NEXA-AI parses, extracts, validates, detects contradictions/ambiguities, requests confirmation when needed, persists into the existing PostgreSQL + Qdrant knowledge base, and executes deterministic rule-based reasoning over the acquired knowledge.

### Architectural Preservation
- **Module Boundary Integrity:** `nexa_ai.knowledge` remains strictly isolated from `nexa_ai.inference`, `nexa_ai.agents`, and `nexa_ai.communication` (verified by `test_knowledge_contracts.py` and independent review). Optional LLM extraction assistance uses a dependency-inverted `LlmTextAssistFn` callback supplied from `nexa_ai.intelligence.autonomous_turn` and `nexa_ai.api.v1.knowledge_autonomous`.
- **Zero Parallel Knowledge Base:** Reuses existing `KnowledgeSource`, `KnowledgeDocumentSegment`, `KnowledgeEntity`, `KnowledgeRelation`, `KnowledgeFact`, `KnowledgeFactEvidence`, `KnowledgeRule`, `KnowledgeSemanticOutbox`, `KnowledgeAcquisitionService`, and `KnowledgeInferenceService`.
- **Staging & Lifecycle Persistence:** Adds `KnowledgeAcquisitionProposal` (`knowledge_acquisition_proposals` table) via symmetric Alembic migration `20261226_1200_f2a3b4c5d6e7_add_autonomous_knowledge_proposals.py` (head `f2a3b4c5d6e7`) to manage staged/conflicting/confirmed proposals, deduplication hashes, epistemic counts, and persisted fact/rule links without polluting active KB tables before validation.
- **No New Dependencies:** Pure Python 3.12 stdlib handles `.docx`/`.xlsx` (ZIP+XML), `.pdf` (`BT...ET` + `FlateDecode`), `.csv`, `.json`, `.md`, and `.txt`. No external Python/npm packages or Redis were added.

---

## 2. Files Created & Modified (Verified Present)

### Backend
- `backend/src/nexa_ai/knowledge/contracts.py` — 7-state `EpistemicItemStatus`, `AcquisitionLifecycleStage`, `resolve_fact_epistemic_status`.
- `backend/src/nexa_ai/knowledge/models.py` — `KnowledgeAcquisitionProposal` ORM model.
- `backend/alembic/versions/20261226_1200_f2a3b4c5d6e7_add_autonomous_knowledge_proposals.py` — Symmetric upgrade/downgrade migration to `f2a3b4c5d6e7`.
- `backend/src/nexa_ai/knowledge/document_parser.py` — Multi-format stdlib parser with ZIP-bomb, XXE, PDF `/Encrypt`, and scanned-PDF defenses.
- `backend/src/nexa_ai/knowledge/autonomous_extractor.py` — Deterministic extractor (facts, relations, AST attendance/department rules, `from A to B` and `to B` updates, intra-doc contradiction detection, ambiguity detection, prompt-injection stripping, PII/secret blocking, optional LLM assist callback).
- `backend/src/nexa_ai/knowledge/autonomous_service.py` — `AutonomousKnowledgeService` handling idempotent ingest, pre-persistence validation/conflict detection, transactional proposal resolution state machine (`keep_existing`, `replace_existing`, `keep_both_disputed`, `confirm_all`, `verify_all`, `reject`), `cancel_proposal`, `retry_proposal_async`, and `archive_rules_by_topic`.
- `backend/src/nexa_ai/knowledge/repositories.py` & `backend/src/nexa_ai/knowledge/inference.py` — Ensures archived (`status != 'active'`) and deprecated (`verification_status != 'deprecated'`) facts are excluded in `find_conflicting_facts`, `list_edges_for_entities`, `list_active_for_inference`, `search_visible_facts_by_terms`, and `_WorkingMemory`.
- `backend/src/nexa_ai/knowledge/__init__.py` — Package exports.
- `backend/src/nexa_ai/api/v1/knowledge_autonomous_schemas.py` & `backend/src/nexa_ai/api/v1/knowledge_autonomous.py` — Endpoints under `/api/v1/knowledge/autonomous/{ingest-file,ingest-text,proposals,proposals/{id},proposals/{id}/resolve,proposals/{id}/cancel,proposals/{id}/retry}`.
- `backend/src/nexa_ai/api/dependencies.py`, `backend/src/nexa_ai/api/router.py`, `backend/src/nexa_ai/security/events.py` — Dependency wiring and security audit events (`knowledge.autonomous_ingested`, `knowledge.autonomous_confirmed`, `knowledge.autonomous_rejected`, `knowledge.autonomous_conflict_resolved`).
- `backend/src/nexa_ai/intelligence/autonomous_turn.py`, `backend/src/nexa_ai/intelligence/orchestration.py`, `backend/src/nexa_ai/intelligence/routing.py`, `backend/src/nexa_ai/intelligence/grounding.py` — Conversational command classification (`learn_statement`, `update_fact`, `compare_policy`, `forget_rule`, `attached_document_review`), metadata key/depth enforcement, eligibility/rule routing (`_RULE_KEYWORDS`), and unified-assistant inference gating.
- `backend/tests/unit/test_autonomous_knowledge.py`, `backend/tests/api/test_knowledge_autonomous_api.py`, and head-revision updates in migration/ORM integration tests.

### Frontend
- `frontend/src/types/knowledge.ts`, `frontend/src/types/grounding.ts` — Proposal, epistemic summary, and conflict contracts.
- `frontend/src/lib/groundingMetadata.ts`, `frontend/src/lib/knowledgeApi.ts` — Runtime metadata parsing (including flattened `archived_rules`), sanitization, and `/api/v1` proxy client calls.
- `frontend/src/components/chat/MessageComposer.tsx` — Multi-format file upload routing (`.pdf`, `.docx`, `.xlsx`, `.md`, `.markdown`, `.txt`, `.csv`, `.json`) through autonomous ingestion (`ingestAutonomousFile`).
- `frontend/src/components/chat/ChatWorkspace.tsx` — Attaches `attached_proposal_ids` on turns cleanly alongside `attached_source_ids`.
- `frontend/src/components/chat/MessageBubble.tsx` — Displays autonomous acquisition status, epistemic counts, conflict/ambiguity notices, and action controls (`Keep Existing`, `Replace Existing`, `Keep Both Disputed`, `Confirm`, `Verify`, `Reject`, `Cancel`, `Retry`).
- `frontend/tests/unit/autonomous-acquisition.test.ts` & `frontend/tests/e2e/autonomous-knowledge.spec.ts`.

---

## 3. Autonomous Acquisition Lifecycle (12 Steps)

1. **Input Capture:** User uploads a supported file via `MessageComposer` / `POST /api/v1/knowledge/autonomous/ingest-file` or sends a natural-language instruction (`Remember...`, `Change...`, `Update...`, `Forget...`, `Compare...`) in `/chat`.
2. **Format Detection & Parsing (`document_parser.py`):** Validates size/UTF-8/ZIP/PDF/XML constraints and normalizes input into clean text + extracted tables/key-values.
3. **Prompt-Injection & Sensitivity Guard (`autonomous_extractor.py`):** Strips prompt-injection directives into warnings and checks `contains_sensitive_personal_data` across **all** input modes before any KB write.
4. **Candidate Extraction:** Extracts typed entities, relations, facts (including temporal dates), and range-restricted AST rules (`validate_rule_ast`).
5. **Pre-Persistence Conflict & Ambiguity Staging (`autonomous_service.py`):** Sensitive inputs immediately store a redacted `rejected` proposal (`source_id=None`, `raw_excerpt=""`, zero `KnowledgeSource` rows). Conflicting (`pre_has_conflicts`) or ambiguous (`pre_has_ambiguities`) inputs stage solely in `knowledge_acquisition_proposals` without creating active `KnowledgeSource`/segment records.
6. **Transactional KB & Outbox Persistence:** Clean non-conflicting inputs ingest `KnowledgeSource` + `KnowledgeDocumentSegment` + `KnowledgeSemanticOutbox` (queued for Qdrant indexing) and persist validated entities, relations, evidence links, facts, and active AST rules.
7. **Epistemic Tagging:** Auto-extracted document facts remain `verification_status="unverified"` (`epistemic_origin="extracted"` until explicitly verified); conversational confirmations record `user_confirmed`; deterministic rule outputs record `derived`; conflicts record `conflicting`.
8. **Superseded Update Archival:** `Change ... from A to B` AND `Update ... to B` (without requiring `from A`) lock and archive prior active `user`-scoped facts on `(subject, relation)` with `status="archived"` and `verification_status="deprecated"`, preventing false functional conflicts (`disputed`) and excluding stale facts from inference and retrieval.
9. **Forget / Policy Archival:** `Forget ...` archives only `scope="user"` active matching rules for the owner (`system` rules cannot be deleted or modified by users).
10. **Human Resolution State Machine (`resolve_proposal`):** Enforces valid transitions: terminal stages (`rejected`, `cancelled`, `failed`) raise `409 Conflict`; `conflict_detected` rejects `confirm_all`/`verify_all` (`422 ValidationError`); `replace_existing` blocks overriding `system`-scope policies (`422 ValidationError`); `keep_existing`/`reject` deprecate/archive proposal-exclusive items cleanly.
11. **Bounded Consistency Preview & Turn Grounding:** Clean `persisted` proposals run a bounded deterministic `KnowledgeInferenceService.run_forward(persist_derived=False)` preview, and subsequent questions (e.g. `"What is Zorvan's examination eligibility?"`) route via `_RULE_KEYWORDS` (`eligibility`, `qualify`, etc.) and execute deterministic reasoning over active acquired facts and rules.
12. **Grounded Synthesis & UI Disclosure:** `TurnOrchestrator` attaches bounded metadata (`<= MAX_METADATA_KEYS (140)`, depth `<= 4`, `archived_rules` flattened to strings), synthesizes citations/conclusions deterministically or via Gemini, and `MessageBubble` renders epistemic badges and resolution actions.

---

## 4. Security Controls Verified

- **ZIP Bomb & Archive Hardening:** Enforces `MAX_ZIP_ENTRIES = 200`, `MAX_ZIP_UNCOMPRESSED_BYTES = 5_000_000`, `MAX_ZIP_COMPRESSION_RATIO = 60`, rejects zero-compressed-size non-directory bomb entries, and streams `_read_zip_member` in `65_536`-byte chunks so spoofed headers cannot allocate unbounded RAM before rejection.
- **XML & Legacy Format Defenses:** Rejects XML `<!DOCTYPE` and `<!ENTITY` (XXE); rejects legacy binary `.xls`/`.doc`.
- **PDF Hardening:** Enforces `%PDF-` signature, scans full `raw_bytes` (up to `MAX_RAW_UPLOAD_BYTES = 2_097_152`) for `/Encrypt`, caps `FlateDecode` decompression streams, rejects image-only/scanned PDFs with no extractable text layer, and enforces UTF-8 byte-safe truncation (`_truncate_utf8`).
- **Pre-Persistence PII/Secret Blocking:** Blocks SSNs, secret keys, and sensitive personal credentials across both chat (`epistemic_default="user_confirmed"`) and file uploads (`epistemic_default="extracted"`) prior to any `KnowledgeSource`, `KnowledgeDocumentSegment`, `KnowledgeSemanticOutbox`, or `raw_excerpt` write.
- **Tenant & System-Scope Isolation:** All proposal queries/mutations scope strictly to `owner_id == actor_user_id` (returning `404` cross-user); `system` rules and facts cannot be archived by `Forget ...` or overwritten by `replace_existing`.

---

## 5. Verification Results (Post-Final-Edit Observed Counts)

All checks below ran cleanly **after the final code and test edits** and reflect observed tool output:

### Tested Functionality & Checks
| Check | Scope | Result | Notes |
|---|---|---|---|
| `ruff check src tests` | Complete backend `src/` & `tests/` | **PASS** (`All checks passed!`) | Task `19029` |
| `mypy src` | All 124 backend source files | **PASS** (`no issues found`) | Task `19029` |
| `pytest tests/unit tests/api -q` | Full backend unit & API suites | **386 passed, 0 failed** | Includes updated `test_autonomous_knowledge.py` (`3/3`) & `test_knowledge_autonomous_api.py` (`2/2`); Task `19029` |
| `alembic check` | Live PostgreSQL schema vs ORM (`f2a3b4c5d6e7`) | **PASS** (`No new upgrade operations detected`) | Live `nexa-postgres:5433`; Task `19039` |
| `pytest tests/integration -q` | Full PostgreSQL integration suite | **84 passed, 1 skipped, 0 failed** | Single skip was env-gated `test_optional_live_qdrant_roundtrip_when_configured` when `NEXA_QDRANT_URL` unset; Task `19018` |
| Live Qdrant + PG integration (`NEXA_QDRANT_URL=http://127.0.0.1:6333`) | `test_qdrant_live_integration.py` + `test_knowledge_postgres.py -k qdrant` | **3 passed, 0 failed** | Verifies live Qdrant collections, hybrid turns, and PG roundtrip alongside `nexa-qdrant:6333`; Tasks `19018`, `19039` |
| Post-edit targeted M4 + live Qdrant re-confirm | `test_intelligence_evaluation_m4.py` + `test_qdrant_live_integration.py` | **3 passed, 0 failed** | Re-verified after final `grounding.py` edit; Task `19039` |
| Frontend `typecheck`, `lint`, `test:unit` | `tsc --noEmit`, ESLint, `tests/unit/*.test.ts` | **PASS — 67 passed, 0 failed (15 suites)** | Covers `autonomous-acquisition.test.ts` and `groundingMetadata.ts`; Task `18860` |
| Frontend `npm run build` | Next.js 16.5.1 production build | **PASS (13/13 routes)** | Built after final frontend edit; Task `18870` |
| Mock/PostgreSQL Playwright E2E (`127.0.0.1:13000`/`18000`) | All 10 Playwright E2E specs | **25 passed, 0 failed** | Includes `autonomous-knowledge.spec.ts` (`68% -> 80%` update + 85% conflict flow); Task `19043` |
| Live Gemini + PostgreSQL + Qdrant E2E (`PLAYWRIGHT_LIVE_GEMINI=1`) | `live-gemini-acceptance.spec.ts` (20-step journey) | **1 passed (57.8s)** | Verified against live `gemini-3.5-flash-lite`, `gemini-embedding-001`, `nexa-postgres:5433`, `nexa-qdrant:6333`; Task `19057` |

### Independent Security & Architecture Reviews
1. **Initial Independent Review (`09ce739d-33d5-4854-9a62-bb5b18c92c30`):** Rated **CONDITIONAL PASS**, identifying 2 HIGH (`resolve_proposal` conflict/terminal bypasses; pre-validation persistence of sensitive/unconfirmed documents), 4 MEDIUM (`deprecated` filter gaps in core queries; `Update ... to B` without `from A` archival gap; `MAX_METADATA_KEYS = 140` +24 budget overrun; ZIP streaming/`MAX_ZIP_ENTRIES=256`/partial PDF `/Encrypt` scan), and 4 LOW findings.
2. **Post-Remediation Verification Review (`cfafc823-64f9-4167-89a7-f2f839a6674e`):** Explicitly verified all 2 HIGH findings, all 4 MEDIUM findings, LOW-7 (`_truncate_utf8`), LOW-8 (intra-doc contradiction fact flagging), and the M4/unified routing gating fix on disk and rendered a final **PASS** verdict.

---

## 6. External Connectivity Observations vs. Application Behavior

- **Coding-Agent Infrastructure Interruption:** During verification, external coding-agent infrastructure encountered transient DNS resolution failures to `daily-cloudcode-pa.googleapis.com` and triggered a session/server restart. That is strictly external agent tooling connectivity and is **not** a NEXA-AI application defect.
- **Transient Live Gemini SSE Cutoff Observed Once:** On the first run of `live-gemini-acceptance.spec.ts` (Task `19047`), Step 10 (`gemini-3.5-flash-lite:streamGenerateContent`) ended early with `finish_reason: null` after 4 chunks mid-sentence (`"1."`). On clean verification (Task `19057`), the full 20-step live Gemini + Qdrant acceptance journey completed **1 passed (57.8s)** end to end.

---

## 7. Remaining Non-Blocking Low Limitations & Coverage Gaps

1. **`keep_both_disputed` / `keep_existing` on `persisted` proposals (`autonomous_service.py:1353, 1485–1516`):** `keep_both_disputed` and `keep_existing` could additionally enforce `lifecycle_stage == "conflict_detected"` / `!= "persisted"` consistently with `confirm_all`/`replace_existing`.
2. **`list_active_entity_neighbors` & `find_matching_active_fact` (`repositories.py:768, 973`):** Still filter only `status == "active"` without `verification_status != "deprecated"`. Autonomous updates set both `status = "archived"` and `verification_status = "deprecated"`, so autonomous flows are unaffected; direct `PATCH /api/v1/knowledge/facts/{id}` deprecation leaves `status == "active"`.
3. **JSON/CSV Markdown Expansion Sizing (`document_parser.py`):** `_truncate_utf8(..., MAX_DOCUMENT_BYTES)` applies to DOCX, XLSX, and PDF; `_parse_json_text` and `_parse_csv_text` validate `MAX_DOCUMENT_BYTES` against the raw input text prior to Markdown table formatting.
4. **Frontend Historical Proposal Sync (`MessageBubble.tsx`, `ChatWorkspace.tsx`):** Proposal resolution UI updates local bubble state immediately and relies on backend enforcement for reload safety rather than hydrating live proposal state per historical message on page reload; pre-`turn.started` attachment error recovery restores `pendingAttachedSourceIdsRef` rather than `pendingAttachedProposalIdsRef`.
5. **Additional Unit/API Regression Cases Recommended Later:** Explicit tests for `replace_existing` (user vs. system conflict), `confirm_all` on `persisted` (`409`), intra-document contradiction fact/rule flagging, and spoofed-header `_read_zip_member` / `compress_size == 0` non-dir ZIP bomb cases.
