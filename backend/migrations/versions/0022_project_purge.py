"""Track durable permanent-deletion requests for recycled projects."""

from alembic import op
import sqlalchemy as sa


revision = "0022"
down_revision = "0021"


def upgrade():
    op.create_table(
        "project_purge",
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("procurement_project.id"), primary_key=True),
        sa.Column("requested_by", sa.String(80), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("automatic", sa.Boolean(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("resources", sa.JSON(), nullable=True),
    )
    op.create_index("ix_project_purge_next_run_at", "project_purge", ["next_run_at"])
    op.create_index("ix_procurement_project_trashed_at", "procurement_project", ["trashed_at"])


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT 1 FROM project_purge LIMIT 1")):
        raise RuntimeError("请等待彻底删除任务完成后再降级")
    op.drop_index("ix_procurement_project_trashed_at", table_name="procurement_project")
    op.drop_table("project_purge")
