# Live Attendance Inference Investigation Report

**Date:** 2026-12-29  
**Repository:** `NEXA-AI` (`backend/`)  
**Scope:** Investigation and remediation of why live conversation inference returned `termination_reason="fixpoint"` and `derived_fact_count=0` when evaluating `Zorvan --[attendance]--> 68` (`Fact ID: 1722aa95-32e3-482d-a940-695d6033f5e5`, `verification_status: unverified`).  
**Preservation Guarantee:** All pre-existing PostgreSQL user accounts (including owner `67ce5cdf-e8a9-488d-977b-72744c8f6eac`), stored facts, rules, and Qdrant collections were preserved without destructive migrations, resets, or Git mutations.

---

## 1. Root Cause Analysis

1. **Primary Root Cause — Zero Executable `KnowledgeRule` AST Rows for the Active Account (`rules_loaded = 0`):**
   - For account `67ce5cdf-e8a9-488d-977b-72744c8f6eac`, `knowledge_rules` contains **0 rows**. Running `KnowledgeInferenceService.run_forward` against its live PostgreSQL snapshot returns:
     - `rules_loaded=0`, `facts_loaded=3`, `derived=0`, `termination_reason="fixpoint"`.
   - When the attendance rules were earlier taught in conversation `f27974c8-9762-4f05-8efa-46522008f462` (prior to conversational conditional rule extraction fixes), the fallback `llm_assist` extractor stored both branches purely as static `KnowledgeFact` SPO triples rather than declarative `KnowledgeRule` AST rows:
     - `74e56cb0-a9ac-4dd9-a351-020ce9da1b9b`: `student-attendance-below-75 --[results-in-eligibility-status]--> "not eligible for the examination"`
     - `985b084b-77a7-4e71-bc5c-82132d877080`: `student-attendance-75-or-above --[results-in-eligibility-status]--> "eligible for the examination"`
   - Meanwhile, executable AST rules (`attendance-eligible` and `attendance-ineligible`) exist in `knowledge_rules` under a separate user account (`2f760ca9-62d6-4c3b-990a-ed65b4f318ef`), which are properly isolated from `67ce5cdf-e8a9-488d-977b-72744c8f6eac` by owner-scoped tenant boundaries.

2. **Did `verification_status: unverified` or Normalization Block Inference? No.**
   - `Fact 1722aa95-32e3-482d-a940-695d6033f5e5` is already properly normalized:
     - Subject: `zorvan`, Relation: `attendance` (`is_functional=true`), `object_value="68"`, `object_datatype="number"`, `verification_status="unverified"`, `status="active"`.
   - `DEFAULT_FACT_VERIFICATION_STATUSES = ("verified", "unverified")` in `backend/src/nexa_ai/knowledge/rules.py` permits `"unverified"` facts to bind `FactPatternNode` premises.
   - Read-only evaluation combining the untouched live fact `1722aa95-32e3-482d-a940-695d6033f5e5` with extracted AST rules in memory immediately derived `examination-eligibility = ineligible` (`derived=1`, `rules=['attendance-ineligible']`, `premise_ids=[['1722aa95-32e3-482d-a940-695d6033f5e5']]`).

3. **Secondary Code Gaps Found During Audit & Cases A–E Testing:**
   - **LLM-assist pseudo-rule leakage (`autonomous_extractor.py`):** When rule extraction returned ambiguities or no rules, `llm_assist` could still propose conditional rule clauses as ordinary SPO triples (e.g., `student-attendance-below-75 --[results-in-eligibility-status]--> ...`). Also checked literal validation (`boolean`/`datetime`) and comparator stopwords (`"has more than 20..."` capturing `"more"`).
   - **Conflicting functional fact handling (`autonomous_service.py` & `inference.py`):**
     - `AutonomousKnowledgeService.resolve_proposal(..., action="keep_both_disputed")` did not mark the pre-existing conflicting user fact `"disputed"` (and initially checked `.kind` instead of `conflict_kind == "fact_conflict"`, and forced unrelated sibling items in the proposal to `disputed`), leaving an active uncontested survivor in forward chaining.
     - `ForwardInferenceEngine` (`inference.py`) lacked a premise-level conflict guard for functional relations (`is_functional=True`) when active conflicting/disputed facts exist (including inside `NotNode` closed-world negation).

