"""Add purchase workflow, gap tasks, and fulfillment originals."""

import sqlalchemy as sa
from alembic import op


revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "gap_task",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("procurement_project.id"), nullable=False),
        sa.Column("gap_key", sa.String(64), nullable=False),
        sa.Column("gap", sa.JSON(), nullable=False),
        sa.Column("assignee", sa.String(80), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("history", sa.JSON(), nullable=False),
        sa.UniqueConstraint("project_id", "gap_key", name="uq_project_gap_task"),
    )
    op.create_index("ix_gap_task_project_id", "gap_task", ["project_id"])
    op.create_table(
        "project_workflow",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("procurement_project.id"), nullable=False, unique=True),
        sa.Column("operator", sa.String(80), nullable=False),
        sa.Column("stage", sa.String(24), nullable=False),
        sa.Column("note", sa.String(300), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("evaluation_run_id", sa.Uuid(), sa.ForeignKey("evaluation_run.id")),
        sa.Column("risk_run_id", sa.Uuid(), sa.ForeignKey("risk_review_run.id")),
        sa.Column("approval_task_id", sa.Uuid(), sa.ForeignKey("approval_task.id")),
        sa.Column("next_run_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_project_workflow_next_run_at", "project_workflow", ["next_run_at"])
    op.add_column("supplier_fulfillment", sa.Column("document_key", sa.String(180)))
    op.add_column("supplier_fulfillment", sa.Column("document_sha256", sa.String(64)))
    op.add_column("supplier_fulfillment", sa.Column("document_filename", sa.String(180)))


def downgrade():
    op.drop_column("supplier_fulfillment", "document_filename")
    op.drop_column("supplier_fulfillment", "document_sha256")
    op.drop_column("supplier_fulfillment", "document_key")
    op.drop_table("project_workflow")
    op.drop_table("gap_task")
