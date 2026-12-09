from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.errors import InvalidFilterError
from app.infra.fastapi.response import (
    ErrorResponse,
    ResourceCreated,
    ResourceFound,
    ResourceNotFound,
    ResourceValidationError,
)

# ---------------------------------------------------------------------------
# Unit tests: response helpers
# ---------------------------------------------------------------------------


def test_resource_found_envelope() -> None:
    r = ResourceFound(foo="bar", count=1)
    assert r["status"] == "success"
    assert r["code"] == 200
    assert r["data"] == {"foo": "bar", "count": 1}


def test_resource_created_envelope() -> None:
    r = ResourceCreated(id="abc")
    assert r["status"] == "success"
    assert r["code"] == 201
    assert r["data"] == {"id": "abc"}


def test_error_response_shape() -> None:
    r = ResourceNotFound("not here")
    assert r.status_code == 404
    body = json.loads(bytes(r.body))
    assert body["status"] == "fail"
    assert body["code"] == 404
    assert body["error"]["message"] == "not here"


def test_resource_validation_error_shape() -> None:
    r = ResourceValidationError("bad input")
    assert r.status_code == 422
    body = json.loads(bytes(r.body))
    assert body["error"]["message"] == "bad input"


def test_error_response_with_data() -> None:
    r = ErrorResponse(status_code=400, message="oops", data={"field": "value"})
    body = json.loads(bytes(r.body))
    assert body["data"] == {"field": "value"}


# ---------------------------------------------------------------------------
# Integration tests: exception handlers and error envelopes
# ---------------------------------------------------------------------------


async def make_test_app() -> FastAPI:
    from fastapi import APIRouter

    from app.infra.sqlite.database import Sqlite
    from app.runner.app import create_app
    from app.runner.container import AppContainer
    from app.runner.settings import Settings

    settings = Settings(database_url="sqlite://")
    database = Sqlite(database_url="sqlite://")
    container = AppContainer(database=database)

    extra = APIRouter()

    @extra.get("/bad-filter", response_model=None)
    async def bad_filter() -> dict[str, Any]:
        raise InvalidFilterError("bad filter field")

    @extra.get("/internal-value-error", response_model=None)
    async def internal_value_error() -> dict[str, Any]:
        raise ValueError("secret internal detail")

    app = create_app(settings=settings, container=container)
    app.include_router(extra)
    return app


async def test_invalid_filter_error_returns_422_envelope() -> None:
    app = await make_test_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/bad-filter")

    assert response.status_code == 422
    body = response.json()
    assert body == {
        "status": "fail",
        "code": 422,
        "error": {"message": "bad filter field"},
    }


async def test_internal_value_error_returns_500_without_leaking_message() -> None:
    app = await make_test_app()
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        response = await client.get("/internal-value-error")

    assert response.status_code == 500
    body = response.json()
    assert body == {
        "status": "fail",
        "code": 500,
        "error": {"message": "Internal server error"},
    }


async def test_request_validation_error_uses_error_envelope() -> None:
    app = await make_test_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/repositories?limit=0")

    assert response.status_code == 422
    body = response.json()
    assert body["status"] == "fail"
    assert body["code"] == 422
    assert "limit" in body["error"]["message"]
    assert "detail" not in body


async def test_http_exceptions_use_error_envelope() -> None:
    app = await make_test_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        not_found = await client.get("/does-not-exist")
        method_not_allowed = await client.delete("/")

    assert not_found.status_code == 404
    assert not_found.json() == {
        "status": "fail",
        "code": 404,
        "error": {"message": "Not Found"},
    }

    assert method_not_allowed.status_code == 405
    assert method_not_allowed.json() == {
        "status": "fail",
        "code": 405,
        "error": {"message": "Method Not Allowed"},
    }
    assert "allow" in {k.lower() for k in method_not_allowed.headers}


def test_openapi_exposes_typed_response_schemas() -> None:
    from app.runner.app import create_app

    schema = create_app().openapi()
    paths = schema["paths"]

    expected_refs = {
        ("/", "get", "200"): "Response_RootResponse_",
        ("/health", "get", "200"): "HealthResponse",
        ("/repositories", "get", "200"): "Response_RepositoriesResponse_",
        ("/repositories/{repo_id}", "get", "200"): "Response_RepositoryEnvelope_",
        ("/repositories/sync", "post", "200"): "Response_SyncResponse_",
        ("/workflows", "get", "200"): "Response_WorkflowsResponse_",
        ("/workflows/{workflow_id}", "get", "200"): "Response_WorkflowEnvelope_",
        (
            "/workflows/{workflow_id}/trigger",
            "post",
            "200",
        ): "Response_DispatchLogEnvelope_",
        ("/schedules", "post", "201"): "Response_ScheduleEnvelope_",
        ("/schedules", "get", "200"): "Response_SchedulesResponse_",
        ("/schedules/{schedule_id}", "get", "200"): "Response_ScheduleEnvelope_",
        ("/schedules/{schedule_id}", "patch", "200"): "Response_ScheduleEnvelope_",
        (
            "/schedules/{schedule_id}/trigger",
            "post",
            "200",
        ): "Response_DispatchLogEnvelope_",
        ("/logs", "get", "200"): "Response_DispatchLogsResponse_",
        ("/logs/{log_id}", "get", "200"): "Response_DispatchLogEnvelope_",
    }

    for (path, method, status_code), schema_name in expected_refs.items():
        response_schema = paths[path][method]["responses"][status_code]["content"][
            "application/json"
        ]["schema"]
        assert response_schema == {"$ref": f"#/components/schemas/{schema_name}"}

    delete_response = paths["/schedules/{schedule_id}"]["delete"]["responses"]["204"]
    assert "content" not in delete_response
