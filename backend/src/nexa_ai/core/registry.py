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
            "HTTP/WebSocket transport layer, versioned routers, middleware, and error contracts."
        ),
    ),
    ModuleDescriptor(
        name="core",
        status="active",
        responsibility=(
            "Shared configuration, structured logging, typed exceptions, and database foundation."
        ),
    ),
    ModuleDescriptor(
        name="perception",
        status="scaffolded",
        responsibility="Multimodal sensory intake and raw input signal extraction.",
    ),
    ModuleDescriptor(
        name="input_processing",
        status="scaffolded",
        responsibility=(
            "Input normalization, validation, sanitization, and structural preprocessing."
        ),
    ),
    ModuleDescriptor(
        name="intelligence",
        status="active",
        responsibility=(
            "Conversational turn orchestration (non-streaming and SSE streaming) bridging "
            "persistence and provider-agnostic AI inference with split transactions and "
            "in-process turn concurrency/cancellation guards."
        ),
    ),
    ModuleDescriptor(
        name="reasoning",
        status="scaffolded",
        responsibility=(
            "Structured analysis, logical deduction, and multi-step reasoning workflows."
        ),
    ),
    ModuleDescriptor(
        name="inference",
        status="active",
        responsibility=(
            "Provider-agnostic AI inference contracts (non-streaming and async delta "
            "streaming), typed provider errors, deterministic mock provider, and async "
            "Google Gemini REST adapter."
        ),
    ),
    ModuleDescriptor(
        name="memory",
        status="scaffolded",
        responsibility=(
            "Short-term working context and long-term persistent episodic/semantic memory."
        ),
    ),
    ModuleDescriptor(
        name="knowledge",
        status="scaffolded",
        responsibility="Knowledge acquisition, indexing, and semantic retrieval backed by Qdrant.",
    ),
    ModuleDescriptor(
        name="planning",
        status="scaffolded",
        responsibility="Goal decomposition, task graphs, and execution plan generation.",
    ),
    ModuleDescriptor(
        name="decision",
        status="scaffolded",
        responsibility="Option scoring, policy evaluation, and autonomy-gated action selection.",
    ),
    ModuleDescriptor(
        name="tools",
        status="scaffolded",
        responsibility="Tool contracts, schema registry, and capability discovery.",
    ),
    ModuleDescriptor(
        name="execution",
        status="scaffolded",
        responsibility=(
            "Controlled tool invocation, sandboxing, retries, and autonomous task runtime."
        ),
    ),
    ModuleDescriptor(
        name="learning",
        status="scaffolded",
        responsibility=(
            "User feedback capture, preference updates, and continuous adaptation loops."
        ),
    ),
    ModuleDescriptor(
        name="reflection",
        status="scaffolded",
        responsibility=(
            "Self-evaluation, output critique, and verification against goals and constraints."
        ),
    ),
    ModuleDescriptor(
        name="communication",
        status="active",
        responsibility=(
            "Internal async event dispatcher, bounded background task manager, application "
            "lifecycle coordination, and owner-scoped conversations and messages; streaming "
            "delivery planned later."
        ),
    ),
    ModuleDescriptor(
        name="agents",
        status="active",
        responsibility=(
            "Agent domain models, policy resolution, built-in system agents, and "
            "REST CRUD/admin lifecycle management."
        ),
    ),
    ModuleDescriptor(
        name="security",
        status="active",
        responsibility=(
            "Security foundation (secret validation, HTTP headers, trusted hosts, payload "
            "limits, log redaction), user identity, Argon2id/JWT auth, rotating sessions, "
            "CSRF protection, and RBAC."
        ),
    ),
    ModuleDescriptor(
        name="monitoring",
        status="active",
        responsibility=(
            "Health reporting, operational telemetry, metrics, and runtime observability."
        ),
    ),
)
