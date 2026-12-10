from pydantic import AfterValidator, BaseModel, Field, PlainSerializer
from typing import Annotated, Optional, List
import logging
from datetime import datetime, timezone


# Interview times are stored as naive UTC (flash spec E16). Input with an offset is converted;
# input without one is taken as UTC. Output always says it is UTC ("...Z"), so a browser shows
# the viewer's local time instead of treating the value as local wall-clock time.
def _to_naive_utc(value: datetime) -> datetime:
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _utc_iso(value: datetime) -> str:
    return _to_naive_utc(value).isoformat() + "Z"


UtcDateTimeIn = Annotated[datetime, AfterValidator(_to_naive_utc)]
UtcDateTime = Annotated[datetime, PlainSerializer(_utc_iso, return_type=str, when_used="json")]

# ============================================
# Interview Panel Schemas
# ============================================
logger = logging.getLogger(__name__)

class InterviewPanelCreate(BaseModel):
    """Schema for creating a new interview panel"""
    candidate_id: str
    round_name: str = Field(..., description="Round name: HR, Technical, Managerial, etc.")
    job_id: Optional[str] = Field(None, description="Job the candidate is being interviewed for")
    level: Optional[str] = Field(
        None, description="SCREEN, L1 (technical), L2 (management) or OTHER. Inferred from round_name when omitted.")
    rehire_justification: Optional[str] = Field(
        None,
        description=(
            "Required only when the candidate has a past no-hire (Reject) outcome on "
            "record -- explains why they should be re-interviewed. Reviewed by AI, "
            "escalated to the hiring manager if not clearly justified."
        ),
    )

class InterviewPanelResponse(BaseModel):
    """Schema for interview panel response"""
    id: int
    candidate_id: str
    round_name: str
    job_id: Optional[str] = None
    job_title: Optional[str] = None
    created_at: datetime
    rehire_review_id: Optional[int] = Field(
        None, description="Set only when this panel was created via the rehire guard."
    )
    rehire_cleared_by: Optional[str] = Field(
        None, description="'AI' or 'Hiring Manager' -- only set when the rehire guard applied."
    )
    level: Optional[str] = None
    verdict: Optional[str] = None

class InterviewPanelWithDetails(BaseModel):
    """Schema for interview panel with member details"""
    id: int
    candidate_id: str
    candidate_name: str
    round_name: str
    job_id: Optional[str] = None
    job_title: Optional[str] = None
    created_at: datetime
    member_count: int
    interview_count: int

# ============================================
# Panel Member Schemas
# ============================================

class PanelMemberCreate(BaseModel):
    """Schema for assigning an interviewer to a panel"""
    panel_id: int
    interviewer_id: str

class PanelMemberResponse(BaseModel):
    """Schema for panel member response"""
    id: int
    panel_id: int
    interviewer_id: str
    diversity_warning: Optional[str] = Field(
        None,
        description="Set when this interviewer already served on a panel for this "
                    "same candidate on a different job -- assignment still succeeds, "
                    "this is advisory only.",
    )

class PanelMemberWithDetails(BaseModel):
    """Schema for panel member with interviewer details"""
    id: int
    panel_id: int
    interviewer_id: str
    interviewer_name: str
    interviewer_email: str
    interviewer_role: Optional[str] = None
    business_unit_name: Optional[str] = None

# ============================================
# Interview Schemas
# ============================================

class InterviewCreate(BaseModel):
    """Schema for creating a new interview"""
    panel_id: int
    candidate_id: str
    start_time: UtcDateTimeIn
    end_time: UtcDateTimeIn
    meeting_link: Optional[str] = None
    outlook_event_id: Optional[str] = None
    status: str = Field(default="Scheduled", description="Status: Scheduled, Completed, Cancelled")
    # ONLINE: HRMS creates the Teams meeting, recorded and transcribed (required); IN_PERSON; PHONE
    mode: str = Field(default="ONLINE", description="ONLINE | IN_PERSON | PHONE")

class InterviewUpdate(BaseModel):
    """Schema for updating an interview"""
    start_time: Optional[UtcDateTimeIn] = None
    end_time: Optional[UtcDateTimeIn] = None
    meeting_link: Optional[str] = None
    outlook_event_id: Optional[str] = None
    status: Optional[str] = None
    feedback_status: Optional[str] = None # pending, completed, cancelled
    reason: Optional[str] = None  # why it was rescheduled or cancelled (required to cancel): written in History

class InterviewResponse(BaseModel):
    """Schema for interview response"""
    id: int
    panel_id: int
    candidate_id: str
    start_time: UtcDateTime
    end_time: UtcDateTime
    meeting_link: Optional[str] = None
    outlook_event_id: Optional[str] = None
    status: str
    feedback_status: Optional[str] = None # pending, completed, cancelled
    mode: Optional[str] = None  # ONLINE | IN_PERSON | PHONE; None = booked before modes existed

