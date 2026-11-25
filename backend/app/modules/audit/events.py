from datetime import datetime, timezone
from uuid import UUID

from app.modules.audit.models import ProcurementEvent
from app.modules.operations.telemetry import trace


def record_event(db, actor, action, resource, *, project_id=None, detail=None):
    db.add(ProcurementEvent(
        organization_id=actor.organization_id, project_id=project_id,
        actor=actor.name, action=action, resource_id=UUID(str(resource)), detail=detail or {},
        request_id=trace.get(), occurred_at=datetime.now(timezone.utc),
    ))
