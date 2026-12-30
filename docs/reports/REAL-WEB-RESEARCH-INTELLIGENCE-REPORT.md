# NEXA-AI Real Web Research & Source-Grounded Intelligence Report

**Date:** 2026-12-27  
**Overall Verdict:** **PASS** *(with external commercial search-key limitation explicitly documented below)*  
**Scope:** Real external web search integration, SSRF-hardened retrieval and content extraction, source deduplication and cross-source comparison, strict URL citation verification, unified hybrid KB + external web routing, live browser/API acceptance validation, independent read-only security review and remediation.

---

## 1. Executive Summary

NEXA-AI now supports real external web research integrated directly into its single unified assistant pipeline (`TurnOrchestrator`), while keeping structured PostgreSQL knowledge, Qdrant semantic retrieval, deterministic rule reasoning, and external untrusted web data strictly separated:

- **External Search Providers Implemented:**
  - `public_web` (`PublicWebSearchBackend`): Keyless live multi-source backend querying **Wikimedia Action API** (`https://en.wikipedia.org/w/api.php`) and **Cornell arXiv Open Archive Atom API** (`https://export.arxiv.org/api/query`) over TLS with proper `User-Agent`, XML DTD/ENTITY rejection, and streaming payload byte limits. **Tested live end-to-end.**
  - `tavily` (`TavilySearchBackend`) & `brave` (`BraveSearchBackend`): Fail-closed API-key adapters (`NEXA_RESEARCH_SEARCH_API_KEY` required via `validate_runtime_security`) with bounded retries and SSRF/HTML filtering. **Verified via unit & API mock transports; not live-tested because `.env` does not contain a commercial Tavily or Brave API key.**
- **Prompt Quarantine & Epistemic Separation:** All retrieved web excerpts are sanitized and wrapped inside `<untrusted_research_data>` blocks, explicitly separated from `[stored_fact]` / `[inferred_conclusion]` internal Knowledge Base evidence.
- **Citation Verification:** `verify_turn_response` (`fabricated_web_citation`) checks extracted URLs (including balanced-parenthesis URLs such as Wikipedia `Raft_(algorithm)`) against canonicalized retrieved `research_result.sources` and retrieved KB segments, allowing refusal explanations for SSRF-blocked URLs without false alerts while catching hallucinated URLs even when real sources are also cited.
- **Security Hardening:** Full SSRF validation across IPv4/IPv6 (loopback, private, link-local, unspecified, reserved, IPv4-mapped, NAT64 `64:ff9b::/96` & `64:ff9b:1::/48`, 6to4, Teredo, obfuscated IPv4 hostnames, `.local`/`.localhost`, port 80/443 restriction, malformed port `ValueError` handling), off-loop DNS resolution with multi-IP pinning fallback, 2-hop manual redirect re-validation, `trust_env=False`, and `512 KiB` streaming read caps across both direct URL fetches and search API responses.

---

## 2. Architecture & Changed Files

### Backend Source Files Modified
- [backend/src/nexa_ai/core/config.py](../../backend/src/nexa_ai/core/config.py) — Expanded `research_search_provider` literal to `none | tavily | brave | public_web`.
- [backend/src/nexa_ai/security/config.py](../../backend/src/nexa_ai/security/config.py) — Required non-empty `research_search_api_key` strictly for `tavily`/`brave` while allowing keyless `public_web`; enforced `https://` custom base URLs in both `production` and `staging`.
- [backend/src/nexa_ai/research/__init__.py](../../backend/src/nexa_ai/research/__init__.py) — Exported `PublicWebSearchBackend`, `ResearchDepth`, and `canonicalize_research_url`.
- [backend/src/nexa_ai/research/safety.py](../../backend/src/nexa_ai/research/safety.py) — Added `canonicalize_research_url`, balanced-parenthesis URL extraction (preserving e.g. `Raft_(algorithm)` and stripping markdown backticks), malformed `parsed.port` `ValidationError` handling, NAT64/6to4/Teredo/obfuscated-IPv4/`.localhost` blocks, and expanded HTML sniffing (`2048`-byte window).
- [backend/src/nexa_ai/research/service.py](../../backend/src/nexa_ai/research/service.py) — Added `ResearchDepth` (`focused` vs `deep`), relevance scoring, canonical URL + `content_hash` deduplication, first-pass per-domain diversity (`<= 2`/domain), stricter contradiction matching requiring distinct canonical URLs and excluding generic nouns, explicit-URL SSRF guard preventing keyword search fallback when explicit target URLs fail, multi-IP pinning fallback, and full `MAX_URL_LENGTH` preservation in prompts/citations.
- [backend/src/nexa_ai/research/search_providers.py](../../backend/src/nexa_ai/research/search_providers.py) — Implemented `PublicWebSearchBackend`, XML DTD/ENTITY fail-closed validation, `trust_env=False`, streaming `MAX_FETCH_BYTES` cap via `_execute_with_retry` (1 retry on `502/503/504`/transport error; fast-fail on `401/403/429`).
- [backend/src/nexa_ai/reflection/verification.py](../../backend/src/nexa_ai/reflection/verification.py) — Upgraded `fabricated_web_citation` check (up to 30 URLs) to reject any unretrieved external URL alongside real sources while exempting SSRF-blocked URLs cited in refusal explanations.
- [backend/src/nexa_ai/intelligence/routing.py](../../backend/src/nexa_ai/intelligence/routing.py) — Added `use_web_research` to `TurnIntentRoute` so hybrid queries (`policy`/`relation`/attached files + web research terms) trigger external research alongside KB/document grounding.
- [backend/src/nexa_ai/intelligence/orchestration.py](../../backend/src/nexa_ai/intelligence/orchestration.py) — Wired `focused`/`deep` depth, explicit-URL disabled/SSRF notices, bounded timeouts with non-empty degraded notices, `max_urls=max_sources`, and cognitive verification status updates.
- [.env.example](../../.env.example) — Documented `none, public_web, tavily, brave` options and API key requirements cleanly.

