"""Store requirement imports, constraints, and supplier fulfillment records."""

import sqlalchemy as sa
from alembic import op


revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "requirement_import",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("procurement_project.id"), nullable=False),
        sa.Column("filename", sa.String(180), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("object_key", sa.String(180), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(80), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("provider_id", sa.String(120)),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.String(240)),
        sa.Column("excerpts", sa.JSON()),
        sa.UniqueConstraint("project_id", "sha256", name="uq_requirement_import_content"),
    )
    op.create_index("ix_requirement_import_project_id", "requirement_import", ["project_id"])
    op.create_index("ix_requirement_import_status", "requirement_import", ["status"])
    op.create_table(
        "supplier_fulfillment",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("supplier_id", sa.Uuid(), sa.ForeignKey("supplier.id"), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("occurred_on", sa.Date(), nullable=False),
        sa.Column("reference", sa.String(120), nullable=False),
        sa.Column("source", sa.String(300), nullable=False),
        sa.Column("notes", sa.String(500), nullable=False),
        sa.Column("recorded_by", sa.String(80), nullable=False),
    )
    op.create_index("ix_supplier_fulfillment_supplier_id", "supplier_fulfillment", ["supplier_id"])
    op.add_column("requirement_version", sa.Column("constraints", sa.JSON(), nullable=True))
    op.add_column("requirement_version", sa.Column("due_date_source", sa.JSON(), nullable=True))
    op.add_column("requirement_item", sa.Column("source_refs", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("requirement_item", "source_refs")
    op.drop_column("requirement_version", "due_date_source")
    op.drop_column("requirement_version", "constraints")
    op.drop_table("supplier_fulfillment")
    op.drop_table("requirement_import")
