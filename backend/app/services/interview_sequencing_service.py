"""
R-05 ("L1 must pass before L2 can be scheduled") applied to the legacy
interview-panel system (`app.models.user.InterviewPanel`/`Interview`/
`InterviewFeedback` -- the original "Schedule Interview" feature). This
is distinct from the newer, leveled `app.models.interview_pipeline.
SubmissionInterview` system, which already enforces R-05 for real in
`app.services.interview_service.create_interview()` -- this module does
not duplicate that, it closes the gap in the OTHER, older system the
Phase 3 doc names specifically ("the existing Onboarding Module code
has zero enforcement of it today").

This legacy system has no L1/L2 concept in its schema at all --
`round_name` is free text ("HR", "Technical", "Managerial", or anything
a caller sends), one `InterviewPanel` per candidate+round, with no
ordering field. Per the Development & Review Standard's own
verification wording ("create an L2 (or any round 2+) panel with zero
prior rounds logged -- must be rejected"), R-05 generalizes here to an
ORDINAL rule: a candidate's next panel cannot be created until their
most recently created prior panel has actually passed.

"Passed" is not an existing concept in this legacy system either --
`Interview.status` only tracks Scheduled/Completed/Cancelled, and
`InterviewFeedback.recommendation` (Hire/Hold/Reject) is per-interviewer,
never aggregated into a round-level decision anywhere in this codebase
(confirmed by reading `_check_and_auto_submit_for_hire()`, the one
existing piece of related automation -- it counts completed interviews,
it never looks at recommendation at all).

A round has passed when its verdict (app.services.interview_verdict_service)
is PASS: any "No Hire" fails it, all "Hire"/"Must Hire" passes it, and mixed
feedback goes to the hiring manager to decide. An L2 (management) round also
needs a passed L1 (technical) round.
"""
import logging
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.candidate import Candidate, CandidateStatus
from app.models.user import (
    CandidateAssignment,
    Interview,
    InterviewFeedback,
    InterviewPanel,
    Jobs,
    Users,
)

logger = logging.getLogger(__name__)

class PriorRoundNotPassed(Exception):
    """R-05: the candidate's most recent prior interview round has not
    been recorded as passed -- a new round cannot be scheduled yet."""

def screening_done(db: Session, candidate_id: str, job_id: Optional[str] = None) -> bool:
    """The hiring pipeline already counts the candidate as screened: screening passed or skipped, not required
    (Thunder engaged them), or a later round is on record (#657: a candidate at offer through L1/L2 with no screen
    decision was booked a screening call). The pipeline is the one record of that (hiring_pipeline_service)."""
    from app.models.hiring_pipeline import HiringPipeline
    from app.services.hiring_pipeline_service import is_screened

    query = db.query(HiringPipeline).filter(HiringPipeline.candidate_id == candidate_id)
    if job_id:
        query = query.filter(HiringPipeline.job_id == job_id)
    return any(is_screened(db, p) for p in query.all())


def _round_has_passed(db: Session, panel: InterviewPanel) -> bool:
    """A round passed when its verdict is PASS (see interview_verdict_service: computed from
    feedback -- any No Hire fails, all Hire/Must Hire passes -- or decided by the hiring
    manager when feedback is mixed). A screening round also counts once the pipeline has the
    candidate screened (CEO 2026-11-16: a screening call Thunder booked for someone already
    screened blocked their L1)."""
    from app.services.interview_verdict_service import verdict_for_panel

    verdict = verdict_for_panel(db, panel)
    if verdict.verdict == "PASS":
        return True
    return verdict.level == "SCREEN" and verdict.verdict == "PENDING" and screening_done(db, panel.candidate_id)

