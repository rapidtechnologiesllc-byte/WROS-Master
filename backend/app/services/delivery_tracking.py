"""Delivery tracking for email sent through Microsoft Graph (#684 step 1, CEO 10 Dec 2026: "Graph first").

- DRAFTED / SENT: GraphMailbox records every draft it makes and every draft it sends, with the queue message that
  sent it (the worker's outbound context), so Queue Monitor shows each email's delivery.
- BOUNCED: a non-delivery report read from the mailbox is matched to our email by its Message-ID (In-Reply-To /
  References) or its thread; the email is marked bounced, the candidate's timeline says so, and Thunder stops writing
  to an address that does not take mail.

Recording a draft or a send uses its own session and never stops the email itself: a tracking failure is logged
(the email is the work; its record is the observation of it)."""
import logging
import re
from datetime import datetime
from typing import Dict, Optional, Tuple

from sqlalchemy.orm import Session

from app.models.email_delivery import EmailDelivery

logger = logging.getLogger(__name__)

BOUNCE_SENDER = re.compile(r"^(postmaster|mailer-daemon|microsoftexchange[0-9a-f]*)@", re.IGNORECASE)
BOUNCE_SUBJECT = re.compile(
    r"^\s*(undeliverable|undelivered mail|delivery status notification \(failure\)|mail delivery (failed|failure)|"
    r"returned mail|delivery has failed|failure notice|message not delivered)", re.IGNORECASE)


def _queue_details(db: Session, queue_message_id: Optional[str]) -> Tuple[Optional[str], Optional[int]]:
    if not queue_message_id:
        return None, None
    from app.models.channel_queue import ChannelQueueItem

    item = db.get(ChannelQueueItem, queue_message_id)
    if item is None:
        return None, None
    payload = item.payload if isinstance(item.payload, dict) else {}
    return payload.get("candidate_id"), item.tenant_id


def drafted(mailbox: str, ids: Tuple[str, Optional[str], Optional[str]], recipient: Optional[str],
            subject: Optional[str]) -> None:
    from app.core.database import SessionLocal
    from app.services import outbound_transport

    graph_id, conversation_id, internet_id = ids
    context = outbound_transport.current()
    db = SessionLocal()
    try:
        candidate_id, tenant_id = _queue_details(db, context.get("queue_message_id"))
        row = db.query(EmailDelivery).filter_by(graph_message_id=graph_id).first() or EmailDelivery(
            graph_message_id=graph_id, status="DRAFTED")
        row.mailbox, row.recipient, row.subject = mailbox, recipient, (subject or "")[:998] or None
        row.internet_message_id, row.conversation_id = internet_id, conversation_id
        row.queue_message_id = context.get("queue_message_id")
        row.candidate_id = candidate_id or (context.get("entity_id") if context.get("entity_type") == "candidate" else None)
        row.tenant_id = tenant_id or context.get("tenant_id")
        db.add(row)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.error(f"[DeliveryTracking] could not record draft {graph_id}: {exc}", exc_info=True)
    finally:
        db.close()


def sent(mailbox: str, graph_id: str) -> None:
    from app.core.database import SessionLocal

    db = SessionLocal()
    try:
        row = db.query(EmailDelivery).filter_by(graph_message_id=graph_id).first()
        if row is None:  # drafted before tracking began, or by another path: the send is still recorded
            row = EmailDelivery(graph_message_id=graph_id, mailbox=mailbox)
            db.add(row)
        if row.status != "BOUNCED":
            row.status, row.sent_at = "SENT", datetime.utcnow()
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.error(f"[DeliveryTracking] could not record send {graph_id}: {exc}", exc_info=True)
    finally:
        db.close()


def is_bounce(message: Dict, sender: str) -> bool:
    return bool(BOUNCE_SENDER.match(sender or "")) or bool(BOUNCE_SUBJECT.match(message.get("subject") or ""))


