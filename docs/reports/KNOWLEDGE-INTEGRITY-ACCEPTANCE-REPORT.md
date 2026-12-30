# NEXA-AI Knowledge Integrity & End-to-End Intelligence Acceptance Report

**Date:** 2026-12-29  
**Repository:** `NEXA-AI`  
**Foundation:** Continues from `LIVE-ATTENDANCE-INFERENCE-INVESTIGATION-REPORT.md`.  
**Preservation Guarantee:** Zero Git operations were executed. Existing databases, pre-existing user accounts (including `67ce5cdf-e8a9-488d-977b-72744c8f6eac`: 5 facts, 0 rules untouched), and all 5 pre-existing Qdrant collections on `127.0.0.1:6333` were preserved intact.

---

## 1. Executive Summary

This milestone validated and hardened NEXA-AI's knowledge integrity end-to-end across knowledge acquisition, structured and semantic persistence (PostgreSQL + Qdrant), deterministic rule-based reasoning, evidence-status policy enforcement, post-generation verification, and chat evidence presentation.

Verification uncovered concrete gaps during policy auditing, Qdrant testing, and two rounds of independent code review (1 High and 5 Medium findings in the second review cycle, plus outbox scoping and unverified-derived grounding/verification gaps). All High and Medium findings were remediated in place without breaking existing module boundaries, introducing circular dependencies, or replacing deterministic inference with LLM guesses.

Following final code edits, all quality gates passed (`ruff`, `mypy`, `404` backend unit/API tests, `31` live PostgreSQL/Qdrant/chat-orchestration integration tests, frontend `typecheck`/`lint`/`77` unit tests/`next build`, and `5` headless Chromium Playwright E2E acceptance tests), and the independent code review re-inspection returned **PASS**.

---

## 2. Original Findings

1. **Unverified / Derived-Only Evidence Policy Gap (`grounding.py`, `verification.py`):**
   - `KnowledgeGroundingService._assemble_grounding_result` previously checked `(selected_verified or selected_derived) and not selected_unverified and not is_incomplete` before assigning `epistemic_status = "verified"`. A derived-only result backed by zero verified stored facts could receive `epistemic_status = "verified"`.
   - `verify_turn_response` check `3b` (`unverified_stated_as_verified`) previously included `and not grounding_result.derived_facts`, skipping premature-certainty detection whenever rule-derived conclusions existed without verified facts, and did not check excerpt-only grounded turns (`semantic_hits`/`document_hits` with zero `verified_facts`) or `_HALLUCINATED_AUTH_RE` phrasing.
   - `verify_turn_response` check `3c` (`derived_conclusion_contradiction`) matched `\beligible\b` inside `"not eligible"` because only `\bineligible\b` exempted negative phrasing.
2. **Global Outbox Assertion Leak in Qdrant Live Test (`test_qdrant_live_integration.py`, `repositories.py`):**
   - `test_qdrant_live_collection_indexing_isolation_and_deletion` failed initially (`AssertionError: assert 6 == 0`) because `count_by_status()` scanned the shared `knowledge_semantic_outbox` table globally, picking up 6 pre-existing historical `dead_letter` rows (`embedding_model_mismatch` from `2026-12-28`) rather than scoping to the test's synthetic sources.
3. **Rule Conflict Asymmetry & Intra-Bundle Bypass (`autonomous_service.py`, `autonomous_extractor.py`):**
   - `resolve_proposal(..., action="keep_both_disputed")` only disabled/marked disputed pre-existing user `fact_conflict` rows while leaving conflicting user `rule_conflict` `KnowledgeRule` rows enabled (`is_enabled=True`).
   - `_detect_conflicts_in_session` did not detect intra-bundle functional conflicts within the same natural-language input or document, and `_explicit_cmd_prefix_re` did not strip secondary `"Also remember..."` clause prefixes.
   - Generic numeric rule extraction (`2b`) allowed `"higher"`, `"lower"`, `"higher-than"`, and `"lower-than"` to be captured as metric relation slugs on `"has higher than ..."` inputs.
4. **Backward-Chaining `NotNode` Over Conflicted Functional Premises (`inference.py`):**
   - Unlike `run_forward_chaining`, `_prove_condition` in `run_backward_chaining` did not thread `conflicts_out` or `conflicting_premise:*` skips into `NotNode`, allowing negated patterns over conflicted functional relations to falsely succeed as absent.

---

## 3. Changes Implemented

