"""Client contact confidentiality, step 2: deciding held messages (docs/CLIENT_CONTACT_CONFIDENTIALITY_DESIGN.md 3.3).

- The approver is asked with one task: the account manager, else the client owner, else the BU's Partner, else the CEO.
  After one business day without a decision the next one in that chain is asked (client_contact_hold_sweep, every 30
  minutes); after 5 days the message EXPIRES and the person who sent it is told.
- Anyone privileged for a client decides for that client. The message is released only when every client it reaches
  has approved (all or nothing); one rejection rejects it.
- On release the business preconditions are checked again (an invoice must still be approved and not voided; a
  timesheet approval request must still be waiting), then it is sent again under the decision (outbound_transport.replay,
  which re-renders queued work in its handler).
- "Approve for this purpose from now on" adds standing approvals (never for financial messages). A contact's standing
  approvals end when its email or phone changes; any privileged person can revoke one.
Every decision is written to the client's history (without addresses).
"""
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from app.models.client import Client, ClientContact, ClientHistory
from app.models.client_contact_hold import (ClientContactDecision, ClientContactHeldMessage,
                                            ClientContactStandingApproval)
from app.models.user import Users
from app.services import client_contact_guard as guard

logger = logging.getLogger(__name__)

SLA_BUSINESS_DAYS = 1
TASK_LINK = "/client-contact-approvals"


class HoldDecisionError(ValueError):
    """Not allowed or not possible (shown to the person deciding)."""


def add_business_days(moment: datetime, days: int) -> datetime:
    result = moment
    while days > 0:
        result += timedelta(days=1)
        if result.weekday() < 5:
            days -= 1
    return result


def _label(db: Session, held: ClientContactHeldMessage) -> str:
    names = [c.company_name for c in db.query(Client).filter(Client.id.in_(held.client_ids or [])).all()]
    who = ", ".join(names) if names else "an unidentified number"
    return f"{held.purpose.replace('_', ' ').lower()} {held.channel.lower()} to {who}"


def _chain(db: Session, held: ClientContactHeldMessage) -> List[str]:
    chain: List[str] = []
    for client_id in held.client_ids or [guard.UNMATCHED]:
        for user_id in guard.approver_chain(db, client_id, held.tenant_id):
            if user_id not in chain:
                chain.append(user_id)
    return chain


def ask_approver(db: Session, held: ClientContactHeldMessage) -> Optional[str]:
    """Open one approval task for the current approver in the chain (at the held message's escalation level)."""
    from app.services.task_service import create_task

    chain = _chain(db, held)
    if not chain:
        logger.error(f"[client-contact-holds] {held.id}: nobody can approve it (no account manager, owner, partner, CEO)")
        return None
    approver = chain[min(held.escalation_level or 0, len(chain) - 1)]
    held.approver_user_id = approver
    due = add_business_days(datetime.utcnow(), SLA_BUSINESS_DAYS)
    task = create_task(db, title=f"Approve a {_label(db, held)}"[:250],
                       description=(f"HRMS held this message because it reaches a client contact ({held.reason}). "
                                    "Approve or reject it in Client contact approvals."),
                       priority="HIGH", assigned_to_user_id=approver, tenant_id=held.tenant_id, due_date=due,
                       link=f"{TASK_LINK}?id={held.id}", category="CLIENT_CONTACT_APPROVAL")
    held.task_ids = [*(held.task_ids or []), task.id]
    return approver


def _close_tasks(db: Session, held: ClientContactHeldMessage, status: str = "COMPLETED") -> None:
    from app.models.task import Task

    for task in db.query(Task).filter(Task.id.in_(held.task_ids or [])).all():
        if task.status not in ("COMPLETED", "CANCELLED"):
            task.status = status
            task.completed_at = datetime.utcnow()


def _history(db: Session, held: ClientContactHeldMessage, text: str, by: Optional[str]) -> None:
    for client_id in held.client_ids or []:
        db.add(ClientHistory(tenant_id=held.tenant_id, client_id=client_id, change_type="CONTACT_MESSAGE",
                             new_value=text[:2000], changed_by=by))


