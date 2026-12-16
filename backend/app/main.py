"""FastAPI application entrypoint.

Run locally with ``uvicorn app.main:app --reload`` from the ``backend/`` directory.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.router import api_router
from app.api.routes import runs
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.observability.middleware import RequestTimingMiddleware
from app.orchestration import Orchestrator

OrchestratorFactory = Callable[[], tuple[Orchestrator, Callable[[], Awaitable[None]]]]


def default_orchestrator() -> tuple[Orchestrator, Callable[[], Awaitable[None]]]:
    """Build the orchestrator from environment variables.

    Returns it with a coroutine function that releases what it opened.
    """
    from app.agents import BrowserSettings, GuardianPolicy
    from app.core.llm import LLMSettings, build_router
    from app.orchestration import OrchestrationSettings, build_orchestrator

    router = build_router(LLMSettings.from_env())
    orchestrator = build_orchestrator(
        router,
        OrchestrationSettings.from_env(),
        guardian_policy=GuardianPolicy.from_env(),
        browser_settings=BrowserSettings.from_env(),
    )

    async def close() -> None:
        await orchestrator.aclose()
        await router.registry.aclose()

    return orchestrator, close


def create_app(
    settings: Settings | None = None,
    *,
    orchestrator_factory: OrchestratorFactory = default_orchestrator,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not settings.runs_api_enabled:
            yield
            return
        orchestrator, close = orchestrator_factory()
        app.state.orchestrator = orchestrator
        try:
            yield
        finally:
            await close()

    app = FastAPI(title=settings.app_name, version=settings.app_version, lifespan=lifespan)
    app.dependency_overrides[get_settings] = lambda: settings
    app.add_middleware(RequestTimingMiddleware)
    app.include_router(api_router)
    if settings.runs_api_enabled:
        app.include_router(runs.router)
    return app


app = create_app()