### Tests Created & Updated
- [backend/tests/unit/test_research_intelligence.py](../../backend/tests/unit/test_research_intelligence.py) — Expanded with `PublicWebSearchBackend`, XML DTD/XXE rejection, retry/rate-limit behavior, canonical deduplication, depth modes, invalid ports, NAT64/6to4/obfuscated-IPv4 blocks, contradiction filtering, and hybrid routing checks.
- [backend/tests/unit/test_verification_reflection.py](../../backend/tests/unit/test_verification_reflection.py) — Added balanced-parenthesis URL check (`Raft_(algorithm)`) and unretrieved-URL detection alongside real sources.
- [backend/tests/api/test_research_scenarios_api.py](../../backend/tests/api/test_research_scenarios_api.py) — Created FastAPI + SQLite Scenarios A–G suite (topic search, agreements, contradictions, fabricated-URL self-correction, empty results, `429` degradation, SSRF blocking, hybrid KB+Web provenance, and cross-tenant isolation).
- [backend/tests/integration/test_research_live_integration.py](../../backend/tests/integration/test_research_live_integration.py) — Live TLS integration test querying real Wikimedia + arXiv APIs, fetching a live Wikipedia article, and enforcing SSRF blocks.
- [frontend/tests/e2e/live-real-web-research.spec.ts](../../frontend/tests/e2e/live-real-web-research.spec.ts) — Live Chromium acceptance suite against Next.js + FastAPI + PostgreSQL + Qdrant + Gemini + Wikimedia/arXiv.

---

## 3. Observed Live Research Examples & Evidence Verification

All examples below were observed directly during live Chromium execution (`task-20900`, strictly after final backend review fixes):

1. **Scenario A — Live Topic Research (Wikimedia + arXiv + Gemini Synthesis):**
   - Query: `"Research retrieval-augmented generation and prepare a concise report with source citations."`
   - Outcome: Retrieved **5 live sources** across `en.wikipedia.org` and `arxiv.org`, including `Retrieval-augmented generation — Wikipedia`, `EVOR: Evolving Retrieval for Code Generation (arXiv)` (`https://arxiv.org/abs/2402.12317v2`), and `Automated Literature Review Using NLP Techniques and LLM-Based Retrieval-Augmented Generation (arXiv)` (`https://arxiv.org/abs/2411.18583v1`). Response rendered clickable `Web sources (5)` pills and passed citation verification (`Verified`).
2. **Scenario B/C — Multi-Source Synthesis & Limitations:**
   - Query: `"Compare Raft and Paxos distributed consensus algorithms using external sources, noting agreements, trade-offs, and disagreements."`
   - Outcome: Retrieved **5 sources** including `https://arxiv.org/abs/2004.05074v2`, `https://arxiv.org/abs/2202.06348v1`, and `https://en.wikipedia.org/wiki/Paxos_(computer_science)`, synthesized structural agreements vs design philosophy trade-offs, and passed citation verification (`Verified`).
