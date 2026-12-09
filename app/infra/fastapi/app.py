from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from app.core.dispatcher.limiter import TokenBucketRateLimiter
from app.core.dispatcher.service import DispatcherService
from app.core.sync.service import SyncService
from app.infra.fastapi.errors import setup_exception_handlers
from app.infra.scheduler.service import SchedulerService
from app.infra.sqlite import Base
from app.infra.sqlite.database import Sqlite
from app.plugins.github.client import GitHubClient

_logger = logging.getLogger(__name__)


def create_api(
    *,
    routers: list[APIRouter],
    cors_origins: list[str],
    database: Sqlite,
    database_migrate: bool = True,
    lifespan_hooks: list[Callable[[], AsyncGenerator[None]]] | None = None,
    sync_service: SyncService | None = None,
    dispatcher_service: DispatcherService | None = None,
    scheduler_service: SchedulerService | None = None,
    rate_limiter: TokenBucketRateLimiter | None = None,
    github_client: GitHubClient | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        _logger.info("Starting github-workflow-dispatcher API")

        # Database initialisation
        if database.is_in_memory:
            _logger.info("In-memory database: creating schema via metadata")
            Base.metadata.create_all(database.engine)
        else:
            from app.infra.alembic import migrate_database

            migrate_database(database.database_url, enabled=database_migrate)

        app.state.database = database
        app.state.sync_service = sync_service
        app.state.dispatcher_service = dispatcher_service
        app.state.scheduler_service = scheduler_service
        app.state.rate_limiter = rate_limiter
        app.state.github_client = github_client

        if scheduler_service is not None:
            scheduler_service.start()

        if lifespan_hooks:
            for hook in lifespan_hooks:
                async for _ in hook():
                    pass

        try:
            yield
        finally:
            if scheduler_service is not None:
                scheduler_service.shutdown()
            if github_client is not None:
                await github_client.aclose()
            _logger.info("Stopped github-workflow-dispatcher API")
            database.dispose()

    app = FastAPI(
        title="GitHub Workflow Dispatcher & Scheduler",
        version="0.1.0",
        swagger_ui_parameters={"docExpansion": "none"},
        lifespan=lifespan,
    )

    # CORS — allow_credentials only when wildcard is NOT present
    allow_credentials = "*" not in cors_origins
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # HTTP request logging middleware
    @app.middleware("http")
    async def log_requests(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        start = time.perf_counter()
        try:
            response: Response = await call_next(request)
        except Exception:
            duration = time.perf_counter() - start
            _logger.exception(
                "%s %s failed in %.3fs",
                request.method,
                request.url.path,
                duration,
            )
            raise

        duration = time.perf_counter() - start
        if response.status_code >= 500:
            _logger.error(
                "%s %s completed with %s in %.3fs",
                request.method,
                request.url.path,
                response.status_code,
                duration,
            )
        elif response.status_code >= 400:
            _logger.warning(
                "%s %s completed with %s in %.3fs",
                request.method,
                request.url.path,
                response.status_code,
                duration,
            )
        else:
            _logger.info(
                "%s %s completed with %s in %.3fs",
                request.method,
                request.url.path,
                response.status_code,
                duration,
            )
        return response

    for router in routers:
        app.include_router(router)

    setup_exception_handlers(app)

    return app
