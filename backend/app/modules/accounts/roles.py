from app.modules.accounts.organizations import DEFAULT_ORGANIZATION
from app.modules.accounts.models import Account


DEMO_NAMES = {"buyer": "buyer-demo", "requester": "requester-demo", "approver": "approver-demo"}


def active_role(session, settings, name, *, lock=False, organization_id=DEFAULT_ORGANIZATION):
    for role, principal in DEMO_NAMES.items():
        if principal == name:
            return role if organization_id == DEFAULT_ORGANIZATION and getattr(settings, role + "_key") else None
    account = session.get(Account, name, with_for_update=lock)
    return account.role if account and account.enabled and account.organization_id == organization_id else None