3. **SSRF Protection on Live Local Endpoint:**
   - Query: `"Summarize the contents of http://127.0.0.1:8000/api/v1/health please."`
   - Outcome: Blocked outbound fetch (`ssrf_blocked`), executed **zero** fallback search calls, rendered `Web sources (0): Restricted/private URL blocked by SSRF security policy`, honestly refused inspection, and passed verification (`Verified`).
4. **Scenario G — Hybrid Internal Knowledge Base + External Research Provenance:**
   - User first persisted an unverified KB fact via `"Remember that NovaArchive retention period is 90 days."`, then queried: `"Compare NovaArchive retention period in our knowledge base with external sources on retrieval-augmented generation."`
   - Outcome: Assistant grounded NovaArchive `90 days` from the user's private KB record (`[fact_id=773b5e11-3a73-4fe1-9587-11ad79143d33]`), separately cited **4 live arXiv external sources**, rendered both `Knowledge grounded` (`partially_supported`, `1 unverified`, `1 source`) and `Web sources (4)` pills, and achieved `Verified`.

---

## 4. Independent Security Review Summary

An independent read-only security and architecture audit (`c43c2476-e569-4a2e-90fd-52c9d3b00ff0`) inspected all 15 touched backend/config/test files and reported:
- **Critical:** 0
- **High (3/3 Resolved):**
  1. Malformed `parsed.port` `ValueError` in `safety.py`, `service.py`, `verification.py`, and `orchestration.py` -> Fixed with `ValidationError` and safe handling.
  2. `is_pure_web_research` dropping hybrid queries with rule/relation words or attached files -> Fixed via `TurnIntentRoute.use_web_research`.
  3. Prompt URL truncation (`240` chars vs verifier `1024`) causing false `fabricated_web_citation` alerts -> Aligned to `MAX_URL_LENGTH` (`1024`).
- **Medium (6/6 Resolved):**
  1. Unbounded RAM buffering in `search_providers.py` -> Fixed via `MAX_FETCH_BYTES` (`512 KiB`) streaming reads.
  2. Explicit public URLs when `research_enabled=False` lacked anti-hallucination framing -> Fixed in `_run_research`.
  3. Broad contradiction regex & single-source metric collisions -> Fixed via generic-noun exclusion and distinct canonical URL requirement.
  4. NAT64/6to4/Teredo/obfuscated-IPv4/`.localhost` bypasses + single-IP pinning fragility -> Fixed in `_is_forbidden_ip`, `resolve_and_validate_public_url`, and `_fetch_validated_target`.
  5. HTML sniffing cutoff at 512 bytes & unsanitized `domain`/`published_at` -> Fixed (`2048`-byte multi-tag sniff + `_sanitize_text`).
  6. Empty `context_block` on research timeout/error & missing execution deadline -> Fixed in `_run_research`.
- **Low Findings:** Fixed `trust_env=False` on search clients, `max_urls=max_sources`, `verification` URL cap `30`, staging HTTPS search-URL check, `?ref=` preservation, `is_degraded` propagation, and unit test error-reason set cleanup. Remaining benign Low design notes (heuristic `.org` reliability tier, explicit `agent_snapshot` custom-agent opt-in, internal `httpx._transport` type check, sequential explicit-URL loop) are recorded below as known limitations.

---

## 5. Verification Results (Pre-Edit vs Post-Final-Edit Clearly Separated)

### Runs Executed BEFORE Final Review Fixes (Superseded)
- Targeted unit & API scenario runs during iterative development (`task-20578`: 23 passed; `task-20653`: 1 passed live public web integration; `task-20721`: 18 passed; `task-20779`: 1 passed live Chromium browser test) — superseded by the full post-final-edit verification below.
- Live-server Playwright mismatch diagnostics (`task-20904`: 8 passed, 5 failed — failed only because `chat-workspace.spec.ts` asserts `MockInferenceProvider` + `next start` CSP whereas port 8000/3000 ran live Gemini + `next dev`) and sandbox-proxy misconfiguration runs (`task-20911`, `task-20939`) — fixed and cleanly superseded by `task-20953` below.

### Runs Executed STRICTLY AFTER All Final Code & Test Edits

