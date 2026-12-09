from __future__ import annotations

from fastapi import APIRouter

from app.infra.fastapi.response import ResourceFound, Response
from app.infra.fastapi.root.schemas import RootResponse

router = APIRouter(tags=["root"])


@router.get("/", response_model=Response[RootResponse])
async def root() -> ResourceFound:
    return ResourceFound(
        message="Hello, World!",
        service="github-workflow-dispatcher",
        version="0.1.0",
        docs="/docs",
    )