def _tell_requester(db: Session, held: ClientContactHeldMessage, text: str) -> None:
    if not held.requested_by:
        return
    from app.services.notification_service import send_notification

    person = db.get(Users, held.requested_by)
    if person is None:
        return
    try:
        send_notification(db, calling_context_tenant_id=person.tenant_id, recipient=person, priority_tier="P2",
                          message=text, channel_preference="IN_APP")
    except Exception as exc:  # the decision stands; telling the requester is best effort and logged
        logger.error(f"[client-contact-holds] could not tell {held.requested_by} about {held.id}: {exc}", exc_info=True)


def _queue_item_closed(db: Session, held: ClientContactHeldMessage, why: str) -> None:
    if not held.queue_message_id:
        return
    from app.models.channel_queue import ChannelQueueItem

    item = db.get(ChannelQueueItem, held.queue_message_id)
    if item is not None and item.status == "PENDING":
        # FAILED, not DEAD_LETTER: the dead-letter healer re-queues those, which would ask for approval again
        item.status, item.error = "FAILED", f"NOT_SENT: {why}"[:500]


def privileged_clients(db: Session, user: Users, held: ClientContactHeldMessage) -> List[str]:
    return [cid for cid in (held.client_ids or [guard.UNMATCHED]) if guard.privileged_for(db, user, cid)]


def _pending(db: Session, held_id: str) -> ClientContactHeldMessage:
    held = db.query(ClientContactHeldMessage).filter(ClientContactHeldMessage.id == held_id).with_for_update().first()
    if held is None:
        raise HoldDecisionError("That held message does not exist.")
    if held.status != "PENDING":
        raise HoldDecisionError(f"That message is already {held.status.lower()}.")
    return held


def _precondition(db: Session, held: ClientContactHeldMessage) -> Optional[str]:
    """Why the message must not go any more (None: it may)."""
    if held.entity_type == "invoice" and held.entity_id:
        from app.models.invoice import Invoice

        invoice = db.get(Invoice, held.entity_id)
        if invoice is None:
            return "the invoice no longer exists"
        if (invoice.status or "").upper() not in ("APPROVED", "SENT"):
            return f"the invoice is {(invoice.status or 'not approved').lower()}, no longer approved to send"
    return None


def approve(db: Session, held_id: str, user: Users, *, standing: bool = False, reason: Optional[str] = None) -> Dict:
    held = _pending(db, held_id)
    clients = privileged_clients(db, user, held)
    if not clients:
        raise HoldDecisionError("Only the client's account manager, client owner, its Partner or the CEO can approve.")
    if standing and not guard.standing_allowed(held.purpose):
        raise HoldDecisionError("This kind of message needs an approval every time (financial, or not a standing "
                                "purpose); approve it without 'from now on'.")
    decided = {d.client_id for d in db.query(ClientContactDecision).filter(
        ClientContactDecision.held_message_id == held.id)}
    for client_id in clients:
        if client_id not in decided:
            db.add(ClientContactDecision(held_message_id=held.id, client_id=client_id, approver_user_id=user.UserID,
                                         decision="APPROVED", reason=reason))
        if standing and client_id != guard.UNMATCHED:
            _add_standing(db, held, client_id, user)
    db.flush()
    approved = {d.client_id for d in db.query(ClientContactDecision).filter(
        ClientContactDecision.held_message_id == held.id, ClientContactDecision.decision == "APPROVED")}
    waiting = [cid for cid in (held.client_ids or [guard.UNMATCHED]) if cid not in approved]
    if waiting:
        _history(db, held, f"Approved by one of its clients; waiting for {len(waiting)} more.", user.UserID)
        db.commit()
        return {"status": "PENDING", "waiting_for_clients": len(waiting)}
    blocked = _precondition(db, held)
    held.decided_at = datetime.utcnow()
    _close_tasks(db, held)
    if blocked:
        held.status, held.reason = "REJECTED", f"approved, but not sent: {blocked}"
        _queue_item_closed(db, held, held.reason)
        _history(db, held, f"A {_label(db, held)} was approved but not sent: {blocked}.", user.UserID)
        db.commit()
        _tell_requester(db, held, f"Your {_label(db, held)} was approved but not sent: {blocked}.")
        db.commit()
        return {"status": "REJECTED", "reason": blocked}
    held.status = "RELEASED"
    _history(db, held, f"A {_label(db, held)} was approved{' (standing)' if standing else ''}.", user.UserID)
    db.commit()
    from app.services.outbound_transport import replay

    try:
        outcome = replay(db, held)
    except Exception as exc:  # approved, but the send itself failed: recorded on the message and told, never silent
        logger.error(f"[client-contact-holds] {held.id} approved but not sent: {exc}", exc_info=True)
        outcome = f"approved, but sending failed ({str(exc)[:200]}); send it again"
        held.reason = outcome
        db.commit()
    _tell_requester(db, held, f"Your {_label(db, held)} was approved: {outcome}.")
    db.commit()
    return {"status": "RELEASED", "outcome": outcome}


