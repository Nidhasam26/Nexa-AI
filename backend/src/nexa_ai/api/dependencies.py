"""FastAPI dependency providers for database sessions, services, JWT auth, RBAC, and CSRF."""

import asyncio
import hmac
import logging
import socket
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from dataclasses import dataclass
from typing import cast
from urllib.parse import urlparse

from fastapi import Depends, Request
from jwt import ExpiredSignatureError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from nexa_ai.agents import AgentPolicyResolver, AgentService
from nexa_ai.communication import BackgroundTaskManager, ConversationService, EventDispatcher
from nexa_ai.core.config import Settings
from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.exceptions import (
    AuthenticationError,
    ConfigurationError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServiceUnavailableError,
)
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.execution import ToolExecutionEngine
from nexa_ai.inference import InferenceProvider
from nexa_ai.intelligence import (
    ActiveTurnGuard,
    KnowledgeGroundingService,
    TurnOrchestrator,
)
from nexa_ai.knowledge import (
    AutonomousKnowledgeService,
    EmbeddingProvider,
    KnowledgeAcquisitionService,
    KnowledgeGraphService,
    KnowledgeInferenceService,
    KnowledgeRuleService,
    KnowledgeService,
    SemanticIndex,
    SemanticIndexingPolicy,
    SemanticSearchService,
)
from nexa_ai.memory import MemoryService
from nexa_ai.monitoring import (
    AdminDiagnosticsService,
    OperationalMetrics,
    publish_audit_event,
)
from nexa_ai.research import ResearchIntelligenceService, create_research_service
from nexa_ai.security import (
    AuditReason,
    AuthService,
    ClientIpResolution,
    InMemoryRateLimiter,
    PasswordService,
    RateLimitPolicy,
    SecurityAuditEvent,
    TokenService,
    UserRole,
    UserService,
    resolve_client_ip,
)
from nexa_ai.security.rate_limit import IPNetwork

logger = logging.getLogger("nexa_ai.api.dependencies")

CSRF_HEADER_NAME = "X-CSRF-Token"
_DB_NETWORK_OS_ERRORS = (ConnectionError, TimeoutError, socket.gaierror)


@dataclass(frozen=True, slots=True)
class ActorContext:
    """Verified authenticated user identity and live database role for this request."""

    user_id: uuid.UUID
    role: UserRole
    token_jti: str


def get_settings_dep(request: Request) -> Settings:
    """Return the application's runtime Settings instance."""
    settings: Settings = request.app.state.settings
    return settings


def get_db_manager(request: Request) -> DatabaseManager:
    """Return the application's DatabaseManager instance."""
    db_manager: DatabaseManager = request.app.state.db_manager
    return db_manager


def get_event_dispatcher(request: Request) -> EventDispatcher:
    """Return the application's in-process EventDispatcher instance."""
    dispatcher: EventDispatcher = request.app.state.event_dispatcher
    return dispatcher


def get_task_manager(request: Request) -> BackgroundTaskManager:
    """Return the application's supervised BackgroundTaskManager instance."""
    manager: BackgroundTaskManager = request.app.state.task_manager
    return manager


def get_token_service(request: Request) -> TokenService:
    """Return the application's JWT/refresh TokenService instance."""
    service: TokenService = request.app.state.token_service
    return service


def get_password_service(request: Request) -> PasswordService:
    """Return the application's Argon2id PasswordService instance."""
    service: PasswordService = request.app.state.password_service
    return service


def get_optional_inference_provider(request: Request) -> InferenceProvider | None:
    """Return the configured ``InferenceProvider`` or ``None`` for offline deterministic mode."""
    return getattr(request.app.state, "inference_provider", None)


def get_inference_provider(request: Request) -> InferenceProvider:
    """Return the configured ``InferenceProvider`` or fail cleanly with HTTP 503."""
    provider: InferenceProvider | None = getattr(request.app.state, "inference_provider", None)
    if provider is None:
        raise ServiceUnavailableError("AI inference provider is not configured.")
    return provider


