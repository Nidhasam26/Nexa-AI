# NEXA-AI College Project Demonstration Script

This guide provides a reproducible live demonstration using the **Company Departments** scenario. All answers, derived classifications, flags, and tool records come dynamically from PostgreSQL knowledge storage, the deterministic Datalog inference engine, and server-controlled read-only tools — nothing is hardcoded.

---

## Evaluator Concept Guide (Non-Technical Summary)

1. **What NEXA-AI Is:** One unified Knowledge-Based Intelligent AI Assistant that pairs structured organizational knowledge, graph relationships, and deterministic rule reasoning with conversational AI.
2. **What Makes It Knowledge-Based:** Instead of trusting a language model's memory alone, NEXA-AI understands user intent, looks up facts and document segments stored in PostgreSQL, traverses graph edges, and evaluates explicit business rules first.
3. **How the Knowledge Base Works:** Documents (Markdown/plain text), tables (CSV), and structured JSON bundles are ingested into PostgreSQL as entities, typed relationships, facts, document segments, and source excerpts, strictly isolated per user account (with optional Qdrant vector indexing when configured).
4. **How Rules & Deterministic Inference Work:** Rules follow structured `IF ... THEN ...` logic (no executable scripts). A deterministic inference engine repeatedly applies active rules until no new conclusions remain (`fixpoint`), catching conflicts rather than hiding them.
5. **How the Assistant Uses Knowledge:** In unified `/chat`, the server routes each prompt across 8 deterministic intents, gathers verified facts, graph neighborhoods, and document excerpts, runs deterministic rule inference, executes authorized read-only tools, and passes only bounded, sanitized `<untrusted_knowledge_data>` and `<untrusted_tool_observations>` blocks to the LLM.
6. **How Users Inspect Evidence:** Users click **`How it reasoned`** under any response or open **`Intelligence & Evidence`** in `/chat` to verify the exact steps taken, intent classification, facts reviewed, rules applied, and source excerpts cited.
7. **Implemented Now vs. Limitations / Future Work:** Single-turn retrieval (PostgreSQL structured facts, graph, and lexical document segments, plus optional Qdrant), stratified forward/backward rule inference (`inference_provider="none"` safe), read-only knowledge tools, and provenance inspection are implemented end-to-end; natural-language chat narration requires `mock` or `gemini`, chat tools are strictly read-only, and automated multi-turn task planning / write-capable external tools remain future work. *(Local demos can run with `NEXA_INFERENCE_PROVIDER=gemini` for live narration or `NEXA_INFERENCE_PROVIDER=mock` for offline determinism.)*

---

## Prerequisites Before Presentation

1. Start PostgreSQL and verify Alembic migrations are at head (`f2a3b4c5d6e7`):
   ```powershell
   docker compose --profile db up -d
   cd backend
   .\.venv\Scripts\python.exe -m alembic upgrade head
   .\.venv\Scripts\python.exe -m alembic current
   ```
2. Configure `.env` at the repository root:
   - **Live LLM Narration (requires valid key & internet):** `NEXA_INFERENCE_PROVIDER=gemini` and `NEXA_GEMINI_API_KEY=<your-key>`
   - **Reliable Offline / Demo Fallback:** `NEXA_INFERENCE_PROVIDER=mock`
   - **Required for Localhost Multi-User Demos:** `NEXA_SECURITY_SHARED_BFF_PROXIES=127.0.0.1,::1`
   - **Optional Qdrant:** Leave `NEXA_QDRANT_URL=` blank unless starting `docker compose --profile vector up -d` (otherwise `/api/v1/health` and `/admin` mark the optional Qdrant probe as `degraded`, while chat, rules, and keyword/graph knowledge continue working cleanly).
3. Start the backend from the repository root so `.env` loads automatically:
   ```powershell
   # From repository root (NEXA-AI/)
   backend\.venv\Scripts\python.exe -m uvicorn nexa_ai.main:app --app-dir backend/src --host 127.0.0.1 --port 8000
   ```
