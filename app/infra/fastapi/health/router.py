from __future__ import annotations

import logging

from fastapi import APIRouter, Request, Response
from sqlalchemy import text

from app.infra.fastapi.health.schemas import (
    HealthResponse,
    RateLimiterStatus,
    SchedulerStatus,
)
from app.infra.sqlite.database import Sqlite

_logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


def _check_database(database: Sqlite | None) -> str:
    if database is None:
        return "unknown"
    try:
        with database.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return "connected"
    except Exception:
        _logger.warning("Health check database probe failed", exc_info=True)
        return "disconnected"


@router.get("/health", response_model=HealthResponse)
async def health(request: Request, response: Response) -> HealthResponse:
    database: Sqlite | None = getattr(request.app.state, "database", None)
    scheduler_service = getattr(request.app.state, "scheduler_service", None)
    rate_limiter = getattr(request.app.state, "rate_limiter", None)

    db_status = _check_database(database)

    scheduler = None
    if scheduler_service is not None:
        scheduler = SchedulerStatus.model_validate(scheduler_service.get_status())

    limiter = None
    if rate_limiter is not None:
        limiter = RateLimiterStatus(
            rate_per_second=rate_limiter.rate_per_second,
            capacity=rate_limiter.capacity,
            current_tokens=rate_limiter.current_tokens,
        )

    if db_status != "connected":
        overall_status = "unhealthy"
        response.status_code = 503
    elif scheduler is not None and not scheduler.is_running:
        overall_status = "degraded"
    else:
        overall_status = "healthy"

    return HealthResponse(
        status=overall_status,
        database=db_status,
        scheduler=scheduler,
        rate_limiter=limiter,
    )
