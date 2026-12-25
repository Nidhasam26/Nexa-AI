"""FastAPI application factory and entrypoint for Nexa-AI."""

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from starlette.middleware.trustedhost import TrustedHostMiddleware

from nexa_ai import __version__
from nexa_ai.agents import (
    AgentPolicyResolver,
    BuiltinAgentInitResult,
    ensure_builtin_agents,
)
from nexa_ai.api.error_handlers import (
    UnhandledExceptionMiddleware,
    register_exception_handlers,
)
from nexa_ai.api.middleware import RequestContextMiddleware
from nexa_ai.api.router import api_router
from nexa_ai.communication import (
    ApplicationLifecycle,
    BackgroundTaskManager,
    EventDispatcher,
)
from nexa_ai.communication.lifecycle import LifecycleHook, ShutdownHook
from nexa_ai.core.config import (
    ACTIVE_TURN_HOOK_OUTER_MARGIN_SECONDS,
    Settings,
    get_settings,
)
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.logging import (
    ConsoleLogFormatter,
    JsonLogFormatter,
    attach_filters_to_uvicorn_loggers,
    configure_logging,
)
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.execution import ToolExecutionEngine, create_full_tool_execution_engine
from nexa_ai.inference import create_inference_provider
from nexa_ai.intelligence import ActiveTurnGuard
from nexa_ai.knowledge import (
    KnowledgeGraphService,
    KnowledgeInferenceService,
    KnowledgeService,
    SemanticIndexWorker,
    SemanticSearchService,
    create_embedding_provider,
    create_qdrant_semantic_index,
)
from nexa_ai.memory import MemoryService
from nexa_ai.monitoring import (
    AdminDiagnosticsService,
    HealthService,
    OperationalMetrics,
    SecurityAuditSubscriber,
)
from nexa_ai.research import create_research_service
from nexa_ai.security import (
    InMemoryRateLimiter,
    PasswordService,
    RequestSizeLimitMiddleware,
    SecretRedactionFilter,
    SecurityAuditEvent,
    SecurityHeadersMiddleware,
    TokenService,
    parse_ip_networks,
    validate_runtime_security,
)

