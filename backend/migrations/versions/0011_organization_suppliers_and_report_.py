"""organization suppliers and report objects"""

from alembic import op
import sqlalchemy as sa


revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('organization',
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name')
    )
    op.execute("INSERT INTO organization (id, name) VALUES ('00000000000000000000000000000001', '默认组织')")
    op.create_table('supplier',
        sa.Column('organization_id', sa.Uuid(), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('credit_code', sa.String(length=18), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(['organization_id'], ['organization.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('organization_id', 'credit_code', name='uq_supplier_organization_credit')
    )
    op.create_index(op.f('ix_supplier_organization_id'), 'supplier', ['organization_id'], unique=False)
    op.create_table('supplier_qualification',
        sa.Column('supplier_id', sa.Uuid(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('certificate_number', sa.String(length=80), nullable=False),
        sa.Column('issuer', sa.String(length=120), nullable=False),
        sa.Column('valid_from', sa.Date(), nullable=False),
        sa.Column('valid_until', sa.Date(), nullable=True),
        sa.Column('source', sa.String(length=300), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(['supplier_id'], ['supplier.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('supplier_id', 'name', 'certificate_number', name='uq_supplier_certificate')
    )
    op.create_index(op.f('ix_supplier_qualification_supplier_id'), 'supplier_qualification', ['supplier_id'], unique=False)
    op.add_column('account', sa.Column('organization_id', sa.Uuid(), server_default=sa.text("'00000000000000000000000000000001'"), nullable=False))
    op.add_column('procurement_project', sa.Column('organization_id', sa.Uuid(), server_default=sa.text("'00000000000000000000000000000001'"), nullable=False))
    op.create_index(op.f('ix_procurement_project_organization_id'), 'procurement_project', ['organization_id'], unique=False)
    op.add_column('procurement_report', sa.Column('object_key', sa.String(length=160), nullable=True))
    op.add_column('project_member', sa.Column('role', sa.String(length=16), nullable=True))
    op.add_column('quotation', sa.Column('supplier_id', sa.Uuid(), nullable=True))
    op.create_index(op.f('ix_quotation_supplier_id'), 'quotation', ['supplier_id'], unique=False)
    op.create_index('uq_quotation_project_supplier', 'quotation', ['project_id', 'supplier_id'], unique=True)


def downgrade() -> None:
    op.drop_index('uq_quotation_project_supplier', table_name='quotation')
    op.drop_index(op.f('ix_quotation_supplier_id'), table_name='quotation')
    op.drop_column('quotation', 'supplier_id')
    op.drop_column('project_member', 'role')
    op.drop_column('procurement_report', 'object_key')
    op.drop_index(op.f('ix_procurement_project_organization_id'), table_name='procurement_project')
    op.drop_column('procurement_project', 'organization_id')
    op.drop_column('account', 'organization_id')
    op.drop_index(op.f('ix_supplier_qualification_supplier_id'), table_name='supplier_qualification')
    op.drop_table('supplier_qualification')
    op.drop_index(op.f('ix_supplier_organization_id'), table_name='supplier')
    op.drop_table('supplier')
    op.drop_table('organization')