def get_active_turn_guard(request: Request) -> ActiveTurnGuard:
    """Return the application's in-process per-conversation active-turn guard."""
    guard: ActiveTurnGuard = request.app.state.active_turn_guard
    return guard


def get_rate_limiter(request: Request) -> InMemoryRateLimiter:
    """Return the application's in-process bounded sliding-window rate limiter."""
    limiter: InMemoryRateLimiter = request.app.state.rate_limiter
    return limiter


def get_metrics(request: Request) -> OperationalMetrics:
    """Return the application's instance-scoped bounded operational metrics store."""
    metrics: OperationalMetrics = request.app.state.metrics
    return metrics


def get_diagnostics_service(request: Request) -> AdminDiagnosticsService:
    """Return the application's admin diagnostics service."""
    service: AdminDiagnosticsService = request.app.state.diagnostics_service
    return service


def resolve_request_client_ip(request: Request) -> ClientIpResolution:
    """Resolve client IP using configured trusted-proxy and shared-BFF policies."""
    trusted: tuple[IPNetwork, ...] = getattr(request.app.state, "trusted_proxies", ())
    shared_bff: tuple[IPNetwork, ...] = getattr(request.app.state, "shared_bff_proxies", ())
    return resolve_client_ip(
        request,
        trusted_proxies=trusted,
        shared_bff_proxies=shared_bff,
    )


def get_user_service(
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> UserService:
    """Provide a request-wired ``UserService`` backed by the app's DB and event dispatcher."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return UserService(db_manager=db_manager, event_publisher=dispatcher)


def get_auth_service(
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    token_service: TokenService = Depends(get_token_service),  # noqa: B008
    password_service: PasswordService = Depends(get_password_service),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
) -> AuthService:
    """Provide a request-wired ``AuthService`` backed by DB, Argon2id, and JWT services."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return AuthService(
        db_manager=db_manager,
        token_service=token_service,
        password_service=password_service,
        event_publisher=dispatcher,
        max_active_sessions_per_user=settings.auth_max_active_sessions_per_user,
        session_prune_retention_seconds=settings.auth_session_prune_retention_seconds,
        rate_limiter=rate_limiter,
        refresh_family_rate_limit=RateLimitPolicy(
            max_requests=settings.rate_limit_refresh_family_requests,
            window_seconds=float(settings.rate_limit_refresh_window_seconds),
        ),
    )


