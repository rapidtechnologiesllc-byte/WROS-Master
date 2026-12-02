"""Client contact confidentiality, step 2: who a send reaches, and whether it may go without approval
(docs/CLIENT_CONTACT_CONFIDENTIALITY_DESIGN.md 3.2(a), CEO 2026-11-28 Q1-Q4).

A recipient is a client contact when it is a saved contact's address or phone, or its domain is one of a client's
domains (its website, plus client_domains), matched within the tenant; an unknown tenant matches every tenant (fails
closed). Public mail providers are never a client's domain; our own domains never count. A phone that can't be parsed
is treated as a client contact no client could be matched for: only the CEO may send to it unapproved.

May it go? Yes when the actor is privileged for every client reached, or (for a purpose that is not financial) a
standing approval covers every client address and the purpose. Flash, Thunder and every job have no actor: they need a
standing approval. Financial messages (invoices, payment reminders, statements) never have standing approvals.
"""
import logging
from typing import Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.client import Client, ClientContact
from app.models.client_contact_hold import ClientContactStandingApproval, ClientDomain
from app.models.user import Users

logger = logging.getLogger(__name__)

UNMATCHED = ""  # the client key of a recipient no client could be matched for (an unparseable phone)
FINANCIAL_PURPOSES = frozenset({"INVOICE", "PAYMENT_REMINDER", "STATEMENT"})
_FINANCIAL_WORDS = ("INVOICE", "PAYMENT", "STATEMENT", "REMITTANCE", "AR_FOLLOW")


def is_financial(purpose: Optional[str]) -> bool:
    """Financial purposes need an approval for every message. An unknown purpose naming money counts (stricter)."""
    value = (purpose or "").upper()
    return value in FINANCIAL_PURPOSES or any(word in value for word in _FINANCIAL_WORDS)