4. Build and start the frontend *(note: `frontend/next.config.ts` sets `output: "standalone"`, so `npm run start` prints a standalone warning locally while serving `/`; `npm run dev` can also be used for local hot-reload development)*:
   ```powershell
   cd frontend
   npm run build
   npm run start
   ```
5. Open `http://127.0.0.1:3000`.

---

## Live Demonstration Steps & Expected Outcomes

### Step 1 — Register or Log In (`/login`)
- Navigate to `http://127.0.0.1:3000/login`, select **Create account**, and register a fresh user (Display name `Demo Presenter`, password >= 12 chars).
- **Expected outcome:** Account is created and navigates cleanly to `/chat`.

### Step 2 — Inspect the Live Overview & Unified Workflow (`/`)
- Open the top-right **Profile Menu → Account & Settings → Workspace Overview**.
- **Expected outcome:** Displays `0` **Knowledge Sources**, `0` **Structured Facts**, `0` **Reasoning Rules**, and `0` **Conversations** alongside the **3-step Unified Intelligent Workflow** (`1. Add Knowledge`, `2. Define Rules`, `3. Ask Nexa-AI`). **Admin** is hidden from ordinary users.

### Step 3 — Acquire Company Departments Knowledge (`/knowledge`)
- Navigate to **Knowledge Management** via **Profile Menu → Account & Settings → Knowledge Management** (or the `Add Knowledge` button on `/`). Keep **JSON Bundle** selected.
- **Source Title:** `Company Organization Handbook`
- Paste this JSON bundle:
  ```json
  {
    "entities": [
      { "slug": "engineering", "name": "Engineering", "entity_type": "department" },
      { "slug": "finance", "name": "Finance", "entity_type": "department" },
      { "slug": "hr", "name": "HR", "entity_type": "department" },
      { "slug": "large", "name": "Large", "entity_type": "classification" }
    ],
    "relations": [
      { "slug": "employee-count", "name": "Employee Count" },
      { "slug": "classified-as", "name": "Classified As" }
    ],
    "facts": [
      {
        "subject_slug": "engineering",
        "relation_slug": "employee-count",
        "object_value": "25",
        "object_datatype": "number",
        "verification_status": "verified",
        "excerpt": "Engineering currently employs 25 full-time staff.",
        "locator": "section-1"
      },
      {
        "subject_slug": "finance",
        "relation_slug": "employee-count",
        "object_value": "10",
        "object_datatype": "number",
        "verification_status": "verified",
        "excerpt": "Finance has 10 staff members.",
        "locator": "section-2"
      },
      {
        "subject_slug": "hr",
        "relation_slug": "employee-count",
        "object_value": "5",
        "object_datatype": "number",
        "verification_status": "verified",
        "excerpt": "HR consists of 5 coordinators.",
        "locator": "section-3"
      }
    ]
  }
  ```
- Click **Acquire Knowledge**.
- **Expected outcome:** Banner confirms `4 entities, 2 relations, 3 facts, 0 segments` acquired, and `Company Organization Handbook` appears in **Knowledge Sources**.

### Step 4 — Inspect Stored Facts & Excerpts (`/knowledge`)
- Switch to **Facts & Evidence** and click **Inspect evidence** on `Engineering (engineering) --[employee-count]--> 25`.
- **Expected outcome:** Displays `verified`, `confidence 100%`, source `Company Organization Handbook`, locator `section-1`, and excerpt *"Engineering currently employs 25 full-time staff."*
- Click **Define Rules →** in the header.

### Step 5 — Author a Classification Rule & Run Forward Preview (`/rules`)
- Click **New Rule**, set **Slug** `large-department-rule`, **Name** `Large Department Classification`, and **Description** `Classify departments with more than 20 employees as Large.`
- In **Guided Builder**:
  - Condition **Relation Slug:** `employee-count` (`?d` subject, `?n` object)
  - Check **AND Comparison Condition** (`gt (>)`, `number`, `20`)
  - Keep **Assert Derived Fact** checked (`?d`, `classified-as`, `Entity Slug`, `large`)
  - Check **Emit Reasoning Flag** (`large-department`, `?d`, `info`, `?d exceeds 20 employees`)