### Backend Fixes Across This Milestone & Prior Remediation Baseline
- `backend/src/nexa_ai/intelligence/grounding.py`: Restricted `epistemic_status = "verified"` to `selected_verified and not selected_unverified and not is_incomplete`, keeping derived-only, unverified, and excerpt-only turns explicitly provisional (`partially_supported`), conflicts as `conflict_detected`, and empty retrieval as `insufficient_knowledge`.
- `backend/src/nexa_ai/reflection/verification.py`: Extended check `3b` (`unverified_stated_as_verified`) to cover provisional derived conclusions and excerpt-only evidence lacking verified facts (checking both `_PREMATURE_CERTAINTY_RE` and `_HALLUCINATED_AUTH_RE`); fixed check `3c` (`derived_conclusion_contradiction`) to recognize `"not eligible"`, `"disqualified"`, and `"barred"` cleanly without false positives.
- `backend/src/nexa_ai/knowledge/repositories.py`: Added optional `*, source_ids: Sequence[uuid.UUID] | None = None` filtering to `KnowledgeSemanticOutboxRepository.count_by_status`.
- `backend/src/nexa_ai/knowledge/autonomous_service.py`: Updated `keep_both_disputed` to mark both existing user `fact_conflict` facts and `rule_conflict` rules disputed/disabled symmetrically, restricted disputed overrides to `disputed_item_ids`, added a `persisted` lifecycle guard, added intra-bundle functional conflict detection (`seen_bundle_functional`) in `_detect_conflicts_in_session`, and safely guarded `existing_id == ""`.
- `backend/src/nexa_ai/knowledge/autonomous_extractor.py`: Stripped `"Also/Additionally remember..."` prefixes per clause in `_explicit_cmd_prefix_re` and clause preprocessing; added `"higher"`, `"lower"`, `"higher-than"`, `"lower-than"`, `"more"`, `"less"`, `"at"`, `"greater"`, `"fewer"`, etc. to `_non_metric_slugs` in `2b`; hardened `llm_assist` filtering (`voice-over-ip` preserved, pseudo-rules rejected, boolean/datetime/number normalized cleanly).
- `backend/src/nexa_ai/knowledge/inference.py`: Threaded `conflicts_out` and `skipped_out` (`conflicting_premise:*`) through `_prove_condition` (`EntityTypeNode`, `FactPatternNode`, `NotNode`, `AndNode`, `OrNode`) in `run_backward_chaining`, matching forward-chaining protection against conflicted/disputed functional premises.

### Tests Added / Updated
- `backend/tests/integration/test_qdrant_live_integration.py` — Scoped outbox assertions cleanly via `source_ids=(doc_sla.source.id, doc_lunch.source.id, doc_b.source.id)`.
- `backend/tests/unit/test_knowledge_grounding.py` — Verified `partially_supported` status for provisional derived/excerpt-only grounding, `unverified_stated_as_verified` enforcement, and non-false-positive `"not eligible"` verification.
- `backend/tests/unit/test_knowledge_inference.py` — Added forward and backward `NotNode` functional-conflict blocking regression tests.
- `backend/tests/unit/test_autonomous_knowledge.py` — Added pseudo-rule filtering, `voice-over-ip` preservation, and comparator stopword exclusion tests (`"more"`, `"higher"`, `"lower"`).
- `backend/tests/integration/test_live_postgres_attendance_inference.py` — Verified Cases A–E, intra-bundle functional conflict staging, `rule_conflict` `keep_both_disputed` symmetric disabling, and `/api/v1/conversations/{id}/turns` orchestration.

---

## 4. Knowledge Lifecycle Verification

Verified end-to-end across backend unit/integration tests and real-browser Playwright autonomous-knowledge E2E scenarios (`autonomous-knowledge.spec.ts` + `test_live_postgres_attendance_inference.py`):
1. **Input Distinction:** Casual statements (`"Zorvan has 68% attendance."`) do not auto-persist (`message-autonomous-acquisition` absent); explicit instructions (`"Remember..."`, `"Update..."`, document upload) enter autonomous extraction.
2. **Candidate Extraction & Normalization:** Extracts structured entities, relations, facts (e.g., numeric `68`, `number` datatype), and executable AST rules (`attendance-eligible`, `attendance-ineligible`), stripping multi-clause prefixes cleanly.
3. **Validation & Anti-Corruption Guards:** Rejects pseudo-rule conditional triples (`student-attendance-below-75 --[results-in-eligibility-status]--> ...`) from `llm_assist`, rejects bogus comparator metric slugs (`more`, `higher`, `lower`), and preserves legitimate hyphenated entities (`voice-over-ip`).
4. **Deduplication & Conflict Gating:** Repeated identical inputs deduplicate; conflicting functional values across existing DB rows or within the same bundle stage `lifecycle_stage="conflict_detected"` without silent overwrite; `keep_both_disputed` marks competing facts `disputed` and disables competing rules symmetrically.
5. **Persistence, Retrieval & Reasoning Availability:** Accepted knowledge persists atomically to PostgreSQL (`knowledge_entities`, `knowledge_relations`, `knowledge_facts`, `knowledge_rules`, `knowledge_sources`, `knowledge_fact_evidence`), enqueues semantic outbox jobs for Qdrant indexing, and participates immediately in subsequent grounding and deterministic forward/backward chaining.

