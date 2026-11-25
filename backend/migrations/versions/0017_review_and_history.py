"""Freeze structured technical checks and preserve restarted workflow history."""

import sqlalchemy as sa
from alembic import op


revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("procurement_project", sa.Column("approval_route", sa.JSON(none_as_null=True)))
    op.create_table("approval_reviewer",
                    sa.Column("task_id", sa.Uuid(), sa.ForeignKey("approval_task.id"), primary_key=True),
                    sa.Column("principal", sa.String(80), primary_key=True),
                    sa.Column("step", sa.Integer(), nullable=False),
                    sa.Column("outcome", sa.String(16)), sa.Column("reason", sa.Text()),
                    sa.Column("decided_at", sa.DateTime(timezone=True)),
                    sa.CheckConstraint("step >= 1", name="ck_reviewer_step"),
                    sa.CheckConstraint("outcome IN ('APPROVE', 'REJECT', 'RETURN')", name="ck_reviewer_outcome"))
    op.create_index("ix_approval_reviewer_principal", "approval_reviewer", ["principal"])
    op.add_column("requirement_item", sa.Column("technical_criterion", sa.JSON(none_as_null=True)))
    op.add_column("rule_set_version", sa.Column("tie_breaker", sa.String(12), nullable=False, server_default="SHARED"))
    op.add_column("supplier_fulfillment", sa.Column("import_key", sa.String(64)))
    op.create_index("uq_fulfillment_import", "supplier_fulfillment", ["supplier_id", "import_key"], unique=True)
    op.create_table(
        "project_workflow_revision",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("procurement_project.id"), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("archived_by", sa.String(80), nullable=False),
        sa.Column("restart_stage", sa.String(12), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
    )
    op.create_index("ix_project_workflow_revision_project_id", "project_workflow_revision", ["project_id"])


def downgrade():
    op.drop_table("project_workflow_revision")
    op.drop_index("uq_fulfillment_import", table_name="supplier_fulfillment")
    op.drop_column("supplier_fulfillment", "import_key")
    op.drop_column("rule_set_version", "tie_breaker")
    op.drop_column("requirement_item", "technical_criterion")
    op.drop_table("approval_reviewer")
    op.drop_column("procurement_project", "approval_route")
