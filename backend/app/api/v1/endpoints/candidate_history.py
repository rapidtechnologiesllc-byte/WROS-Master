"""
Candidate History API
=====================
Provides a chronological audit trail / timeline for every candidate.

Routes:
  POST  /history/{candidate_id}         — log a new timeline event
  GET   /history/{candidate_id}         — get full history for a candidate
  GET   /history/{candidate_id}/latest  — get the most recent N events
"""

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_internal_user, require_resource_permission
from app.core.logging import logger
from app.models.candidate import Candidate
from app.models.candidate_history import CandidateHistory
from app.schemas.candidate_history import (
    VALID_EVENT_TYPES,
    CandidateHistoryCreateRequest,
    CandidateHistoryCreateResponse,
    CandidateHistoryListResponse,
    CandidateHistoryResponse,
)
from app.services.interview_scheduling_service import interview_numbers

router = APIRouter(prefix="/history", tags=["candidate-history"])

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# when an entry happened: its event time, but never after it was recorded (#669: entries written before 2026-12-10
# could carry a future time, the booked interview's start)
HAPPENED_AT = func.least(CandidateHistory.event_at, func.coalesce(CandidateHistory.createdAt, CandidateHistory.event_at))


def happened_at(h: CandidateHistory):
    if h.event_at is not None and h.createdAt is not None:
        return min(h.event_at, h.createdAt)
    return h.event_at or h.createdAt


def _to_response(h: CandidateHistory, numbers: Optional[dict] = None) -> CandidateHistoryResponse:
    return CandidateHistoryResponse(
        id=h.id,
        candidate_id=h.candidateID,
        event_type=h.event_type,
        note=h.note,
        performed_by_id=h.performed_by_id,
        performed_by_name=h.performed_by_name,
        job_id=h.job_id,
        interview_id=h.interview_id,
        interview_number=(numbers or {}).get(h.interview_id) if h.interview_id else None,
        offer_letter_id=h.offer_letter_id,
        event_at=happened_at(h),
        created_at=h.createdAt,
    )

def _get_candidate_or_404(candidate_id: str, db: Session) -> Candidate:
    candidate = db.query(Candidate).filter(Candidate.candidateID == candidate_id).first()
    if not candidate:
        raise HTTPException(
            status_code=404,
            detail=f"Candidate '{candidate_id}' not found.",
        )
    return candidate

# ---------------------------------------------------------------------------
# POST  /history/{candidate_id}  — create a new history event
# ---------------------------------------------------------------------------

@router.post(
    "/{candidate_id}",
    response_model=CandidateHistoryCreateResponse,
    status_code=201,
    dependencies=[Depends(require_resource_permission("candidates", "create"))],
    summary="Log a new timeline event for a candidate",
)
def create_candidate_history(
    candidate_id: str,
    request: CandidateHistoryCreateRequest,
    db: Session = Depends(get_db),
    user=Depends(get_current_internal_user),
):
    """
    Record a new event in the candidate's history / timeline.

    **event_type** must be one of:
    - `Applied` — candidate applied for a job
    - `Candidate Added` — candidate was added to the platform
    - `Candidate Edited` — candidate profile details were edited
    - `Screening` — HR screened the candidate
    - `Job Assigned` — candidate was assigned to a job
    - `Interview Scheduled` — interview has been scheduled
    - `Feedback Submitted` — interviewer feedback was submitted
    - `Interview Completed` — interview was conducted
    - `Interview Rescheduled` — interview was rescheduled
    - `Interview Cancelled` — interview was cancelled
    - `Candidate No Show` — candidate did not show up for the interview
    - `Preonboarding Document Rejected` — a pre-onboarding document was rejected
    - `Candidate Archived` — candidate was archived
    - `Candidate Restored` — candidate was restored from archive
    - `Offer Updated` — offer letter details were updated
    - `Preonboarding Approval` — pre-onboarding approval event
    - `Preonboarding` — general pre-onboarding action
    - `Preonboarding document verifiy` — a pre-onboarding document was verified
    - `Offer Released` — offer letter was generated & sent
    - `Offer Accepted` — candidate accepted the offer
    - `Offer Rejected` — candidate rejected the offer
    - `Pre-Onboarding` — pre-onboarding tasks started
    - `Onboarded` — candidate has joined
    - `Rejected` — candidate was rejected at any stage
    - `Custom` — any other freeform event (describe it in `note`)

    The `performed_by_id` / `performed_by_name` default to the calling user's
    details if not explicitly supplied in the request body.
    """
    # Validate candidate exists
    _get_candidate_or_404(candidate_id, db)

    # Validate event_type
    if request.event_type not in VALID_EVENT_TYPES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Invalid event_type '{request.event_type}'. "
                f"Allowed: {sorted(VALID_EVENT_TYPES)}"
            ),
        )

    # Resolve performer — fall back to the calling user if not supplied
    performed_by_id = request.performed_by_id or user.UserID
    performed_by_name = request.performed_by_name or user.UserName or user.UserEmail

    # history records what happened, so never a future time (#669: a booking was dated at the interview's time and
    # sat on top as the "latest update" after the interview had been moved)
    # screens send an ISO time with a zone ("...Z"); history is stored as naive UTC, so compare like with like
    # (an aware time against utcnow() raised TypeError: every screen's history write was a 500, #695)
    event_at = request.event_at
    if event_at is not None and event_at.tzinfo is not None:
        event_at = event_at.astimezone(timezone.utc).replace(tzinfo=None)
    event_at = min(event_at or datetime.utcnow(), datetime.utcnow())

    # An interview finishes once: the feedback that finished it already wrote this event.
    if request.event_type == "Interview Completed" and request.interview_id:
        written = db.query(CandidateHistory).filter(CandidateHistory.interview_id == request.interview_id,
                                                    CandidateHistory.event_type == request.event_type).first()
        if written:
            return CandidateHistoryCreateResponse(status="success", message="Already recorded.", event=_to_response(written))

    history_row = CandidateHistory(
        candidateID=candidate_id,
        event_type=request.event_type,
        note=request.note,
        performed_by_id=performed_by_id,
        performed_by_name=performed_by_name,
        job_id=request.job_id,
        interview_id=request.interview_id,
        offer_letter_id=request.offer_letter_id,
        event_at=event_at,
    )

    db.add(history_row)
    db.commit()
    db.refresh(history_row)

    logger.info(
        f"candidate_history — event '{request.event_type}' logged "
        f"for candidate '{candidate_id}' by '{performed_by_id}'"
    )

    return CandidateHistoryCreateResponse(
        status="success",
        message=f"Event '{request.event_type}' logged for candidate '{candidate_id}'.",
        event=_to_response(history_row),
    )

