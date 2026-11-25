"""operation history and alert delivery"""

from alembic import op
import sqlalchemy as sa


revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('alert_delivery',
        sa.Column('code', sa.String(length=80), nullable=False),
        sa.Column('sent_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('code')
    )
    op.create_table('operation_sample',
        sa.Column('stage', sa.String(length=120), nullable=False),
        sa.Column('outcome', sa.String(length=24), nullable=False),
        sa.Column('duration_ms', sa.Integer(), nullable=False),
        sa.Column('task_id', sa.Uuid(), nullable=True),
        sa.Column('trace_id', sa.String(length=32), nullable=True),
        sa.Column('tokens', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_operation_sample_created_at'), 'operation_sample', ['created_at'], unique=False)
    op.create_index(op.f('ix_operation_sample_task_id'), 'operation_sample', ['task_id'], unique=False)
    op.create_index(op.f('ix_operation_sample_trace_id'), 'operation_sample', ['trace_id'], unique=False)
    op.add_column('task_outbox', sa.Column('trace_id', sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column('task_outbox', 'trace_id')
    op.drop_index(op.f('ix_operation_sample_trace_id'), table_name='operation_sample')
    op.drop_index(op.f('ix_operation_sample_task_id'), table_name='operation_sample')
    op.drop_index(op.f('ix_operation_sample_created_at'), table_name='operation_sample')
    op.drop_table('operation_sample')
    op.drop_table('alert_delivery')
