from __future__ import annotations

from typing import Any, Protocol


class GitHubSync(Protocol):
    """Protocol for fetching organization repositories and workflows from GitHub."""

    @property
    def org(self) -> str: ...

    async def list_org_repositories(self) -> list[dict[str, Any]]: ...

    async def list_repo_workflows(
        self, owner: str, repo: str
    ) -> list[dict[str, Any]]: ...

    async def get_workflow_file(
        self, owner: str, repo: str, path: str
    ) -> tuple[str | None, str | None]: ...
