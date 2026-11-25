from alembic import context

from app.common.models import Base
from app.core.config import Settings
from app.infra.database import make_engine
from app.modules.accounts import models as accounts_models
from app.modules.procurement import supplier_models, workflow_models
from app.modules.operations import models as operations_models
from app.modules.approval import models as approval_models
from app.modules.audit import models as audit_models
from app.modules.compliance import import_models, models as compliance_models
from app.modules.documents import models as document_models
from app.modules.evaluation import models as evaluation_models
from app.modules.procurement import models as procurement_models


checkpoint_tables = {"checkpoint_migrations", "checkpoints", "checkpoint_blobs", "checkpoint_writes"}


def include_name(name, kind, parent_names):
    return kind != "table" or name not in checkpoint_tables


def migrate(connection):
    context.configure(connection=connection, target_metadata=Base.metadata, include_name=include_name,
                      version_table_schema=context.config.attributes.get("version_table_schema"))
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    url = Settings.from_environment().database_url
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    configured = context.config.attributes.get("connection")
    if configured is not None:
        migrate(configured)
    else:
        engine = make_engine(Settings.from_environment().database_url)
        with engine.connect() as connection:
            migrate(connection)
        engine.dispose()