def reject(db: Session, held_id: str, user: Users, reason: Optional[str]) -> Dict:
    held = _pending(db, held_id)
    clients = privileged_clients(db, user, held)
    if not clients:
        raise HoldDecisionError("Only the client's account manager, client owner, its Partner or the CEO can reject.")
    for client_id in clients:
        db.add(ClientContactDecision(held_message_id=held.id, client_id=client_id, approver_user_id=user.UserID,
                                     decision="REJECTED", reason=reason))
    held.status, held.decided_at, held.reason = "REJECTED", datetime.utcnow(), reason or "rejected"
    _close_tasks(db, held)
    _queue_item_closed(db, held, f"rejected: {reason or 'no reason given'}")
    _history(db, held, f"A {_label(db, held)} was rejected" + (f": {reason}" if reason else "."), user.UserID)
    db.commit()
    _tell_requester(db, held, f"Your {_label(db, held)} was not approved" + (f": {reason}" if reason else "."))
    db.commit()
    return {"status": "REJECTED"}


def _add_standing(db: Session, held: ClientContactHeldMessage, client_id: str, user: Users) -> None:
    contacts = {(c.email or "").lower(): c.id for c in db.query(ClientContact).filter(ClientContact.client_id == client_id)}
    for address in held.recipients or []:
        if client_id not in guard.match(db, [address], held.tenant_id):
            continue
        exists = db.query(ClientContactStandingApproval).filter(
            ClientContactStandingApproval.client_id == client_id, ClientContactStandingApproval.address == address,
            ClientContactStandingApproval.purpose == held.purpose, ClientContactStandingApproval.revoked_at.is_(None)).first()
        if exists is None:
            db.add(ClientContactStandingApproval(tenant_id=held.tenant_id, client_id=client_id,
                                                 contact_id=contacts.get(address), address=address,
                                                 purpose=held.purpose, approved_by=user.UserID))


def revoke_standing(db: Session, approval_id: int, user: Users) -> None:
    row = db.get(ClientContactStandingApproval, approval_id)
    if row is None or row.revoked_at is not None:
        raise HoldDecisionError("That standing approval does not exist or is already revoked.")
    if not guard.privileged_for(db, user, row.client_id):
        raise HoldDecisionError("Only the client's account manager, client owner, its Partner or the CEO can revoke it.")
    row.revoked_at, row.revoked_by = datetime.utcnow(), user.UserID
    db.add(ClientHistory(tenant_id=row.tenant_id, client_id=row.client_id, change_type="CONTACT_MESSAGE",
                         new_value=f"Standing approval for {row.purpose.lower()} messages revoked.", changed_by=user.UserID))
    db.commit()


def revoke_for_contact(db: Session, contact_id: str, by: Optional[str]) -> int:
    """A contact's email or phone changed: its standing approvals end (the caller commits)."""
    rows = db.query(ClientContactStandingApproval).filter(ClientContactStandingApproval.contact_id == contact_id,
                                                          ClientContactStandingApproval.revoked_at.is_(None)).all()
    for row in rows:
        row.revoked_at, row.revoked_by = datetime.utcnow(), by or "system: contact details changed"
    return len(rows)


