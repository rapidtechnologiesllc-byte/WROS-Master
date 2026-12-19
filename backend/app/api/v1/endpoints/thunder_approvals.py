"""#801: Flash's approval queue for Thunder emails.

GET  /thunder/approvals?status=PENDING     proposals for this organisation, newest first
POST /thunder/approvals/{id}/approve       releases the send and queues the intelligence refresh
POST /thunder/approvals/{id}/reject        the email is not sent; the cadence stops planning that step
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_internal_user, require_resource_permission
from app.models.thunder_email import ThunderSendApproval
from app.models.user import Users
from app.services.thunder_mail import cadence_service as cadence
from app.services.thunder_mail import send_approval

router = APIRouter(prefix="/thunder/approvals", tags=["thunder-approvals"])

INTELLIGENCE_TASK = "candidate_intelligence_refresh"


def _thunder_approval_or_404(db: Session, approval_id: int, user: Users) -> ThunderSendApproval:
    approval = db.query(ThunderSendApproval).filter(
        ThunderSendApproval.id == approval_id, ThunderSendApproval.tenant_id == user.tenant_id,
    ).first()
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval not found")
    return approval


def _thunder_approval_row(a: ThunderSendApproval) -> dict:
    return {
        "id": a.id, "candidate_id": a.candidate_id, "step": a.step, "status": a.status,
        "subject": a.subject, "body_html": a.body_html, "signal": a.signal,
        "proposed_at": a.proposed_at.isoformat() if a.proposed_at else None,
        "decided_at": a.decided_at.isoformat() if a.decided_at else None,
        "decided_by_name": a.decided_by_name,
    }


@router.get("", dependencies=[Depends(require_resource_permission("candidates", "view"))])
def list_approvals(status: Optional[str] = Query("PENDING"), db: Session = Depends(get_db),
                   current_user: Users = Depends(get_current_internal_user)):
    query = db.query(ThunderSendApproval).filter(ThunderSendApproval.tenant_id == current_user.tenant_id)
    if status:
        query = query.filter(ThunderSendApproval.status == status.upper())
    return {"approvals": [_thunder_approval_row(a) for a in query.order_by(ThunderSendApproval.proposed_at.desc()).limit(200)]}


@router.post("/{approval_id}/approve", dependencies=[Depends(require_resource_permission("candidates", "edit"))])
def approve_thunder_send(approval_id: int, db: Session = Depends(get_db),
            current_user: Users = Depends(get_current_internal_user)):
    approval = _thunder_approval_or_404(db, approval_id, current_user)
    if approval.status != send_approval.PENDING:
        raise HTTPException(status_code=409, detail=f"Approval is {approval.status}, not PENDING")
    if not send_approval.approve_proposal(db, approval, current_user, datetime.utcnow()):
        db.rollback()
        raise HTTPException(status_code=409, detail="The plan has moved on; the email is no longer the next step")
    db.commit()
    # one send per approval: the approved text goes out verbatim (see the send handler)
    cadence.enqueue_once(
        cadence.SEND_TASK, f"thunder_send:{approval.candidate_id}:{approval.cadence_seq}:{approval.step}:approved:{approval.id}",
        {"candidate_id": approval.candidate_id, "cadence_seq": approval.cadence_seq,
         "step": approval.step, "tenant_id": approval.tenant_id},
        approval.tenant_id,
    )
    # the in-house model refreshes the candidate's Intelligence tab after approval
    cadence.enqueue_once(
        INTELLIGENCE_TASK, f"candidate_intelligence:{approval.candidate_id}:{approval.id}",
        {"candidate_id": approval.candidate_id, "approval_id": approval.id},
        approval.tenant_id,
    )
    return _thunder_approval_row(approval)


@router.post("/{approval_id}/reject", dependencies=[Depends(require_resource_permission("candidates", "edit"))])
def reject_thunder_send(approval_id: int, db: Session = Depends(get_db),
           current_user: Users = Depends(get_current_internal_user)):
    approval = _thunder_approval_or_404(db, approval_id, current_user)
    if approval.status != send_approval.PENDING:
        raise HTTPException(status_code=409, detail=f"Approval is {approval.status}, not PENDING")
    send_approval.reject_proposal(db, approval, current_user, datetime.utcnow())
    db.commit()
    return _thunder_approval_row(approval)