class InterviewDetailedResponse(BaseModel):
    """Schema for detailed interview response with related data"""
    id: int
    panel_id: int
    panel_round_name: str
    # 2026-08-05 -- InterviewPanel.job_id already existed (a candidate can
    # be interviewed for more than one job, each panel/round tied to a
    # specific one) but was never surfaced here, so the frontend had no
    # way to group a candidate's interview history by job. Both nullable:
    # a panel with no job_id (legacy data) still returns real round info,
    # just ungrouped.
    job_id: Optional[str] = None
    job_title: Optional[str] = None
    candidate_id: str
    candidate_name: str
    candidate_email: str
    start_time: UtcDateTime
    end_time: UtcDateTime
    meeting_link: Optional[str] = None
    outlook_event_id: Optional[str] = None
    status: str
    feedback_count: int
    feedback_status: Optional[str] = None # pending, completed, cancelled
    # a logged (after the fact) interview: how it was held, its summary, whether a transcript is
    # attached, Claude's suggestion, and whether the candidate's 5+ years were unverified when logged
    meeting_platform: Optional[str] = None
    logged_summary: Optional[str] = None
    has_transcript: bool = False
    experience_unverified: bool = False
    suggested_recommendation: Optional[str] = None
    candidate_timezone: Optional[str] = None  # IANA, so the screen shows the candidate's own time too
    mode: Optional[str] = None
    number: Optional[int] = None  # the candidate's interviews numbered in the order they were booked (#642)
    cancel_reason: Optional[str] = None

# ============================================
# Interview Feedback Schemas
# ============================================

class InterviewFeedbackCreate(BaseModel):
    """Schema for creating interview feedback"""
    interview_id: int
    interviewer_id: str
    technical_score: int = Field(..., ge=0, le=10, description="Score from 0-10")
    communication_score: int = Field(..., ge=0, le=10, description="Score from 0-10")
    problem_solving_score: int = Field(..., ge=0, le=10, description="Score from 0-10")
    culture_fit_score: int = Field(..., ge=0, le=10, description="Score from 0-10")
    comments: Optional[str] = None
    recommendation: str = Field(..., description="No Hire, Not sure, Average, Hire or Must Hire")

class InterviewFeedbackUpdate(BaseModel):
    """Schema for updating interview feedback"""
    technical_score: Optional[int] = Field(None, ge=0, le=10)
    communication_score: Optional[int] = Field(None, ge=0, le=10)
    problem_solving_score: Optional[int] = Field(None, ge=0, le=10)
    culture_fit_score: Optional[int] = Field(None, ge=0, le=10)
    comments: Optional[str] = None
    recommendation: Optional[str] = None

class InterviewFeedbackResponse(BaseModel):
    """Schema for interview feedback response"""
    id: int
    interview_id: int
    interviewer_id: str
    technical_score: Optional[int] = None
    communication_score: Optional[int] = None
    problem_solving_score: Optional[int] = None
    culture_fit_score: Optional[int] = None
    comments: Optional[str] = None
    recommendation: str
    submitted_at: datetime

class InterviewFeedbackWithDetails(BaseModel):
    """Schema for feedback with interviewer details"""
    id: int
    interview_id: int
    interviewer_id: str
    interviewer_name: str
    interviewer_email: str
    technical_score: Optional[int] = None
    communication_score: Optional[int] = None
    problem_solving_score: Optional[int] = None
    culture_fit_score: Optional[int] = None
    average_score: Optional[float] = None
    comments: Optional[str] = None
    recommendation: str
    submitted_at: datetime

# ============================================
# Filter and Query Schemas
# ============================================

class InterviewFilterParams(BaseModel):
    """Schema for filtering interviews"""
    candidate_id: Optional[str] = None
    panel_id: Optional[int] = None
    job_id: Optional[str] = None
    status: Optional[str] = None
    start_date: Optional[datetime] = None
    end_date: Optional[datetime] = None

class InterviewStatistics(BaseModel):
    """Schema for interview statistics"""
    total_interviews: int
    scheduled: int
    completed: int
    cancelled: int
    total_panels: int
    total_feedback: int
    average_feedback_score: Optional[float] = None

# ============================================
# Candidate Interview History
# ============================================

class CandidateInterviewHistory(BaseModel):
    """Schema for candidate's complete interview history"""
    candidate_id: str
    candidate_name: str
    candidate_email: str
    total_interviews: int
    scheduled_interviews: int
    completed_interviews: int
    cancelled_interviews: int
    interviews: List[InterviewDetailedResponse]

# ============================================
# Interviewer Workload
# ============================================

class InterviewerWorkload(BaseModel):
    """Schema for interviewer workload statistics"""
    interviewer_id: str
    interviewer_name: str
    interviewer_email: str
    total_panels: int
    total_interviews: int
    scheduled_interviews: int
    completed_interviews: int
    feedback_submitted: int
    upcoming_interviews: List[InterviewDetailedResponse]