def enforce_interview_sequencing_gate(db: Session, candidate_id: str, level: str = None, job_id: str = None,
                                     before_panel: InterviewPanel = None) -> None:
    """
    R-05 at panel-creation time. The candidate's first panel is always
    allowed -- there is nothing to sequence against yet. Every
    subsequent panel requires the most recently created existing panel
    to have passed, per _round_has_passed() above. Raises
    PriorRoundNotPassed otherwise; callers must not catch this and
    proceed.

    before_panel: re-check for an existing panel (an interview being scheduled on it): only
    the rounds created before that panel count.
    """
    if level == "L2":
        from app.services.interview_verdict_service import level_passed

        if not level_passed(db, candidate_id, "L1", job_id) and not level_passed(db, candidate_id, "L1"):
            raise PriorRoundNotPassed(
                f"Candidate {candidate_id} has no passed L1 (technical) round -- an L2 "
                f"(management) round can only follow an L1 pass.")
    earlier = db.query(InterviewPanel).filter(InterviewPanel.candidate_id == candidate_id)
    if before_panel is not None:
        earlier = earlier.filter(InterviewPanel.id < before_panel.id)
    # a round that never took place does not stand in the way: all its interviews cancelled (#673: a cancelled
    # screening blocked every new booking), or none left at all -- deleted, or a booking that failed after the round
    # was created (#699: Parbeen's deleted screening blocked his L1). A round recorded as passed always counts.
    held = db.query(Interview.id).filter(Interview.panel_id == InterviewPanel.id, Interview.status != "Cancelled")
    most_recent = next((panel for panel in earlier.order_by(InterviewPanel.created_at.desc(), InterviewPanel.id.desc())
                        if db.query(held.filter(Interview.panel_id == panel.id).exists()).scalar()
                        or _round_has_passed(db, panel)), None)
    if most_recent is None:
        return  # first round -- nothing to sequence against

    if not _round_has_passed(db, most_recent):
        raise PriorRoundNotPassed(_waiting_message(db, most_recent))


def _waiting_message(db: Session, panel: InterviewPanel) -> str:
    from app.services.interview_verdict_service import _recommendations, verdict_for_panel

    name = panel.round_name or panel.level or "the previous round"
    verdict = verdict_for_panel(db, panel).verdict
    if verdict == "FAIL":
        return f"{name} (panel {panel.id}) was not passed, so the next round cannot be booked."
    if verdict == "NEEDS_DECISION":
        recs = _recommendations(db, panel.id) or []
        return (f"Waiting for the hiring manager to decide {name} (panel {panel.id}): the panel's feedback is "
                f"mixed ({', '.join(str(r) for r in recs)}). They record a Pass or Fail, then the next round can be booked.")
    return (f"Waiting for panel feedback on {name} (panel {panel.id}). The next round can be booked once the "
            f"round is decided.")

# ---------------------------------------------------------------------------
# S-102/HRMS-P207 -- Hiring Manager Candidate Review. app.schemas.interview's
# HMFeedbackDetail/HMInterviewRound/HMCandidateReviewItem/HMCandidateReview
# ListResponse were already fully defined but imported into interviews.py
# and wired to no route -- this is the real, missing aggregation behind
# them, using the exact same round-level Hire/Reject vocabulary
# _round_has_passed() above already established for this legacy interview
# system, not a second competing definition.
#
# "Must Hire" is a valid value in the schema's own comment but no doc read
# this session defines what earns it (a score threshold would be guessed,
# not grounded) -- this function never emits it, only Hire/Mixed/No
# Feedback. The BR "HM must view all feedback before approving" is NOT
# enforced here or at the existing PUT /status/{candidate_id} approval
# endpoint (out of scope for this gap-fill -- that's a pre-existing,
# separately-owned, tested endpoint); flagged, not silently added.
# ---------------------------------------------------------------------------

def _round_overall_recommendation(feedbacks: List[InterviewFeedback]) -> str:
    if not feedbacks:
        return "No Feedback"
    from app.services.interview_verdict_service import HIRE, NO_HIRE

    recommendations = {f.recommendation for f in feedbacks}
    if recommendations & NO_HIRE:
        return "No Hire"
    if recommendations <= HIRE:
        return "Hire"
    return "Mixed"