---

## 2. Files Changed

### Application Code
- `backend/src/nexa_ai/knowledge/autonomous_extractor.py`
  - Guarded `extract_candidates_with_optional_llm` against emitting conditional policy rules as plain SPO surrogate facts while preserving legitimate hyphenated entities (e.g., `voice-over-ip`).
  - Safely normalized/validated `boolean`, `datetime`, and `number` LLM-assist literals and preserved intra-document functional contradictions.
  - Added comparator stopword exclusions in `2b` generic numeric rule extraction so phrases like `"has more than 20 employees"` do not extract bogus metric relation slugs (`"more"`, `"at"`, `"less"`).
- `backend/src/nexa_ai/knowledge/autonomous_service.py`
  - Fixed `resolve_proposal(..., action="keep_both_disputed")` to mark pre-existing owner-scoped conflicting user facts (`conflict_kind == "fact_conflict"`, `existing_scope == "user"`) as `verification_status="disputed"` and `epistemic_origin="conflicting"`.
  - Restricted `disputed`/`conflicting` marking to `disputed_item_ids` so unrelated sibling facts/rules in the same proposal are preserved cleanly, and added a lifecycle guard rejecting `keep_both_disputed` on already-`persisted` proposals.
- `backend/src/nexa_ai/knowledge/inference.py`
  - Added `_WorkingMemory.get_functional_conflict_items` and `get_all_functional_conflicts_for_relation`.
  - Updated `_ConditionEvaluator._eval_fact_pattern` and `NotNode` evaluation in `_eval_node` so active disputed or multi-valued functional base facts refuse to match (even under `NotNode` negation) and emit `InferenceConflict(conflict_type="functional_conflict", resolution="marked_disputed", ...)`.

### Tests
- `backend/tests/unit/test_autonomous_knowledge.py` — Added unit checks for `llm_assist` pseudo-rule rejection, preservation of `voice-over-ip`, and comparator stopword exclusion.
- `backend/tests/unit/test_knowledge_inference.py` — Added unit tests covering functional conflict blocking on attendance rules and `NotNode` refusal over conflicted functional facts.
- `backend/tests/integration/test_live_postgres_attendance_inference.py` — Added live PostgreSQL acceptance suite covering Cases A–E and end-to-end `/api/v1/conversations/{id}/turns` orchestration.

---

## 3. Actual Persisted Rule & Fact Records Inspected (Live DB `nexa_ai`)

### Account Under Investigation (`owner_id = 67ce5cdf-e8a9-488d-977b-72744c8f6eac`)
- **Active Target Attendance Fact:**
  - `id`: `1722aa95-32e3-482d-a940-695d6033f5e5`
  - `scope`: `user`, `subject`: `zorvan`, `relation`: `attendance` (`is_functional: true`)
  - `object_value`: `"68"`, `object_datatype`: `"number"`
  - `verification_status`: `"unverified"`, `status`: `"active"`
  - `metadata`: `{"autonomous": true, "proposal_id": "72ea569b-ffde-4ec9-a2eb-e9a3af613a89", "epistemic_origin": "user_confirmed"}`
- **Historical Archived Zorvan Facts (Same Owner):**
  - `1c5117fc-a520-4be6-9c64-77baf92860b8`: `zorvan --[attendance]--> 68` (`ver=deprecated`, `status=archived`)
  - `a237cdec-ef55-4dc8-a88b-82aa3ecbdbac`: `zorvan --[attendance]--> 82` (`ver=deprecated`, `status=archived`)
- **Non-Executable Pseudo-Rule Facts (Same Owner, Source `32c9bee8-63d0-4480-b51e-be4a681e11f9`):**
  - `74e56cb0-a9ac-4dd9-a351-020ce9da1b9b`: `student-attendance-below-75 --[results-in-eligibility-status]--> "not eligible for the examination"` (`string`, `verified`, `active`)
  - `985b084b-77a7-4e71-bc5c-82132d877080`: `student-attendance-75-or-above --[results-in-eligibility-status]--> "eligible for the examination"` (`string`, `verified`, `active`)
