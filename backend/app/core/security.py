from dataclasses import dataclass
from hashlib import sha256
from secrets import compare_digest
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app.infra.database import DB
from app.modules.accounts.models import Account
from app.modules.accounts.organizations import DEFAULT_ORGANIZATION


@dataclass(frozen=True)
class Actor:
    name: str
    role: str
    organization_id: UUID = DEFAULT_ORGANIZATION


bearer = HTTPBearer(auto_error=False)


def identify(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    db: DB,
) -> Actor:
    settings = request.app.state.settings
    if credentials:
        token = credentials.credentials.encode()
        if settings.buyer_key and compare_digest(token, settings.buyer_key.encode()):
            return Actor("buyer-demo", "buyer")
        if settings.requester_key and compare_digest(token, settings.requester_key.encode()):
            return Actor("requester-demo", "requester")
        if settings.approver_key and compare_digest(token, settings.approver_key.encode()):
            return Actor("approver-demo", "approver")
        if settings.admin_key and compare_digest(token, settings.admin_key.encode()):
            return Actor("system-admin", "admin")
        if credentials.credentials.startswith("sp_") and len(token) == 46:
            account = db.scalar(select(Account).where(Account.token_hash == sha256(token).hexdigest(), Account.enabled.is_(True)))
            if account is not None:
                return Actor(account.name, account.role, account.organization_id)
    raise HTTPException(401, "请输入有效的访问密钥", headers={"WWW-Authenticate": "Bearer"})


User = Annotated[Actor, Depends(identify)]


def require_buyer(actor: User) -> Actor:
    if actor.role != "buyer":
        raise HTTPException(403, "此操作需要采购人员权限")
    return actor


Buyer = Annotated[Actor, Depends(require_buyer)]


def require_approver(actor: User) -> Actor:
    if actor.role != "approver":
        raise HTTPException(403, "此操作需要审批人员权限")
    return actor


Approver = Annotated[Actor, Depends(require_approver)]


def require_admin(actor: User) -> Actor:
    if actor.role != "admin":
        raise HTTPException(403, "此操作需要管理员权限")
    return actor


Admin = Annotated[Actor, Depends(require_admin)]