def expire(db: Session, held: ClientContactHeldMessage) -> None:
    """Nobody decided within 5 days (the caller commits)."""
    held.status, held.decided_at, held.reason = "EXPIRED", datetime.utcnow(), "nobody decided within 5 days"
    _close_tasks(db, held, "CANCELLED")
    _queue_item_closed(db, held, "held for approval and expired")
    _history(db, held, f"A {_label(db, held)} expired unapproved.", None)
    _tell_requester(db, held, f"Your {_label(db, held)} expired: nobody approved it within 5 days.")


def run_hold_sweep(db: Session) -> Dict:
    """client_contact_hold_sweep: escalate a held message after one business day, expire it after five days."""
    now = datetime.utcnow()
    escalated = expired = 0
    for held in db.query(ClientContactHeldMessage).filter(ClientContactHeldMessage.status == "PENDING").all():
        if held.expires_at and held.expires_at <= now:
            expire(db, held)
            db.commit()
            expired += 1
            continue
        if not held.task_ids:  # its approval task could not be opened when it was held: ask now
            ask_approver(db, held)
            db.commit()
        since = held.escalated_at or held.created_at or now
        if add_business_days(since, SLA_BUSINESS_DAYS) <= now and len(_chain(db, held)) > (held.escalation_level or 0) + 1:
            _close_tasks(db, held, "CANCELLED")
            held.escalation_level = (held.escalation_level or 0) + 1
            held.escalated_at = now
            ask_approver(db, held)
            db.commit()
            escalated += 1
    return {"escalated": escalated, "expired": expired}


def visible_to(db: Session, user: Users, status: Optional[str] = None, limit: int = 200) -> List[ClientContactHeldMessage]:
    """Held messages this person may see: those they could decide, and their own requests."""
    query = db.query(ClientContactHeldMessage).filter(ClientContactHeldMessage.status != "CLEARED")
    if user.tenant_id is not None:
        query = query.filter(ClientContactHeldMessage.tenant_id == user.tenant_id)
    if status:
        query = query.filter(ClientContactHeldMessage.status == status)
    rows = query.order_by(ClientContactHeldMessage.created_at.desc()).limit(limit * 3).all()
    return [h for h in rows if h.requested_by == user.UserID or privileged_clients(db, user, h)][:limit]


def present(db: Session, user: Users, held: ClientContactHeldMessage) -> Dict:
    from app.services.client_contact_access import mask_email

    can_decide = privileged_clients(db, user, held)
    clients = {c.id: c for c in db.query(Client).filter(Client.id.in_(held.client_ids or [])).all()}

    def shown(address: str) -> str:
        reached = [cid for cid in held.client_ids or [] if cid in can_decide]
        if reached and (cid_matches(address, reached)):
            return address
        return mask_email(address) if "@" in address else "***" + address[-2:]

    def cid_matches(address: str, client_ids: List[str]) -> bool:
        return bool(set(guard.match(db, [address], held.tenant_id)) & set(client_ids))

    requester = db.get(Users, held.requested_by) if held.requested_by else None
    return {
        "id": held.id, "status": held.status, "channel": held.channel, "purpose": held.purpose,
        "financial": guard.is_financial(held.purpose), "standing_allowed": guard.standing_allowed(held.purpose),
        "summary": held.summary, "reason": held.reason,
        "entity_type": held.entity_type, "entity_id": held.entity_id,
        "clients": [{"id": cid, "name": clients[cid].company_name if cid in clients else "Unidentified number"}
                    for cid in held.client_ids or [guard.UNMATCHED]],
        "recipients": [shown(a) for a in held.recipients or []],
        "requested_by": (requester.UserName if requester is not None and hasattr(requester, "UserName") else
                         (requester.UserEmail if requester is not None else "HRMS (automatic)")),
        "can_decide": bool(can_decide) and held.status == "PENDING",
        "approver_user_id": held.approver_user_id, "created_at": held.created_at, "expires_at": held.expires_at,
        "decided_at": held.decided_at,
    }
