"""#801: Flash's approval queue for Thunder emails. Decisions run on the message queue (#817).

GET  /thunder/approvals?status=PENDING     proposals for this organisation, newest first, with the
                                           outcome of each decision: SUCCESS, FAILURE or PENDING
POST /thunder/approvals/{id}/approve       queues the approval (202); the queue releases the send
POST /thunder/approvals/{id}/reject        queues the rejection (202); the email is not sent

Each decision is one queue message, thunder_approval_decision, keyed on the approval id. Its outcome is
recorded by the queue: COMPLETED is SUCCESS, FAILED or DEAD_LETTER is FAILURE. A decision still pending
after DECISION_STUCK_MINUTES is flagged as stuck.
"""
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_internal_user, require_resource_permission
from app.models.channel_queue import ChannelQueueItem
from app.models.thunder_email import ThunderSendApproval
from app.models.user import Users
from app.services.message_handlers.thunder_approval_decision_handler import APPROVE, REJECT
from app.services.thunder_mail import cadence_service as cadence
from app.services.thunder_mail import send_approval

router = APIRouter(prefix="/thunder/approvals", tags=["thunder-approvals"])

DECISION_TASK = "thunder_approval_decision"
DECISION_STUCK_MINUTES = 30
SUCCESS, FAILURE, PENDING = "SUCCESS", "FAILURE", "PENDING"


def _decision_task_id(approval_id: int) -> str:
    return f"{DECISION_TASK}:{approval_id}"


def _thunder_approval_or_404(db: Session, approval_id: int, user: Users) -> ThunderSendApproval:
    approval = db.query(ThunderSendApproval).filter(
        ThunderSendApproval.id == approval_id, ThunderSendApproval.tenant_id == user.tenant_id,
    ).first()
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval not found")
    return approval


def _outcome(item: Optional[ChannelQueueItem], now: datetime) -> dict:
    """SUCCESS / FAILURE / PENDING for a decision's queue item, and whether a pending one is stuck."""
    if item is None:
        return {"decision_outcome": None, "decision_stuck": False, "decision_error": None}
    if item.status == "COMPLETED":
        outcome = SUCCESS
    elif item.status in ("FAILED", "DEAD_LETTER"):
        outcome = FAILURE
    else:
        outcome = PENDING
    stuck = outcome == PENDING and item.created_at is not None and \
        item.created_at < now - timedelta(minutes=DECISION_STUCK_MINUTES)
    return {"decision_outcome": outcome, "decision_stuck": stuck, "decision_error": item.error}


def _thunder_approval_row(a: ThunderSendApproval, item: Optional[ChannelQueueItem] = None,
                          now: Optional[datetime] = None) -> dict:
    return {
        "id": a.id, "candidate_id": a.candidate_id, "step": a.step, "status": a.status,
        "subject": a.subject, "body_html": a.body_html, "signal": a.signal,
        "proposed_at": a.proposed_at.isoformat() if a.proposed_at else None,
        "decided_at": a.decided_at.isoformat() if a.decided_at else None,
        "decided_by_name": a.decided_by_name,
        **_outcome(item, now or datetime.utcnow()),
    }


def _queue_decision(db: Session, approval: ThunderSendApproval, decision: str, user: Users) -> dict:
    """Queue one decision. The task id is the approval, so a repeat is idempotent; a conflicting decision
    already queued for this approval is refused."""
    task_id = _decision_task_id(approval.id)
    existing = db.query(ChannelQueueItem).filter(ChannelQueueItem.id == task_id).first()
    if existing is not None:
        queued = (existing.payload or {}).get("decision")
        if queued != decision:
            raise HTTPException(status_code=409, detail=f"A {queued.lower()} decision is already queued for this email")
    else:
        cadence.enqueue_once(
            DECISION_TASK, task_id,
            {"approval_id": approval.id, "decision": decision, "candidate_id": approval.candidate_id,
             "step": approval.step, "decided_by_user_id": user.UserID,
             "decided_by_name": user.UserName or user.UserEmail, "tenant_id": approval.tenant_id},
            approval.tenant_id,
        )
    return {"approval_id": approval.id, "decision": decision, "queue_id": task_id,
            "approval_status": approval.status, "queued": True}


@router.get("", dependencies=[Depends(require_resource_permission("candidates", "view"))])
def list_approvals(status: Optional[str] = Query("PENDING"), db: Session = Depends(get_db),
                   current_user: Users = Depends(get_current_internal_user)):
    query = db.query(ThunderSendApproval).filter(ThunderSendApproval.tenant_id == current_user.tenant_id)
    if status:
        query = query.filter(ThunderSendApproval.status == status.upper())
    rows = query.order_by(ThunderSendApproval.proposed_at.desc()).limit(200).all()
    ids = [_decision_task_id(a.id) for a in rows]
    items = {i.id: i for i in db.query(ChannelQueueItem).filter(ChannelQueueItem.id.in_(ids)).all()} if ids else {}
    now = datetime.utcnow()
    return {"approvals": [_thunder_approval_row(a, items.get(_decision_task_id(a.id)), now) for a in rows]}


@router.post("/{approval_id}/approve", status_code=202,
             dependencies=[Depends(require_resource_permission("candidates", "edit"))])
def approve_thunder_send(approval_id: int, db: Session = Depends(get_db),
                         current_user: Users = Depends(get_current_internal_user)):
    approval = _thunder_approval_or_404(db, approval_id, current_user)
    if approval.status != send_approval.PENDING:
        raise HTTPException(status_code=409, detail=f"Approval is {approval.status}, not PENDING")
    return _queue_decision(db, approval, APPROVE, current_user)


@router.post("/{approval_id}/reject", status_code=202,
             dependencies=[Depends(require_resource_permission("candidates", "edit"))])
def reject_thunder_send(approval_id: int, db: Session = Depends(get_db),
                        current_user: Users = Depends(get_current_internal_user)):
    approval = _thunder_approval_or_404(db, approval_id, current_user)
    if approval.status != send_approval.PENDING:
        raise HTTPException(status_code=409, detail=f"Approval is {approval.status}, not PENDING")
    return _queue_decision(db, approval, REJECT, current_user)
