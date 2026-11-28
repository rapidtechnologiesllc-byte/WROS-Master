"""Client contact confidentiality, step 1: who may see a client's contacts (docs/CLIENT_CONTACT_CONFIDENTIALITY_DESIGN.md).

CEO 2026-11-27/28: a client's contact details are visible only to its account manager, its client owner, a Partner of
the client's business unit, and the CEO. Everyone else sees a contact's name, title and role type; the email is masked
(j***@acme.com), phone and LinkedIn are hidden. Authority comes from the role template (authority.is_ceo / is_partner)
and business_units.partner_user_id, never a role name. Org-wide visibility (is_org_level) does not grant it.

Every surface that shows a contact address goes through present_contact / present_address; a request-scoped cache
(per session and user) keeps a list of hundreds of rows from re-checking the same client.
"""
import logging
import re
from typing import Any, Dict, Iterable, Optional

from sqlalchemy.orm import Session

from app.models.client import Client, ClientContact
from app.models.user import Users

logger = logging.getLogger(__name__)

HIDDEN = None  # phone, LinkedIn: not shown at all to someone not privileged
_EMAIL = re.compile(r"^\s*([^@\s]+)@([^@\s]+)\s*$")
_CACHE_KEY = "_client_contact_privilege"


def mask_email(address: Optional[str]) -> Optional[str]:
    """j***@acme.com; an empty value stays empty; something that is not an address is hidden entirely."""
    if not address:
        return address
    match = _EMAIL.match(address)
    if match is None:
        return "***"
    local, domain = match.groups()
    return f"{local[0]}***@{domain}"


def _cache(db: Session) -> Dict:
    return db.info.setdefault(_CACHE_KEY, {})


def _legacy_account_manager(db: Session, client: Client) -> Optional[str]:
    """The account manager recorded the old way (an employee), as a user id."""
    if not client.account_manager_employee_id:
        return None
    from app.models.employee import Employee

    row = db.query(Employee.wros_user_id).filter(Employee.id == client.account_manager_employee_id).first()
    return row[0] if row else None


def viewer(db: Session) -> Optional[Users]:
    """The signed-in staff member this request answers (set by the auth dependency); None outside a request."""
    return db.info.get("viewer")


_VIEWER = object()  # "the request's viewer": serializers that don't receive the user pass nothing


def privileged(db: Session, user: Any, client: Optional[Client]) -> bool:
    """True when the user may see this client's contacts and write to them without approval. With no user (a job,
    no signed-in staff member) it is False: fail closed."""
    if user is _VIEWER:
        user = viewer(db)
    if user is None or client is None or not isinstance(user, Users):
        return False
    key = (user.UserID, client.id)
    cache = _cache(db)
    if key in cache:
        return cache[key]
    from app.core import authority

    allowed = (
        user.UserID in (client.account_manager_user_id, client.client_owner_user_id)
        or authority.is_ceo(db, user)
        or user.UserID == _legacy_account_manager(db, client)
    )
    if not allowed and client.business_unit_id and authority.is_partner(db, user):
        from app.services.bu_leadership import partnered_business_units

        allowed = client.business_unit_id in {bu.id for bu in partnered_business_units(db, user.UserID, client.tenant_id)}
    cache[key] = bool(allowed)
    return cache[key]


def client_of(db: Session, client_id: Optional[str]) -> Optional[Client]:
    return db.get(Client, client_id) if client_id else None


def present_contact(db: Session, user: Optional[Users], contact: ClientContact,
                    client: Optional[Client] = None) -> Dict[str, Any]:
    """A contact as this user may see it."""
    client = client or client_of(db, contact.client_id)
    full = privileged(db, user, client)
    return {
        "id": contact.id,
        "client_id": contact.client_id,
        "name": contact.name,
        "title": contact.title,
        "email": contact.email if full else mask_email(contact.email),
        "phone": contact.phone if full else HIDDEN,
        "role_type": contact.role_type,
        "is_primary": contact.is_primary,
        "linkedin_url": contact.linkedin_url if full else HIDDEN,
        "is_active": contact.is_active,
        "created_at": contact.created_at,
        "details_visible": full,
    }


def present_address(db: Session, user: Any, address: Optional[str],
                    client: Optional[Client]) -> Optional[str]:
    """A client-side address (an approver, an invoicing contact, a delivery address) as this user may see it."""
    if not address:
        return address
    return address if privileged(db, user, client) else mask_email(address)


def present_addresses(db: Session, user: Any, addresses: Iterable[str], client: Optional[Client]) -> list:
    return [present_address(db, user, a, client) for a in addresses or []]


def for_viewer(db: Session, address: Optional[str], client: Optional[Client]) -> Optional[str]:
    """present_address for the request's signed-in viewer (serializers that don't receive the user)."""
    return present_address(db, _VIEWER, address, client)


def text_for_viewer(db: Session, text: Optional[str], client: Optional[Client]) -> Optional[str]:
    return present_text(db, _VIEWER, text, client)


_ANY_EMAIL = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def present_text(db: Session, user: Any, text: Optional[str], client: Optional[Client]) -> Optional[str]:
    """Free text holding addresses (an email's from/to/cc): every address that is not one of our own is masked for
    someone not privileged for the client."""
    if not text or privileged(db, user, client):
        return text
    from app.core.mail_domains import domain_of, own_domains

    ours = own_domains(db, client.tenant_id if client is not None else None)
    found = {m.group(0).lower() for m in _ANY_EMAIL.finditer(text)}
    users = _user_addresses(db, found)
    return _ANY_EMAIL.sub(lambda m: m.group(0) if domain_of(m.group(0)) in ours or m.group(0).lower() in users
                          else mask_email(m.group(0)), text)


def _user_addresses(db: Session, addresses) -> set:
    """Which of these addresses are HRMS users' own sign-in addresses (already visible in the user list)."""
    if not addresses:
        return set()
    from sqlalchemy import func

    return {e.lower() for (e,) in db.query(Users.UserEmail).filter(func.lower(Users.UserEmail).in_(list(addresses)))}


def contact_address(db: Session, contact_id: Optional[str], client_id: Optional[str]) -> Optional[str]:
    """The address of a contact picked by id (pickers send the id, never the address). Raises ValueError when the
    contact is not one of this client's active contacts."""
    if not contact_id:
        return None
    contact = db.get(ClientContact, contact_id)
    if contact is None or (client_id and contact.client_id != client_id) or not contact.is_active:
        raise ValueError("That contact is not an active contact of this client.")
    return contact.email


def foreign_for_viewer(db: Session, address: Optional[str]) -> Optional[str]:
    """An address seen outside any client's record (another person's calendar): ours and the CEO's view stay whole;
    anything else could be a client contact and is masked."""
    if not address:
        return address
    from app.core import authority
    from app.core.mail_domains import domain_of, own_domains

    user = viewer(db)
    if domain_of(address) in own_domains(db, getattr(user, "tenant_id", None)) or (user is not None and authority.is_ceo(db, user))             or _user_addresses(db, {address.lower()}):
        return address
    return mask_email(address)


def scrub_for_viewer(db: Session, value: Any) -> Any:
    """Every address inside a value (a queue payload, a result, an error), walked through dicts and lists, masked as
    foreign_for_viewer does."""
    if isinstance(value, str):
        return _ANY_EMAIL.sub(lambda m: foreign_for_viewer(db, m.group(0)), value) if "@" in value else value
    if isinstance(value, dict):
        return {k: scrub_for_viewer(db, v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub_for_viewer(db, v) for v in value]
    return value