def get_conversation_service(
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> ConversationService:
    """Provide a request-wired ``ConversationService`` backed by the app's DB and events."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return ConversationService(db_manager=db_manager, event_publisher=dispatcher)


def get_agent_policy_resolver(request: Request) -> AgentPolicyResolver:
    """Return the application's ``AgentPolicyResolver`` instance."""
    resolver: AgentPolicyResolver | None = getattr(
        request.app.state,
        "agent_policy_resolver",
        None,
    )
    if resolver is not None:
        return resolver
    return AgentPolicyResolver(get_settings_dep(request))


def get_agent_service(
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    policy_resolver: AgentPolicyResolver = Depends(get_agent_policy_resolver),  # noqa: B008
) -> AgentService:
    """Provide a request-wired ``AgentService`` backed by DB and policy resolver."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return AgentService(db_manager=db_manager, policy_resolver=policy_resolver)


def get_knowledge_service(
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> KnowledgeService:
    """Provide a request-wired ``KnowledgeService`` backed by the app's DB manager."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return KnowledgeService(lambda: create_unit_of_work(db_manager))


def get_knowledge_graph_service(
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> KnowledgeGraphService:
    """Provide a request-wired ``KnowledgeGraphService`` backed by the app's DB manager."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return KnowledgeGraphService(lambda: create_unit_of_work(db_manager))


def get_knowledge_rule_service(
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> KnowledgeRuleService:
    """Provide a request-wired ``KnowledgeRuleService`` backed by the app's DB manager."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return KnowledgeRuleService(lambda: create_unit_of_work(db_manager))


def get_knowledge_inference_service(
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> KnowledgeInferenceService:
    """Provide a request-wired ``KnowledgeInferenceService`` backed by the app's DB manager."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return KnowledgeInferenceService(lambda: create_unit_of_work(db_manager))


def get_semantic_indexing_policy(
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
) -> SemanticIndexingPolicy:
    """Resolve the active ``SemanticIndexingPolicy`` from application runtime settings."""
    return SemanticIndexingPolicy.from_settings(settings)


def get_knowledge_acquisition_service(
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    policy: SemanticIndexingPolicy = Depends(get_semantic_indexing_policy),  # noqa: B008
) -> KnowledgeAcquisitionService:
    """Provide a request-wired ``KnowledgeAcquisitionService``."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return KnowledgeAcquisitionService(
        lambda: create_unit_of_work(db_manager),
        indexing_policy=policy,
    )


def get_autonomous_knowledge_service(
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    acquisition_service: KnowledgeAcquisitionService = Depends(  # noqa: B008
        get_knowledge_acquisition_service
    ),
    inference_service: KnowledgeInferenceService = Depends(  # noqa: B008
        get_knowledge_inference_service
    ),
    policy: SemanticIndexingPolicy = Depends(get_semantic_indexing_policy),  # noqa: B008
) -> AutonomousKnowledgeService:
    """Provide a request-wired ``AutonomousKnowledgeService``."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return AutonomousKnowledgeService(
        lambda: create_unit_of_work(db_manager),
        acquisition_service=acquisition_service,
        inference_service=inference_service,
        indexing_policy=policy,
    )


def get_semantic_search_service(
    request: Request,
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
) -> SemanticSearchService:
    """Provide a request-wired ``SemanticSearchService`` with optional Qdrant/embeddings."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    embedding_provider: EmbeddingProvider | None = getattr(
        request.app.state,
        "embedding_provider",
        None,
    )
    qdrant_index: SemanticIndex | None = getattr(request.app.state, "qdrant_index", None)
    return SemanticSearchService(
        uow_factory=lambda: create_unit_of_work(db_manager),
        embedding_provider=embedding_provider,
        qdrant_index=qdrant_index,
        collection_prefix=settings.qdrant_collection_prefix,
    )


def get_knowledge_grounding_service(
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    knowledge_service: KnowledgeService = Depends(get_knowledge_service),  # noqa: B008
    graph_service: KnowledgeGraphService = Depends(get_knowledge_graph_service),  # noqa: B008
    inference_service: KnowledgeInferenceService = Depends(  # noqa: B008
        get_knowledge_inference_service
    ),
    semantic_search_service: SemanticSearchService = Depends(  # noqa: B008
        get_semantic_search_service
    ),
) -> KnowledgeGroundingService:
    """Provide a request-wired ``KnowledgeGroundingService`` for opt-in grounded agent turns."""
    return KnowledgeGroundingService(
        knowledge_service=knowledge_service,
        graph_service=graph_service,
        inference_service=inference_service,
        semantic_search_service=semantic_search_service,
        server_enabled=settings.knowledge_grounding_enabled,
        max_seed_entities=settings.knowledge_grounding_max_seed_entities,
        max_facts=settings.knowledge_grounding_max_facts,
        max_derived_facts=settings.knowledge_grounding_max_derived_facts,
        max_semantic_hits=settings.knowledge_grounding_max_semantic_hits,
        max_execution_seconds=settings.knowledge_grounding_max_execution_seconds,
        semantic_timeout_seconds=settings.knowledge_grounding_semantic_timeout_seconds,
        max_context_chars=settings.knowledge_grounding_max_context_chars,
        semantic_score_threshold=settings.knowledge_grounding_semantic_score_threshold,
    )


def get_tool_execution_engine(request: Request) -> ToolExecutionEngine | None:
    """Return the application's bounded ``ToolExecutionEngine`` when configured."""
    engine: ToolExecutionEngine | None = getattr(
        request.app.state,
        "tool_execution_engine",
        None,
    )
    return engine


def get_memory_service(
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> MemoryService:
    """Provide a request-wired ``MemoryService`` backed by the app's DB manager."""
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")
    return MemoryService(lambda: create_unit_of_work(db_manager))


async def get_research_service(
    request: Request,
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
) -> AsyncGenerator[ResearchIntelligenceService, None]:
    """Provide a request-wired SSRF-safe ``ResearchIntelligenceService``."""
    app_svc = getattr(request.app.state, "research_service", None)
    if app_svc is not None:
        yield cast(ResearchIntelligenceService, app_svc)
        return
    svc = create_research_service(settings)
    try:
        yield svc
    finally:
        await svc.aclose()


def get_turn_orchestrator(
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    conversation_service: ConversationService = Depends(get_conversation_service),  # noqa: B008
    inference_provider: InferenceProvider | None = Depends(  # noqa: B008
        get_optional_inference_provider
    ),
    agent_policy_resolver: AgentPolicyResolver = Depends(get_agent_policy_resolver),  # noqa: B008
    active_turn_guard: ActiveTurnGuard = Depends(get_active_turn_guard),  # noqa: B008
    grounding_service: KnowledgeGroundingService = Depends(  # noqa: B008
        get_knowledge_grounding_service
    ),
    autonomous_knowledge_service: AutonomousKnowledgeService = Depends(  # noqa: B008
        get_autonomous_knowledge_service
    ),
    tool_execution_engine: ToolExecutionEngine | None = Depends(  # noqa: B008
        get_tool_execution_engine
    ),
    memory_service: MemoryService = Depends(get_memory_service),  # noqa: B008
    research_service: ResearchIntelligenceService = Depends(get_research_service),  # noqa: B008
    metrics: OperationalMetrics = Depends(get_metrics),  # noqa: B008
) -> TurnOrchestrator:
    """Provide a request-wired ``TurnOrchestrator`` sharing the app's active-turn guard."""
    return TurnOrchestrator(
        conversation_service=conversation_service,
        inference_provider=inference_provider,
        active_turn_guard=active_turn_guard,
        max_history_messages=settings.inference_max_history_messages,
        max_output_tokens=settings.inference_max_output_tokens,
        timeout_seconds=settings.inference_timeout_seconds,
        stream_heartbeat_seconds=settings.inference_stream_heartbeat_seconds,
        stream_idle_timeout_seconds=settings.inference_stream_idle_timeout_seconds,
        stream_max_duration_seconds=settings.inference_stream_max_duration_seconds,
        default_system_prompt=settings.inference_system_prompt,
        agent_policy_resolver=agent_policy_resolver,
        grounding_service=grounding_service,
        autonomous_knowledge_service=autonomous_knowledge_service,
        tool_execution_engine=tool_execution_engine,
        memory_service=memory_service,
        research_service=research_service,
        on_turn_outcome=lambda kind, outcome: metrics.record_turn_outcome(
            kind=kind,
            outcome=outcome,
        ),
    )


async def run_blocking_db_call[ResultT](
    func: Callable[..., ResultT],
    *args: object,
    **kwargs: object,
) -> ResultT:
    """Execute a synchronous DB/service call off the event loop with safe error translation."""
    try:
        return await asyncio.to_thread(func, *args, **kwargs)
    except ConfigurationError as exc:
        logger.warning("Database configuration error during domain request")
        raise ServiceUnavailableError("Database configuration is invalid.") from exc
    except (SQLAlchemyError, *_DB_NETWORK_OS_ERRORS) as exc:
        logger.warning(
            "Database error during domain request",
            extra={"error_type": type(exc).__name__},
        )
        raise ServiceUnavailableError("Database is currently unavailable.") from exc


async def run_async_db_call[ResultT](coro: Awaitable[ResultT]) -> ResultT:
    """Await a domain service coroutine while translating unexpected DB errors to 503."""
    try:
        return await coro
    except ConfigurationError as exc:
        logger.warning("Database configuration error during domain request")
        raise ServiceUnavailableError("Database configuration is invalid.") from exc
    except (SQLAlchemyError, *_DB_NETWORK_OS_ERRORS) as exc:
        logger.warning(
            "Database error during domain request",
            extra={"error_type": type(exc).__name__},
        )
        raise ServiceUnavailableError("Database is currently unavailable.") from exc


def _extract_bearer_token(request: Request) -> str:
    raw_auth = request.headers.get("authorization")
    if not raw_auth:
        raise AuthenticationError("Authentication credentials were not provided.")
    parts = raw_auth.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AuthenticationError("Invalid Authorization header format.")
    return parts[1].strip()


async def get_actor_context(
    request: Request,
    token_service: TokenService = Depends(get_token_service),  # noqa: B008
    db_manager: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> ActorContext:
    """Authenticate Bearer JWT and verify live active user & role in all environments."""
    try:
        raw_token = _extract_bearer_token(request)
    except AuthenticationError as exc:
        reason: AuditReason = (
            "missing_credentials"
            if "not provided" in exc.message
            else "invalid_token"
        )
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.authentication",
                outcome="failure",
                reason=reason,
                source="api",
            ),
        )
        raise

    try:
        claims = token_service.verify_access_token(raw_token)
    except AuthenticationError as exc:
        token_reason: AuditReason = (
            "expired_token"
            if isinstance(exc.__cause__, ExpiredSignatureError)
            else "invalid_token"
        )
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.authentication",
                outcome="failure",
                reason=token_reason,
                source="api",
            ),
        )
        raise

    user_service = get_user_service(db_manager=db_manager, dispatcher=dispatcher)
    try:
        active_user = await run_blocking_db_call(user_service.get_active_user, claims.user_id)
    except NotFoundError as exc:
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.authentication",
                outcome="failure",
                actor_user_id=claims.user_id,
                reason="account_deleted",
                source="api",
            ),
        )
        raise AuthenticationError("Authentication credentials are no longer valid.") from exc
    except PermissionDeniedError:
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.authentication",
                outcome="denied",
                actor_user_id=claims.user_id,
                reason="account_suspended",
                source="api",
            ),
        )
        raise

    return ActorContext(
        user_id=active_user.id,
        role=cast(UserRole, active_user.role),
        token_jti=claims.jti,
    )