- **Persisted `KnowledgeRule` Rows for Owner `67ce5cdf-e8a9-488d-977b-72744c8f6eac`:** `0`

### Existing Executable Attendance AST Rules Found in Another Account (`owner_id = 2f760ca9-62d6-4c3b-990a-ed65b4f318ef`)
- `b5f0b5bc-087f-4ce1-9678-6fef62a016f2`: slug `attendance-eligible`, `enabled=True`, `status=active`, `scope=user`
  - Condition: `AND(fact_pattern(?s, "attendance", ?n, verification_statuses=["verified", "unverified"]), comparison(?n gte 75))`
  - Conclusions: `assert_fact(?s, "examination-eligibility", entity_ref("eligible"))`, `emit_flag("examination-eligible", severity="info")`
- `677c1494-a184-47b7-92bf-5ba9f646c3c4`: slug `attendance-ineligible`, `enabled=True`, `status=active`, `scope=user`
  - Condition: `AND(fact_pattern(?s, "attendance", ?n, verification_statuses=["verified", "unverified"]), comparison(?n lt 75))`
  - Conclusions: `assert_fact(?s, "examination-eligibility", entity_ref("ineligible"))`, `emit_flag("attendance-below-minimum", severity="warning")`

---

## 4. Inference Execution Before & After Remediation (Cases A–E)

### Live Account Read-Only Replay (`1722aa95-32e3-482d-a940-695d6033f5e5`)
- **Before (Actual DB Snapshot):** `rules_loaded=0`, `facts_loaded=3`, `derived=0`, `termination_reason="fixpoint"`.
- **After (Untouched Fact + Extracted AST Rules in Memory):** `rules_loaded=2`, `facts_loaded=3`, `derived=1`, `termination_reason="fixpoint"`, `conclusions=['ineligible']`, `rules=['attendance-ineligible']`.

### Live PostgreSQL Cases A–E (`test_live_postgres_attendance_inference.py`)
- **Case A (`attendance = 68`, `unverified`, threshold `75`):** Derived `Zorvan --[examination-eligibility]--> ineligible` via `attendance-ineligible`.
- **Case B (`attendance = 82`, threshold `75`):** Derived `Zorvan --[examination-eligibility]--> eligible` via `attendance-eligible`.
- **Case C (`attendance = 75`, boundary `>= 75`):** Derived `Zorvan --[examination-eligibility]--> eligible` via `attendance-eligible`.
- **Case D (Missing attendance / unknown entity):** `derived=0`; grounding returned `epistemic=partially_supported` / `unknown_entity_epistemic=partially_supported` with zero fabricated eligibility conclusions.
- **Case E (`attendance = 82` vs `attendance = 68` resolved via `keep_both_disputed`):** Both base facts marked `disputed`, `derived=0`, `epistemic=conflict_detected`, `conflicts=2` (`functional_conflict on Zorvan (zorvan) --[attendance]--> (marked_disputed)`).
- **Live Chat Turn Pipeline (`/api/v1/conversations/{id}/turns` & Standalone Uvicorn HTTP `127.0.0.1:8010`):**
  - Conversationally taught rules -> remembered `68%` unverified attendance -> queried eligibility -> derived `['Zorvan (zorvan) --[examination-eligibility]--> Ineligible (ineligible) (attendance-ineligible@v1)']` with `rule_refs=['attendance-ineligible@v1']`.

---

## 5. Derived Fact IDs and Provenance (Post-Edit Live PostgreSQL Run)

- **Case A:**
  - Premise fact ID: `fbd553c6-be95-469b-84ff-1c3e417e014d`
  - Derived fact ID: `ef0f5177-1627-4881-848e-28659efa2dfd`
  - Rule: `attendance-ineligible` (`3f16a28f-a919-4ac2-b43f-66e4518c6a79`)
  - Evidence source type: `rule_derived`
- **Case B:**
  - Premise fact ID: `433b9a4b-8a09-497c-af16-f90d4f88b950`
  - Derived fact ID: `1e8451ce-b6e9-4891-8457-3eaac7039ac4`
  - Rule: `attendance-eligible` (`efd78638-1ac2-470b-85c8-571dd01e7b72`)