---

## 5. Evidence-Status Verification (Situations A–D)

| Situation | Direct Inference & Grounding | Reflection Verification (`verification.py`) | Chat Metadata & UI Presentation |
|---|---|---|---|
| **A. Verified Knowledge** | Participates in forward & backward chaining; `epistemic_status="verified"` when verified facts present with zero unverified facts and complete reasoning (`test_offline_deterministic_integration.py`). | Allows authoritative citations grounded in retrieved verified facts; enforces math/syntax/tool honesty. | Displayed in blue/cyan `Verified facts` / `Stored Fact` section with `source_ids`, confidence, and provenance panel. |
| **B. Unverified Knowledge** | Permitted via `DEFAULT_FACT_VERIFICATION_STATUSES = ("verified", "unverified")`; derived facts stay `verification_status="unverified"` (`[DERIVED (not verified)]`); derived-only & excerpt-only turns stay `epistemic_status="partially_supported"`. | Check `3b` (`unverified_stated_as_verified`) rejects `"verified fact"` / `"verified in the knowledge base"` overclaims on unverified, derived-only, and excerpt-only evidence unless explicitly qualified (`unverified`, `provisional`, `disputed`). | Separated into amber `Unverified facts` and purple `Derived conclusions (Rule-inferred · Not verified)` + epistemic legend distinguishing stored vs inferred vs LLM prose. |
| **C. Conflicting Knowledge** | Conflicted/disputed functional premises refuse silent selection in both forward chaining (`test_live_postgres_attendance_inference.py` Case E) and backward chaining including `NotNode` (`test_knowledge_inference.py`), emitting `epistemic_status="conflict_detected"` and `functional_conflict` records. | Check `2` (`undisclosed_conflict`) requires explicit acknowledgment of KB or source conflicts. | Highlighted in amber `Conflicts & Limitations` section (`grounding-conflicts-alert`) and `1 conflict` header chip without silently smoothing competing values. |
| **D. Missing Knowledge** | Missing attendance returns `derived=0` (`test_live_postgres_attendance_inference.py` Case D); unknown-entity / empty retrieval sets `epistemic_status="insufficient_knowledge"` with explicit `"NO MATCHING KNOWLEDGE FOUND"` instruction. | Check `3` (`unsupported_authority_claim`) rejects fabricated authority claims when retrieval is empty. | Displays `Insufficient evidence` banner and `No matching structured facts...` notice in `Conflicts & Limitations`. |

---

## 6. Qdrant Integration Results

Executed against live Qdrant container (`http://127.0.0.1:6333`) and live PostgreSQL (`127.0.0.1:5433`):
- **Health & Readiness:** FastAPI `/api/v1/health` reported both `postgresql` and `qdrant` as `healthy`.
- **Collection Lifecycle & Schema Guard:** Collection creation succeeded on `Cosine` similarity; mismatched vector dimension raised `SemanticIndexDimensionError`.
- **Outbox & Retrieval Consistency:** `KnowledgeAcquisitionService` enqueued `KnowledgeSemanticOutbox` jobs -> `SemanticIndexWorker` drained cleanly (`dead_letter=0`, `pending=0` for scoped sources) -> semantic paraphrase search retrieved relevant segments without shared literal keywords and linked related structured facts.
- **Tenant & Privilege Isolation:** Cross-user search queries returned strictly owner-visible documents (`doc_b` invisible to `uid_a`), and spoofed `owner_id` payloads written directly into Qdrant were blocked by authoritative PostgreSQL reauthorization.
- **Archival Cleanup & Degradation:** Archiving a source drained delete jobs to live Qdrant (confirming 0 remaining points via raw Qdrant search); pointing `app.state.qdrant_index` to unreachable `127.0.0.1:59999` degraded cleanly (`semantic_available=False`, `semantic_degraded_reason="unavailable"`) while preserving structured PG retrieval.
- **Collection & Data Preservation:** Verified post-run `http://127.0.0.1:6333/collections` contains only the 5 pre-existing collections with zero leftover test collections.