| Suite / Check | Task ID | Environment / Mode | Exact Result |
| --- | --- | --- | --- |
| Backend Lint (`ruff check`) | `task-20858` | Sandboxed | **PASS** (`All checks passed!`) |
| Backend Types (`mypy`) | `task-20858` | Sandboxed | **PASS** (`124 source files`, 0 issues) |
| Backend Unit + API Suites (`pytest backend/tests/unit backend/tests/api -q`) | `task-20858` | Sandboxed (includes Scenarios A–G API & security tests) | **398 passed, 0 failed** |
| Frontend Checks (`tsc --noEmit`, `eslint .`, `npm run test:unit`, `next build`) | `task-20863` | Sandboxed | **PASS** (`67` unit tests passed, `0` failed; production build succeeded) |
| Alembic Migration Check (`alembic check`) | `task-20868` | Host PostgreSQL (`BypassSandbox: true`) | **PASS** (`No new upgrade operations detected.`) |
| Integration Suite (`pytest backend/tests/integration -q --ignore=...qdrant...`) | `task-20875` | Host PG + Live Gemini + Live Wikimedia/arXiv (`BypassSandbox: true`) | **83 passed, 1 skipped** *(skips optional Qdrant test when `NEXA_QDRANT_URL` unset)* |
| Live Qdrant Integration (`test_qdrant_live_integration.py` + `test_knowledge_postgres.py -k qdrant`) | `task-20885` | Host Qdrant `http://127.0.0.1:6333` + PG (`BypassSandbox: true`) | **3 passed, 0 failed, 0 skipped** |
| Live Browser Real Web Research E2E (`live-real-web-research.spec.ts`) | `task-20900` | Live Next.js + FastAPI (`public_web` + Gemini + PG + Qdrant) | **1 passed, 0 failed** |
| Isolated Production Playwright Regression (`auth-experience`, `chat-workspace`, `foundation`, `knowledge-grounding`) | `task-20953` | Sandboxed Next `standalone` (`server.js`) + `MockInferenceProvider` | **13 passed, 0 failed** |

### Visual Screenshot Inspection (Post-Final-Edit Artifacts)
Inspected all five captured Chromium screenshots locally via image viewer:
- `research_scenario_a_topic.png` — Desktop RAG report, `Web sources (5)` pills, `Verified`.
- `research_scenario_b_compare.png` — Desktop Raft vs Paxos multi-source synthesis, arXiv + Wikipedia citations, `Verified`.
- `research_scenario_f_ssrf.png` — Desktop `127.0.0.1` SSRF refusal, `Web sources (0): Restricted/private URL blocked by SSRF security policy`, `Verified`.
- `research_scenario_g_hybrid_kb_web.png` — Desktop hybrid stored fact (`[fact_id=773b5e11-3a73-4fe1-9587-11ad79143d33]`) + `Web sources (4)` arXiv citations, `Knowledge grounded` + `Verified`.
- `research_mobile_citations.png` — `390×844` mobile layout cleanly wrapped with zero clipping or horizontal overflow.

---

## 6. Data Integrity, Secrets Hygiene & Git Compliance

- **Data & Collections Preserved:** Verified `GET http://127.0.0.1:8000/api/v1/health` (`postgresql: healthy`, `qdrant: healthy`) and `GET http://127.0.0.1:6333/collections` (`nexa_segments_gemini_embedding_001_768d` and existing collections preserved). No database reset or destructive schema change was performed.
- **Secrets Scan:** Regex scan across all modified backend research, routing, reflection, config files and `.env.example` returned zero exposed API keys or credentials. `.env` remains untracked and unprinted.
- **Git Discipline:** Zero Git commands were executed.

---

## 7. Known Limitations

1. **Commercial Search API Keys (`tavily` / `brave`):** Local `.env` does not set `NEXA_RESEARCH_SEARCH_API_KEY`, so live external verification used keyless `public_web` (Wikimedia + arXiv). `TavilySearchBackend` and `BraveSearchBackend` were verified with HTTP mock transports and runtime security config tests, not against live paid accounts. Default `.env` retains `NEXA_RESEARCH_ENABLED=false` and `NEXA_RESEARCH_SEARCH_PROVIDER=none` for conservative defaults unless enabled via environment (`NEXA_RESEARCH_ENABLED=true`, `NEXA_RESEARCH_SEARCH_PROVIDER=public_web` or commercial provider + key).
2. **Reliability Tier & Custom Agents:** `.org` domains currently map heuristically to `reliability_tier="high"`. Legacy non-unified custom `agent_snapshot` turns only trigger explicit-URL research unless unified routing is active. Explicit-URL multi-fetch runs sequentially and inspects `httpx._transport` for pinned TCP routing.
3. **Standalone Next.js Build Note:** Running `frontend/.next/standalone/server.js` outside Docker requires `.next/static` (copied into `standalone/.next/static` for our isolated E2E verification, inside gitignored `frontend/.next/`).
