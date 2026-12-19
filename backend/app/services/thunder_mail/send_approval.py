"""#801: Flash approves every Thunder email before it leaves. Thunder only proposes.

The send handler composes an email, then calls hold_for_approval() instead of sending. The proposal
keeps the exact subject and body Flash will see. Flash approves or rejects it (the endpoints in
thunder_approvals.py). Approval re-queues the send under a new task id; the send handler then sends
the approved text verbatim and never composes a new one. Personal emails (role outreach, approved
replies) already have a person's approval and do not pass through here.

Every decision is written to the candidate's History through held_notes.
"""
import logging
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.thunder_email import ThunderCadenceState, ThunderEmailMessage, ThunderSendApproval
from app.services.thunder_mail import held_notes

logger = logging.getLogger(__name__)

PENDING, APPROVED, REJECTED = "PENDING", "APPROVED", "REJECTED"
HELD = "HELD"  # the OUT row while the proposal waits for Flash


def approved_for(db: Session, candidate_id: str, cadence_seq: int, step: str) -> Optional[ThunderSendApproval]:
    return db.query(ThunderSendApproval).filter_by(
        candidate_id=candidate_id, cadence_seq=cadence_seq, step=step, status=APPROVED).first()


def signal_for(db: Session, candidate: Candidate, step: str, job, missing_count: int = 0) -> str:
    """The candidate signal the email is based on, in one line for the approver."""
    role = f" · role: {job.jobTitle}" if job is not None and getattr(job, "jobTitle", None) else ""
    if step.startswith("ACK_"):
        latest = db.query(ThunderEmailMessage).filter(
            ThunderEmailMessage.candidate_id == candidate.candidateID, ThunderEmailMessage.direction == "IN",
        ).order_by(ThunderEmailMessage.received_at.desc(), ThunderEmailMessage.created_at.desc()).first()
        intent = (latest.intent if latest is not None else None) or "unclear"
        return f"Replied to Thunder: {intent.lower().replace('_', ' ')}{role}"[:500]
    if step.startswith("DETAILS"):
        return f"Profile still missing {missing_count} detail(s){role}"[:500]
    if step.startswith("NURTURE"):
        return f"Monthly nurture: matching open roles and this month's highlight{role}"[:500]
    return f"Follow-up after silence, step {step}{role}"[:500]


def hold_for_approval(db: Session, candidate: Candidate, state: ThunderCadenceState, *, cadence_seq: int,
                      step: str, out: ThunderEmailMessage, subject: str, body: str, signal: str) -> dict:
    """Store the proposal (upsert on candidate, cadence, step) and hold the OUT row. Nothing is sent.
    The caller commits. The cadence plan stays where it was, so the step waits for Flash."""
    approval = db.query(ThunderSendApproval).filter_by(
        candidate_id=candidate.candidateID, cadence_seq=cadence_seq, step=step).first()
    if approval is None:
        approval = ThunderSendApproval(candidate_id=candidate.candidateID, cadence_seq=cadence_seq, step=step,
                                       tenant_id=candidate.tenant_id)
        db.add(approval)
    approval.subject, approval.body_html, approval.signal = subject, body, signal
    approval.status, approval.proposed_at = PENDING, datetime.utcnow()
    approval.decided_at = approval.decided_by_user_id = approval.decided_by_name = None
    out.status = HELD
    out.not_sent_reason = "awaiting Flash approval"
    db.flush()
    held_notes.note(db, candidate.candidateID, f"awaiting Flash approval for step {step}: {signal}")
    logger.info(f"[ThunderApproval] proposed candidate={candidate.candidateID} step={step}")
    return {"status": "awaiting_approval", "candidate_id": candidate.candidateID, "step": step,
            "approval_id": None}


def approve_proposal(db: Session, approval: ThunderSendApproval, user, now: datetime) -> bool:
    """Flash approves. Returns False when the plan has moved on (the step is no longer the next one)."""
    state = db.query(ThunderCadenceState).filter_by(candidate_id=approval.candidate_id).first()
    # an acknowledgement answers the candidate's reply, so it does not wait for the plan's next step
    # (the send handler applies the same rule in its validation 1)
    is_ack = approval.step.startswith("ACK_")
    if state is None or state.stage == "STOPPED" or state.cadence_seq != approval.cadence_seq \
            or (not is_ack and state.next_step != approval.step):
        return False
    approval.status, approval.decided_at = APPROVED, now
    approval.decided_by_user_id = user.UserID
    approval.decided_by_name = user.UserName or user.UserEmail
    db.flush()
    held_notes.note(db, approval.candidate_id,
                    f"Flash approved the email for step {approval.step} ({approval.decided_by_name})")
    return True


def reject_proposal(db: Session, approval: ThunderSendApproval, user, now: datetime) -> None:
    """Flash rejects: the email is not sent and the cadence stops planning this step until someone
    plans it again. The candidate is not opted out."""
    approval.status, approval.decided_at = REJECTED, now
    approval.decided_by_user_id = user.UserID
    approval.decided_by_name = user.UserName or user.UserEmail
    state = db.query(ThunderCadenceState).filter_by(candidate_id=approval.candidate_id).first()
    if state is not None and state.next_step == approval.step:
        state.next_step, state.next_action_at = None, None
    db.flush()
    held_notes.note(db, approval.candidate_id,
                    f"Flash rejected the email for step {approval.step} ({approval.decided_by_name}); not sent")
