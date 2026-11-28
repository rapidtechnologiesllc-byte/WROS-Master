"""Mail domains shared by every check that asks "whose address is this?".

GENERIC_DOMAINS: public mail providers; an address there never identifies a company (a vendor, a client).
own_domains: our own domains (the tenant's users and the HRMS mailbox); an address there is never a client contact.
"""
from typing import Optional, Set

from sqlalchemy import func
from sqlalchemy.orm import Session

GENERIC_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "ymail.com", "outlook.com", "hotmail.com", "live.com",
    "msn.com", "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com", "zoho.com", "gmx.com", "mail.com",
    "rediffmail.com", "yandex.com",
})


def domain_of(address: Optional[str]) -> str:
    address = (address or "").strip().lower()
    return address.rsplit("@", 1)[1].strip(">").strip() if "@" in address else ""


def own_domains(db: Session, tenant_id: Optional[int] = None) -> Set[str]:
    """Domains our own people mail from: the HRMS mailbox's, OWN_MAIL_DOMAINS (comma-separated, optional), and the
    domains of users who are employees (a client interviewer can be a user, never an employee). Public providers
    excluded. Cached per session."""
    cache = db.info.setdefault("_own_mail_domains", {})
    if tenant_id in cache:
        return cache[tenant_id]
    import os

    from app.core.config import settings
    from app.models.employee import Employee
    from app.models.user import Users

    query = (db.query(func.lower(func.split_part(Users.UserEmail, "@", 2)))
             .join(Employee, Employee.wros_user_id == Users.UserID).filter(Users.UserEmail.like("%@%")))
    if tenant_id is not None:
        query = query.filter(Users.tenant_id == tenant_id)
    domains = {row[0] for row in query.distinct() if row[0]}
    domains.add(domain_of(settings.THUNDER_MAILBOX))
    domains |= {d.strip().lower() for d in os.getenv("OWN_MAIL_DOMAINS", "").split(",") if d.strip()}
    cache[tenant_id] = {d for d in domains if d and d not in GENERIC_DOMAINS}
    return cache[tenant_id]
