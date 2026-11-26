"""Persist permanent deletion requests for quotation attachments."""

from alembic import op
import sqlalchemy as sa


revision = "0023"
down_revision = "0022"


def upgrade():
    op.create_table(
        "attachment_purge",
        sa.Column("attachment_id", sa.Uuid(), sa.ForeignKey("quotation_attachment.id"), primary_key=True),
        sa.Column("requested_by", sa.String(80), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_attachment_purge_next_run_at", "attachment_purge", ["next_run_at"])


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT 1 FROM attachment_purge LIMIT 1")):
        raise RuntimeError("请等待附件清理完成后再降级")
    op.drop_table("attachment_purge")