logger = logging.getLogger("nexa_ai.main")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct and configure the Nexa-AI FastAPI application."""
    runtime_settings = settings or get_settings()
    configure_logging(
        level=runtime_settings.log_level,
        log_format=runtime_settings.log_format,
        filters=(SecretRedactionFilter(),),
    )
    validate_runtime_security(runtime_settings)

    inference_provider = create_inference_provider(runtime_settings)
    embedding_provider = create_embedding_provider(runtime_settings)
    qdrant_index = create_qdrant_semantic_index(runtime_settings)

    db_manager = create_database_manager(runtime_settings)
    health_service = HealthService(
        runtime_settings,
        db_manager=db_manager,
        qdrant_index=qdrant_index,
    )
    token_service = TokenService.from_settings(runtime_settings)
    password_service = PasswordService()
    rate_limiter = InMemoryRateLimiter(
        enabled=runtime_settings.rate_limit_enabled,
        max_keys=runtime_settings.rate_limit_max_keys,
        max_total_entries=runtime_settings.rate_limit_max_total_entries,
    )
    trusted_proxies = parse_ip_networks(
        runtime_settings.trusted_proxy_list,
        setting_name="NEXA_SECURITY_TRUSTED_PROXIES",
    )
    shared_bff_proxies = parse_ip_networks(
        runtime_settings.shared_bff_proxy_list,
        setting_name="NEXA_SECURITY_SHARED_BFF_PROXIES",
    )
    agent_policy_resolver = AgentPolicyResolver(runtime_settings)
    active_turn_guard = ActiveTurnGuard(
        max_concurrent_turns_per_user=runtime_settings.inference_max_concurrent_turns_per_user,
        max_concurrent_turns_global=runtime_settings.inference_max_concurrent_turns_global,
    )
    event_dispatcher = EventDispatcher()
    metrics = OperationalMetrics()
    audit_subscriber = SecurityAuditSubscriber(metrics=metrics)
    event_dispatcher.subscribe(SecurityAuditEvent, audit_subscriber.handle)
    task_manager = BackgroundTaskManager(
        max_concurrent_tasks=runtime_settings.max_background_tasks,
        shutdown_timeout_seconds=runtime_settings.task_shutdown_timeout_seconds,
    )
    async def _cancel_active_turns() -> None:
        await active_turn_guard.cancel_all_for_shutdown(
            timeout_seconds=runtime_settings.active_turn_shutdown_timeout_seconds,
        )

    pre_shutdown_hooks_list: list[ShutdownHook] = [
        (
            "active_turns",
            _cancel_active_turns,
            runtime_settings.active_turn_shutdown_timeout_seconds
            + ACTIVE_TURN_HOOK_OUTER_MARGIN_SECONDS,
        ),
    ]
    shutdown_hooks_list: list[ShutdownHook] = []
    if inference_provider is not None:
        shutdown_hooks_list.append(
            (
                "inference_provider",
                inference_provider.aclose,
                runtime_settings.provider_shutdown_timeout_seconds,
            )
        )
    if embedding_provider is not None:
        shutdown_hooks_list.append(
            (
                "embedding_provider",
                embedding_provider.aclose,
                runtime_settings.provider_shutdown_timeout_seconds,
            )
        )
    if qdrant_index is not None:
        shutdown_hooks_list.append(
            (
                "qdrant_index",
                qdrant_index.aclose,
                runtime_settings.provider_shutdown_timeout_seconds,
            )
        )

    research_service = create_research_service(runtime_settings)
    shutdown_hooks_list.append(
        (
            "research_service",
            research_service.aclose,
            runtime_settings.provider_shutdown_timeout_seconds,
        )
    )

    tool_execution_engine: ToolExecutionEngine | None = None
    if db_manager.is_configured:
        uow_factory = lambda: create_unit_of_work(db_manager)  # noqa: E731
        semantic_search_service = SemanticSearchService(
            uow_factory=uow_factory,
            embedding_provider=embedding_provider,
            qdrant_index=qdrant_index,
            collection_prefix=runtime_settings.qdrant_collection_prefix,
        )
        tool_execution_engine = create_full_tool_execution_engine(
            knowledge_service=KnowledgeService(uow_factory),
            graph_service=KnowledgeGraphService(uow_factory),
            inference_service=KnowledgeInferenceService(uow_factory),
            semantic_search_service=semantic_search_service,
            memory_service=MemoryService(uow_factory),
            research_service=research_service,
        )

        async def _shutdown_tool_engine() -> None:
            if tool_execution_engine is not None:
                tool_execution_engine.shutdown(wait=False)

        shutdown_hooks_list.append(
            (
                "tool_execution_engine",
                _shutdown_tool_engine,
                2.0,
            )
        )

    semantic_worker: SemanticIndexWorker | None = None
    if embedding_provider is not None and qdrant_index is not None:
        semantic_worker = SemanticIndexWorker(
            uow_factory=lambda: create_unit_of_work(db_manager),
            embedding_provider=embedding_provider,
            qdrant_index=qdrant_index,
            batch_size=runtime_settings.semantic_worker_batch_size,
            lease_seconds=runtime_settings.semantic_worker_lease_seconds,
            poll_interval_seconds=runtime_settings.semantic_worker_poll_interval_seconds,
        )

        async def _stop_semantic_worker() -> None:
            if semantic_worker is not None:
                semantic_worker.stop()

        pre_shutdown_hooks_list.append(
            (
                "semantic_index_worker",
                _stop_semantic_worker,
                1.0,
            )
        )

    builtin_init_timeout_seconds = runtime_settings.db_health_check_timeout_seconds

    async def _initialize_builtin_agents() -> None:
        deadline = time.monotonic() + max(0.1, float(builtin_init_timeout_seconds))
        cancelled = threading.Event()

        def _init_tx() -> BuiltinAgentInitResult:
            if cancelled.is_set():
                raise TimeoutError(
                    "Built-in agent initialization cancelled before acquiring DB session."
                )
            with create_unit_of_work(db_manager) as uow:
                remaining_seconds = deadline - time.monotonic()
                if cancelled.is_set() or remaining_seconds <= 0.0:
                    raise TimeoutError(
                        "Built-in agent initialization exceeded timeout budget before query."
                    )
                if uow.session.get_bind().dialect.name == "postgresql":
                    budget_ms = max(100, int(remaining_seconds * 1000.0))
                    stmt_timeout_ms = min(runtime_settings.db_statement_timeout_ms, budget_ms)
                    lock_timeout_ms = min(runtime_settings.db_lock_timeout_ms, budget_ms)
                    uow.session.execute(text(f"SET LOCAL statement_timeout = {stmt_timeout_ms}"))
                    uow.session.execute(text(f"SET LOCAL lock_timeout = {lock_timeout_ms}"))
                result = ensure_builtin_agents(uow.session)
                if cancelled.is_set():
                    raise TimeoutError(
                        "Built-in agent initialization cancelled prior to commit."
                    )
                uow.commit()
                return result

        try:
            result = await asyncio.to_thread(_init_tx)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        logger.info(
            "Built-in system agents verified at startup",
            extra={
                "inserted_count": len(result.inserted_ids),
                "existing_count": len(result.existing_ids),
                "default_agent_id": str(result.default_agent_id),
            },
        )

    post_db_ready_hooks_list: list[LifecycleHook] = [
        (
            "builtin_agents",
            _initialize_builtin_agents,
            builtin_init_timeout_seconds,
        ),
    ]
    if semantic_worker is not None:
        active_semantic_worker = semantic_worker

        async def _start_semantic_worker() -> None:
            task_manager.submit("semantic_index_worker", active_semantic_worker.run_loop())

        post_db_ready_hooks_list.append(
            (
                "semantic_index_worker",
                _start_semantic_worker,
                2.0,
            )
        )

    startup_reset_callbacks_list = [active_turn_guard.allow_turns]
    if semantic_worker is not None:
        startup_reset_callbacks_list.append(semantic_worker.reset)

    lifecycle = ApplicationLifecycle(
        settings=runtime_settings,
        db_manager=db_manager,
        event_dispatcher=event_dispatcher,
        task_manager=task_manager,
        pre_shutdown_hooks=tuple(pre_shutdown_hooks_list),
        shutdown_hooks=tuple(shutdown_hooks_list),
        post_db_ready_hooks=tuple(post_db_ready_hooks_list),
        startup_reset_callbacks=tuple(startup_reset_callbacks_list),
        unfinished_persisting_turns_provider=lambda: active_turn_guard.persisting_count,
    )
    diagnostics_service = AdminDiagnosticsService(
        settings=runtime_settings,
        db_manager=db_manager,
        lifecycle=lifecycle,
        task_manager=task_manager,
        active_turn_guard=active_turn_guard,
        rate_limiter=rate_limiter,
        metrics=metrics,
        inference_provider=inference_provider,
        embedding_provider=embedding_provider,
        semantic_worker=semantic_worker,
        started_at=health_service.started_at,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        del application
        # Re-attach redaction filters onto Uvicorn handlers at lifespan startup so
        # programmatic `uvicorn.run(app)` (which applies dictConfig after create_app)
        # cannot overwrite handler-level secret redaction.
        uvicorn_formatter: logging.Formatter = (
            JsonLogFormatter()
            if runtime_settings.log_format == "json"
            else ConsoleLogFormatter()
        )
        attach_filters_to_uvicorn_loggers(
            (SecretRedactionFilter(),),
            formatter=uvicorn_formatter,
        )
        await lifecycle.startup()
        try:
            yield
        finally:
            await lifecycle.shutdown()

    docs_enabled = runtime_settings.is_docs_enabled
    application = FastAPI(
        title=runtime_settings.app_name,
        version=__version__,
        debug=runtime_settings.debug,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
        lifespan=lifespan,
        telemetry={"tracing": False, "metrics": False, "logs": False},
    )

    application.state.settings = runtime_settings
    application.state.db_manager = db_manager
    application.state.health_service = health_service
    application.state.token_service = token_service
    application.state.password_service = password_service
    application.state.rate_limiter = rate_limiter
    application.state.trusted_proxies = trusted_proxies
    application.state.shared_bff_proxies = shared_bff_proxies
    application.state.inference_provider = inference_provider
    application.state.embedding_provider = embedding_provider
    application.state.qdrant_index = qdrant_index
    application.state.semantic_worker = semantic_worker
    application.state.research_service = research_service
    application.state.tool_execution_engine = tool_execution_engine
    application.state.agent_policy_resolver = agent_policy_resolver
    application.state.active_turn_guard = active_turn_guard
    application.state.event_dispatcher = event_dispatcher
    application.state.metrics = metrics
    application.state.audit_subscriber = audit_subscriber
    application.state.diagnostics_service = diagnostics_service
    application.state.task_manager = task_manager
    application.state.lifecycle = lifecycle

    # Starlette executes middleware in reverse registration order (last added is outermost).
    # Order from outermost to innermost:
    # RequestContext -> SecurityHeaders -> TrustedHost -> CORS -> UnhandledException
    # -> RequestSizeLimit -> Router
    application.add_middleware(
        RequestSizeLimitMiddleware,
        max_body_bytes=runtime_settings.max_request_body_bytes,
        on_payload_too_large=metrics.record_payload_too_large,
        on_invalid_content_length=metrics.record_invalid_content_length,
    )
    application.add_middleware(
        UnhandledExceptionMiddleware,
        debug=runtime_settings.debug,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=runtime_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Accept",
            "Authorization",
            "Content-Type",
            "X-CSRF-Token",
            "X-Request-ID",
        ],
        expose_headers=["X-Request-ID"],
    )
    application.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=runtime_settings.allowed_host_list,
    )
    application.add_middleware(
        SecurityHeadersMiddleware,
        hsts_enabled=runtime_settings.security_hsts_enabled,
        hsts_max_age=runtime_settings.security_hsts_max_age,
        trust_proxy_proto=runtime_settings.security_trust_proxy_proto,
    )
    def _record_request_complete(
        method: str,
        route: str,
        status_code: int,
        duration_ms: float,
    ) -> None:
        metrics.record_http_request(
            method=method,
            route_template=route,
            status_code=status_code,
            duration_ms=duration_ms,
        )

    application.add_middleware(
        RequestContextMiddleware,
        on_request_complete=_record_request_complete,
    )

    register_exception_handlers(
        application,
        on_validation_error=metrics.record_validation_error,
    )
    application.include_router(api_router)

    return application


app = create_app()
