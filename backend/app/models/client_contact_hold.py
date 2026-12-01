"""Client contact confidentiality, step 2 (docs/CLIENT_CONTACT_CONFIDENTIALITY_DESIGN.md 3.2-3.3).

ClientDomain: a client's mail domains beyond its website, added by its privileged people (an address there is a client
contact, saved or not; CEO Q4).
ClientContactHeldMessage: one guarded send that reached a client contact. CLEARED (sent at once: the sender was
privileged, or a standing approval covered it) is the audit row; PENDING waits for approval; RELEASED / REJECTED /
EXPIRED end it. It stores the intent (purpose, entity, recipients, how to send it again), never a rendered message that
holds a live credential.
ClientContactDecision: one per (held message, client); the message is released only when every client approved.
ClientContactStandingApproval: one per (client, address, purpose); never for a financial purpose (CEO Q1).
"""
from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func

from app.models.base import Base

HOLD_STATUSES = ("CLEARED", "PENDING", "RELEASED", "REJECTED", "EXPIRED")
DECISIONS = ("APPROVED", "REJECTED")


class ClientDomain(Base):
    __tablename__ = "client_domains"
    __table_args__ = (UniqueConstraint("client_id", "domain", name="uq_client_domain"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    client_id = Column(String(512), ForeignKey("clients.id"), nullable=False, index=True)
    domain = Column(String(255), nullable=False, index=True)
    added_by = Column(String(512), nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class ClientContactHeldMessage(Base):
    __tablename__ = "client_contact_held_messages"

    id = Column(String(36), primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    requested_by = Column(String(512), nullable=True, index=True)  # the staff member acting; None = the system
    channel = Column(String(20), nullable=False)  # EMAIL | CALENDAR | WHATSAPP | SMS
    purpose = Column(String(60), nullable=False)
    entity_type = Column(String(60), nullable=True)
    entity_id = Column(String(512), nullable=True)
    summary = Column(String(300), nullable=True)  # what it is, never its content
    recipients = Column(JSON, nullable=False)  # the client recipients it covers (lower-case address or E.164)
    client_ids = Column(JSON, nullable=False)  # [] = an address no client could be matched for (CEO decides)
    replay = Column(JSON, nullable=True)  # how to send it on release: {"kind": "queue" | "graph" | "draft" | ...}
    queue_message_id = Column(String(512), nullable=True, index=True)
    status = Column(String(20), nullable=False, index=True)
    reason = Column(Text, nullable=True)
    approver_user_id = Column(String(512), nullable=True, index=True)  # who is asked now (escalates by SLA)
    escalation_level = Column(Integer, nullable=False, default=0)
    escalated_at = Column(DateTime, nullable=True)
    task_ids = Column(JSON, nullable=True)
    expires_at = Column(DateTime, nullable=True, index=True)
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)


class ClientContactDecision(Base):
    __tablename__ = "client_contact_decisions"
    __table_args__ = (UniqueConstraint("held_message_id", "client_id", name="uq_client_contact_decision"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    held_message_id = Column(String(36), ForeignKey("client_contact_held_messages.id"), nullable=False, index=True)
    client_id = Column(String(512), nullable=False)  # "" = the unmatched-address decision (CEO)
    approver_user_id = Column(String(512), nullable=False)
    decision = Column(String(20), nullable=False)
    reason = Column(Text, nullable=True)
    decided_at = Column(DateTime, server_default=func.now())


class ClientContactStandingApproval(Base):
    __tablename__ = "client_contact_standing_approvals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    client_id = Column(String(512), ForeignKey("clients.id"), nullable=False, index=True)
    contact_id = Column(String(512), nullable=True, index=True)  # set when the address is a saved contact
    address = Column(String(320), nullable=False, index=True)  # lower-case email or E.164 phone
    purpose = Column(String(60), nullable=False)
    approved_by = Column(String(512), nullable=False)
    approved_at = Column(DateTime, server_default=func.now())
    revoked_at = Column(DateTime, nullable=True)
    revoked_by = Column(String(512), nullable=True)


def _revoke_on_contact_change(session, _flush_context, _instances) -> None:
    """A contact's standing approvals end when its email or phone changes or it is deactivated, whatever code changes
    it (design 3.3)."""
    from datetime import datetime

    from sqlalchemy import inspect

    from app.models.client import ClientContact

    for contact in [o for o in session.dirty if isinstance(o, ClientContact)]:
        state = inspect(contact)
        changed = any(state.attrs[name].history.has_changes() for name in ("email", "phone"))
        deactivated = state.attrs["is_active"].history.has_changes() and contact.is_active is False
        if not (changed or deactivated):
            continue
        rows = (session.query(ClientContactStandingApproval)
                .filter(ClientContactStandingApproval.contact_id == contact.id,
                        ClientContactStandingApproval.revoked_at.is_(None)).all())
        for row in rows:
            row.revoked_at, row.revoked_by = datetime.utcnow(), "system: contact details changed"


def _register() -> None:
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    if not event.contains(Session, "before_flush", _revoke_on_contact_change):
        event.listen(Session, "before_flush", _revoke_on_contact_change)


_register()