def get_hm_candidate_review_list(db: Session, hiring_manager: Users) -> dict:
    """Every candidate assigned to this hiring manager (CandidateAssignment.
    hiring_manager_id), with their full interview-round + feedback history.
    Returns a plain dict shaped exactly like HMCandidateReviewListResponse
    -- the API layer wraps it, this stays framework-agnostic."""
    assignments = (
        db.query(CandidateAssignment)
        .filter(CandidateAssignment.hiring_manager_id == hiring_manager.UserID)
        .all()
    )

    candidates = []
    for assignment in assignments:
        candidate = db.query(Candidate).filter(Candidate.candidateID == assignment.candidate_id).first()
        if candidate is None:
            continue

        status = (
            db.query(CandidateStatus)
            .filter(CandidateStatus.candidateID == candidate.candidateID)
            .order_by(CandidateStatus.updatedAt.desc())
            .first()
        )

        panels = (
            db.query(InterviewPanel)
            .filter(InterviewPanel.candidate_id == candidate.candidateID)
            .order_by(InterviewPanel.created_at.asc())
            .all()
        )

        job_title = None
        job_id = None
        completed_count = 0
        rounds = []
        for panel in panels:
            if panel.job_id and job_id is None:
                job_id = panel.job_id
                job = db.query(Jobs).filter(Jobs.jobID == panel.job_id).first()
                job_title = job.jobTitle if job else None

            interviews = db.query(Interview).filter(Interview.panel_id == panel.id).all()
            for interview in interviews:
                if interview.status == "Completed":
                    completed_count += 1

                feedback_rows = (
                    db.query(InterviewFeedback)
                    .filter(InterviewFeedback.interview_id == interview.id)
                    .all()
                )
                feedback_details = []
                for f in feedback_rows:
                    interviewer = db.query(Users).filter(Users.UserID == f.interviewer_id).first()
                    scores = [f.technical_score, f.communication_score, f.problem_solving_score, f.culture_fit_score]
                    valid_scores = [s for s in scores if s is not None]
                    feedback_details.append({
                        "feedback_id": f.id, "interviewer_id": f.interviewer_id,
                        "interviewer_name": interviewer.UserName if interviewer else "(unknown)",
                        "technical_score": f.technical_score, "communication_score": f.communication_score,
                        "problem_solving_score": f.problem_solving_score, "culture_fit_score": f.culture_fit_score,
                        "average_score": round(sum(valid_scores) / len(valid_scores), 2) if valid_scores else 0.0,
                        "comments": f.comments, "recommendation": f.recommendation, "submitted_at": f.submitted_at,
                    })

                rounds.append({
                    "interview_id": interview.id, "round_name": panel.round_name,
                    "start_time": interview.start_time, "end_time": interview.end_time,
                    "status": interview.status, "panel_id": panel.id,
                    "feedbacks": feedback_details,
                    "overall_recommendation": _round_overall_recommendation(feedback_rows),
                })

        candidates.append({
            "candidate_id": candidate.candidateID,
            "candidate_name": f"{candidate.candidateFirstName or ''} {candidate.candidateLastName or ''}".strip(),
            "candidate_email": candidate.candidateEmail,
            "candidate_mobile": candidate.candidateMobile,
            "candidate_experience": candidate.candidateExperience,
            "job_id": job_id, "job_title": job_title,
            "pipeline_status": status.piplineStatus if status else "Applied",
            "completed_interview_count": completed_count,
            "approval_endpoint": f"/status/{candidate.candidateID}",
            "interviews": rounds,
        })

    return {
        "hiring_manager_id": hiring_manager.UserID,
        "hiring_manager_name": hiring_manager.UserName or hiring_manager.UserID,
        "total_candidates": len(candidates),
        "candidates": candidates,
    }
