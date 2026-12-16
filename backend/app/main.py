"""FastAPI application entrypoint.

Run locally with ``uvicorn app.main:app --reload`` from the ``backend/`` directory.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI

from app.api.router import api_router
from app.api.routes import audit, conversations, knowledge, runs, slack, tools, usage
from app.api.routes import metrics as metrics_routes
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.integrations.slack import SlackIntegration
from app.knowledge import KnowledgeService
from app.memory import ConversationStore
from app.observability.metrics import Metrics
from app.observability.middleware import RequestContextMiddleware
from app.observability.usage import UsageMeter
from app.orchestration import Orchestrator
from app.security import APIKeyStore, AuditLog, Authenticator
from app.tools import Tooling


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


ServicesFactory = Callable[[Settings], Services]


def default_services(settings: Settings, metrics: Metrics | None = None) -> Services:
    """Build the agent runtime, and memory, knowledge, tools and Slack when enabled."""
    from app.agents import BrowserSettings, GuardianAgent, GuardianPolicy
    from app.core.db import SQLiteDatabase
    from app.core.llm import LLMSettings, build_embedder, build_router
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

    router = build_router(LLMSettings.from_env())
    router.metrics = metrics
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
            ),
            knowledge_settings,
        )
        knowledge_service.recover()

    guardian = GuardianAgent(GuardianPolicy.from_env())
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
    if tenant_permissions is not None:
        tenant_permissions.validate_against(
            orchestrator.agents.names(), tooling.registry.names() if tooling else None
        )
        if tooling is not None:
            tooling.executor.tenant_permissions = tenant_permissions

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
        if tooling is not None:
            await tooling.aclose()
        if slack_client is not None:
            await slack_client.aclose()
        await router.registry.aclose()
        db.close()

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
        if not settings.runs_api_enabled:
            yield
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
        try:
            yield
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
    return app


app = create_app()
