"""Keep draft edit revisions and the published version a draft was copied from."""

import sqlalchemy as sa
from alembic import op


revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("requirement_version", sa.Column("draft_revision", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("requirement_version", sa.Column("copied_from_version", sa.Integer()))


def downgrade():
    op.drop_column("requirement_version", "copied_from_version")
    op.drop_column("requirement_version", "draft_revision")
