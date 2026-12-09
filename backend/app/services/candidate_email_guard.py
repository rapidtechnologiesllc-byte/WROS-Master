"""Who may never become a candidate, checked wherever a candidate is created (CEO 2026-12-09).

- A client's address (a saved contact, or a client's domain: its website or client_domains). A client's email is the
  client's business: it is filed on the client for Flash, never turned into a candidate, never sent Thunder outreach.
- Our own people's domains.
- Test and throwaway data: reserved example domains (example.com, *.test, ...), disposable inboxes (mailinator, ...),
  penetration-test addresses, and placeholder names ("Test User", "Pen Test"). Production holds real people only.

candidate_service.create_candidate() runs it for every path (the one sanctioned way to create a candidate); the
screens, the API and the mailbox intake run it first so the person gets a clear answer instead of a failed job.
"""
import os
import re
from typing import Optional

from sqlalchemy.orm import Session

from app.core.mail_domains import domain_of

# RFC 2606 / 6761 reserved names: no real mailbox is there
RESERVED_DOMAINS = frozenset({"example.com", "example.org", "example.net", "localhost", "test.com", "domain.com"})
RESERVED_SUFFIXES = (".example", ".test", ".invalid", ".localhost", ".local")
# throwaway inboxes: anyone can read them, nobody is reached there
DISPOSABLE_DOMAINS = frozenset({
    "mailinator.com", "guerrillamail.com", "guerrillamail.net", "sharklasers.com", "yopmail.com", "10minutemail.com",
    "tempmail.com", "temp-mail.org", "trashmail.com", "dispostable.com", "maildrop.cc", "getnada.com", "throwawaymail.com",
    "fakeinbox.com", "mailnesia.com", "mohmal.com", "emailondeck.com", "burnermail.io", "mailcatch.com",
})
TEST_LOCAL_PART = re.compile(r"^(?:pen-?test|pentest|qa-?test|test-?user|dummy|fake)\d*(?:[._+-]|$)", re.IGNORECASE)
PLACEHOLDER_WORDS = frozenset({"test", "tester", "user", "pen", "pentest", "dummy", "sample", "demo", "fake", "asdf",
                               "qwerty", "xyz", "abc", "foo", "bar", "na", "none"})


class NotACandidateError(ValueError):
    """The address or name cannot be a candidate (a ValueError: a queued job fails without retrying)."""


def test_data_reason(email: Optional[str], first_name: Optional[str] = None, last_name: Optional[str] = None) -> Optional[str]:
    """Why these are test or throwaway details, or None for a real-looking person."""
    domain = domain_of(email)
    if domain in RESERVED_DOMAINS or domain.endswith(RESERVED_SUFFIXES):
        return f"{email} is a reserved example address, not a real mailbox"
    if domain in DISPOSABLE_DOMAINS:
        return f"{email} is a disposable inbox, not a person's own address"
    if TEST_LOCAL_PART.match((email or "").split("@")[0]):
        return f"{email} is a test address"
    words = [w for w in re.split(r"[\s._-]+", f"{first_name or ''} {last_name or ''}".lower()) if w]
    if words and all(w in PLACEHOLDER_WORDS or (len(w) == 1 and w.isalpha()) for w in words) and \
            any(w in PLACEHOLDER_WORDS for w in words):
        full_name = f"{first_name or ''} {last_name or ''}".strip()
        return f"\"{full_name}\" is a placeholder name, not a person"
    return None


def client_reason(db: Session, email: Optional[str], tenant_id: Optional[int]) -> Optional[str]:
    """Why the address is a client's, or None."""
    if not email or "@" not in email:
        return None
    from app.models.client import Client
    from app.services import client_contact_guard as guard

    matched = guard.match(db, [email.strip().lower()], tenant_id)
    client_ids = sorted(client_id for client_id in matched if client_id)  # client id -> the addresses that reach it
    if not client_ids:
        return None
    names = [n for (n,) in db.query(Client.company_name).filter(Client.id.in_(client_ids)).all() if n]
    return f"{email} belongs to the client {', '.join(names) or client_ids[0]}: client email goes to Flash, not to candidates"


def own_domain_reason(db: Session, email: Optional[str], tenant_id: Optional[int]) -> Optional[str]:
    from app.core.mail_domains import own_domains

    domain = domain_of(email)
    if domain and domain in own_domains(db, tenant_id):
        return f"{email} is one of our own addresses, not a candidate"
    return None


def refuses_test_data() -> bool:
    """Production holds real people only; development and the test suite use example addresses on purpose."""
    return os.getenv("ENVIRONMENT", "").strip().lower() == "production"


def not_a_candidate_reason(db: Session, email: Optional[str], tenant_id: Optional[int], first_name: Optional[str] = None,
                           last_name: Optional[str] = None) -> Optional[str]:
    """The first reason these details cannot be a candidate, or None."""
    return ((test_data_reason(email, first_name, last_name) if refuses_test_data() else None)
            or client_reason(db, email, tenant_id) or own_domain_reason(db, email, tenant_id))


def ensure_candidate_allowed(db: Session, email: Optional[str], tenant_id: Optional[int], first_name: Optional[str] = None,
                             last_name: Optional[str] = None) -> None:
    reason = not_a_candidate_reason(db, email, tenant_id, first_name, last_name)
    if reason:
        raise NotACandidateError(reason)
