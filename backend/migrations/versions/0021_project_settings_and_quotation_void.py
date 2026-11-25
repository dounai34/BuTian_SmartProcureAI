"""Add project settings revisions and quotation void metadata."""

from alembic import op
import sqlalchemy as sa


revision = "0021"
down_revision = "0020"


def upgrade():
    op.add_column("procurement_project", sa.Column("settings_revision", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("procurement_project", sa.Column("category_revision", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("quotation", sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("quotation", sa.Column("voided_by", sa.String(80), nullable=True))
    op.add_column("quotation", sa.Column("void_reason", sa.String(1000), nullable=True))


def downgrade():
    connection = op.get_bind()
    if (connection.scalar(sa.text("SELECT 1 FROM quotation WHERE voided_at IS NOT NULL LIMIT 1"))
            or connection.scalar(sa.text("SELECT 1 FROM procurement_project WHERE settings_revision > 1 LIMIT 1"))):
        raise RuntimeError("存在报价作废或项目资料变更，请从升级前的备份恢复")
    for column in ("void_reason", "voided_by", "voided_at"):
        op.drop_column("quotation", column)
    for column in ("category_revision", "settings_revision"):
        op.drop_column("procurement_project", column)
