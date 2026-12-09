from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.infra.fastapi.dependencies import (
    RepositoriesServiceDependency,
    SyncServiceDependency,
)
from app.infra.fastapi.query import parse_query_filters
from app.infra.fastapi.repositories.mappers import map_repository
from app.infra.fastapi.repositories.schemas import (
    RepositoriesResponse,
    RepositoryEnvelope,
    SyncResponse,
)
from app.infra.fastapi.response import ResourceFound, Response

router = APIRouter(prefix="/repositories", tags=["repositories"])


@router.get("", response_model=Response[RepositoriesResponse])
async def list_repositories(
    request: Request,
    service: RepositoriesServiceDependency,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ResourceFound:
    parsed = parse_query_filters(request.query_params)
    sort_by = parsed.pop("sort_by", None)
    parsed.pop("limit", None)
    parsed.pop("offset", None)
    repositories = service.read_many(
        limit=limit, offset=offset, sort_by=sort_by, **parsed
    )
    total = service.count(**parsed)
    return ResourceFound(
        repositories=[map_repository(r) for r in repositories],
        count=len(repositories),
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/sync", response_model=Response[SyncResponse])
async def sync_repositories(
    sync_service: SyncServiceDependency,
) -> ResourceFound:
    result = await sync_service.sync_all()
    return ResourceFound(
        repositories_synced=result.repositories_synced,
        workflows_synced=result.workflows_synced,
        workflows_marked_deleted=result.workflows_marked_deleted,
    )


@router.get("/{repo_id}", response_model=Response[RepositoryEnvelope])
async def get_repository(
    repo_id: str,
    service: RepositoriesServiceDependency,
) -> ResourceFound:
    repository = service.read_one(repo_id)
    return ResourceFound(repository=map_repository(repository))