async def require_admin(
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> ActorContext:
    """Enforce administrator role authorization on privileged endpoints."""
    if actor.role != "admin":
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.rbac",
                outcome="denied",
                actor_user_id=actor.user_id,
                reason="admin_required",
                source="api",
            ),
        )
        raise PermissionDeniedError("Administrator privileges are required.")
    return actor


async def enforce_turn_rate_limit(
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> None:
    """Enforce per-user rate limiting across streaming and non-streaming AI turn endpoints."""
    try:
        rate_limiter.check(
            f"turns:user:{actor.user_id}",
            RateLimitPolicy(
                max_requests=settings.rate_limit_turns_requests,
                window_seconds=float(settings.rate_limit_turns_window_seconds),
            ),
        )
    except RateLimitError as exc:
        rl_reason: AuditReason = (
            "rate_limiter_saturated"
            if exc.details.get("saturated") is True
            else "turn_rate_limited"
        )
        rl_meta = (
            (("retry_after_seconds", exc.retry_after_seconds),)
            if exc.retry_after_seconds is not None
            else ()
        )
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.rate_limit",
                outcome="throttled",
                actor_user_id=actor.user_id,
                reason=rl_reason,
                metadata=rl_meta,
                source="api",
            ),
        )
        raise


async def enforce_agent_mutation_rate_limit(
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> None:
    """Enforce per-user rate limiting across agent and conversation-binding writes."""
    try:
        rate_limiter.check(
            f"agents:mutate:user:{actor.user_id}",
            RateLimitPolicy(
                max_requests=settings.rate_limit_agents_requests,
                window_seconds=float(settings.rate_limit_agents_window_seconds),
            ),
        )
    except RateLimitError as exc:
        rl_reason: AuditReason = (
            "rate_limiter_saturated"
            if exc.details.get("saturated") is True
            else "agent_rate_limited"
        )
        rl_meta = (
            (("retry_after_seconds", exc.retry_after_seconds),)
            if exc.retry_after_seconds is not None
            else ()
        )
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.rate_limit",
                outcome="throttled",
                actor_user_id=actor.user_id,
                reason=rl_reason,
                metadata=rl_meta,
                source="api",
            ),
        )
        raise


