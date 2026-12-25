# NEXA-AI User Guide

NEXA-AI is a **Knowledge-Based Intelligent AI Agent** web application (`http://127.0.0.1:3000`). Instead of relying only on a language model's training memory, NEXA-AI stores your structured knowledge in PostgreSQL, evaluates deterministic rules to derive verified conclusions, runs authorized read-only tools when enabled, and lets you inspect the exact evidence behind every grounded answer.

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
3. After signing in, you arrive at `/chat`. Use the top navigation bar to move between **Overview** (`/`), **Chat** (`/chat`), **Knowledge Base** (`/knowledge`), **Rules** (`/rules`), **Activity** (`/activity`), and **Account** (`/account`).
   - **Overview** (`/`) displays real counts for **Knowledge Sources**, **Structured Facts**, **Reasoning Rules**, and **Conversations**, plus the **Unified Intelligent Workflow** (`1. Add Knowledge`, `2. Define Rules`, `3. Ask Nexa-AI`).
4. Use the top-right avatar menu to open **Account & Profile** (`/account`) to update your display name or sign out (this device or all devices).
5. **Admin Dashboard (`/admin`):** Hidden from ordinary user navigation; direct navigation by non-administrators shows an access-denied notice without admin controls or privileged diagnostics.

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

## 5. Chat, Activity Transparency & Evidence Inspection (`/chat`)

1. Open **Chat** (`/chat`) and click **New chat**.
2. Click one of the suggested **Starter prompts** or type your own question and press **Enter** (press **Stop** while streaming to cancel cleanly). No manual agent selection is needed.
3. Click **Intelligence & Evidence** in the header at any time to open the context drawer showing:
   - Active **Nexa-AI Unified Core** capabilities (Intent Routing, Knowledge Grounding, Deterministic Rules, Controlled Read-Only Tools).
   - Live counts from your Knowledge Base (**Sources**, **Facts**, **Rules**).
   - Latest answer intent route, activity trace, and tool execution statuses.
4. Beneath any grounded assistant reply:
   - Check the **`Intent`** category badge, **`Knowledge grounded`** toggle badge (`derived`, `flags`, `conflicts`, `truncated`), and **`Tools used:`** pills.
   - Click **`How it reasoned`** to inspect:
     - **What Nexa-AI did on this turn** (honest step-by-step activity log matching actual backend operations).
     - Derived conclusions, insight flags, and unresolved conflict warnings.
     - Verified/unverified facts and backing source titles resolved securely from PostgreSQL.
     - Optional technical provenance IDs and rule references.
5. Open **Activity** (`/activity`) to filter and jump straight into any conversation, source, or rule, and reload `/chat` to confirm persistent history in PostgreSQL.

---

## Known Limitations

- **Read-Only Assistant Boundaries:** Conversations in `/chat` run read-only lookups and deterministic rule checks (`persist_derived=false`); create, verify, edit, or delete facts and rules explicitly in `/knowledge` and `/rules`.
- **Optional Vector Indexing:** Semantic vector search via Qdrant is optional; core keyword, graph, and document-segment search run directly against PostgreSQL.
- **Chat Text Generation vs. Rule Reasoning:** Rule testing (`/rules`) runs deterministically without any LLM (`NEXA_INFERENCE_PROVIDER=none` supported), whereas `/chat` responses require configuring `mock` (offline demo) or `gemini`.
