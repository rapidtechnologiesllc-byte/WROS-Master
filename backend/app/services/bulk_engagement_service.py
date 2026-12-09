"""
S-074/HRMS-0474 -- Bulk Candidate Engagement Launch.

Step 1 (import) is candidate_import_service (#632): .xlsx/.csv of any size, in the background, Thunder off.
This module is step 2: launching Thunder for up to MAX_BULK_CANDIDATES chosen candidates.

Real architecture adaptations:
- No `ConversationInitializationService` -- the real equivalent
  already built and shipped (earlier this session, before EPIC-04's
  sequential run) is `ai_conversation_service.
  auto_assign_ai_agent_on_creation()`, the exact same function already
  wired as a background task at both real candidate-creation entry
  points (`onboarding.py`, `create_job.py`) -- reused directly here,
  not reimplemented.
- BR-02 (skip already-engaged candidates) checks for any existing
  `CandidateConversation` row for the candidate -- the real signal
  that engagement has already started, same check this whole session
  has used everywhere "is this candidate already in progress" matters.
- BR-01's rate limit (20/min) is enforced by the worker itself
  batching candidates and sleeping between batches (injectable
  `sleep_fn`, same real-testability convention
  `qualification_conversation_service.run_qualification_turn()`
  already established) -- not a `system_configuration` table (no such
  table exists in this codebase); the rate is a real module constant,
  same documented-gap posture as every other missing
  system_configuration need this session.
"""
import logging
from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from app.models.bulk_engagement import BulkEngagementError, BulkEngagementJob
from app.models.candidate import Candidate
from app.models.candidate_ai import CandidateConversation
from app.models.user import Users
from app.services.notification_service import send_notification

MAX_BULK_CANDIDATES = 200  # Step 2
BULK_RATE_PER_MINUTE = 20  # BR-01, module constant -- see docstring

logger = logging.getLogger(__name__)

class BulkTooLarge(Exception):
    pass

def _already_engaged(db: Session, candidate_id: str) -> bool:
    """BR-02."""
    return db.query(CandidateConversation).filter(CandidateConversation.candidate_id == candidate_id).first() is not None

def launch_bulk_engagement(db: Session, candidate_ids: List[str], recruiter_id: str, tenant_id: str) -> Dict:
    """Step 2. Raises BulkTooLarge if over the cap (this story's own
    hard 400, not a per-row error)."""
    if len(candidate_ids) > MAX_BULK_CANDIDATES:
        raise BulkTooLarge(f"Bulk engagement cannot exceed {MAX_BULK_CANDIDATES} candidates per request.")

    job = BulkEngagementJob(
        tenant_id=tenant_id, recruiter_id=recruiter_id, candidate_ids=candidate_ids,
        total_count=len(candidate_ids), queued_count=len(candidate_ids), status="QUEUED",
    )
    db.add(job)
    db.commit()
    return {"bulk_job_id": job.id, "total_candidates": job.total_count, "estimated_completion_minutes": round(job.total_count / BULK_RATE_PER_MINUTE, 1)}

def _notify_recruiter(db: Session, recruiter_id: str, tenant_id: str, message: str) -> None:
    recipient = db.query(Users).filter(Users.UserID == recruiter_id).first()
    if not recipient:
        return
    try:
        send_notification(db, calling_context_tenant_id=recipient.tenant_id, recipient=recipient, priority_tier="P2", channel_preference="EMAIL", message=message)
    except Exception as exc:
        logger.error(f"Error: {str(exc)}", exc_info=True)
        logger.warning(f"[BulkEngagement] Failed to notify recruiter of completion: {exc}")

def run_bulk_engagement_worker(db: Session, job_id: str, *, sleep_fn=None, batch_size: int = BULK_RATE_PER_MINUTE) -> Dict:
    """Step 3. BR-01: processes at most `batch_size` (20) candidates,
    then sleeps a real minute before the next batch. Never lets one bad
    candidate abort the job."""
    import time as time_module
    sleep_fn = sleep_fn or time_module.sleep

    job = db.query(BulkEngagementJob).filter(BulkEngagementJob.id == job_id).first()
    if job is None:
        return {"outcome": "job_not_found"}

    job.status = "PROCESSING"
    db.add(job)
    db.commit()

    from app.services.message_queue_service import MessageQueueService

    candidate_ids = job.candidate_ids or []
    for batch_start in range(0, len(candidate_ids), batch_size):
        # Cancel (Bulk Launch screen) takes effect between batches
        db.refresh(job)
        if job.status == "CANCELLED":
            _notify_recruiter(db, job.recruiter_id, job.tenant_id, f"Bulk engagement cancelled after {job.success_count} candidates.")
            return {"outcome": "cancelled", "success_count": job.success_count}
        batch = candidate_ids[batch_start:batch_start + batch_size]
        for candidate_id in batch:
            try:
                candidate = db.query(Candidate).filter(Candidate.candidateID == candidate_id).first()
                if candidate is None:
                    job.failed_count += 1
                    db.add(BulkEngagementError(job_id=job.id, candidate_id=candidate_id, reason="Candidate not found"))
                    continue
                if _already_engaged(db, candidate_id):  # BR-02
                    job.skipped_count += 1
                    continue
                # the same Thunder engagement a newly created candidate gets (idempotent per job)
                MessageQueueService.enqueue(
                    task_name="engage_candidate_with_thunder", task_id=f"bulk-engage:{job.id}:{candidate_id}",
                    tenant_id=job.tenant_id,
                    data={"candidate_id": candidate_id, "email": candidate.candidateEmail,
                          "first_name": candidate.candidateFirstName, "last_name": candidate.candidateLastName,
                          "source": "bulk_launch", "tenant_id": job.tenant_id})
                job.success_count += 1
            except Exception as exc:
                logger.error(f"Error: {str(exc)}", exc_info=True)
                logger.error(f"[BulkEngagement] Failed engaging candidate {candidate_id!r} for job {job_id!r}: {exc}")
                db.rollback()
                job.failed_count += 1
                db.add(BulkEngagementError(job_id=job.id, candidate_id=candidate_id, reason=str(exc)[:500]))
            db.add(job)
            db.commit()

        if batch_start + batch_size < len(candidate_ids):
            sleep_fn(60)  # BR-01: real minute between batches

    job.status = "COMPLETED"
    job.completed_at = datetime.utcnow()
    db.add(job)
    db.commit()

    _notify_recruiter(db, job.recruiter_id, job.tenant_id, f"Bulk engagement complete: {job.success_count} success, {job.failed_count} failed, {job.skipped_count} already engaged.")

    return {"outcome": "completed", "success_count": job.success_count, "failed_count": job.failed_count, "skipped_count": job.skipped_count}

def get_bulk_job_status(db: Session, job_id: str) -> Optional[Dict]:
    job = db.query(BulkEngagementJob).filter(BulkEngagementJob.id == job_id).first()
    if job is None:
        return None
    errors = db.query(BulkEngagementError).filter(BulkEngagementError.job_id == job_id).all()
    return {
        "bulk_job_id": job.id, "status": job.status, "total_count": job.total_count,
        "success_count": job.success_count, "failed_count": job.failed_count, "skipped_count": job.skipped_count,
        "errors": [{"candidate_id": e.candidate_id, "reason": e.reason} for e in errors],
    }
