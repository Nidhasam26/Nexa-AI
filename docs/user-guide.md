# NEXA-AI User Guide

**NEXA-AI — Beyond Artificial Conversation** (`http://127.0.0.1:3000`). NEXA-AI is built so it does not merely know answers — it knows how to build understanding. Structured facts live in PostgreSQL, declarative rules execute deterministically, read-only tools run under authorization gates, and every grounded reply lets you inspect its exact evidence and provenance.

---

## How NEXA-AI Works (Plain-English Overview)

- **Structured Knowledge Base (`/knowledge`):** Stores sources (JSON bundles, CSV tables, or text/Markdown documents), entities (like departments), relationships (like `employee-count`), and individual facts tagged as `verified` or `unverified` with supporting excerpts.
- **Declarative Rules & Deterministic Inference (`/rules`):** Lets you define explicit `IF -> THEN` rules without writing code. Because evaluation uses deterministic logic rather than LLM guesswork, the same facts and rules always yield the exact same conclusions and flags.
- **Unified Intelligent Assistant (`/chat`):** Instead of picking or managing separate bots, you converse with one unified **Nexa-AI** assistant. On every turn, the backend classifies your intent, retrieves stored knowledge when relevant, evaluates active declarative rules, executes authorized read-only lookup tools, and passes verified evidence to the language model to write a natural-language response.
- **Inspectable Provenance & Activity (`/activity`):** Every grounded reply includes an **`Intent`** badge, **`How it reasoned`** step-by-step server trace, resolved facts and source excerpts, and a toggleable **`Intelligence & Evidence`** drawer. When no stored facts match, NEXA-AI reports that honestly instead of inventing claims. You can browse all real conversations, sources, and rules chronologically in **Activity** (`/activity`).

---

## 1. Register and Log In

1. Open `http://127.0.0.1:3000/login` (or click **Sign in** in the header).
2. Switch to the **Create account** tab to register (display name, email, password of at least 12 characters), or sign in with an existing account.
3. After signing in, you land directly inside **Chat** (`/chat`), the unified home experience. The minimalist primary header keeps focus on **Chat** while the **Profile Menu** (top-right avatar) opens **Account & Settings** (`/account`), where you can reach:
   - **Knowledge Management** (`/knowledge`) — Sources, facts, entities, and relations.
   - **Rules & Reasoning** (`/rules`) — Guided IF/THEN rule builder, AST editor, forward preview, and goal proof check.
   - **Activity & History** (`/activity`) — Chronological workspace feed across conversations, sources, and rules.
   - **Workspace Overview** (`/`) — Live metrics (**Knowledge Sources**, **Structured Facts**, **Reasoning Rules**, **Conversations**) and the **3-step Unified Intelligent Workflow** (`1. Add Knowledge`, `2. Define Rules`, `3. Ask Nexa-AI`).
   - **Assistant Memory Controls** and session security (**Sign out** / **Sign out all devices**).
4. **Admin Dashboard (`/admin`):** Hidden from ordinary user navigation; direct navigation by non-administrators shows an access-denied notice without admin controls or privileged diagnostics.

---

## 2. Unified Assistant Behavior

No agent configuration or bot switching is required. **Nexa-AI** routes each prompt automatically through intent classification (such as *Fact Lookup*, *Rule Reasoning*, *Relationship & Graph Query*, *Document & Source Lookup*, *Tool-Assisted Lookup*, *Knowledge Synthesis*, *Direct Conversation*, or *Clarification Check*). *(Legacy agent-management endpoints and `/agents` remain preserved strictly for backward compatibility.)*

---

## 3. Acquire and Explore Structured Knowledge (`/knowledge`)

Open **Knowledge Base** (`/knowledge`), organized into three tabs:

### A. Sources & Acquisition
Choose an ingestion method on the left:
- **JSON Bundle:** Structured `entities`, `relations`, and `facts` with provenance metadata (`excerpt`, `locator`).
- **CSV Triples:** CSV rows (`subject_slug,relation_slug,object_slug,object_value,object_datatype,confidence,verification_status,excerpt`).
- **Document:** Markdown or plain text split automatically into indexed document segments searchable directly via PostgreSQL (and vector similarity when optional Qdrant is configured).

Manage existing sources on the right (**Active** / **Archived**, **All scopes** / **My private sources** / **System sources**), inspect **Segments**, or **Archive / Delete** your own sources.

