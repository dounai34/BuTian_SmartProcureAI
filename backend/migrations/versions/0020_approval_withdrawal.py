"""Allow an approval to be closed by its original submitter."""

from alembic import op
import sqlalchemy as sa


revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

OLD_TASK = "status IN ('PENDING', 'APPROVED', 'REJECTED', 'RETURNED')"
OLD_DECISION = "outcome IN ('APPROVE', 'REJECT', 'RETURN')"


def replace_constraints(task, decision):
    for table, name, expression in (
        ("approval_task", "ck_approval_status", task),
        ("approval_decision", "ck_approval_outcome", decision),
    ):
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(name, type_="check")
            batch.create_check_constraint(name, expression)


def migrate_constraints(task, decision):
    if op.get_context().dialect.name == "sqlite":
        # Incoming foreign keys reference both tables rebuilt by batch mode.
        with op.get_context().autocommit_block():
            op.execute("PRAGMA foreign_keys=OFF")
            try:
                replace_constraints(task, decision)
            finally:
                op.execute("PRAGMA foreign_keys=ON")
    else:
        replace_constraints(task, decision)


def upgrade():
    migrate_constraints("status IN ('PENDING', 'APPROVED', 'REJECTED', 'RETURNED', 'WITHDRAWN')",
                        "outcome IN ('APPROVE', 'REJECT', 'RETURN', 'WITHDRAW')")


def downgrade():
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT 1 FROM approval_task WHERE status = 'WITHDRAWN' LIMIT 1")) is not None:
        raise RuntimeError("存在撤回记录，原版本无法保留该审批状态")
    migrate_constraints(OLD_TASK, OLD_DECISION)