*(Note: Live Qdrant integration tests used `_ConceptClusterEmbeddingProvider` (16D) and `DeterministicMockEmbeddingProvider` (32D) to verify real Qdrant HTTP storage, similarity ranking, filtering, and deletion deterministically without depending on external embedding API quotas.)*

---

## 7. Deterministic Reasoning Results

Verified across `test_knowledge_inference.py` (unit), `test_offline_deterministic_integration.py`, `test_knowledge_postgres.py`, `test_unified_acceptance_audit.py`, and `test_live_postgres_attendance_inference.py`:
- **Simple Factual Lookup:** Direct SPO fact lookup with entity/relation normalization and source provenance.
- **Multi-Hop Reasoning & Graph Paths:** Multi-hop rule chains and bounded neighborhood traversal with cyclic graph guards (`test_knowledge_inference.py`, `test_offline_deterministic_integration.py`).
- **Rule-Based Inference & Numeric Comparisons / Boundaries:** `attendance < 75` (`68`, `70`) derives `ineligible` via `attendance-ineligible`; `attendance >= 75` (`75` boundary and `82`, `80`) derives `eligible` via `attendance-eligible`.
- **Negation (`NotNode`):** Stratified closed-world negation works cleanly on non-conflicted facts, refuses to prove absence over truncated snapshots or conflicted functional premises (both forward and backward chaining), and rejects unstratifiable negative cycles.
- **Missing & Unverified Premises:** Zero derived facts when attendance is missing; unverified premises fire `attendance-ineligible` while preserving provisional status and premise fact IDs.
- **Conflicting & Disputed Knowledge:** Conflicting functional facts (`68` vs `82`) and `disputed` rows emit `functional_conflict` and block derived conclusions; symmetric rule conflict disabling works cleanly.
- **User Isolation & Provenance:** User B's rules and facts never leak into User A's snapshot; every `DerivedFact` preserves `derived_by_rule_id`, `derived_by_rule_slug`, `premise_fact_ids`, and `source_type="rule_derived"` evidence links; LLM synthesis is strictly isolated from deterministic rule conclusions (`NEXA_INFERENCE_PROVIDER=none` offline test passed).

---

## 8. End-to-End Chat Acceptance Results

Verified via both FastAPI HTTP turn orchestration (`test_live_postgres_attendance_inference.py`, `test_offline_deterministic_integration.py`, `test_agent_turns_postgres_integration.py`, `test_turns_postgres_integration.py`) and real headless Chromium Playwright execution (`autonomous-knowledge.spec.ts`, `knowledge-grounding.spec.ts`):
- Complete pipeline exercised: `User message -> Conversation turn API -> Intent routing & autonomous acquisition / retrieval -> Structured facts, graph edges & Qdrant/document segments -> Deterministic inference -> Reflection verifier -> Grounded response metadata -> KnowledgeEvidencePanel UI`.
- Headless browser assertions (`5 passed`) verified `A. Knowledge Retrieved`, `B. Reasoning Process` (activated rule refs, `Rules Activated`, `Derived conclusions` with `"Rule-inferred · Not verified"`, execution trace), `C. Evidence & Provenance` (source docs, fact IDs, lazy evidence resolution), `Conflicts & Limitations`, insufficient-evidence notices, streaming transitions, cross-user isolation, and `Company Departments` multi-rule tool scenarios.

---

## 9. Test Counts and Failures

All verification suites listed below ran cleanly **after the final code and test edits** (0 failures, 0 skipped):

| Verification Command | Scope | Passed | Failed | Skipped |
|---|---|---:|---:|---:|
| `backend\.venv\Scripts\python.exe -m ruff check src tests\unit tests\integration\test_qdrant_live_integration.py tests\integration\test_live_postgres_attendance_inference.py` | Backend lint | 100% | 0 | 0 |
| `backend\.venv\Scripts\python.exe -m mypy src` | Backend static typing (124 source files) | 100% | 0 | 0 |
| `backend\.venv\Scripts\python.exe -m pytest tests\unit tests\api -q` | Full backend unit + API suites | 404 | 0 | 0 |
| `NEXA_QDRANT_URL=http://127.0.0.1:6333` + `pytest tests\integration\test_qdrant_live_integration.py tests\integration\test_knowledge_postgres.py tests\integration\test_live_postgres_attendance_inference.py tests\integration\test_offline_deterministic_integration.py tests\integration\test_agent_turns_postgres_integration.py tests\integration\test_turns_postgres_integration.py tests\integration\test_unified_acceptance_audit.py -q` | Live Qdrant + Live PostgreSQL + Knowledge + Deterministic Inference + Chat Orchestration integration suites | 31 | 0 | 0 |
| `npm run typecheck && npm run lint && npm run test:unit && npm run build` (`frontend/`) | Frontend TypeScript, ESLint, Node unit tests (`16 suites`), Next.js 16.5.1 production build | 77 unit (+3 gates) | 0 | 0 |
| `npx playwright test tests/e2e/knowledge-grounding.spec.ts tests/e2e/autonomous-knowledge.spec.ts` (isolated Next.js `127.0.0.1:3010` + FastAPI `127.0.0.1:8010`, `NEXA_INFERENCE_PROVIDER=mock`, real PostgreSQL `127.0.0.1:5433`) | Headless Chromium real-browser Chat Evidence & Autonomous Knowledge acceptance | 5 | 0 | 0 |

