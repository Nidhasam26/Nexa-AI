# Nexa-AI Architecture Overview

## Architectural Philosophy

Nexa-AI is built initially as a **Modular Monolith** following **Clean Architecture** principles:

1. **Single deployable backend unit**: Eliminates distributed-systems complexity, network serialization overhead, and multi-container memory overhead while the domain boundaries are still evolving.
2. **Strict module isolation**: Each of the 14 active architectural modules owns its internal domain models, services, and contracts (`perception`, `input_processing`, `planning`, `reasoning`, `decision`, and `learning` are consolidated directly into `intelligence`, `knowledge`, `tools`, `reflection`, and `memory` without empty stub packages). Cross-module collaboration happens only through explicit public module interfaces (`__init__.py` exports and typed contracts).
3. **Independent testability**: Modules are designed to be tested in isolation using dependency injection and pure unit tests without requiring live PostgreSQL, Qdrant, or external AI APIs (`NEXA_INFERENCE_PROVIDER=none` preserves knowledge retrieval and deterministic rule inference).
4. **Honest implementation registry**: Every module registered in `ARCHITECTURAL_MODULES` is genuinely active, wired, and verified by tests.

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

        subgraph Cognition["Cognitive & Verification Core"]
            Intelligence["intelligence (Understanding, Routing, Bounded Loop, Grounding)"]
            Inference["inference (Optional Provider Adapter / Mock / Gemini)"]
            Reflection["reflection (Synchronous Claim & Conflict Verification)"]
        end

        subgraph State["Memory & Knowledge Intelligence Engine"]
            Memory["memory (Owner-Isolated Persistent Memory)"]
            Knowledge["knowledge (Entities, Facts, Graph, Rules, Datalog Inference, Hybrid Retrieval)"]
        end

        subgraph Action["Tools, Research & Conversation Runtime"]
            Tools["tools (Contracts, Policies, MCP Discovery)"]
            Execution["execution (Controlled Runtime & Read-Only Handlers)"]
            Research["research (SSRF-Safe External Lookup)"]
            Agents["agents (Unified Default & Legacy Compatibility Specs)"]
            Communication["communication (Conversations, Messages, Lifecycle)"]
        end
    end

    subgraph Infra["Backing Stores (Profile-Gated Docker)"]
        PG["PostgreSQL 16 (Authoritative Relational State & Migrations)"]
        Qdrant["Qdrant (Optional Vector Index & Hybrid Search)"]
    end

    ChatUI --> API
    AdminUI --> API

    API --> Security
    API --> Monitoring
    API --> Communication
    API --> Intelligence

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
3. **Domain & Intelligence Modules** (`knowledge`, `memory`, `tools`, `execution`, `reflection`, `research`, `communication`, `agents`) must not import FastAPI request/response objects from `api`.
4. **Orchestration (`intelligence`)** coordinates workflows across knowledge retrieval, deterministic reasoning, bounded execution loops, verification, and optional inference providers via typed interfaces.
5. **Cross-cutting Controls (`security`, `monitoring`)** enforce permissions, autonomy gates, audit trails, and observability hooks across boundaries.

---

## Evolution Path

Keeping these module boundaries strict inside a single Python package preserves low operational complexity while supporting future growth:

- **Unified Modular Monolith (Current)**: All 14 modules (`api`, `core`, `security`, `monitoring`, `agents`, `communication`, `inference`, `intelligence`, `knowledge`, `memory`, `reflection`, `research`, `tools`, `execution`) are implemented and tested cleanly in one deployable service.
- **Future Extraction (Only When Needed)**: If a specific capability (such as heavy multimodal intake or isolated sandboxed tool execution) requires independent scaling or hardware isolation, its clean typed interface allows extracting it without rewriting the rest of Nexa-AI.
