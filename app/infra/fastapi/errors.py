from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.errors import (
    DoesNotExistError,
    GitHubApiError,
    GitHubNotConfiguredError,
    InvalidCronExpressionError,
    InvalidFilterError,
    WorkflowNotDispatchableError,
)
from app.infra.fastapi.response import (
    ErrorResponse,
    ResourceNotFound,
    ResourceValidationError,
)

_logger = logging.getLogger(__name__)


def _format_validation_error(exc: RequestValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc_items = [str(item) for item in err.get("loc", ()) if item != "body"]
        msg = str(err.get("msg", "Invalid value"))
        parts.append(f"{'.'.join(loc_items)}: {msg}" if loc_items else msg)
    return "; ".join(parts) or "Validation error"


def setup_exception_handlers(app: FastAPI) -> None:
    """Register exception handlers on the FastAPI application."""

    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(
        _request: Request, exc: RequestValidationError
    ) -> ResourceValidationError:
        return ResourceValidationError(message=_format_validation_error(exc))

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        _request: Request, exc: StarletteHTTPException
    ) -> ErrorResponse:
        return ErrorResponse(
            status_code=exc.status_code,
            message=str(exc.detail),
            headers=exc.headers,
        )

    @app.exception_handler(InvalidFilterError)
    async def invalid_filter_handler(
        _request: Request, exc: InvalidFilterError
    ) -> ResourceValidationError:
        return ResourceValidationError(message=str(exc))

    @app.exception_handler(DoesNotExistError)
    async def does_not_exist_handler(
        _request: Request, exc: DoesNotExistError
    ) -> ResourceNotFound:
        return ResourceNotFound(message=f"{exc.entity} with id {exc.id} not found")

    @app.exception_handler(GitHubApiError)
    async def github_api_error_handler(
        _request: Request, exc: GitHubApiError
    ) -> ErrorResponse:
        status_code = 502 if exc.status_code >= 500 else exc.status_code
        return ErrorResponse(status_code=status_code, message=str(exc))

    @app.exception_handler(GitHubNotConfiguredError)
    async def github_not_configured_handler(
        _request: Request, exc: GitHubNotConfiguredError
    ) -> ErrorResponse:
        return ErrorResponse(status_code=503, message=str(exc))

    @app.exception_handler(InvalidCronExpressionError)
    async def invalid_cron_handler(
        _request: Request, exc: InvalidCronExpressionError
    ) -> ResourceValidationError:
        return ResourceValidationError(message=str(exc))

    @app.exception_handler(WorkflowNotDispatchableError)
    async def workflow_not_dispatchable_handler(
        _request: Request, exc: WorkflowNotDispatchableError
    ) -> ResourceValidationError:
        return ResourceValidationError(message=str(exc))

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request, _exc: Exception
    ) -> ErrorResponse:
        _logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return ErrorResponse(status_code=500, message="Internal server error")
