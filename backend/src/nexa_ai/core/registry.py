"""Authoritative registry of Nexa-AI modular monolith packages and their status."""

from dataclasses import dataclass
from typing import Literal

ModuleStatus = Literal["active", "scaffolded"]


@dataclass(frozen=True, slots=True)
class ModuleDescriptor:
    """Describes an independent architectural module in Nexa-AI."""

    name: str
    status: ModuleStatus
    responsibility: str


ARCHITECTURAL_MODULES: tuple[ModuleDescriptor, ...] = (
    ModuleDescriptor(
        name="api",
        status="active",
        responsibility=(
            "HTTP/SSE transport layer, versioned routers, input validation schemas, "
            "middleware, and standardized error contracts."
        ),
    ),
    ModuleDescriptor(
        name="core",
        status="active",
        responsibility=(
            "Shared configuration, structured logging, typed exceptions, unit-of-work, "
            "and database foundation."
        ),
    ),
    ModuleDescriptor(
        name="intelligence",
        status="active",
        responsibility=(
            "Cognitive intelligence, perception term extraction, input sanitization, "
            "intent classification/routing, bounded PLAN->ACT->OBSERVE->VERIFY orchestration, "
            "knowledge-first grounding, and in-process turn concurrency/cancellation guards."
        ),
    ),
    ModuleDescriptor(
        name="inference",
        status="active",
        responsibility=(
            "Provider-agnostic AI inference contracts (non-streaming and async delta "
            "streaming), typed provider errors, deterministic mock provider, and async "
            "Google Gemini REST adapter (optional when NEXA_INFERENCE_PROVIDER='none')."
        ),
    ),
    ModuleDescriptor(
        name="memory",
        status="active",
        responsibility=(
            "Short-term conversational continuity, safety filtering, and owner-isolated "
            "persistent user memory with consent proposals."
        ),
    ),
    ModuleDescriptor(
        name="knowledge",
        status="active",
        responsibility=(
            "Knowledge Intelligence Engine: structured entities/relations/facts/provenance, "
            "acquisition (JSON/CSV/documents), bounded graph traversal, declarative AST rules, "
            "deterministic forward/backward inference, hybrid retrieval, and Qdrant outbox."
        ),
    ),
    ModuleDescriptor(
        name="tools",
        status="active",
        responsibility=(
            "Tool contracts, capability registry, policy-gated authorization decisions, and "
            "MCP-compatible schema discovery."
        ),
    ),
    ModuleDescriptor(
        name="execution",
        status="active",
        responsibility=(
            "Controlled tool invocation engine, sandboxing, timeouts, human approval gates, "
            "and read-only knowledge/compute/analysis handlers."
        ),
    ),
    ModuleDescriptor(
        name="reflection",
        status="active",
        responsibility=(
            "Synchronous post-synthesis verification, contradiction/missing-evidence detection, "
            "claim qualification, and bounded self-correction."
        ),
    ),
    ModuleDescriptor(
        name="research",
        status="active",
        responsibility=(
            "SSRF-safe external web research with off-loop DNS/IP pinning, host hygiene, "
            "cross-source contradiction checks, and sanitized citations."
        ),
    ),
    ModuleDescriptor(
        name="communication",
        status="active",
        responsibility=(
            "Internal async event dispatcher, bounded background task manager, application "
            "lifecycle coordination, and owner-scoped conversations and messages."
        ),
    ),
    ModuleDescriptor(
        name="agents",
        status="active",
        responsibility=(
            "Unified default and private agent domain models, policy resolution, built-in "
            "system agents, and REST CRUD/admin lifecycle management."
        ),
    ),
    ModuleDescriptor(
        name="security",
        status="active",
        responsibility=(
            "Security foundation (secret validation, HTTP headers, trusted hosts, payload "
            "limits, log redaction), Argon2id/JWT auth, rotating sessions, CSRF guards, and RBAC."
        ),
    ),
    ModuleDescriptor(
        name="monitoring",
        status="active",
        responsibility=(
            "Health reporting, operational latency/outcome telemetry, security audit logging, "
            "and admin diagnostics with structured alerts."
        ),
    ),
)