*(All synthetic test users created during integration and HTTP verification runs were deleted cleanly on teardown; pre-existing account data was untouched.)*

---

## 6. Post-Final-Edit Verification Results

All checks below ran cleanly after the final source and test edits:

1. **Ruff Lint (`backend/`):**
   - Command: `.venv\Scripts\python.exe -m ruff check src tests\unit tests\integration\test_live_postgres_attendance_inference.py`
   - Result: `All checks passed!` (exit code `0`)
2. **Mypy Type Check (`backend/`):**
   - Command: `.venv\Scripts\python.exe -m mypy src`
   - Result: `Success: no issues found in 124 source files` (exit code `0`)
3. **Full Backend Unit & API Test Suite:**
   - Command: `.venv\Scripts\python.exe -m pytest tests\unit tests\api -q`
   - Result: **`404 passed`**, `0 failed`, `0 skipped` (`2 warnings in 279.00s`)
4. **Live PostgreSQL Attendance Inference & Chat Turn Acceptance Suite:**
   - Command: `.venv\Scripts\python.exe -m pytest tests\integration\test_live_postgres_attendance_inference.py -s -v`
   - Result: **`2 passed`**, `0 failed`, `0 skipped` (`1 warning in 10.91s`)
5. **Combined Live PostgreSQL Knowledge, Deterministic Inference & Unified Acceptance Integration Suites:**
   - Command: `.venv\Scripts\python.exe -m pytest tests\integration\test_live_postgres_attendance_inference.py tests\integration\test_knowledge_postgres.py tests\integration\test_offline_deterministic_integration.py tests\integration\test_unified_acceptance_audit.py -q`
   - Result: **`19 passed, 1 skipped`**, `0 failed` (`1 warning in 48.13s`; skipped test: `test_knowledge_postgres.py:1587` because `NEXA_QDRANT_URL` is unset in the integration test environment).
6. **Standalone Live Uvicorn HTTP Check (`127.0.0.1:8010`, Real PostgreSQL `127.0.0.1:5433`, `NEXA_INFERENCE_PROVIDER=mock`):**
   - Verified `/api/v1/health -> 200 OK` and Turn 3 `/api/v1/conversations/{id}/turns` deriving `attendance-ineligible@v1` cleanly (`exit code 0`), with the temporary server stopped and synthetic user removed afterward.

---

## 7. Remaining Limitations & Operational Notes

- **Pre-Existing Account `67ce5cdf-e8a9-488d-977b-72744c8f6eac` Data:** Because existing user data was strictly preserved untouched, account `67ce5cdf-e8a9-488d-977b-72744c8f6eac` still holds 0 `KnowledgeRule` rows and the two older `llm_assist` plain facts (`74e56cb0-...`, `985b084b-...`). Re-teaching `"If a student's attendance is below 75% ... If attendance is 75% or above ..."` in chat will now create active AST rules in `knowledge_rules` so future queries against fact `1722aa95-32e3-482d-a940-695d6033f5e5` derive `ineligible` deterministically.
- **Standalone HTTP Test Used Mock Response Synthesis:** The live Uvicorn verification on `127.0.0.1:8010` set `NEXA_INFERENCE_PROVIDER=mock` to avoid external Gemini API quota/network variance during answer phrasing while exercising real PostgreSQL persistence, rule extraction, grounding, and deterministic inference.
- **Optional Live Qdrant Test:** One test in `test_knowledge_postgres.py` (`line 1587`) was skipped because `NEXA_QDRANT_URL` was not exported in that pytest shell environment; full live Gemini and Qdrant end-to-end suites were not re-run in this targeted remediation scope.
- **Independent Code Review Disposition:** Independent review returned `CONDITIONAL PASS` with 4 Medium findings (`llm_assist` hyphenated entity preservation & literal normalization, comparator stopword guard in generic numeric rule regex, `keep_both_disputed` item-scoped marking & `persisted` guard, and `NotNode` blocking on conflicted functional premises). All 4 Medium findings were remediated and covered by unit and integration tests prior to the final verification runs above.
