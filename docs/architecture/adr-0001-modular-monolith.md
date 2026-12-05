# ADR-0001: Modular Monolith Architecture and Resource-Conscious Local Infrastructure

- **Status**: Accepted
- **Date**: 2026-12-04

## Context

Nexa-AI is planned to grow into a comprehensive autonomous AI agent platform spanning 19 architectural capabilities (from perception and reasoning to memory, knowledge retrieval, tools, multi-agent coordination, security, and monitoring).

At the same time:
1. Domain boundaries and inter-module contracts are still at Phase 0 (Foundation).
2. Prematurely splitting 19 modules into microservices would introduce heavy operational complexity, brittle network contracts, and slow refactoring.
3. The local development environment has approximately **3.77 GB RAM available to Docker**, making a multi-container microservice stack impractical during daily development.

## Decision

1. **Adopt a Modular Monolith** inside `backend/src/nexa_ai/` with 19 top-level Python packages enforcing clear separation of concerns and independent unit testability.
2. **Use Python 3.12 + FastAPI + Pydantic v2 + SQLAlchemy 2.0 + Alembic** for the backend, isolated inside `backend/.venv` and configured via `backend/pyproject.toml`.
3. **Use Next.js + React + TypeScript + Tailwind CSS + Playwright** for the frontend (`frontend/`), communicating with the backend strictly through versioned HTTP APIs (`/api/v1`).
4. **Gate Docker Compose infrastructure behind explicit profiles** (`db` for PostgreSQL 16, `vector` for Qdrant) with strict `512m` memory limits and conservative PostgreSQL buffer tuning. Developers run the FastAPI backend and Next.js frontend natively on the host machine and start only the backing store(s) actively needed.
5. **Defer external AI provider integrations and full agent loops** until the foundational architecture, security boundaries, and storage layers are established and verified.

## Consequences

### Positive
- Fast local feedback loop with minimal RAM consumption (< 1 GB Docker RAM even when running both PostgreSQL and Qdrant simultaneously).
- Zero network overhead between cognitive modules during early iteration, with strict Python package boundaries preserving the option to extract services later.
- Full testability of backend core logic and HTTP contracts without requiring live external databases or paid AI APIs.

### Trade-offs
- Developers must maintain discipline around module import boundaries (no reaching into private internals of sibling modules) so the modular monolith does not degrade into tight coupling.
- Local developers manage a host Python 3.12 virtual environment and Node.js toolchain alongside on-demand Docker backing stores.
