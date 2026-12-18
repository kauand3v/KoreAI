"""FastAPI application entrypoint.

Run locally with ``uvicorn app.main:app --reload`` from the ``backend/`` directory.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI

from app.api.router import api_router
from app.api.routes import (
    attachments,
    audio,
    audit,
    conversations,
    knowledge,
    runs,
    slack,
    tools,
    usage,
)
from app.api.routes import metrics as metrics_routes
from app.core.config import Settings, get_settings
from app.core.lifecycle import ReadinessCheck, stop_accepting_on_signal
from app.core.logging import configure_logging
from app.integrations.slack import SlackIntegration
from app.knowledge import KnowledgeService
from app.memory import ConversationStore
from app.multimodal import MultimodalRuntime, install_error_handler
from app.observability.metrics import Metrics
from app.observability.middleware import RequestContextMiddleware
from app.observability.usage import UsageMeter
from app.orchestration import Orchestrator
from app.security import APIKeyStore, AuditLog, Authenticator
from app.tools import Tooling

logger = logging.getLogger(__name__)


@dataclass
class Services:
    """What the HTTP API serves, and how to release it at shutdown."""

    orchestrator: Orchestrator
    close: Callable[[], Awaitable[None]]
    #: Present when MEMORY_ENABLED is on.
    conversations: ConversationStore | None = None
    #: Present when KNOWLEDGE_ENABLED is on.
    knowledge: KnowledgeService | None = None
    #: Present when TOOLS_ENABLED is on.
    tooling: Tooling | None = None
    #: Present when Slack events or Slack approvals are configured.
    slack: SlackIntegration | None = None
    #: API keys; required with AUTH_MODE=api_keys.
    api_keys: APIKeyStore | None = None
    #: The audit log (log stream only when there is no database).
    audit: AuditLog | None = None
    #: Token consumption and cost of every model call (GET /api/v1/usage).
    usage: UsageMeter | None = None
    #: Waits up to the given seconds for runs and ingestions in progress
    #: (Phase 6: graceful shutdown); called before ``close``.
    drain: Callable[[float], Awaitable[None]] | None = None
    #: Refuses new runs and uploads at once, without waiting; called as soon
    #: as a shutdown signal arrives (Phase 6: graceful shutdown).
    stop_accepting: Callable[[], None] | None = None
    #: Dependencies checked by GET /ready, by name.
    checks: dict[str, ReadinessCheck] = field(default_factory=dict)
    #: Present when MULTIMODAL_ENABLED is on (Phase 7.0 foundation; serves the
    #: audio routes of Phase 7.1 when VOICE_ENABLED is on too).
    multimodal: MultimodalRuntime | None = None


ServicesFactory = Callable[[Settings], Services]


def default_services(settings: Settings, metrics: Metrics | None = None) -> Services:
    """Build the agent runtime, and memory, knowledge, tools, Slack and the
    multimodal foundation when enabled."""
    from app.agents import BrowserSettings, GuardianAgent, GuardianPolicy
    from app.core.cache import Cache, CacheSettings, build_cache_backend
    from app.core.db import SQLiteDatabase
    from app.core.llm import LLMSettings, build_embedder, build_router, circuit_logger
    from app.core.llm.circuit import CircuitBreakers
    from app.core.llm.pricing import PriceTable
    from app.integrations.slack import (
        SlackApprovalNotifier,
        SlackClient,
        SlackEventHandler,
        SlackInteractionHandler,
        SlackSettings,
        slack_tools,
    )
    from app.knowledge import DocumentStore, KnowledgeSettings, QdrantVectorStore
    from app.memory import MemorySettings, SQLiteRunStore
    from app.multimodal import (
        MultimodalSettings,
        build_attachment_service,
        build_multimodal_runtime,
    )
    from app.multimodal.providers import build_speech_providers
    from app.observability.usage import SQLiteUsageStore
    from app.orchestration import OrchestrationSettings, build_orchestrator
    from app.security import SandboxSettings, SQLiteAuditStore
    from app.security.tenants import TenantPermissions
    from app.tools import SQLiteApprovalStore, ToolsConfig, ToolsSettings, build_tooling
    from app.tools.sandbox import sandbox_tools

    slack_settings = SlackSettings.from_env()
    if slack_settings.approvals_channel and not settings.tools_enabled:
        raise ValueError("SLACK_APPROVALS_CHANNEL requires TOOLS_ENABLED")
    if (
        settings.auth_mode == "api_keys"
        and (slack_settings.events_enabled or slack_settings.approvals_channel)
        and slack_settings.tenant_id is None
    ):
        raise ValueError(
            "with AUTH_MODE=api_keys, Slack events and approvals need SLACK_TENANT_ID "
            "(the tenant the Slack workspace belongs to)"
        )
    tenant_permissions = TenantPermissions.from_env()
    prices = PriceTable.from_env()
    tools_config = tools_settings = None
    if settings.tools_enabled:
        tools_settings = ToolsSettings.from_env()
        tools_config = ToolsConfig.load(tools_settings.config_path)

    llm_settings = LLMSettings.from_env()
    cache_settings = CacheSettings.from_env()
    cache_backend = build_cache_backend(cache_settings)

    def cache_for(name: str, ttl: float) -> Cache | None:
        if cache_backend is None or ttl <= 0:
            return None
        return Cache(cache_backend, name, ttl, prefix=cache_settings.key_prefix, observer=metrics)

    guardian = GuardianAgent(GuardianPolicy.from_env())
    # Answers the Guardian would block are never cached (it checks task
    # outputs only after the model answered).
    router = build_router(
        llm_settings,
        cache=cache_for("llm", cache_settings.llm_ttl_seconds),
        may_cache=lambda text: not guardian.check_output(text),
    )
    router.metrics = metrics
    if router.breakers is not None and metrics is not None:

        def on_circuit_change(ref, state) -> None:  # noqa: ANN001
            circuit_logger(ref, state)
            metrics.llm_circuit(ref.provider, ref.model, state.value)

        router.breakers.on_change = on_circuit_change
    # The runs API always has the database: API keys and the audit log live there.
    db = SQLiteDatabase(settings.sqlite_path)
    audit_log = AuditLog(SQLiteAuditStore(db))
    api_keys = APIKeyStore(db)
    usage_meter = UsageMeter(prices, SQLiteUsageStore(db), metrics=metrics)
    router.usage = usage_meter

    conversation_store = run_store = None
    if settings.memory_enabled:
        conversation_store = ConversationStore(db, MemorySettings.from_env())
        run_store = SQLiteRunStore(db)
        run_store.recover()

    knowledge_service = None
    if settings.knowledge_enabled:
        knowledge_settings = KnowledgeSettings.from_env()
        api_key = knowledge_settings.qdrant_api_key
        knowledge_service = KnowledgeService(
            DocumentStore(db),
            QdrantVectorStore(
                knowledge_settings.qdrant_url,
                knowledge_settings.qdrant_collection,
                api_key=api_key.get_secret_value() if api_key else None,
                timeout=knowledge_settings.qdrant_timeout_seconds,
            ),
            build_embedder(
                router.registry,
                knowledge_settings.embedding_model,
                batch_size=knowledge_settings.embedding_batch_size,
                usage=usage_meter,
                cache=cache_for("embedding", cache_settings.embedding_ttl_seconds),
            ),
            knowledge_settings,
        )
        knowledge_service.recover()

    slack_client = (
        SlackClient(
            slack_settings.bot_token.get_secret_value(), timeout=slack_settings.timeout_seconds
        )
        if slack_settings.bot_token is not None
        else None
    )
    tooling = notifier = None
    if tools_config is not None:
        if slack_settings.approvals_channel and slack_client is not None:
            notifier = SlackApprovalNotifier(
                slack_client, slack_settings.approvals_channel, tenant_id=slack_settings.tenant_id
            )
        extra_tools = [
            *(slack_tools(slack_settings, slack_client) if slack_client else ()),
            *sandbox_tools(SandboxSettings.from_env()),
        ]
        tooling = build_tooling(
            tools_config,
            tools_settings,
            store=SQLiteApprovalStore(db),
            extra_tools=extra_tools,
            guard=guardian,
            notifier=notifier,
            audit=audit_log,
            metrics=metrics,
        )
        tooling.approvals.recover()

    orchestrator = build_orchestrator(
        router,
        OrchestrationSettings.from_env(),
        guardian=guardian,
        browser_settings=BrowserSettings.from_env(),
        retriever=knowledge_service.retriever if knowledge_service else None,
        memory=conversation_store,
        store=run_store,
        tools=tooling.executor if tooling else None,
        audit=audit_log,
        metrics=metrics,
        tenant_permissions=tenant_permissions,
        usage_meter=usage_meter,
    )
    unknown_routes = sorted(set(llm_settings.routes) - set(orchestrator.model_routes()))
    if unknown_routes:
        raise ValueError(
            f"MODEL_ROUTES names unknown routes: {', '.join(unknown_routes)} "
            f"(available: {', '.join(orchestrator.model_routes())})"
        )
    if tenant_permissions is not None:
        tenant_permissions.validate_against(
            orchestrator.agents.names(), tooling.registry.names() if tooling else None
        )
        if tooling is not None:
            tooling.executor.tenant_permissions = tenant_permissions

    multimodal = None
    if settings.multimodal_enabled:
        mm_settings = MultimodalSettings.from_env()
        if settings.voice_enabled and not mm_settings.speech_chain():
            raise ValueError("VOICE_ENABLED requires STT_MODEL (e.g. openai/gpt-transcribe)")
        # Speech models get their own breakers, with the chat models' thresholds.
        # Transcripts go through the same Guardian checks as model output.
        multimodal = build_multimodal_runtime(
            mm_settings,
            db=db,
            audit=audit_log,
            tenant_permissions=tenant_permissions,
            speech_providers=build_speech_providers(llm_settings, mm_settings),
            breakers=CircuitBreakers(
                llm_settings.circuit_failures, llm_settings.circuit_cooldown_seconds
            )
            if llm_settings.circuit_failures > 0
            else None,
            guardian=guardian,
        )
        if settings.attachments_enabled:
            multimodal.attachments = build_attachment_service(
                mm_settings,
                db,
                default_dir=Path(settings.sqlite_path).resolve().parent / "attachments",
                audit=audit_log,
            )

    slack = None
    if slack_client is not None and (slack_settings.events_enabled or notifier is not None):
        slack = SlackIntegration(
            settings=slack_settings,
            client=slack_client,
            events=SlackEventHandler(
                slack_settings,
                slack_client,
                orchestrator,
                max_active_runs=settings.runs_api_max_active,
                max_active_runs_per_tenant=settings.runs_max_active_per_tenant,
            )
            if slack_settings.events_enabled
            else None,
            interactions=SlackInteractionHandler(
                slack_settings, slack_client, tooling.approvals, notifier
            )
            if notifier is not None and tooling is not None
            else None,
        )

    async def close() -> None:
        await orchestrator.aclose()
        if knowledge_service is not None:
            await knowledge_service.aclose()
        if multimodal is not None:
            await multimodal.aclose()
        if tooling is not None:
            await tooling.aclose()
        if slack_client is not None:
            await slack_client.aclose()
        await router.registry.aclose()
        if cache_backend is not None:
            await cache_backend.aclose()
        db.close()

    def stop_accepting() -> None:
        orchestrator.accepting = False
        if knowledge_service is not None:
            knowledge_service.accepting = False
        if multimodal is not None:
            multimodal.stop_accepting()

    async def drain(grace_seconds: float) -> None:
        work = [orchestrator.drain(grace_seconds)]
        if knowledge_service is not None:
            work.append(knowledge_service.drain(grace_seconds))
        if multimodal is not None:
            work.append(multimodal.drain(grace_seconds))
        await asyncio.gather(*work)

    async def check_database() -> None:
        # Reads the schema page, so the file itself must be readable. In a
        # thread: a lock held elsewhere (busy_timeout is 5 s) must not stall
        # the event loop past the readiness check's time limit.
        await asyncio.to_thread(db.query_one, "SELECT count(*) FROM sqlite_master")

    checks = {"database": ReadinessCheck(check_database, required=True)}
    if cache_backend is not None:
        checks["cache"] = ReadinessCheck(cache_backend.ping)
    if knowledge_service is not None:
        checks["vector_store"] = ReadinessCheck(knowledge_service.ping)
    if multimodal is not None:
        # Optional: without it media requests fail, runs still work.
        checks["media_storage"] = ReadinessCheck(multimodal.check_ready)

    return Services(
        orchestrator=orchestrator,
        close=close,
        conversations=conversation_store,
        knowledge=knowledge_service,
        tooling=tooling,
        slack=slack,
        api_keys=api_keys,
        audit=audit_log,
        usage=usage_meter,
        drain=drain,
        stop_accepting=stop_accepting,
        checks=checks,
        multimodal=multimodal,
    )


def create_app(
    settings: Settings | None = None,
    *,
    services_factory: ServicesFactory | None = None,
    metrics: Metrics | None = None,
) -> FastAPI:
    """Build the app. ``services_factory`` replaces :func:`default_services` (tests);
    ``metrics`` replaces the registry created when ``METRICS_ENABLED`` is on."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    metrics_registry = metrics or (Metrics() if settings.metrics_enabled else None)
    if services_factory is None:

        def services_factory(s: Settings) -> Services:
            return default_services(s, metrics_registry)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.metrics = metrics_registry
        app.state.readiness_checks = {}
        app.state.draining = False

        def begin_draining(stop: Callable[[], None] | None = None) -> None:
            app.state.draining = True
            if stop is not None:
                stop()

        if not settings.runs_api_enabled:
            app.state.started = True
            with stop_accepting_on_signal(begin_draining):
                yield
            app.state.draining = True
            return
        services = services_factory(settings)
        try:
            app.state.authenticator = Authenticator(
                settings.auth_mode, shared_key=settings.runs_api_key, keys=services.api_keys
            )
        except ValueError:
            await services.close()
            raise
        app.state.audit = services.audit or AuditLog()
        app.state.usage = services.usage
        app.state.orchestrator = services.orchestrator
        app.state.conversations = services.conversations
        app.state.knowledge = services.knowledge
        app.state.tooling = services.tooling
        app.state.slack = services.slack
        app.state.multimodal = services.multimodal
        if services.multimodal is not None:
            services.multimodal.start()
        app.state.readiness_checks = services.checks
        app.state.started = True
        try:
            # From the shutdown signal on, new work is refused while uvicorn
            # finishes the requests already open (see app.core.lifecycle).
            with stop_accepting_on_signal(lambda: begin_draining(services.stop_accepting)):
                yield
        finally:
            app.state.draining = True
            try:
                if services.drain is not None and settings.shutdown_grace_seconds > 0:
                    await services.drain(settings.shutdown_grace_seconds)
            except Exception:
                logger.exception("draining work in progress failed")
            finally:
                await services.close()

    app = FastAPI(title=settings.app_name, version=settings.app_version, lifespan=lifespan)
    app.dependency_overrides[get_settings] = lambda: settings
    app.add_middleware(RequestContextMiddleware)
    app.include_router(api_router)
    if settings.metrics_enabled:
        app.include_router(metrics_routes.router)
    if settings.runs_api_enabled:
        app.include_router(runs.router)
        app.include_router(audit.router)
        app.include_router(usage.router)
        # Each Slack endpoint answers 404 unless its Slack feature is configured.
        app.include_router(slack.router)
    if settings.memory_enabled:
        app.include_router(conversations.router)
    if settings.knowledge_enabled:
        app.include_router(knowledge.router)
    if settings.tools_enabled:
        app.include_router(tools.router)
    if settings.multimodal_enabled:
        # Media errors answer {"detail", "code"} with their own status.
        install_error_handler(app)
    if settings.voice_enabled:
        app.include_router(audio.router)
    if settings.attachments_enabled:
        app.include_router(attachments.router)
    return app


app = create_app()
