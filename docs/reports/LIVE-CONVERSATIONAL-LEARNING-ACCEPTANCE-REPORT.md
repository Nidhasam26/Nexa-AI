# NEXA-AI — Live Real-Browser Conversational Autonomous Knowledge Acquisition Acceptance Report

**Final Verdict:** **PASS**  
**Test Execution Stack:** Live Next.js Dev Server (`http://127.0.0.1:3000`), Live FastAPI / Uvicorn (`http://127.0.0.1:8000`), PostgreSQL (`nexa-postgres:5433`), Qdrant (`nexa-qdrant:6333`), and Live Gemini (`gemini-3.5-flash-lite` + `gemini-embedding-001`) — **zero mocked API responses**.  
**Live Browser Acceptance Test:** [live-conversational-learning-acceptance.spec.ts](../../frontend/tests/e2e/live-conversational-learning-acceptance.spec.ts) (`task-19820`, **1 passed in 1.6m**).  
**Independent Read-Only Review:** [33559cdb-24f6-4a57-b7cf-52890ec7adc6](conversation://33559cdb-24f6-4a57-b7cf-52890ec7adc6) (**0 Critical / 0 High / 0 Medium / 4 Low**).

---

## 1. Environment Preparation & Service Health

1. **Pre-Test Inspection:**
   - Port `3000` (`next dev`, PID `21472` -> `25148`) was started at `18:22:16`, after all frontend edits (`17:14`), so it was already running the latest build.
   - Port `8000` (`uvicorn nexa_ai.main:app --reload`, parent PID `7480`, worker PID `19472`) originated at `16:02:19` before backend remediations. That backend process was gracefully restarted (`task-19805`) without touching PostgreSQL (`5433`), Qdrant (`6333`), existing user accounts, or collections.
2. **Pre-Test Health Verification:**
   - `GET http://127.0.0.1:8000/api/v1/health/ready` -> HTTP `200`, `{"status": "ready", "database": {"name": "postgresql", "state": "healthy"}}`.
   - `GET http://127.0.0.1:8000/api/v1/health` -> PostgreSQL `healthy`, Qdrant `healthy`.
   - `GET http://127.0.0.1:3000/login` -> HTTP `200`.

---

## 2. Live Browser Scenarios (Scenarios A–E) & UX Verification

Executed as a fresh authenticated user (`live_conv_accept_my5iuy0y_qwdd9@example.com`, registered and signed out / re-signed in through `/register` and `/login` UI forms with HTTP-only session cookies):

| Scenario / Check | User Prompt / Action | Observed Real-Browser Outcome | Status |
|---|---|---|---|
| **Baseline Guard (Casual Statement)** | `"Zorvan has 68% attendance."` | Routed to `knowledge_query` (`Knowledge Synthesis`); no `message-autonomous-acquisition` card created; casual statement was **not** auto-persisted to KB. | **PASS** |
| **Rule & Unrelated Context Setup** | `"Remember that our attendance threshold is 75%."` and `"Remember that Section Q room is B-204."` | Both routed to `Knowledge Acquisition` (`persisted`), establishing active user rules (`attendance-eligible`, `attendance-ineligible`) and an unrelated active user fact (`section-q -> room: B-204`). | **PASS** |
| **Scenario A — Teach** | `"Remember that Zorvan has 68% attendance."` | Badged `KNOWLEDGE ACQUISITION`; card showed `Knowledge Acquisition · User-Provided Knowledge [PLAIN_TEXT] [persisted] 1 fact(s) 1 segment(s)`; Gemini explicitly confirmed saving `zorvan --[attendance]--> 68` as **unverified (user-confirmed)** knowledge rather than verified system policy, making no false claim of verification. | **PASS** |
| **Duplicate Submission** | Re-sent `"Remember that Zorvan has 68% attendance."` | Handled cleanly with deduplication confirmation (`already indexed` / `duplicate`), keeping KB source and fact counts at `3` (`live_conv_kb_page.png`). | **PASS** |
| **KB UI Counts (`/knowledge`)** | Navigated via profile menu -> Settings -> Knowledge | Displayed `Sources & Acquisition (3)`, `Facts & Evidence (3)`, `Entities (6) & Relations (4)` after Scenario A without duplicates. | **PASS** |
| **Scenario B — Recall (Fresh Chat)** | Navigated back to `/chat`, clicked `New chat`, asked `"What is Zorvan's attendance?"` | Recalled `68` (`status: unverified`), derived `attendance-ineligible@v1` (`1 derived`, `1 rule`, `1 flag`), and evidence panel reported `Retrieved 0 verified stored facts, 3 unverified stored facts` backed by `3` sources. | **PASS** |
| **Scenario C — Update** | Sent `"Change Zorvan's attendance from 68% to 80%."` | Badged `KNOWLEDGE ACQUISITION` (`persisted`); updated Zorvan's active attendance to `80` (`user_confirmed`) and confirmed update in UI; superseded `68` archived & deprecated in PG alongside its conversational source. | **PASS** |
| **Scenario D — Reason** | Asked `"Does Zorvan meet the 75% attendance requirement?"` | Badged `Rule Reasoning` with `Inferred Conclusion · 1` and `Rule Activated · attendance-eligible`; evaluated `attendance=80` (with `0` occurrences of archived `68`) against `min-attendance-requirement=75`, deriving `examination-eligibility = Eligible` and flag `examination-eligible`. | **PASS** |
| **Scenario E — Forget** | Sent `"Forget Zorvan's attendance."` | Badged `KNOWLEDGE ACQUISITION` (`persisted`); displayed `Archived 1 matching fact(s): Zorvan -> Attendance: 80` (`Archived facts: Zorvan -> Attendance: 80 [...]`). | **PASS** |
| **Post-Forget Recall & Isolation** | Started another `New chat`; asked `"What is Zorvan's attendance?"` then `"What room is Section Q?"` | Reported no active attendance record for Zorvan (`not.toContainText(/\b68\b|\b80\b/)`); recalled unrelated `"B-204"` for Section Q; attendance rules & `system` scope remained untouched. | **PASS** |
| **Error Handling, Drawer, Switching & Mobile UX** | Uploaded unsupported `.xls` file, opened `Intelligence & Evidence` drawer, switched to Scenario B–E conversation, tested `390×844` mobile | Showed `composer-attachment-error` without breaking chat; drawer displayed live capabilities, authorized tools, `2` active sources, and `Intent Route: Knowledge Acquisition`; switching threads restored the Scenario B–E conversation; mobile viewport had `0` horizontal overflow (`scrollWidth <= innerWidth + 1`). | **PASS** |

---

## 3. Defects Found & Resolved During Live Browser Acceptance

Real-browser execution against live Gemini + Qdrant exposed three genuine integration defects that were fixed and re-verified before declaring **PASS**:

1. **Requirement Questions Bypassing Deterministic Inference ([routing.py](../../backend/src/nexa_ai/intelligence/routing.py), [grounding.py](../../backend/src/nexa_ai/intelligence/grounding.py)):**
   - **Observed Failure (`task-19651`):** `"Does Zorvan meet the 75% attendance requirement?"` routed to `knowledge_query`, and `grounding.py` skipped forward rule inference unless intent was `rule_reasoning` or `tool_task`.
   - **Fix:** Added `requirement`, `requirements`, `meet`, `meets`, `satisfy`, `satisfies`, `qualifies` to `_RULE_KEYWORDS` in `routing.py`, and enabled entity-scoped rule evaluation (`bool(structured.entities)`) on `knowledge_query` and `fact_lookup` in `grounding.py` while keeping results filtered to matched entity IDs (`relevant_eids`).
2. **Duplicate Paraphrased Relation Leakage from Redundant LLM Assist ([autonomous_extractor.py](../../backend/src/nexa_ai/knowledge/autonomous_extractor.py)):**
   - **Observed Failure (`task-19729`):** Live Gemini `llm_assist` ran alongside deterministic conversational extraction and emitted alias triples (`zorvan --[has-attendance]--> "68%"`), which were not superseded by `"Change Zorvan's attendance from 68% to 80%."`.
   - **Fix:** Skipped redundant LLM paraphrasing when `file_format == "conversational_text"` and deterministic facts/rules already extracted; expanded non-possessive `poss_fact` (`Section Q room is B-204`); added `has-` functional relation & `%` numeric normalization when LLM fallback does run.
3. **Orphaned Conversational Sources Resurfacing in Qdrant Semantic Search ([autonomous_service.py](../../backend/src/nexa_ai/knowledge/autonomous_service.py)):**
   - **Observed Failure (`task-19752`):** Updating (`68 -> 80`) and forgetting (`"Forget Zorvan's attendance."`) archived `KnowledgeFact` rows, leaving behind active `conversational_text` `KnowledgeSource` segments in Qdrant that resurfaced `"68%"` and `"80%"` in subsequent semantic queries.
   - **Fix:** Added `_archive_orphaned_conversational_sources_in_session` (including `session.flush()` required for `autoflush=False`), archiving user-owned `conversational_text` sources once zero active facts reference them and calling `_enqueue_source_cleanup_outbox` to delete stale Qdrant vectors (without affecting uploaded documents).

---

## 4. Database Persistence & Archival Evidence

Direct read-only PostgreSQL verification of user `live_conv_accept_my5iuy0y_qwdd9@example.com` after completing `task-19820`:

- **`knowledge_sources` (4 rows):**
  - `('User-Provided Knowledge', status='active', type='manual', file_format='conversational_text')` *(75% threshold)*
  - `('User-Provided Knowledge', status='active', type='manual', file_format='conversational_text')` *(Section Q room B-204)*
  - `('User-Provided Knowledge', status='archived', type='manual', file_format='conversational_text')` *(orphaned 68% teach source archived on update)*
  - `('Conversational Knowledge Update', status='archived', type='manual', file_format='conversational_text')` *(orphaned 80% update source archived on forget)*
- **`knowledge_facts` (4 rows):**
  - `('attendance-policy', 'min-attendance-requirement', '75', status='active', verification_status='unverified', version=1)`
  - `('section-q', 'room', 'B-204', status='active', verification_status='unverified', version=1)`
  - `('zorvan', 'attendance', '68', status='archived', verification_status='deprecated', version=2)`
  - `('zorvan', 'attendance', '80', status='archived', verification_status='deprecated', version=2)`
- **`knowledge_rules` (2 user rows, untouched by fact forget):**
  - `('attendance-eligible', status='active', is_enabled=True, version=1)`
  - `('attendance-ineligible', status='active', is_enabled=True, version=1)`
- **`knowledge_semantic_outbox` (6 rows):**
  - 4 `upsert` jobs -> `status='completed'`
  - 2 `delete` cleanup jobs (`c9a7ed41`, `946e6e9d`) -> `status='completed'` (stale Qdrant vectors removed cleanly).
- **`system` scope preservation:** `0` existing system facts modified or removed (`SYSTEM_ACTIVE_FACTS=0` in DB; existing accounts & data untouched).

---

## 5. Captured Screenshots

All screenshots were captured locally in `<local-artifact-dir>\` and visually inspected:

- `live_conv_scenario_a_teach.png` — Scenario A (`Remember that Zorvan has 68% attendance.` -> `KNOWLEDGE ACQUISITION`, persisted unverified notice, Living Robot `Response complete`).
- `live_conv_kb_page.png` — `/knowledge` page after Scenario A + duplicate attempt (`Sources & Acquisition (3)`, `Facts & Evidence (3)`).
- `live_conv_scenario_b_recall.png` — Scenario B fresh-conversation recall (`68%` unverified + `attendance-ineligible@v1`, `0 verified stored facts`).
- `live_conv_scenario_c_update.png` — Scenario C update (`Change Zorvan's attendance from 68% to 80%.` -> `persisted`).
- `live_conv_scenario_d_reason.png` — Scenario D deterministic rule reasoning (`80` + `75`, `attendance-eligible@v1` -> `Eligible`).
- `live_conv_scenario_e_forget.png` — Scenario E forget (`Forget Zorvan's attendance.` -> `Archived facts: Zorvan -> Attendance: 80`).
- `live_conv_mobile.png` — `390×844` mobile layout with `Intelligence & Evidence` drawer open, `0` horizontal overflow, `2 Sources`, `4 Facts`, `2 Rules`.

---

## 6. Post-Final-Edit Regression Verification

| Suite | Command / Scope | Observed Result | Task |
|---|---|---|---|
| **Live Browser Acceptance** | `PLAYWRIGHT_LIVE_GEMINI=1 npx playwright test tests/e2e/live-conversational-learning-acceptance.spec.ts` against `127.0.0.1:3000`/`8000` + PG + Qdrant + Gemini | **1 passed, 0 failed** (`1.6m`) | `task-19820` |
| **Backend Quality & Unit/API** | `ruff check backend/src/nexa_ai backend/tests`, `mypy backend/src/nexa_ai`, `pytest backend/tests/unit backend/tests/api -q` | **PASS** (`0` lint/mypy errors across `124` files; **389 passed, 0 failed**) | `task-19837` |
| **Frontend Checks & Production Build** | `npm run typecheck`, `npm run lint`, `npm run test:unit`, `npm run build` | **PASS** (`0` TS/ESLint errors; **67 passed, 0 failed**; Next.js **13/13** routes built) | `task-19838` |
| **Alembic, PostgreSQL & Live Gemini Integration** | `alembic check` + `pytest tests/integration -q` | **PASS** (`No new upgrade operations detected.`; **84 passed, 1 skipped** *(optional `NEXA_QDRANT_URL` unset)*, **0 failed**, including all `6` live Gemini integration tests) | `task-19850` |
| **Live Qdrant Integration** | `NEXA_QDRANT_URL=http://127.0.0.1:6333 pytest tests/integration/test_qdrant_live_integration.py tests/integration/test_knowledge_postgres.py -k "qdrant" -q` | **3 passed, 0 failed** (`15 deselected`) | `task-19857` |

---

## 7. Independent Review Summary & Known Low Limitations

An independent strictly read-only review ([33559cdb-24f6-4a57-b7cf-52890ec7adc6](conversation://33559cdb-24f6-4a57-b7cf-52890ec7adc6)) audited all modified backend modules, unit/API tests, live E2E spec, and the 7 captured screenshots, finding **0 Critical, 0 High, 0 Medium**, and **4 non-blocking Low** observations:

1. **[Low] Weak History-Switch Selector Wait (`live-conversational-learning-acceptance.spec.ts:293-301`):** Asserts first assistant bubble visibility after switching back to Scenario B–E rather than waiting for all `4` assistant bubbles; visually confirmed via `LATEST ANSWER TRACE: Knowledge Acquisition` in `live_conv_mobile.png`.
2. **[Low] `resolve_proposal(..., action="reject")` Orphaned Conversational Source (`autonomous_service.py:1353-1396`):** Clicking the UI `Reject` button on an already-persisted conversational proposal archives its facts without calling `_archive_orphaned_conversational_sources_in_session` (unlike update superseding and topic forgetting).
3. **[Low] Non-Possessive `poss_fact` Determiner Edge (`autonomous_extractor.py:903-906`):** Phrases like `"Remember that the room is B-204"` could extract `"the"` as the subject entity when explicitly prefixed with `"Remember that..."`.
4. **[Low] Mobile Screenshot Captured with Drawer Open (`live-conversational-learning-acceptance.spec.ts:304-318`):** `live_conv_mobile.png` captures mobile overflow check with the `Intelligence & Evidence` drawer open rather than closed chat composer view (note: closed mobile chat layout without overflow was separately verified in `final_mobile_chat.png` and `chat-workspace.spec.ts`).
5. **Minor Drawer Fact Counter Note:** In `live_conv_mobile.png`, `Your Knowledge Base` shows `4 Facts` (all non-deleted user rows: `2` active + `2` archived), matching the existing `GET /api/v1/knowledge/facts` contract, while `Sources` (`2`) reflects active sources.

---

## 8. Final Decision

**PASS** — NEXA-AI's conversational autonomous knowledge acquisition pipeline (`Teach -> Recall -> Update -> Reason -> Forget`, epistemic separation, PostgreSQL persistence/archival, Qdrant semantic cleanup, and responsive UI feedback) works reliably end-to-end against real services with **0 Critical, 0 High, and 0 Medium** findings.
