# Nexa-AI Architecture Overview

## Architectural Philosophy

Nexa-AI is built initially as a **Modular Monolith** following **Clean Architecture** principles:

1. **Single deployable backend unit**: Eliminates distributed-systems complexity, network serialization overhead, and multi-container memory overhead while the domain boundaries are still evolving.
2. **Strict module isolation**: Each of the 19 architectural modules owns its internal domain models, services, and contracts. Cross-module collaboration happens only through explicit public module interfaces (`__init__.py` exports and typed contracts), never via ad-hoc deep imports into private internals.
3. **Independent testability**: Modules are designed to be tested in isolation using dependency injection and pure unit tests without requiring live PostgreSQL, Qdrant, or external AI APIs.
4. **Honest incremental implementation**: Scaffolded packages clearly declare `MODULE_STATUS = "scaffolded"` until genuinely implemented and covered by automated tests.

---

## High-Level System Architecture

```mermaid
flowchart TB
    subgraph Client["Frontend (Next.js / React / TypeScript)"]
        ChatUI["Chat Workspace (/chat)"]
        AdminUI["Admin Dashboard (/admin)"]
    end

    subgraph Backend["Backend Modular Monolith (Python 3.12 / FastAPI)"]
        API["api (HTTP/WS Transport, Middleware, Error Envelopes)"]
        Core["core (Config, Structured Logging, Exceptions, DB Foundation)"]
        Monitoring["monitoring (Health, Telemetry, Observability)"]
        Security["security (Auth, Permissions, Autonomy Policies)"]

        subgraph Intake["Input & Perception Layer"]
            Perception["perception"]
            InputProc["input_processing"]
        end

        subgraph Cognition["Cognitive & Control Core"]
            Intelligence["intelligence"]
            Reasoning["reasoning"]
            Inference["inference"]
            Planning["planning"]
            Decision["decision"]
            Reflection["reflection"]
            Learning["learning"]
        end

        subgraph State["Memory & Knowledge Layer"]
            Memory["memory"]
            Knowledge["knowledge"]
        end

        subgraph Action["Tools, Execution & Multi-Agent Layer"]
            Tools["tools"]
            Execution["execution"]
            Agents["agents"]
            Communication["communication"]
        end
    end

    subgraph Infra["Backing Stores (Profile-Gated Docker)"]
        PG["PostgreSQL 16 (Relational State & Migrations)"]
        Qdrant["Qdrant (Vector Storage & Semantic Retrieval)"]
    end

    ChatUI --> API
    AdminUI --> API

    API --> Security
    API --> Monitoring
    API --> Intake
    API --> Communication

    Intake --> Intelligence
    Intelligence --> Cognition
    Intelligence --> State
    Intelligence --> Action

    Memory --> PG
    Knowledge --> Qdrant
    Knowledge --> PG
    Core --> PG
```

---

## Clean Architecture Layering & Dependency Rules

To keep the modular monolith maintainable as Nexa-AI grows, dependencies must follow a strict direction:

1. **Transport (`api`)** depends on application services and schemas, never directly on raw database queries or internal cognitive implementation details.
2. **Core (`core`)** has zero dependencies on domain or transport modules. Every other module may depend on `core` for configuration, logging, base exceptions, and database primitives.
3. **Domain & Cognitive Modules** (`perception`, `input_processing`, `reasoning`, `memory`, `knowledge`, `planning`, `decision`, `tools`, `execution`, `learning`, `reflection`, `communication`, `agents`) must not import FastAPI request/response objects from `api`.
4. **Orchestration (`intelligence`)** coordinates workflows across cognitive, state, and execution modules via typed interfaces.
5. **Cross-cutting Controls (`security`, `monitoring`)** enforce permissions, autonomy gates, audit trails, and observability hooks across boundaries.

---

## Evolution Path

Keeping these module boundaries strict inside a single Python package makes future scaling low-risk:

- **Phase 0 (Current)**: Foundation — `core`, `api`, `monitoring`, Alembic/SQLAlchemy setup, frontend shell, automated tests, and documentation.
- **Phase 1+**: Incremental activation of `security`, `communication`, `memory`, `knowledge`, `inference` (provider-agnostic contracts first), `tools`, `execution`, and cognitive planning/reflection modules.
- **Future Extraction (Only When Needed)**: If a specific capability (for example, heavy multimodal `perception` or isolated sandboxed `execution`) requires independent scaling or hardware isolation, its clean interface allows extracting it into a dedicated worker or service without rewriting the rest of Nexa-AI.
