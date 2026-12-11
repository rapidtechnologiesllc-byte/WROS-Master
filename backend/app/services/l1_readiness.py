"""Every requirement for booking an interview, in one place (#709, CEO 2026-12-10).

Every round (screening included):
- not rejected in the last 90 days (the no-contact period; before #709 the interview was booked and its invitation
  silently held);
- not archived;
- a real email address (the Teams invitation goes there);
- the job, when there is one, is open.

An L1 also needs:
- 5+ years of experience (the CEO rule, also checked by require_experience);
- the screening call done (where the recruiter confirms the experience, CEO 2026-11-27);
- the identity check passed (Aadhaar and PAN; candidates in India added from IDENTITY_CHECK_REQUIRED_FROM);
- no other upcoming L1 for the same job.

blockers() lists what is unmet, each with its reason, for the schedule form; require_ready() refuses a booking with
all of them at once. Both are used by every booking path (interview_scheduling_service: the schedule form, Flash, Thunder).
"""
import logging
from datetime import datetime
from typing import Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.user import Interview, InterviewPanel, Jobs

logger = logging.getLogger(__name__)

CLOSED_JOB_STATUSES = ("closed", "cancelled", "canceled", "filled", "deleted", "inactive")


def _blocker(rule: str, message: str) -> Dict[str, str]:
    return {"rule": rule, "message": message}


def _general(db: Session, candidate: Candidate, job_id: Optional[str]) -> List[Dict[str, str]]:
    from app.core.email_policy import is_non_person_email
    from app.services.candidate_contact_policy import is_archived, rejection_cooldown_until
    from app.services.linkedin_pipeline_task_service import is_placeholder_email

    found = []
    until = rejection_cooldown_until(db, candidate.candidateID)
    if until is not None:
        found.append(_blocker("rejected_recently", f"The candidate was rejected less than 90 days ago: no interview "
                                                   f"before {until:%d %b %Y}."))
    if is_archived(db, candidate.candidateID):
        found.append(_blocker("archived", "The candidate is archived: unarchive them first."))
    email = candidate.candidateEmail
    if not email or is_placeholder_email(email) or is_non_person_email(email):
        found.append(_blocker("no_email", "The candidate has no real email address, so the invitation cannot reach "
                                          "them: add it on the profile."))
    if job_id:
        job = db.query(Jobs).filter(Jobs.jobID == job_id).first()
        if job is None or job.is_deleted or (job.jobStatus or "").lower() in CLOSED_JOB_STATUSES:
            state = "deleted" if job is None or job.is_deleted else job.jobStatus
            found.append(_blocker("job_closed", f"The job is {state}: interviews are only booked for open jobs."))
    return found


def _upcoming_l1(db: Session, candidate_id: str, job_id: Optional[str], panel: Optional[InterviewPanel]):
    from app.services.interview_scheduling_service import _panel_level

    query = db.query(Interview, InterviewPanel).join(InterviewPanel, Interview.panel_id == InterviewPanel.id).filter(
        Interview.candidate_id == candidate_id, Interview.status == "Scheduled",
        Interview.start_time > datetime.utcnow())
    if job_id:
        query = query.filter(InterviewPanel.job_id == job_id)
    if panel is not None and panel.id is not None:
        query = query.filter(InterviewPanel.id != panel.id)
    return next((interview for interview, other in query.all() if _panel_level(db, other) == "L1"), None)


def _screened(db: Session, candidate_id: str, job_id: Optional[str]) -> bool:
    """The pipeline counts the candidate as screened, or a screening round is recorded as passed (a candidate with no
    pipeline yet). Screening confirms the candidate's own experience, so it counts for any job."""
    from app.services.interview_sequencing_service import screening_done
    from app.services.interview_verdict_service import candidate_verdicts

    if screening_done(db, candidate_id):  # the candidate's screening, whichever job it was for (one open pipeline)
        return True
    return any(v.level == "SCREEN" and v.verdict == "PASS" for _, v in candidate_verdicts(db, candidate_id))


