"""Classify quotation and contract materials without reclassifying archived files."""
import sqlalchemy as sa
from alembic import op


revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("quotation_attachment", sa.Column("purpose", sa.String(12)))


def downgrade():
    op.drop_column("quotation_attachment", "purpose")