---

## 10. Independent Review Findings

An independent read-only subagent code & security review (`Knowledge Integrity Independent Reviewer`) examined all modified modules (`autonomous_extractor.py`, `autonomous_service.py`, `inference.py`, `repositories.py`, `grounding.py`, `verification.py`, `KnowledgeEvidencePanel.tsx`, `groundingMetadata.ts`, and integration/unit test suites) across all 9 required review dimensions:

- **Initial Review Verdict:** **CONDITIONAL PASS** — **0 Critical**, **1 High** (`keep_both_disputed` asymmetry on `rule_conflict`), **5 Medium** (backward-chaining `NotNode` missing `conflicting_premise:*` / `conflicts_out`, false-positive `"not eligible"` in `verification.py` `3c`, `3b` missing excerpt-only & `_HALLUCINATED_AUTH_RE` guards, intra-bundle functional conflict bypass, `"higher"` comparator stopword missing), **4 Low**.
- **Remediation & Re-Inspection:** All **1 High** and **5 Medium** findings were fixed, regression-tested, and re-inspected by the same independent reviewer subagent, which confirmed every fix resolved its finding cleanly and updated the review verdict to **PASS** (zero Critical/High/Medium findings remaining).
- **Non-Blocking Low Observations Retained (4):**
  1. `grounding.py` `max_facts` budget truncation of `unverified_all` does not toggle `is_incomplete`.
  2. `verify_all` on already-persisted proposals updates `cands["rules"]` epistemic state and promotes `KnowledgeFact` rows but does not rewrite `metadata_json` on deduplicated `KnowledgeRule` rows.
  3. `extract_candidates_with_optional_llm` downgrades naive date-only ISO strings (`"2026-05-01"`) to `"string"` rather than appending `T00:00:00Z`.
  4. `KnowledgeEvidencePanel.tsx` labels Section D `"Conflicts & Limitations"` without a `"D. "` prefix matching Sections A–C.

---

## 11. Remaining Limitations

1. **External Cloud Provider Tests Not Re-Run in This Acceptance Scope:** Live external Gemini LLM generation (`test_gemini_live_integration.py`), external web research (`test_research_live_integration.py`), and `PLAYWRIGHT_LIVE_GEMINI=1` specs were not executed in this run; chat turn E2E and Playwright runs used `NEXA_INFERENCE_PROVIDER=mock` / `none`, and live Qdrant integration used `ConceptCluster` (16D) and `DeterministicMock` (32D) embeddings to avoid external quota/network coupling while exercising real PostgreSQL and real Qdrant servers.
2. **Pre-Existing Historical Account Rows Preserved:** Owner `67ce5cdf-e8a9-488d-977b-72744c8f6eac` (`5` facts, `0` rules) and the 6 historical `dead_letter` outbox rows (`embedding_model_mismatch` from `2026-12-28`) remain untouched per data-preservation safeguards; re-teaching the attendance rules in that account will populate executable `KnowledgeRule` rows cleanly going forward.
3. **Other Auxiliary Integration / Playwright Specs:** Remaining integration specs outside the knowledge/Qdrant/PostgreSQL/chat scope (e.g., auth/migrations/communication) and legacy unrelated Playwright suites were not all re-run in full during this targeted acceptance milestone.

---

## 12. Final Verdict

**VERDICT: PASS**

NEXA-AI satisfies the Knowledge Integrity & End-to-End Intelligence Acceptance criteria: deterministic knowledge representation, autonomous acquisition with pseudo-rule & conflict protections, live Qdrant/PostgreSQL persistence and isolation, sound forward and backward deterministic inference with full provenance, strict A–D evidence-status separation across grounding, reflection verification, and chat UI evidence panels, verified cleanly across all executed test suites and independent code review.
