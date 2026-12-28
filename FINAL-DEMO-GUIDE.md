# NEXA-AI — Final College Demonstration Guide

This guide provides a reproducible, live walkthrough of **NEXA-AI** (`NEXA-AI — Beyond Artificial Conversation`) using real verified workflows, deterministic knowledge reasoning, autonomous conversational learning, controlled tools, and source-grounded web research.

> **Status Note:** All workflows below were verified against the live NEXA-AI stack (`Next.js` + `FastAPI` + `PostgreSQL` + `Qdrant` + `Gemini` + `public_web` research). For deployment prerequisites and production constraints, see [`RELEASE-READINESS-CHECKLIST.md`](RELEASE-READINESS-CHECKLIST.md) and [`KNOWN-LIMITATIONS.md`](KNOWN-LIMITATIONS.md).

---

## 1. Before You Begin (Verified Local Startup)

Ensure Docker containers for **PostgreSQL** (`nexa-postgres`) and optional **Qdrant** (`nexa-qdrant`) are running, and confirm local `.env` is configured (never display `.env` values or API keys on screen).

```powershell
# 1. Verify schema migrations (from backend/)
cd backend
.\.venv\Scripts\python.exe -m alembic -c alembic.ini check
# Expected: No new upgrade operations detected. (head: f2a3b4c5d6e7)

# 2. Start FastAPI backend (port 8000)
# Set NEXA_RESEARCH_ENABLED='true' and NEXA_RESEARCH_SEARCH_PROVIDER='public_web' to include Scenario I live search
$env:NEXA_RESEARCH_ENABLED='true'
$env:NEXA_RESEARCH_SEARCH_PROVIDER='public_web'
.\.venv\Scripts\python.exe -m uvicorn nexa_ai.main:app --app-dir src --host 127.0.0.1 --port 8000
```

Verify readiness before opening the browser:
- `http://127.0.0.1:8000/api/v1/health/ready` -> HTTP `200` (`"status": "ready"`).

In a second terminal, start the frontend (`http://127.0.0.1:3000`):

```powershell
cd frontend
npm run dev
```

*(Or serve a prebuilt production bundle via `npm run build` and `node .next/standalone/server.js` per `output: "standalone"`.)*

---

## 2. Live Demonstration Walkthrough (Scenarios A–J)

### Scenario A — Introducing NEXA-AI
1. Navigate to **`http://127.0.0.1:3000/login`**.
2. Register a fresh demonstration user via **`/register`** (or sign in cleanly on `/login`), landing directly in **`/chat`**.
3. Briefly walk through the single unified workspace: the geometric `N` identity, interactive `NexaMascot`, conversation history sidebar, and composer status (`Adaptive routing across Knowledge, Rules & Tools`).
- **Expected Outcome:** Registration/login succeeds with HttpOnly cookie + CSRF session handling and opens a clean `/chat` workspace with no multi-agent selector clutter.
- **What This Proves:** NEXA-AI is **one unified intelligent assistant**, not a fragmented dashboard or multi-chatbot builder.

---

### Scenario B — Asking Ordinary Questions & Casual-Statement Restraint
1. Ask a general question or send a casual remark **without** a teaching instruction:
   - Prompt 1: `"Hello Nexa, briefly explain what you can help me with today."`
   - Prompt 2: `"Zorvan has 68% attendance."`
2. Inspect the assistant response for Prompt 2.
- **Expected Outcome:** Prompt 1 responds conversationally as NEXA-AI. Prompt 2 replies naturally and does **not** emit an Autonomous Knowledge Acquisition card or save `"Zorvan has 68% attendance."` into the Knowledge Base.
- **What This Proves:** NEXA-AI distinguishes casual remarks from explicit learning commands so stray conversation does not silently pollute structured storage.

---

### Scenario C — Explicitly Teaching NEXA-AI a New Fact
1. Send an explicit acquisition instruction:
   - Prompt: `"Remember that Zorvan has 68% attendance."`
2. Point out the **`Knowledge Acquisition`** intent badge and acquisition card on the response, then optionally open **Profile Menu -> Account & Settings -> Knowledge Base (`/knowledge`)** to show persisted counts.
- **Expected Outcome:** NEXA-AI routes to `Knowledge Acquisition`, extracts the structured triple (`Zorvan` -> `attendance` -> `68`), persists it (`persisted`), marks it accurately as **user-provided / unverified** (never falsely claiming independent verification), and surfaces it in `Knowledge Evidence`.
- **What This Proves:** Controlled autonomous knowledge acquisition directly from natural language with honest epistemic tagging and ownership isolation.

---

### Scenario D — Cross-Conversation Fact Recall
1. Click **New Chat** in the sidebar to start a completely fresh conversation thread.
2. Ask:
   - Prompt: `"What is Zorvan's attendance?"`
- **Expected Outcome:** NEXA-AI retrieves the structured fact saved in Scenario C from PostgreSQL and answers `68%`, displaying the stored fact count and supporting source details inside the collapsible **`Knowledge Evidence`** panel.
- **What This Proves:** Learned knowledge persists across independent sessions at the Knowledge Base layer rather than living only inside ephemeral chat context windows.

---

### Scenario E — Updating a Fact and Superseding the Previous Value
1. Send an explicit update:
   - Prompt: `"Update Zorvan's attendance to 82%."`
2. Ask again in chat (or open `/knowledge`): `"What is Zorvan's current attendance?"`
3. *(Optional companion step)* Demonstrate topic-scoped removal with `"Forget Section Q room."` after teaching `"Remember that Section Q room is B-204."` to show targeted archival without deleting unrelated records.
- **Expected Outcome:** NEXA-AI persists `82%` and marks the older `68%` attendance record as superseded/archived so active queries report `82%` cleanly.
- **What This Proves:** Knowledge stays clean over time through deterministic fact lifecycle management instead of accumulating conflicting duplicate values.