- Click **Create Rule**, then click **Test Rules (Forward Preview)**.
- **Expected outcome:** Preview shows `Status: fixpoint`, `Derived facts: 1`, `Emitted flags: 1` (classifying **Engineering** only; Finance `10` and HR `5` do not trigger).
- Click **Use in Chat →**.

### Step 6 — Query Unified Nexa-AI & Inspect Evidence (`/chat`)
- No agent selection is required; stay directly in **Chat** (`/chat`).
- Ask: `Check Engineering and see which departments exceed 20 employees.`
- **Expected outcome:**
  - Assistant reply streams cleanly (`[mock:nexa-mock-v1:turn=1] ...` in mock mode, or live Gemini prose in live mode), tagged **`Intent: Rule Reasoning`**.
  - **`Knowledge grounded`** toggle reports `1 derived` and `1 flag`, and **`Tools used:`** pills show `knowledge.search_entities · succeeded` and `knowledge.run_inference · succeeded`.
  - Clicking **`How it reasoned`** reveals **B. Reasoning Process** (**Derivation & execution trace**), `Engineering (engineering) --[classified-as]--> Large (large)`, `large-department`, verified fact `Engineering — employee-count → 25`, and source `Company Organization Handbook`.
  - Clicking **Intelligence & Evidence** in the header shows **Nexa-AI Intelligent Assistant** capabilities, live KB totals (`1` source, `3` facts, `1` rule), and latest turn reasoning trail.

### Step 7 — Demonstrate Honest Insufficient-Knowledge Handling (`/chat` & `/rules`)
- Note that active declarative rules run deterministically over all active stored facts on every grounded turn. To test a question with zero matching knowledge or active rule derivations:
  1. Open **Rules** and click **Disable** on `Large Department Classification` (demonstrating live rule enable/disable control), OR open a fresh clean user account with an empty Knowledge Base.
  2. Return to **Chat** (`/chat`) and ask: `What is Marketing's employee count?`
- **Expected outcome:**
  - The grounding badge displays **`No KB match`** (`0` verified facts, `0` derived facts, `0` sources).
  - Clicking **`How it reasoned`** explicitly states: *"Insufficient evidence: checked the Knowledge Base and active rules, and found no directly matching structured facts for this question."*
  - *(Note: When running with `NEXA_INFERENCE_PROVIDER=mock`, mock output echoes `[mock:nexa-mock-v1:turn=...] What is Marketing's employee count?`, whereas live `gemini` narrates the lack of stored facts directly in prose.)*
  - Re-enable `Large Department Classification` in **Rules** if you want the rule active again afterward.

### Step 8 — Verify Persistence, Activity Timeline & Dashboard Metrics
- Reload `/chat` (`F5`) -> confirm messages, intent badge, grounding panel, and tool execution pills persist in PostgreSQL.
- Open **Activity & History** via **Profile Menu → Account & Settings → Activity & History** -> confirm your conversation, handbook source, and classification rule appear chronologically with direct deep links.
- Open **Workspace Overview** via **Account & Settings** -> confirm stats show `1` **Knowledge Source**, `3` **Structured Facts**, `1` **Reasoning Rule**, and `1`+ **Conversation**.

---

## Automated Verification Equivalents

```powershell
# Backend PostgreSQL Scenario Test
cd backend
.\.venv\Scripts\python.exe -m pytest tests/integration/test_day1_demo_workflow.py -q

# Full UI Playwright Scenario Tests (requires live backend with NEXA_INFERENCE_PROVIDER=mock & NEXA_SECURITY_SHARED_BFF_PROXIES=127.0.0.1,::1 + Next.js on 127.0.0.1:3000)
cd frontend
npx playwright test tests/e2e/knowledge-and-rules-ui.spec.ts tests/e2e/knowledge-grounding.spec.ts
```
