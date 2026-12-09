from __future__ import annotations

from unittest.mock import patch

from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import OperationalError

from app.runner.app import create_app
from app.runner.settings import Settings


async def test_health_returns_healthy() -> None:
    app = create_app(
        settings=Settings(database_url="sqlite://", sync_interval_hours=0),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        response = await client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "healthy"
    assert body["database"] == "connected"
    assert body["scheduler"]["is_running"] is True
    # Health endpoint is un-enveloped
    assert "code" not in body
    assert "data" not in body


async def test_health_returns_degraded_when_scheduler_stopped() -> None:
    app = create_app(
        settings=Settings(database_url="sqlite://", sync_interval_hours=0),
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["database"] == "connected"
    assert body["scheduler"]["is_running"] is False


async def test_health_returns_503_when_database_probe_fails() -> None:
    app = create_app(
        settings=Settings(database_url="sqlite://", sync_interval_hours=0),
    )
    with patch.object(
        app.state.database.engine,
        "connect",
        side_effect=OperationalError("SELECT 1", {}, Exception("db down")),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/health")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unhealthy"
    assert body["database"] == "disconnected"