# ---------------------------------------------------------------------------
# GET  /history/{candidate_id}  — full timeline (paginated)
# ---------------------------------------------------------------------------

@router.get(
    "/event-types",
    dependencies=[Depends(require_resource_permission("candidates", "view"))],
    summary="Event types the history can hold (the History tab filter)",
)
def list_history_event_types() -> dict:
    """The same list event creation validates against, so the filter offers every type that
    can exist (it was a hardcoded copy in the frontend that lacked e.g. Candidate Added)."""
    from app.schemas.candidate_history import VALID_EVENT_TYPES

    return {"event_types": sorted(VALID_EVENT_TYPES)}


@router.get(
    "/{candidate_id}",
    response_model=CandidateHistoryListResponse,
    dependencies=[Depends(require_resource_permission("candidates", "view"))],
    summary="Get the full history / timeline for a candidate",
)
def get_candidate_history(
    candidate_id: str,
    db: Session = Depends(get_db),
    user=Depends(get_current_internal_user),
    event_type: Optional[str] = Query(
        default=None,
        description="Filter by event type (e.g. 'Interview Scheduled')",
    ),
    skip: int = Query(default=0, ge=0, description="Number of records to skip (for pagination)"),
    limit: int = Query(default=50, ge=1, le=200, description="Max records to return (1–200)"),
):
    """
    Returns the chronological timeline of events for a single candidate,
    ordered newest-first.

    **Optional query parameters:**
    - `event_type` — filter to a specific event type
    - `skip` / `limit` — standard pagination
    """
    _get_candidate_or_404(candidate_id, db)

    query = db.query(CandidateHistory).filter(
        CandidateHistory.candidateID == candidate_id
    )

    if event_type:
        query = query.filter(CandidateHistory.event_type == event_type)

    total = query.count()
    events = (
        query.order_by(HAPPENED_AT.desc(), CandidateHistory.id.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )

    numbers = interview_numbers(db, candidate_id)  # #642: "Interview 2" beside each interview's events
    return CandidateHistoryListResponse(
        candidate_id=candidate_id,
        total=total,
        events=[_to_response(e, numbers) for e in events],
    )

# ---------------------------------------------------------------------------
# GET  /history/{candidate_id}/latest  — last N events (convenience endpoint)
# ---------------------------------------------------------------------------

@router.get(
    "/{candidate_id}/latest",
    response_model=CandidateHistoryListResponse,
    dependencies=[Depends(require_resource_permission("candidates", "view"))],
    summary="Get the N most recent history events for a candidate",
)
def get_latest_candidate_history(
    candidate_id: str,
    db: Session = Depends(get_db),
    user=Depends(get_current_internal_user),
    n: int = Query(default=10, ge=1, le=100, description="How many recent events to return (1–100)"),
):
    """
    Convenience endpoint — returns the `n` most recent timeline events for a
    candidate. Useful for dashboards that show a summary card.
    """
    _get_candidate_or_404(candidate_id, db)

    total = (
        db.query(CandidateHistory)
        .filter(CandidateHistory.candidateID == candidate_id)
        .count()
    )
    events = (
        db.query(CandidateHistory)
        .filter(CandidateHistory.candidateID == candidate_id)
        .order_by(HAPPENED_AT.desc(), CandidateHistory.id.desc())
        .limit(n)
        .all()
    )

    numbers = interview_numbers(db, candidate_id)  # #642: "Interview 2" beside each interview's events
    return CandidateHistoryListResponse(
        candidate_id=candidate_id,
        total=total,
        events=[_to_response(e, numbers) for e in events],
    )
