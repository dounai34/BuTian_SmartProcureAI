"""approval reports and audit"""

from alembic import op
import sqlalchemy as sa


revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('approval_task',
        sa.Column('project_id', sa.Uuid(), nullable=False),
        sa.Column('evaluation_run_id', sa.Uuid(), nullable=False),
        sa.Column('risk_run_id', sa.Uuid(), nullable=False),
        sa.Column('quotation_version_id', sa.Uuid(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('submitted_by', sa.String(length=80), nullable=False),
        sa.Column('approver', sa.String(length=80), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('snapshot_hash', sa.String(length=64), nullable=False),
        sa.Column('snapshot', sa.JSON(), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.CheckConstraint("status IN ('PENDING', 'APPROVED', 'REJECTED', 'RETURNED')", name='ck_approval_status'),
        sa.ForeignKeyConstraint(['evaluation_run_id'], ['evaluation_run.id']),
        sa.ForeignKeyConstraint(['project_id'], ['procurement_project.id']),
        sa.ForeignKeyConstraint(['quotation_version_id'], ['quotation_version.id']),
        sa.ForeignKeyConstraint(['risk_run_id'], ['risk_review_run.id']),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_approval_task_approver'), 'approval_task', ['approver'], unique=False)
    op.create_index(op.f('ix_approval_task_project_id'), 'approval_task', ['project_id'], unique=False)
    op.create_index('uq_project_pending_approval', 'approval_task', ['project_id'], unique=True, postgresql_where=sa.text("status = 'PENDING'"), sqlite_where=sa.text("status = 'PENDING'"))
    op.create_table('approval_decision',
        sa.Column('task_id', sa.Uuid(), nullable=False),
        sa.Column('outcome', sa.String(length=16), nullable=False),
        sa.Column('actor', sa.String(length=80), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("outcome IN ('APPROVE', 'REJECT', 'RETURN')", name='ck_approval_outcome'),
        sa.ForeignKeyConstraint(['task_id'], ['approval_task.id']),
        sa.PrimaryKeyConstraint('task_id')
    )
    op.create_table('audit_event',
        sa.Column('project_id', sa.Uuid(), nullable=False),
        sa.Column('task_id', sa.Uuid(), nullable=False),
        sa.Column('actor', sa.String(length=80), nullable=False),
        sa.Column('action', sa.String(length=32), nullable=False),
        sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('detail', sa.JSON(), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['procurement_project.id']),
        sa.ForeignKeyConstraint(['task_id'], ['approval_task.id']),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_audit_event_task_id'), 'audit_event', ['task_id'], unique=False)
    op.create_index('ix_audit_project_timeline', 'audit_event', ['project_id', 'occurred_at', 'id'], unique=False)
    op.create_table('procurement_report',
        sa.Column('task_id', sa.Uuid(), nullable=False),
        sa.Column('template_version', sa.String(length=16), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(['task_id'], ['approval_decision.task_id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('task_id')
    )


def downgrade() -> None:
    op.drop_table('procurement_report')
    op.drop_index('ix_audit_project_timeline', table_name='audit_event')
    op.drop_index(op.f('ix_audit_event_task_id'), table_name='audit_event')
    op.drop_table('audit_event')
    op.drop_table('approval_decision')
    op.drop_index('uq_project_pending_approval', table_name='approval_task', postgresql_where=sa.text("status = 'PENDING'"), sqlite_where=sa.text("status = 'PENDING'"))
    op.drop_index(op.f('ix_approval_task_project_id'), table_name='approval_task')
    op.drop_index(op.f('ix_approval_task_approver'), table_name='approval_task')
    op.drop_table('approval_task')
