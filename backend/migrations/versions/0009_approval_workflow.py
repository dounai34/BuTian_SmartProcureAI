"""Persist approval workflow delivery state."""

from alembic import op
import sqlalchemy as sa


revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("approval_task", sa.Column("workflow_status", sa.String(16), nullable=True))
    op.add_column("approval_task", sa.Column("workflow_retry_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_approval_task_workflow_status", "approval_task", ["workflow_status"])
    op.execute("UPDATE approval_task SET workflow_status = 'QUEUED' WHERE status = 'PENDING'")


def downgrade() -> None:
    op.drop_index("ix_approval_task_workflow_status", table_name="approval_task")
    op.drop_column("approval_task", "workflow_retry_at")
    op.drop_column("approval_task", "workflow_status")
