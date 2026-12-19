"""Message Handler: thunder_approval_decision (#801, #817)

Queued by the approve and reject endpoints (thunder_approvals.py), one message per approval. Applies
Flash's decision to one Thunder email proposal. An approval queues the send and the in-house intelligence
refresh, which run on the queue too.

Outcome is recorded on the queue item by the worker: COMPLETED is SUCCESS; FAILED or DEAD_LETTER is
FAILURE. A decision on a plan that has moved on raises ValueError, a permanent failure whose reason is
kept on the item. A decision on a proposal already decided returns a success with no change.
"""
import logging
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Dict

from sqlalchemy.orm import Session

from app.models.thunder_email import ThunderSendApproval
from app.services.message_handlers.base_message_handler import time_bound
from app.services.thunder_mail import cadence_service as cadence
from app.services.thunder_mail import send_approval

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 30
APPROVE, REJECT = "APPROVE", "REJECT"
SEND_TASK = "thunder_send_email"
INTELLIGENCE_TASK = "candidate_intelligence_refresh"


class ThunderApprovalDecisionHandler:
    TIMEOUT_SECONDS = TIMEOUT_SECONDS

    @staticmethod
    @time_bound(timeout_seconds=TIMEOUT_SECONDS)
    def apply_decision(message: Any, db: Session) -> Dict[str, Any]:
        payload = message.payload or {}
        approval_id, decision = payload.get("approval_id"), payload.get("decision")
        if approval_id is None or decision not in (APPROVE, REJECT):
            raise ValueError(f"Message {message.id} needs approval_id and decision APPROVE or REJECT")
        approval = db.query(ThunderSendApproval).filter(ThunderSendApproval.id == approval_id).first()
        if approval is None:
            raise ValueError(f"Approval {approval_id} not found")
        if approval.status != send_approval.PENDING:
            return {"status": "already_decided", "approval_id": approval_id, "approval_status": approval.status}

        decider = SimpleNamespace(UserID=payload.get("decided_by_user_id"),
                                  UserName=payload.get("decided_by_name"), UserEmail=None)
        now = datetime.utcnow()
        if decision == REJECT:
            send_approval.reject_proposal(db, approval, decider, now)
            db.commit()
            return {"status": "rejected", "approval_id": approval_id, "approval_status": approval.status}

        if not send_approval.approve_proposal(db, approval, decider, now):
            db.rollback()
            raise ValueError("The plan has moved on; the email is no longer the next step")
        db.commit()
        # one send per approval: the approved text goes out verbatim (see the send handler)
        cadence.enqueue_once(
            SEND_TASK, f"thunder_send:{approval.candidate_id}:{approval.cadence_seq}:{approval.step}:approved:{approval.id}",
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
        logger.info(f"[ThunderApproval] approved approval={approval_id} step={approval.step}")
        return {"status": "approved", "approval_id": approval_id, "approval_status": approval.status}