def _l1(db: Session, candidate: Candidate, job_id: Optional[str], panel: Optional[InterviewPanel],
        include_experience: bool) -> List[Dict[str, str]]:
    from app.services.identity_check_service import PASS, identity_required, run_identity_check
    from app.services.submission_service import check_experience_eligibility

    found = []
    if include_experience:
        experience = check_experience_eligibility(candidate)
        if not experience["is_eligible"]:
            found.append(_blocker("experience", experience["message"]))
    if not _screened(db, candidate.candidateID, job_id):
        found.append(_blocker("not_screened", "The screening call is not done: the recruiter confirms the experience "
                                              "there before any L1."))
    if identity_required(candidate):
        check = run_identity_check(db, candidate)
        if check.status != PASS:
            detail = "; ".join(check.reasons or []) or f"score {check.score}"
            found.append(_blocker("identity", f"Identity not verified ({check.status.lower()}, {check.score}/100): "
                                              f"{detail}."))
    other = _upcoming_l1(db, candidate.candidateID, job_id, panel)
    if other is not None:
        found.append(_blocker("l1_already_booked", f"An L1 is already booked for {other.start_time:%d %b %Y %H:%M} "
                                                   f"UTC: reschedule that one instead."))
    return found


def blockers(db: Session, candidate: Candidate, level: Optional[str], job_id: Optional[str] = None,
             panel: Optional[InterviewPanel] = None, include_experience: bool = True) -> List[Dict[str, str]]:
    """Every unmet requirement for booking this round (empty: it may be booked)."""
    found = _general(db, candidate, job_id)
    if (level or "").upper() == "L1":
        found += _l1(db, candidate, job_id, panel, include_experience)
    return found


def require_ready(db: Session, candidate: Candidate, level: Optional[str], job_id: Optional[str] = None,
                  panel: Optional[InterviewPanel] = None) -> None:
    """Refuse the booking (400) with every unmet requirement. The experience rule is left to require_experience,
    which runs first. When the identity check is what is missing, Thunder asks the candidate for it."""
    found = blockers(db, candidate, level, job_id, panel, include_experience=False)
    if not found:
        return
    if any(b["rule"] == "identity" for b in found):
        ask_for_identity_documents(db, candidate)
    round_label = "the L1" if (level or "").upper() == "L1" else "this interview"
    raise HTTPException(status_code=400, detail=f"Can't book {round_label} yet: "
                                                + " ".join(b["message"] for b in found))


def ask_for_identity_documents(db: Session, candidate: Candidate) -> Optional[str]:
    """Email the candidate (once) to fill in their Aadhaar and PAN with a copy of each card, when something is
    missing (a mismatch is for the recruiter to sort out, not an automatic email)."""
    from app.models.candidate_identity_check import CandidateIdentityCheck
    from app.services.identity_check_service import INCOMPLETE
    from app.services.thunder_mail.candidate_notices import ID_DOCUMENTS, queue_notice, safely

    check = db.query(CandidateIdentityCheck).filter(CandidateIdentityCheck.candidate_id == candidate.candidateID).first()
    if check is None or check.status != INCOMPLETE:
        return None
    return safely("identity documents request", queue_notice, db, candidate, ID_DOCUMENTS, "identity")


def readiness_note(db: Session, candidate: Candidate, level: Optional[str], job_id: Optional[str]) -> Optional[str]:
    """For an interview recorded after the fact (logged, or set up in Outlook): the facts are kept, and what was not
    met is written on the history (None when everything was)."""
    try:
        found = blockers(db, candidate, level, job_id)
    except Exception as exc:
        logger.error(f"[L1Readiness] could not check {candidate.candidateID}: {exc}", exc_info=True)
        return f"requirements could not be checked: {exc}"
    return "not met when it was held: " + " ".join(b["message"] for b in found) if found else None