### B. Facts & Evidence
- Browse stored facts with verification and scope filters.
- Click **Inspect evidence** on any fact to see its backing source title, excerpt, locator, and confidence.
- Mark private facts as **Verify** or **Dispute**, or create individual backed facts via **New Fact**.

### C. Entities & Relations
- Search entities by name or slug, filter by scope, and create or delete private entities and relations. Use **Define Rules →** in the header when ready for the next step.

---

## 4. Author and Test Declarative Rules (`/rules`)

Open **Declarative Knowledge Rules** (`/rules`):

1. Click **New Rule** and provide a **Slug**, **Name**, **Priority** (`-1000` to `1000`), optional **Description**, and optional **Provenance Source**.
2. Choose either editor tab:
   - **Guided Builder:** Define an `IF` fact pattern (e.g., `?d --[employee-count]--> ?n`), an optional `AND Comparison Condition` (`gt`, `gte`, `lt`, `lte`, `eq`, `ne`, `contains`, `starts_with`), and `THEN` outcomes (**Assert Derived Fact** and/or **Emit Reasoning Flag**).
   - **Declarative AST JSON:** Edit structured schema v1 rule conditions directly (arbitrary Python or executable code is always rejected).
3. Click **Create Rule**.
4. Click **Test Rules (Forward Preview)** to test all active rules against your active facts in read-only mode (`fixpoint` status, derived facts, emitted flags, and conflicts).
5. Use **Use in Chat →** when ready to ask questions.

---

## 5. Chat, Living Companion & Evidence Inspection (`/chat`)

1. Open **Chat** (`/chat`) and click **New chat**.
2. Click one of the suggested **Starter prompts**, attach a file via the paperclip button (`.md`, `.txt`, `.csv`, `.json` files ingest into your Knowledge Base; `.py`, `.ts`, `.tsx`, `.js`, `.sql` snippets attach for analysis), or type a question and press **Enter** (press **Stop** while streaming to cancel cleanly).
3. Watch the integrated **Living Robot companion** above the composer reflect real application states: friendly wave on arrival, gentle float/blink in idle, subtle eye tracking while typing, glowing antenna during thinking, cyan visor scan during knowledge retrieval/indexing, glowing torso conduits during deterministic inference, conversational hand gestures while streaming tokens, happy expression on completion, concerned amber expression on errors, and calm settle on cancel (all animations pause cleanly when OS `prefers-reduced-motion: reduce` is enabled).
4. Click **Intelligence & Evidence** in the header to open the context drawer showing:
   - Active **Nexa-AI Unified Core** capabilities (Intent Routing, Knowledge Grounding, Deterministic Rules, Controlled Read-Only Tools, Memory).
   - **Authorized Tools** console where you can run read-only tools directly (including approval prompts for write-scoped tools such as `memory.propose_save`).
   - Live counts from your Knowledge Base (**Sources**, **Facts**, **Rules**) and latest answer trace.
5. Beneath any grounded assistant reply:
   - Review inline epistemic pills (**`Stored Fact`**, **`Inferred Conclusion`**, **`Rule Activated`**, **`Conflicting Knowledge`**, **`Insufficient Evidence`**) plus **`Intent`**, **`Knowledge grounded`**, verification badge, and **`Tools used:`** pills.
   - Click **`How it reasoned`** (or click any epistemic pill) to inspect **A. Knowledge Retrieved**, **B. Reasoning Process** (**Derivation & execution trace**), **C. Evidence & Provenance**, derived conclusions, flags, unresolved conflicts, verified/unverified facts, and backing source excerpts resolved from PostgreSQL (or open **Latest Answer Trace** inside the **Intelligence & Evidence** drawer).
6. Open **Activity** (`/activity`) via **Profile Menu → Account & Settings** to filter and jump straight into any conversation, source, or rule.

---

## Known Limitations

- **Read-Only Assistant Boundaries:** Conversations in `/chat` run read-only lookups and deterministic rule checks (`persist_derived=false`); create, verify, edit, or delete facts and rules explicitly in `/knowledge` and `/rules`.
- **Optional Vector Indexing:** Semantic vector search via Qdrant is optional; core keyword, graph, and document-segment search run directly against PostgreSQL.
- **Chat Text Generation vs. Rule Reasoning:** Rule testing (`/rules`) runs deterministically without any LLM (`NEXA_INFERENCE_PROVIDER=none` supported), whereas `/chat` responses require configuring `mock` (offline demo) or `gemini`.
