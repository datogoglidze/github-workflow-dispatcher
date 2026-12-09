from __future__ import annotations

import contextlib
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request

from app.core.errors import DoesNotExistError
from app.infra.fastapi.dependencies import (
    DispatcherServiceDependency,
    RepositoriesServiceDependency,
    SyncServiceDependency,
    WorkflowsServiceDependency,
)
from app.infra.fastapi.logs.mappers import map_dispatch_log
from app.infra.fastapi.logs.schemas import DispatchLogEnvelope
from app.infra.fastapi.query import parse_query_filters
from app.infra.fastapi.repositories.mappers import map_repository
from app.infra.fastapi.response import ResourceFound, Response
from app.infra.fastapi.workflows.schemas import (
    SyncResponse,
    TriggerWorkflowRequest,
    WorkflowEnvelope,
    WorkflowResponse,
    WorkflowsResponse,
)

router = APIRouter(tags=["workflows"])


@router.post("/repositories/sync", response_model=Response[SyncResponse])
async def sync_repositories(
    sync_service: SyncServiceDependency,
) -> ResourceFound:
    result = await sync_service.sync_all()
    return ResourceFound(
        repositories_synced=result.repositories_synced,
        workflows_synced=result.workflows_synced,
        workflows_marked_deleted=result.workflows_marked_deleted,
    )


def _build_workflow_response(
    workflow: Any, repo_map: dict[str, Any]
) -> WorkflowResponse:
    repo = repo_map.get(workflow.repo_id)
    return WorkflowResponse(
        id=workflow.id,
        repo_id=workflow.repo_id,
        github_workflow_id=workflow.github_workflow_id,
        name=workflow.name,
        path=workflow.path,
        state=workflow.state,
        is_dispatchable=workflow.is_dispatchable,
        sha=workflow.sha,
        url=workflow.url,
        repository=map_repository(repo) if repo is not None else None,
    )


@router.get("/workflows", response_model=Response[WorkflowsResponse])
async def list_workflows(
    request: Request,
    workflows_service: WorkflowsServiceDependency,
    repositories_service: RepositoriesServiceDependency,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ResourceFound:
    parsed = parse_query_filters(request.query_params)
    sort_by = parsed.pop("sort_by", None)
    parsed.pop("limit", None)
    parsed.pop("offset", None)

    workflows = workflows_service.read_many(
        limit=limit, offset=offset, sort_by=sort_by, **parsed
    )
    total = workflows_service.count(**parsed)

    # Batch-load only the repositories referenced by this page
    repo_ids = {w.repo_id for w in workflows}
    repos = (
        repositories_service.read_many(limit=None, id__in=list(repo_ids))
        if repo_ids
        else []
    )
    repo_map = {r.id: r for r in repos}

    return ResourceFound(
        workflows=[_build_workflow_response(w, repo_map) for w in workflows],
        count=len(workflows),
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/workflows/{workflow_id}", response_model=Response[WorkflowEnvelope])
async def get_workflow(
    workflow_id: str,
    workflows_service: WorkflowsServiceDependency,
    repositories_service: RepositoriesServiceDependency,
) -> ResourceFound:
    workflow = workflows_service.read_one(workflow_id)
    repo = None
    with contextlib.suppress(DoesNotExistError):
        repo = repositories_service.read_one(workflow.repo_id)
    repo_map = {repo.id: repo} if repo else {}
    return ResourceFound(workflow=_build_workflow_response(workflow, repo_map))


@router.post(
    "/workflows/{workflow_id}/trigger",
    response_model=Response[DispatchLogEnvelope],
)
async def trigger_workflow(
    workflow_id: str,
    dispatcher: DispatcherServiceDependency,
    body: TriggerWorkflowRequest | None = None,
) -> ResourceFound:
    ref = body.ref if body is not None else None
    inputs = body.inputs if body is not None else None
    log = await dispatcher.trigger_workflow(workflow_id, ref=ref, inputs=inputs)
    return ResourceFound(log=map_dispatch_log(log))
