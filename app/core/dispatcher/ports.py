from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class WorkflowDispatchResult:
    """Outcome of a workflow_dispatch request."""

    status_code: int
    body: str
    run_url: str | None = None


class WorkflowDispatcher(Protocol):
    """Protocol for dispatching GitHub Actions workflow_dispatch events."""

    async def dispatch_workflow(
        self,
        owner: str,
        repo: str,
        workflow_id: int | str,
        ref: str,
        inputs: dict[str, Any] | None = None,
    ) -> WorkflowDispatchResult: ...