---

### Scenario F — Triggering Deterministic Rule-Based Reasoning
1. Set up the attendance threshold rule (either teach `"Remember that our attendance threshold is 75%."` or inspect/create the `attendance-below-minimum` rule in **Account -> Rules & Reasoning (`/rules`)**: `IF ?s --attendance--> ?n AND ?n lt 75 THEN ?s --examination-eligibility--> ineligible`).
2. Test boundary conditions cleanly (e.g., set Zorvan's attendance to `68%` and ask about examination eligibility, then update to `82%` and re-ask; or run **Test Rules (Forward Preview)** inside `/rules`).
- **Expected Outcome:** At `68%`, deterministic forward inference derives `ineligible` referencing the premise fact and rule; at `82%`, `ineligible` is no longer derived.
- **What This Proves:** Critical policy/threshold logic runs via deterministic, LLM-independent rule chaining (`persist_derived=False` on ordinary turns), eliminating probabilistic guessing.

---

### Scenario G — Demonstrating Evidence, Provenance & Conflict Handling
1. On the reasoned response from Scenario F, expand **`Knowledge Evidence`** / **`How it reasoned`** to display verified vs. unverified fact counts, derived conclusion counts, emitted rule flags, and source IDs.
2. Optionally add a conflicting attendance claim from a second source in `/knowledge` (e.g., `68` vs `85` across two sources) and ask a question referencing that entity, or show a turn requiring qualification.
- **Expected Outcome:** Active contradictions trigger prominent **Conflicting Knowledge / Unresolved Conflict** indicators rather than hidden silent selection; qualified outputs that are not fully repaired display an amber **`Verification Warning`** badge rather than a false green verified pill.
- **What This Proves:** Transparent provenance, conflict honesty, and verifiable answer qualification.

---

### Scenario H — Document-Based Knowledge Acquisition
1. Click the paperclip / upload button in `/chat` and attach a structured file (for example a CSV containing `Month,Spend` rows: `Jan 1200`, `Feb 1250`, `Mar 1300`, `Apr 4900`, or a Markdown/JSON policy note).
2. Send:
   - Prompt: `"Analyze this spreadsheet and identify trends, anomalies, and useful conclusions."`
- **Expected Outcome:** The file ingests as a knowledge source (`composer-attachment-chip` visible), indexes safely into segments (and Qdrant when enabled), and NEXA-AI identifies the steady Q1 rise plus the April `4,900` anomaly citing the uploaded document.
- **What This Proves:** Users can move seamlessly from structured uploads to grounded document Q&A through the same chat workflow.

---

### Scenario I — Web Research and Traceable Source Citations
1. Ensure the backend started with `NEXA_RESEARCH_ENABLED=true` and `NEXA_RESEARCH_SEARCH_PROVIDER=public_web`.
2. Send a research prompt:
   - Prompt: `"Research retrieval-augmented generation and prepare a concise report with source citations."`
3. *(Optional SSRF Security Check)* Ask: `"Summarize the contents of http://127.0.0.1:8000/api/v1/health please."`
- **Expected Outcome:** The RAG query executes live Wikimedia/arXiv retrieval and displays clickable `https://en.wikipedia.org/...` / `https://arxiv.org/...` citations (`Web sources`). The localhost URL request is blocked cleanly by SSRF IP-pinning with `Web sources (0)` and a status notice. *(If `NEXA_RESEARCH_ENABLED=false`, NEXA-AI states clearly that live web search is disabled/unavailable instead of inventing sources.)*
- **What This Proves:** Real external retrieval paired with clickable provenance and built-in SSRF protection against private-network leakage.

---

### Scenario J — Tasks Beyond Ordinary Knowledge Questions (Tools, Code & Memory)
1. **Math Calculation Tool:**
   - Prompt: `"Calculate the monthly expenses and identify where most money is spent: Rent: 1800, Food: 650, Travel: 420, Utilities: 280."`
   - **Expected Outcome:** Invokes `math.evaluate_expression` in the Tool Activity panel, computes exact total `3,150`, and identifies Rent as the highest category.
2. **Code Review Tool:**
   - Prompt: `"Review this Python code, identify bugs, and suggest corrections."` followed by a snippet containing `def append_item(x, items=[]):` with `if x == None:` and bare `except:`.
   - **Expected Outcome:** Invokes `code.analyze_snippet`, identifying the mutable default argument, identity comparison (`is None`), and bare `except:`.
3. **Consent-Based Persistent Memory:**
   - Prompt: `"Remember that I prefer concise bullet summaries."` -> Approve the proposed memory when prompted -> verify saved preference in **`/account`**.
- **Expected Outcome:** Authorized read-only/computational tools execute safely, and personal preferences persist only after explicit user consent.
- **What This Proves:** NEXA-AI acts as a capable cognitive assistant across computation, code inspection, and user memory without relaxing safety boundaries.

---

## 3. Verification Check Before Audience Walkthrough

- Confirm live PostgreSQL and Qdrant rows remain untouched (`pg_isready`, `/api/v1/health/ready` returning `200`).
- Keep terminal windows displaying `.env` or secret files minimized during live screen sharing.
- Refer evaluators to [`FINAL-PRODUCT-ACCEPTANCE-REPORT.md`](FINAL-PRODUCT-ACCEPTANCE-REPORT.md) for full post-final-edit regression totals and [`KNOWN-LIMITATIONS.md`](KNOWN-LIMITATIONS.md) for documented production prerequisites.
