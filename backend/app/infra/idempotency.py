from datetime import datetime, timezone
from hashlib import sha256
import json

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.modules.operations.models import IdempotentWrite


def once(db, actor, request, payload, work):
    key = request.headers.get("Idempotency-Key")
    if key is None:
        return work(db)
    if not key or len(key) > 128 or not key.isascii() or not all(char.isalnum() or char in "._-" for char in key):
        raise HTTPException(422, "Idempotency-Key 须为 1–128 位 ASCII 字母、数字、点、横线或下划线")
    scope = f"{request.method} {request.url.path}"
    fingerprint = sha256(json.dumps(jsonable_encoder(payload), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    identifier = (actor.organization_id, actor.name, scope, key)
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    inserted_key = db.scalar(insert(IdempotentWrite).values(
        organization_id=identifier[0], principal=identifier[1], operation=identifier[2], key=identifier[3],
        fingerprint=fingerprint, created_at=datetime.now(timezone.utc),
    ).on_conflict_do_nothing().returning(IdempotentWrite.key))
    row = db.get(IdempotentWrite, identifier)
    if row.fingerprint != fingerprint:
        raise HTTPException(409, "同一幂等键已用于不同请求内容")
    if inserted_key is None:
        return row.result
    # The inner service may commit or refresh. The outer transaction owns durability.
    with Session(bind=db.connection(), join_transaction_mode="rollback_only", expire_on_commit=False) as business:
        result = jsonable_encoder(work(business))
    row.result = result
    db.commit()
    return result
