# NEXA-AI — Known Limitations & Release Conditions

This document records verified architectural boundaries, deployment conditions (accounting for the **CONDITIONAL PASS** production verdict), and non-blocking low-severity observations observed during Final Product-Wide Acceptance.

---

## 1. Production Deployment Conditions (Mandatory Before Public Launch)

1. **Single-Worker Process Constraint (`WEB_CONCURRENCY=1`)**
   - In-process rate limiting, single-flight turn guards, and the semantic indexing outbox worker use process-local memory/coordination. Deploying multiple backend worker processes (`WEB_CONCURRENCY > 1`) without introducing an external shared store (such as Redis, excluded from the current architecture) will split rate-limit counters and turn guards across workers.
2. **External TLS Certificates & Hostname Customization**
   - `infrastructure/nginx/nexa-ai.conf` provides hardened reverse-proxy settings and server-level HSTS (`Strict-Transport-Security "max-age=31536000; includeSubDomains" always;`), but operators must supply valid TLS certificates (`fullchain.pem`, `privkey.pem`) and update placeholder domain/host directives before serving public HTTPS traffic.
3. **External Web Search Provider Scope (`public_web` vs. Commercial Keys)**
   - The keyless `public_web` backend queries public Wikimedia and arXiv APIs and is subject to upstream availability and public API rate limits (which can yield occasional `"degraded"` research fallbacks under bursty traffic). General commercial web search requires setting `NEXA_RESEARCH_SEARCH_PROVIDER=tavily` or `brave` with a valid `NEXA_RESEARCH_SEARCH_API_KEY`.
4. **Backup Scheduling & Off-Host Retention**
   - Tested scripts exist for encrypted PostgreSQL (`infrastructure/scripts/backup_postgres.*`, `restore_postgres.*`) and Qdrant (`backup_qdrant.*`, `restore_qdrant.*`) snapshots, verified in isolated container restores. Production hosts must configure external scheduling and off-host artifact replication.
5. **Admin Page Operational Scope (`/admin`)**
   - `/admin` displays system health, readiness, and verification telemetry. It does not expose a web UI for user-account creation or role mutation; user administration continues via backend APIs/DB scripts.

---

## 2. Non-Blocking Low Observations (Preserved by Design or Deferred)

1. **Direct REST `PATCH /api/v1/knowledge/facts/{id}` Deprecation Nuance**
   - Conversational updates and topic-forget flows archive superseded facts cleanly (`archived`). However, directly calling the low-level REST `PATCH /api/v1/knowledge/facts/{id}` deprecation path retains `status='active'` in certain active-neighbor helpers (`list_active_entity_neighbors` / `find_matching_active_fact`).
2. **Proposal Resolution State Upon Full Page Reload**
   - Backend persistence of proposal accept/reject actions (`keep_both_disputed` / `keep_existing`) is authoritative, while reloading the browser renders historical assistant turn snapshots rather than re-hydrating interactive state onto past chat bubbles.
3. **Hidden Compatibility Route (`/agents`)**
   - Removed from all primary navigation links to preserve the unified **NEXA-AI** single-assistant experience, but intentionally kept directly routable at `/agents` so legacy tests and API contracts remain backward compatible.
4. **Knowledge UI / Drawer Secondary Engineering Copy**
   - Secondary surfaces such as the optional `AgentContextDrawer` `Authorized Tools` JSON arguments editor expose structured technical controls intended for power/demo inspection rather than everyday chat users.
5. **JSON/CSV Pre-Markdown Validation Bounds**
   - Structured JSON and CSV acquisition payloads apply row/bundle validation, with large raw payloads bounded prior to Markdown chunk generation.