def _strip_phone(value: str) -> str:
    text = value.strip()
    for prefix in ("whatsapp:", "tel:", "sms:"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
    return text.strip()


def e164(value: Optional[str], region: Optional[str] = None) -> Optional[str]:
    """+15551234567, or None when it can't be read as a phone number."""
    if not value:
        return None
    import phonenumbers

    try:
        number = phonenumbers.parse(_strip_phone(value), region)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_possible_number(number):
        return None
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def normalize(recipient: str) -> Tuple[str, Optional[str]]:
    """("EMAIL", lower-case address) or ("PHONE", E.164 or None when unreadable)."""
    text = (recipient or "").strip()
    if "@" in text and not text.lower().startswith("whatsapp:"):
        return "EMAIL", text.strip("<>").lower()
    return "PHONE", e164(text)


def client_domain(website: Optional[str]) -> Optional[str]:
    from app.services.client_email_log_service import _domain

    return _domain(website)


def _clients(db: Session, tenant_id: Optional[int]):
    query = db.query(Client)
    return query.filter(Client.tenant_id == tenant_id) if tenant_id is not None else query


def _domain_map(db: Session, tenant_id: Optional[int]) -> Dict[str, Set[str]]:
    """domain -> client ids. Cached per session and tenant."""
    cache = db.info.setdefault("_client_domain_map", {})
    if tenant_id in cache:
        return cache[tenant_id]
    from app.core.mail_domains import GENERIC_DOMAINS

    found: Dict[str, Set[str]] = {}
    for client_id, website in _clients(db, tenant_id).with_entities(Client.id, Client.website):
        domain = client_domain(website)
        if domain:
            found.setdefault(domain, set()).add(client_id)
    extra = db.query(ClientDomain.domain, ClientDomain.client_id)
    if tenant_id is not None:
        extra = extra.filter(ClientDomain.tenant_id == tenant_id)
    for domain, client_id in extra:
        found.setdefault(domain.lower(), set()).add(client_id)
    cache[tenant_id] = {d: ids for d, ids in found.items() if d not in GENERIC_DOMAINS}
    return cache[tenant_id]


def _contact_phones(db: Session, tenant_id: Optional[int]) -> Dict[str, Set[str]]:
    """E.164 phone -> client ids, each contact's number read with its client's country. Cached per session."""
    cache = db.info.setdefault("_client_contact_phones", {})
    if tenant_id in cache:
        return cache[tenant_id]
    from app.services.employment_type_policy import country_code

    query = (db.query(ClientContact.phone, ClientContact.client_id, Client.country)
             .join(Client, Client.id == ClientContact.client_id).filter(ClientContact.phone.isnot(None)))
    if tenant_id is not None:
        query = query.filter(Client.tenant_id == tenant_id)
    found: Dict[str, Set[str]] = {}
    for phone, client_id, country in query:
        number = e164(phone, country_code(country)) or e164(phone)
        if number:
            found.setdefault(number, set()).add(client_id)
    cache[tenant_id] = found
    return found


def match(db: Session, recipients: Iterable[str], tenant_id: Optional[int] = None) -> Dict[str, Set[str]]:
    """client id -> the normalized recipients that reach that client ({} when none is a client contact).
    UNMATCHED collects phone numbers that could not be read."""
    from app.core.mail_domains import domain_of, own_domains

    emails, phones, unreadable = set(), set(), set()
    for recipient in recipients or []:
        if not recipient:
            continue
        kind, value = normalize(recipient)
        if kind == "EMAIL":
            emails.add(value)
        elif value:
            phones.add(value)
        else:
            unreadable.add(_strip_phone(recipient))
    found: Dict[str, Set[str]] = {}
    if emails:
        ours = own_domains(db, tenant_id)
        emails = {e for e in emails if domain_of(e) not in ours}
    if emails:
        saved = (db.query(func.lower(ClientContact.email), ClientContact.client_id)
                 .join(Client, Client.id == ClientContact.client_id)
                 .filter(func.lower(ClientContact.email).in_(list(emails))))
        if tenant_id is not None:
            saved = saved.filter(Client.tenant_id == tenant_id)
        for address, client_id in saved:
            found.setdefault(client_id, set()).add(address)
        domains = _domain_map(db, tenant_id)
        for address in emails:
            for client_id in domains.get(domain_of(address), ()):
                found.setdefault(client_id, set()).add(address)
    if phones:
        by_phone = _contact_phones(db, tenant_id)
        for phone in phones:
            for client_id in by_phone.get(phone, ()):
                found.setdefault(client_id, set()).add(phone)
    if unreadable:
        found.setdefault(UNMATCHED, set()).update(unreadable)
    return found


def _user(db: Session, user) -> Optional[Users]:
    if user is None or isinstance(user, Users):
        return user
    return db.query(Users).filter(Users.UserID == user).first()


def privileged_for(db: Session, user, client_id: str) -> bool:
    from app.core import authority
    from app.services.client_contact_access import privileged

    person = _user(db, user)
    if person is None:
        return False
    if client_id == UNMATCHED:
        return authority.is_ceo(db, person)
    return privileged(db, person, db.get(Client, client_id))


def standing_allowed(purpose: Optional[str]) -> bool:
    """Only named, non-financial purposes can have standing approvals; unknown or unspecified ones never (stricter)."""
    from app.services.outbound_transport import STANDING_PURPOSES

    return (purpose or "") in STANDING_PURPOSES and not is_financial(purpose)


def standing_covers(db: Session, client_id: str, addresses: Iterable[str], purpose: str) -> bool:
    if client_id == UNMATCHED or not standing_allowed(purpose):
        return False
    wanted = set(addresses)
    have = {a for (a,) in db.query(ClientContactStandingApproval.address).filter(
        ClientContactStandingApproval.client_id == client_id, ClientContactStandingApproval.purpose == purpose,
        ClientContactStandingApproval.revoked_at.is_(None), ClientContactStandingApproval.address.in_(list(wanted)))}
    return wanted <= have


def decide(db: Session, actor, matched: Dict[str, Set[str]], purpose: str) -> Tuple[bool, str]:
    """(may send now, why). Privileged for every client, or standing approvals cover every non-financial address."""
    if not matched:
        return True, "no client contact"
    pending = [cid for cid in matched if not privileged_for(db, actor, cid)]
    if not pending:
        return True, "sent by someone privileged for the client"
    if all(standing_covers(db, cid, matched[cid], purpose) for cid in pending):
        return True, "covered by a standing approval"
    if is_financial(purpose):
        return False, "financial messages to a client need approval every time"
    if not standing_allowed(purpose):
        return False, "a message to a client contact needs the account manager's approval every time"
    return False, "a client contact needs the account manager's approval"


def allowed_recipients(db: Session, actor, recipients: Iterable[str], purpose: str,
                       tenant_id: Optional[int], decision_recipients: Iterable[str] = ()) -> Tuple[List[str], List[str]]:
    """Split recipients into (may receive now, held back). A recipient covered by an approved decision passes."""
    approved = {normalize(r)[1] or r for r in decision_recipients}
    allowed, held = [], []
    for recipient in recipients:
        matched = match(db, [recipient], tenant_id)
        value = normalize(recipient)[1]
        if not matched or value in approved or decide(db, actor, matched, purpose)[0]:
            allowed.append(recipient)
        else:
            held.append(recipient)
    return allowed, held


def ceo_user_ids(db: Session, tenant_id: Optional[int]) -> List[str]:
    from app.core import authority

    query = db.query(Users).filter(Users.terminated_at.is_(None))
    if tenant_id is not None:
        query = query.filter(Users.tenant_id == tenant_id)
    return [u.UserID for u in query.all() if authority.is_ceo(db, u)]


def approver_chain(db: Session, client_id: str, tenant_id: Optional[int]) -> List[str]:
    """Account manager, client owner, the BU's Partner, then the CEO (design 3.3). No duplicates, no leavers."""
    from app.models.business_unit import BusinessUnit
    from app.services.client_contact_access import _legacy_account_manager

    from app.core import authority

    chain: List[Optional[str]] = []
    client = db.get(Client, client_id) if client_id != UNMATCHED else None
    partner = None
    if client is not None and client.business_unit_id:
        bu = db.get(BusinessUnit, client.business_unit_id)
        partner = bu.partner_user_id if bu is not None else None
    account_manager = client.account_manager_user_id or _legacy_account_manager(db, client) if client is not None else None
    owner_is_ceo = bool(client is not None and client.client_owner_user_id
                        and authority.is_ceo(db, db.get(Users, client.client_owner_user_id)))
    if client is not None and not account_manager and owner_is_ceo:
        # CEO rule (2026-12-02): the CEO owns a client with no account manager, so the request goes to the BU's
        # partner first; the CEO is the next step if the partner does not act in time.
        chain += [partner, client.client_owner_user_id]
    elif client is not None:
        chain += [account_manager, client.client_owner_user_id, partner]
    chain += ceo_user_ids(db, tenant_id if client is None else client.tenant_id)
    active = {u for (u,) in db.query(Users.UserID).filter(Users.UserID.in_([c for c in chain if c]),
                                                           Users.terminated_at.is_(None))}
    return list(dict.fromkeys(c for c in chain if c in active))