# ============================================
# My Interviews (Panel Member view)
# ============================================

class MyInterviewFeedback(BaseModel):
    """Feedback submitted by the current panel member for a completed interview"""
    feedback_id: int
    technical_score: Optional[int] = None
    communication_score: Optional[int] = None
    problem_solving_score: Optional[int] = None
    culture_fit_score: Optional[int] = None
    average_score: Optional[float] = None
    comments: Optional[str] = None
    recommendation: str
    submitted_at: datetime

class MyInterviewItem(BaseModel):
    """A single interview entry as seen by the current panel member"""
    interview_id: int
    panel_id: int
    round_name: str
    candidate_id: str
    candidate_name: str
    candidate_email: str
    start_time: UtcDateTime
    end_time: UtcDateTime
    meeting_link: Optional[str] = None
    status: str
    feedback_submitted: bool
    my_feedback: Optional[MyInterviewFeedback] = None

class MyInterviewsResponse(BaseModel):
    """Response for 'Get My Interviews' endpoint"""
    interviewer_id: str
    interviewer_name: str
    total_interviews: int
    pending_feedback: int
    interviews: List[MyInterviewItem]

# ============================================
# Common Response Schemas
# ============================================

class DeleteResponse(BaseModel):
    """Schema for delete operation response"""
    status: str = "Success"
    message: str

class BulkDeleteResponse(BaseModel):
    """Schema for bulk delete operation response"""
    status: str = "Success"
    message: str
    deleted_count: int

# ============================================
# Hiring Manager Candidate Review
# ============================================

class HMFeedbackDetail(BaseModel):
    """Single interviewer's feedback on one interview round."""
    feedback_id: int
    interviewer_id: str
    interviewer_name: str
    technical_score: Optional[int] = None
    communication_score: Optional[int] = None
    problem_solving_score: Optional[int] = None
    culture_fit_score: Optional[int] = None
    average_score: Optional[float] = None
    comments: Optional[str] = None
    recommendation: str
    submitted_at: datetime

class HMInterviewRound(BaseModel):
    """One completed interview round with all its feedback entries."""
    interview_id: int
    round_name: str
    start_time: UtcDateTime
    end_time: UtcDateTime
    status: str
    panel_id: int
    feedbacks: List[HMFeedbackDetail]
    overall_recommendation: str  # "Hire" | "Must Hire" | "Mixed" | "No Feedback"

class HMCandidateReviewItem(BaseModel):
    """Full interview summary for one candidate — used by Hiring Manager review list."""
    candidate_id: str
    candidate_name: str
    candidate_email: str
    candidate_mobile: Optional[str] = None
    candidate_experience: Optional[str] = None
    job_id: Optional[str] = None
    job_title: Optional[str] = None
    pipeline_status: str
    completed_interview_count: int
    approval_endpoint: str   # convenience: the POST path to approve/reject
    interviews: List[HMInterviewRound]

class HMCandidateReviewListResponse(BaseModel):
    """Response for the Hiring Manager candidate review list endpoint."""
    hiring_manager_id: str
    hiring_manager_name: str
    total_candidates: int
    candidates: List[HMCandidateReviewItem]

# ============================================
# Rehire Guard Schemas (2026-08-05)
# ============================================

class RehireReviewResponse(BaseModel):
    """A single rehire-guard review row."""
    id: int
    candidate_id: str
    candidate_name: Optional[str] = None
    round_name: str
    job_id: Optional[str] = None
    job_title: Optional[str] = None
    requested_by: Optional[str] = None
    requested_by_name: Optional[str] = None
    justification: str
    past_no_hire_panel_ids: Optional[List[int]] = None
    status: str  # PENDING_HM_APPROVAL | AI_CLEARED | APPROVED | REJECTED
    ai_decision: Optional[str] = None
    ai_reasoning: Optional[str] = None
    ai_confidence: Optional[float] = None
    decided_by: Optional[str] = None
    decided_at: Optional[datetime] = None
    decision_note: Optional[str] = None
    resulting_panel_id: Optional[int] = None
    created_at: datetime

class RehireReviewListResponse(BaseModel):
    total: int
    reviews: List[RehireReviewResponse]

class RehireReviewDecideRequest(BaseModel):
    decision: str = Field(..., description="'approve' or 'reject'")
    note: Optional[str] = None


class RoundLevelRequest(BaseModel):
    level: str = Field(..., description="SCREEN, L1, L2 or OTHER")


class RoundVerdictRequest(BaseModel):
    verdict: str = Field(..., description="PASS or FAIL")
    rationale: Optional[str] = None


class RoundVerdictResponse(BaseModel):
    panel_id: int
    candidate_id: str
    job_id: Optional[str] = None
    round_name: Optional[str] = None
    level: str
    verdict: str
    source: str
    decided_by_user_id: Optional[str] = None
    decided_at: Optional[datetime] = None
    rationale: Optional[str] = None
