"""qualification rule sets org policies and procurement events"""

from alembic import op
import sqlalchemy as sa


revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('procurement_event',
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('project_id', sa.Uuid(), nullable=True),
    sa.Column('actor', sa.String(length=80), nullable=False),
    sa.Column('action', sa.String(length=40), nullable=False),
    sa.Column('resource_id', sa.Uuid(), nullable=False),
    sa.Column('request_id', sa.String(length=32), nullable=True),
    sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('detail', sa.JSON(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['organization_id'], ['organization.id'], ),
    sa.ForeignKeyConstraint(['project_id'], ['procurement_project.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_procurement_event_org_time', 'procurement_event', ['organization_id', 'occurred_at'], unique=False)
    op.create_index('ix_procurement_event_project_time', 'procurement_event', ['project_id', 'occurred_at'], unique=False)
    op.create_table('rule_set_version',
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('code', sa.String(length=40), nullable=False),
    sa.Column('name', sa.String(length=100), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('category', sa.String(length=80), nullable=True),
    sa.Column('weights', sa.JSON(), nullable=False),
    sa.Column('tax_included', sa.Boolean(), nullable=False),
    sa.Column('required_qualifications', sa.JSON(), nullable=False),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('published_by', sa.String(length=80), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['organization_id'], ['organization.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'code', 'version', name='uq_rule_set_revision')
    )
    op.create_index(op.f('ix_rule_set_version_organization_id'), 'rule_set_version', ['organization_id'], unique=False)
    op.add_column('policy_clause', sa.Column('required', sa.Boolean(), server_default=sa.true(), nullable=False))
    change_policy_scope(allow_organization=True)


def downgrade() -> None:
    change_policy_scope(allow_organization=False)
    op.drop_column('policy_clause', 'required')
    op.drop_index(op.f('ix_rule_set_version_organization_id'), table_name='rule_set_version')
    op.drop_table('rule_set_version')
    op.drop_index('ix_procurement_event_project_time', table_name='procurement_event')
    op.drop_index('ix_procurement_event_org_time', table_name='procurement_event')
    op.drop_table('procurement_event')



def change_policy_scope(*, allow_organization):
    def change():
        with op.batch_alter_table("policy_version") as batch:
            if allow_organization:
                batch.add_column(sa.Column("organization_id", sa.Uuid(), nullable=True))
                batch.add_column(sa.Column("category", sa.String(80), nullable=True))
                batch.alter_column("project_id", existing_type=sa.Uuid(), nullable=True)
                batch.create_foreign_key("fk_policy_organization", "organization", ["organization_id"], ["id"])
                batch.create_index("uq_org_policy_revision", ["organization_id", "code", "version"], unique=True)
            else:
                batch.drop_index("uq_org_policy_revision")
                batch.drop_constraint("fk_policy_organization", type_="foreignkey")
                batch.drop_column("category")
                batch.drop_column("organization_id")
                batch.alter_column("project_id", existing_type=sa.Uuid(), nullable=False)

    ctx = op.get_context()
    if ctx.dialect.name == "sqlite":
        # Existing policy clauses reference the table being rebuilt.
        with ctx.autocommit_block():
            op.execute("PRAGMA foreign_keys=OFF")
            try:
                change()
            finally:
                op.execute("PRAGMA foreign_keys=ON")
    else:
        change()
