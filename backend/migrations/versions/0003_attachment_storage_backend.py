"""Track the storage backend for quotation originals."""

from alembic import op
import sqlalchemy as sa


revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "quotation_attachment",
        sa.Column("storage_backend", sa.String(length=16), nullable=False, server_default="legacy"),
    )


def downgrade() -> None:
    op.drop_column("quotation_attachment", "storage_backend")
