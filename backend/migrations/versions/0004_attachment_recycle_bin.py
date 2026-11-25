"""Support recoverable removal of quotation attachments."""

from alembic import op
import sqlalchemy as sa


revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("quotation_attachment", sa.Column("trashed_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("quotation_attachment", "trashed_at")
