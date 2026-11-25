"""accounts project access and task outbox"""

from alembic import op
import sqlalchemy as sa


revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('account',
        sa.Column('name', sa.String(length=80), nullable=False),
        sa.Column('display_name', sa.String(length=100), nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('buyer', 'requester', 'approver', 'auditor')", name='ck_account_role'),
        sa.PrimaryKeyConstraint('name'),
        sa.UniqueConstraint('token_hash')
    )
    op.create_table('task_outbox',
        sa.Column('queue', sa.String(length=16), nullable=False),
        sa.Column('kind', sa.String(length=24), nullable=False),
        sa.Column('task_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('dispatched_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_task_outbox_pending', 'task_outbox', ['queue', 'created_at'], unique=False, postgresql_where=sa.text('dispatched_at IS NULL'), sqlite_where=sa.text('dispatched_at IS NULL'))
    op.create_table('worker_heartbeat',
        sa.Column('queue', sa.String(length=16), nullable=False),
        sa.Column('seen_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('transport', sa.String(length=16), nullable=False),
        sa.PrimaryKeyConstraint('queue')
    )
    op.add_column('procurement_project', sa.Column('approver_principal', sa.String(length=80), nullable=True))


def downgrade() -> None:
    op.drop_column('procurement_project', 'approver_principal')
    op.drop_table('worker_heartbeat')
    op.drop_index('ix_task_outbox_pending', table_name='task_outbox', postgresql_where=sa.text('dispatched_at IS NULL'), sqlite_where=sa.text('dispatched_at IS NULL'))
    op.drop_table('task_outbox')
    op.drop_table('account')