async def _enforce_user_rate_limit(
    *,
    key: str,
    policy: RateLimitPolicy,
    limit_reason: AuditReason,
    actor: ActorContext,
    rate_limiter: InMemoryRateLimiter,
    dispatcher: EventDispatcher,
) -> None:
    try:
        rate_limiter.check(key, policy)
    except RateLimitError as exc:
        rl_reason: AuditReason = (
            "rate_limiter_saturated"
            if exc.details.get("saturated") is True
            else limit_reason
        )
        rl_meta = (
            (("retry_after_seconds", exc.retry_after_seconds),)
            if exc.retry_after_seconds is not None
            else ()
        )
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.rate_limit",
                outcome="throttled",
                actor_user_id=actor.user_id,
                reason=rl_reason,
                metadata=rl_meta,
                source="api",
            ),
        )
        raise


async def enforce_knowledge_mutation_rate_limit(
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> None:
    """Enforce per-user rate limiting across knowledge write endpoints."""
    await _enforce_user_rate_limit(
        key=f"knowledge:mutate:user:{actor.user_id}",
        policy=RateLimitPolicy(
            max_requests=settings.rate_limit_knowledge_mutation_requests,
            window_seconds=float(settings.rate_limit_knowledge_mutation_window_seconds),
        ),
        limit_reason="knowledge_mutation_rate_limited",
        actor=actor,
        rate_limiter=rate_limiter,
        dispatcher=dispatcher,
    )


async def enforce_knowledge_ingestion_rate_limit(
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> None:
    """Enforce per-user rate limiting across knowledge acquisition and admin index endpoints."""
    await _enforce_user_rate_limit(
        key=f"knowledge:ingest:user:{actor.user_id}",
        policy=RateLimitPolicy(
            max_requests=settings.rate_limit_knowledge_ingestion_requests,
            window_seconds=float(settings.rate_limit_knowledge_ingestion_window_seconds),
        ),
        limit_reason="knowledge_ingestion_rate_limited",
        actor=actor,
        rate_limiter=rate_limiter,
        dispatcher=dispatcher,
    )


async def enforce_knowledge_query_rate_limit(
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> None:
    """Enforce per-user rate limiting across graph traversal and semantic search endpoints."""
    await _enforce_user_rate_limit(
        key=f"knowledge:query:user:{actor.user_id}",
        policy=RateLimitPolicy(
            max_requests=settings.rate_limit_knowledge_query_requests,
            window_seconds=float(settings.rate_limit_knowledge_query_window_seconds),
        ),
        limit_reason="knowledge_query_rate_limited",
        actor=actor,
        rate_limiter=rate_limiter,
        dispatcher=dispatcher,
    )


async def enforce_tool_execution_rate_limit(
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> None:
    """Enforce per-user rate limiting on controlled tool execution calls."""
    await _enforce_user_rate_limit(
        key=f"tools:execute:user:{actor.user_id}",
        policy=RateLimitPolicy(
            max_requests=settings.rate_limit_turns_requests,
            window_seconds=float(settings.rate_limit_turns_window_seconds),
        ),
        limit_reason="tool_rate_limited",
        actor=actor,
        rate_limiter=rate_limiter,
        dispatcher=dispatcher,
    )


async def enforce_memory_mutation_rate_limit(
    actor: ActorContext = Depends(get_actor_context),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    rate_limiter: InMemoryRateLimiter = Depends(get_rate_limiter),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> None:
    """Enforce per-user rate limiting on persistent memory write endpoints."""
    await _enforce_user_rate_limit(
        key=f"memory:mutate:user:{actor.user_id}",
        policy=RateLimitPolicy(
            max_requests=settings.rate_limit_knowledge_mutation_requests,
            window_seconds=float(settings.rate_limit_knowledge_mutation_window_seconds),
        ),
        limit_reason="memory_rate_limited",
        actor=actor,
        rate_limiter=rate_limiter,
        dispatcher=dispatcher,
    )


def _extract_origin_from_referer(referer: str) -> str | None:
    parsed = urlparse(referer)
    if not parsed.scheme or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}".lower()


async def verify_refresh_csrf(
    request: Request,
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    dispatcher: EventDispatcher = Depends(get_event_dispatcher),  # noqa: B008
) -> None:
    """Defense-in-depth CSRF validation for cookie-authenticated auth endpoints.

    Enforces:
      1. Fetch Metadata rejection of ``Sec-Fetch-Site: cross-site``.
      2. ``Origin`` (or ``Referer`` origin fallback) allowlist validation when present.
      3. Constant-time double-submit validation matching ``X-CSRF-Token`` header
         against the ``nexa_csrf_token`` cookie.
    """
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site and fetch_site.strip().lower() == "cross-site":
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.csrf",
                outcome="denied",
                reason="cross_site_fetch",
                source="api",
            ),
        )
        raise PermissionDeniedError("Cross-site authentication request rejected.")

    origin = request.headers.get("origin")
    if not origin:
        referer = request.headers.get("referer")
        origin = _extract_origin_from_referer(referer) if referer else None

    if origin is not None:
        normalized_origin = origin.strip().rstrip("/").lower()
        allowed_origins = {o.rstrip("/").lower() for o in settings.cors_origin_list}
        host_header = request.headers.get("host")
        if host_header:
            allowed_origins.add(f"{request.url.scheme}://{host_header}".lower())
        if normalized_origin not in allowed_origins:
            await publish_audit_event(
                dispatcher,
                SecurityAuditEvent(
                    action="security.csrf",
                    outcome="denied",
                    reason="untrusted_origin",
                    source="api",
                ),
            )
            raise PermissionDeniedError("Untrusted request origin.")

    cookie_csrf = request.cookies.get(settings.auth_csrf_cookie_name)
    header_csrf = request.headers.get(CSRF_HEADER_NAME)
    if (
        not cookie_csrf
        or not header_csrf
        or not hmac.compare_digest(cookie_csrf.strip(), header_csrf.strip())
    ):
        await publish_audit_event(
            dispatcher,
            SecurityAuditEvent(
                action="security.csrf",
                outcome="denied",
                reason="csrf_mismatch",
                source="api",
            ),
        )
        raise PermissionDeniedError("Missing or invalid CSRF token.")


def get_db_session(request: Request) -> Generator[Session, None, None]:
    """Provide a request-scoped SQLAlchemy session with safe failure translation."""
    db_manager = get_db_manager(request)
    if not db_manager.is_configured:
        raise ServiceUnavailableError("Database is not configured.")

    try:
        yield from db_manager.session_scope()
    except ConfigurationError as exc:
        logger.warning("Database configuration error during request")
        raise ServiceUnavailableError("Database configuration is invalid.") from exc
    except (SQLAlchemyError, *_DB_NETWORK_OS_ERRORS) as exc:
        logger.warning(
            "Database error during request",
            extra={"error_type": type(exc).__name__},
        )
        raise ServiceUnavailableError("Database is currently unavailable.") from exc
