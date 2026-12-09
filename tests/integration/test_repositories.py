from __future__ import annotations

from datetime import UTC, datetime

from httpx import AsyncClient

from tests.integration.conftest import seed_repositories

from app.core.repositories.entities import Repository
from app.infra.sqlite.database import Sqlite


async def test_list_repositories_empty(client: AsyncClient) -> None:
    response = await client.get("/repositories")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "success"
    assert body["code"] == 200
    data = body["data"]
    assert data["repositories"] == []
    assert data["count"] == 0
    assert data["total"] == 0
    assert data["limit"] == 100
    assert data["offset"] == 0


async def test_list_repositories_seeded(client: AsyncClient, database: Sqlite) -> None:
    repo1 = Repository(name="alpha", full_name="org/alpha", default_branch="main")
    repo2 = Repository(name="beta", full_name="org/beta", default_branch="main")
    seed_repositories(database, repo1, repo2)

    response = await client.get("/repositories")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 2
    assert data["count"] == 2
    assert len(data["repositories"]) == 2
    names = {r["name"] for r in data["repositories"]}
    assert names == {"alpha", "beta"}


async def test_list_repositories_pagination(
    client: AsyncClient, database: Sqlite
) -> None:
    repos = [
        Repository(name=f"repo{i}", full_name=f"org/repo{i}", default_branch="main")
        for i in range(5)
    ]
    seed_repositories(database, *repos)

    response = await client.get("/repositories?limit=2&offset=1")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 5
    assert data["count"] == 2
    assert data["limit"] == 2
    assert data["offset"] == 1


async def test_get_repository(client: AsyncClient, database: Sqlite) -> None:
    repo = Repository(
        name="myrepo",
        full_name="org/myrepo",
        default_branch="main",
        github_repository_id=42,
        url="https://github.com/org/myrepo",
    )
    seed_repositories(database, repo)

    response = await client.get(f"/repositories/{repo.id}")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "success"
    r = body["data"]["repository"]
    assert r["id"] == repo.id
    assert r["name"] == "myrepo"
    assert r["full_name"] == "org/myrepo"
    assert r["github_repository_id"] == 42
    assert r["url"] == "https://github.com/org/myrepo"


async def test_get_repository_not_found(client: AsyncClient) -> None:
    response = await client.get("/repositories/nonexistent-id")
    assert response.status_code == 404
    body = response.json()
    assert body["status"] == "fail"
    assert body["code"] == 404
    assert "not found" in body["error"]["message"].lower()


async def test_datetime_serialized_with_offset(
    client: AsyncClient, database: Sqlite
) -> None:
    synced = datetime(2024, 6, 15, 12, 0, 0, tzinfo=UTC)
    repo = Repository(
        name="dated",
        full_name="org/dated",
        default_branch="main",
        last_synced_at=synced,
    )
    seed_repositories(database, repo)

    response = await client.get(f"/repositories/{repo.id}")
    assert response.status_code == 200
    r = response.json()["data"]["repository"]
    # Must include a UTC offset (+00:00 or Z), not be a naive ISO string
    assert r["last_synced_at"] is not None
    assert "+" in r["last_synced_at"] or r["last_synced_at"].endswith("Z")


async def test_sort_by_query_param_does_not_crash(
    client: AsyncClient, database: Sqlite
) -> None:
    seed_repositories(
        database,
        Repository(name="alpha", full_name="org/alpha", default_branch="main"),
    )
    response = await client.get("/repositories?sort_by=abc")
    assert response.status_code == 200
    assert response.json()["data"]["count"] == 1


async def test_has_operator_without_dot_returns_422(client: AsyncClient) -> None:
    response = await client.get("/repositories?name[has]=alpha")
    assert response.status_code == 422
    body = response.json()
    assert body["status"] == "fail"
    assert body["code"] == 422


async def test_datetime_iso_filter_and_invalid_datetime_returns_422(
    client: AsyncClient, database: Sqlite
) -> None:
    early = Repository(
        name="early",
        full_name="org/early",
        default_branch="main",
        last_synced_at=datetime(2025, 1, 1, 10, 0, 0, tzinfo=UTC),
    )
    late = Repository(
        name="late",
        full_name="org/late",
        default_branch="main",
        last_synced_at=datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC),
    )
    seed_repositories(database, early, late)

    iso_resp = await client.get("/repositories?last_synced_at[gt]=2026-01-01T00:00:00Z")
    assert iso_resp.status_code == 200
    names = [r["name"] for r in iso_resp.json()["data"]["repositories"]]
    assert names == ["late"]

    date_resp = await client.get("/repositories?last_synced_at[eq]=2026-06-15")
    assert date_resp.status_code == 200
    assert [r["name"] for r in date_resp.json()["data"]["repositories"]] == ["late"]

    range_resp = await client.get(
        "/repositories?last_synced_at[between]=2025-01-01T00:00:00Z,2025-12-31T23:59:59Z"
    )
    assert range_resp.status_code == 200
    assert [r["name"] for r in range_resp.json()["data"]["repositories"]] == ["early"]

    bad_resp = await client.get("/repositories?last_synced_at=not-a-date")
    assert bad_resp.status_code == 422
    assert bad_resp.json()["status"] == "fail"

    ilike_resp = await client.get("/repositories?last_synced_at[ilike]=%2026%")
    assert ilike_resp.status_code == 422
    assert ilike_resp.json()["status"] == "fail"