def _original(db: Session, message: Dict, headers: Dict[str, str]) -> Optional[EmailDelivery]:
    referenced = f"{headers.get('in-reply-to', '')} {headers.get('references', '')}".split()
    if referenced:
        row = db.query(EmailDelivery).filter(EmailDelivery.internet_message_id.in_(referenced)) \
            .order_by(EmailDelivery.id.desc()).first()
        if row is not None:
            return row
    if message.get("conversationId"):  # Exchange files its report in the original's thread
        return db.query(EmailDelivery).filter(EmailDelivery.conversation_id == message["conversationId"],
                                              EmailDelivery.status.in_(("SENT", "BOUNCED"))) \
            .order_by(EmailDelivery.sent_at.desc().nullslast(), EmailDelivery.id.desc()).first()
    return None


def record_bounce(db: Session, message: Dict, headers: Dict[str, str], sender: str, received: datetime) -> bool:
    """True when the message is a bounce (handled here, never read as a reply or a forward)."""
    if not is_bounce(message, sender):
        return False
    original = _original(db, message, headers)
    if original is None:
        logger.warning(f"[DeliveryTracking] bounce '{message.get('subject')}' matches no email we sent")
        return True
    if original.status == "BOUNCED":
        return True
    body = message.get("bodyPreview") or (message.get("uniqueBody") or {}).get("content") or ""
    reason = " ".join(re.sub(r"<[^>]+>", " ", body).split())[:500] or (message.get("subject") or "")[:500]
    original.status, original.bounced_at, original.bounce_reason = "BOUNCED", received, reason
    _mark_thunder_email(db, original)
    if original.candidate_id:
        _on_candidate(db, original, received)
    db.commit()
    logger.warning(f"[DeliveryTracking] {original.recipient} bounced '{original.subject}'")
    return True


def _mark_thunder_email(db: Session, original: EmailDelivery) -> None:
    from app.models.thunder_email import ThunderEmailMessage

    if original.internet_message_id:
        db.query(ThunderEmailMessage).filter(
            ThunderEmailMessage.direction == "OUT",
            ThunderEmailMessage.internet_message_id == original.internet_message_id,
        ).update({ThunderEmailMessage.status: "BOUNCED"}, synchronize_session=False)


def _on_candidate(db: Session, original: EmailDelivery, received: datetime) -> None:
    from app.models.candidate import Candidate
    from app.models.candidate_history import CandidateHistory
    from app.models.thunder_email import ThunderCadenceState
    from app.services.thunder_mail import held_notes

    candidate = db.get(Candidate, original.candidate_id)
    if candidate is None:
        return
    db.add(CandidateHistory(candidateID=candidate.candidateID, event_type="Email Bounced",
                            performed_by_name="System", event_at=received,
                            note=f"\"{original.subject or 'Email'}\" to {original.recipient} was not delivered: "
                                 f"{(original.bounce_reason or '')[:200]}"))
    to_their_address = (original.recipient or "").lower() in {
        (candidate.candidateEmail or "").lower(), (candidate.candidateSecondaryEmail or "").lower()} - {""}
    state = db.query(ThunderCadenceState).filter_by(candidate_id=candidate.candidateID).first()
    if to_their_address and state is not None and state.stage != "STOPPED":
        # the address does not take mail: Thunder stops writing to it (consent is untouched; a corrected
        # address starts again)
        held_notes.note(db, candidate.candidateID, f"outreach stopped: email to {original.recipient} bounced")
        state.stage, state.stop_reason = "STOPPED", "email bounced"
        state.next_step, state.next_action_at = None, None


def by_queue_message(db: Session, queue_message_ids) -> Dict[str, Dict]:
    """Queue Monitor: the delivery of the emails each queue message sent (the latest per message)."""
    ids = [i for i in queue_message_ids if i]
    if not ids:
        return {}
    out: Dict[str, Dict] = {}
    for row in db.query(EmailDelivery).filter(EmailDelivery.queue_message_id.in_(ids)).order_by(EmailDelivery.id):
        out[row.queue_message_id] = {
            "status": row.status,
            "sent_at": row.sent_at.isoformat() if row.sent_at else None,
            "bounced_at": row.bounced_at.isoformat() if row.bounced_at else None,
            "bounce_reason": row.bounce_reason,
        }
    return out
