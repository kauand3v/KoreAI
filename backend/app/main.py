"""FastAPI application entrypoint.

Run locally with ``uvicorn app.main:app --reload`` from the ``backend/`` directory.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI

from app.api.router import api_router
from app.api.routes import conversations, knowledge, runs
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.knowledge import KnowledgeService
from app.memory import ConversationStore
from app.observability.middleware import RequestTimingMiddleware
from app.orchestration import Orchestrator


@dataclass
class Services:
    """What the HTTP API serves, and how to release it at shutdown."""

    orchestrator: Orchestrator
    close: Callable[[], Awaitable[None]]
    #: Present when MEMORY_ENABLED is on.
    conversations: ConversationStore | None = None
    #: Present when KNOWLEDGE_ENABLED is on.
    knowledge: KnowledgeService | None = None


ServicesFactory = Callable[[Settings], Services]


def default_services(settings: Settings) -> Services:
    """Build the agent runtime, and memory and knowledge when enabled, from env vars."""
    from app.agents import BrowserSettings, GuardianPolicy
    from app.core.db import SQLiteDatabase
    from app.core.llm import LLMSettings, build_embedder, build_router
    from app.knowledge import DocumentStore, KnowledgeSettings, QdrantVectorStore
    from app.memory import MemorySettings, SQLiteRunStore
    from app.orchestration import OrchestrationSettings, build_orchestrator

    router = build_router(LLMSettings.from_env())
    db = (
        SQLiteDatabase(settings.sqlite_path)
        if settings.memory_enabled or settings.knowledge_enabled
        else None
    )

    conversation_store = run_store = None
    if settings.memory_enabled and db is not None:
        conversation_store = ConversationStore(db, MemorySettings.from_env())
        run_store = SQLiteRunStore(db)
        run_store.recover()

    knowledge_service = None
    if settings.knowledge_enabled and db is not None:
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
            ),
            knowledge_settings,
        )
        knowledge_service.recover()

    orchestrator = build_orchestrator(
        router,
        OrchestrationSettings.from_env(),
        guardian_policy=GuardianPolicy.from_env(),
        browser_settings=BrowserSettings.from_env(),
        retriever=knowledge_service.retriever if knowledge_service else None,
        memory=conversation_store,
        store=run_store,
    )

    async def close() -> None:
        await orchestrator.aclose()
        if knowledge_service is not None:
            await knowledge_service.aclose()
        await router.registry.aclose()
        if db is not None:
            db.close()

    return Services(
        orchestrator=orchestrator,
        close=close,
        conversations=conversation_store,
        knowledge=knowledge_service,
    )


def create_app(
    settings: Settings | None = None,
    *,
    services_factory: ServicesFactory = default_services,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not settings.runs_api_enabled:
            yield
            return
        services = services_factory(settings)
        app.state.orchestrator = services.orchestrator
        app.state.conversations = services.conversations
        app.state.knowledge = services.knowledge
        try:
            yield
        finally:
            await services.close()

    app = FastAPI(title=settings.app_name, version=settings.app_version, lifespan=lifespan)
    app.dependency_overrides[get_settings] = lambda: settings
    app.add_middleware(RequestTimingMiddleware)
    app.include_router(api_router)
    if settings.runs_api_enabled:
        app.include_router(runs.router)
    if settings.memory_enabled:
        app.include_router(conversations.router)
    if settings.knowledge_enabled:
        app.include_router(knowledge.router)
    return app


app = create_app()
