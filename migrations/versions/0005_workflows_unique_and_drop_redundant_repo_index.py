"""add unique constraint on workflows and drop redundant repository index

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-09 00:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("workflows") as batch_op:
        batch_op.create_unique_constraint(
            "uq_workflows_repo_github_id",
            ["repo_id", "github_workflow_id"],
        )
    op.drop_index(
        "ix_repositories_github_repository_id",
        table_name="repositories",
    )


def downgrade() -> None:
    op.create_index(
        "ix_repositories_github_repository_id",
        "repositories",
        ["github_repository_id"],
        unique=False,
    )
    with op.batch_alter_table("workflows") as batch_op:
        batch_op.drop_constraint("uq_workflows_repo_github_id", type_="unique")
