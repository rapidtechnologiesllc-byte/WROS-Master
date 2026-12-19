"""
Candidate ownership rules (#813, replaces the #763 rules; CEO 2026-12-18).

Two people are shown on a candidate:
  - Owner: the person who brought the candidate in (uploaded, added, or referred). For an import, the person
    who ran it. An online application with no person has no owner (organization).
  - Recruiter: the person who submitted the candidate to a job.

Effective owner, right now:
  - No job submission yet: the owner stays the person who brought the candidate in.
  - Submitted and still active on the job (SUBMITTED ... PLACED): the recruiter is the owner.
  - Submission rejected by the client or withdrawn (the candidate is no longer active on the job):
    the organization is the owner.
  - Submitted more than OWNERSHIP_WINDOW_DAYS (90) after upload: the recruiter is recorded as the owner
    (candidate_owner_id moves to the recruiter at submission). Interpretation pending CEO confirmation (#813).

Incentive attribution is unchanged: the recruiter who submitted the candidate to the onboarding job.

Pure functions where possible so the rules are testable without a database.
"""
from datetime import datetime, timedelta
from typing import Optional

OWNERSHIP_WINDOW_DAYS = 90

# Submission statuses (app.models.submission): active on the job, or no longer active.
ACTIVE_JOB_STATUSES = frozenset({
    "SUBMITTED", "SHORTLISTED", "CLIENT_INTERVIEW_REQUESTED", "OFFER_EXTENDED", "PLACED",
})
INACTIVE_JOB_STATUSES = frozenset({"REJECTED_BY_CLIENT", "WITHDRAWN"})

# An online application has no person behind it: it belongs to the organization.
ORGANIZATION_SOURCES = frozenset({"Online Application", "ONLINE_APPLICATION", "Career Site", "CAREER_SITE"})


def is_organization_sourced(source: Optional[str]) -> bool:
    return (source or "") in ORGANIZATION_SOURCES


def ownership_at_creation(creator_id: Optional[str], referrer_id: Optional[str], now: datetime,
                          source: Optional[str] = None) -> dict:
    """The ownership fields to store when a candidate is first entered in the HRMS.

    The owner is the referrer when there is one, otherwise the person who entered the candidate. No person
    at all (an online application) means the organization owns the candidate."""
    owner = referrer_id or creator_id
    if is_organization_sourced(source) or not owner:
        return {"candidate_owner_id": None, "owner_since": None, "first_hrms_entry_at": now}
    return {"candidate_owner_id": owner, "owner_since": now, "first_hrms_entry_at": now}


def is_submitted_late(first_hrms_entry_at: Optional[datetime], submitted_at: datetime) -> bool:
    """True when the submission came more than OWNERSHIP_WINDOW_DAYS after the candidate was uploaded."""
    if first_hrms_entry_at is None:
        return False
    return submitted_at - first_hrms_entry_at > timedelta(days=OWNERSHIP_WINDOW_DAYS)


def effective_owner_id(candidate, latest_submission) -> Optional[str]:
    """The owner the candidate has right now.

    latest_submission is the candidate's most recent Submission, or None when never submitted."""
    if latest_submission is None:
        return getattr(candidate, "candidate_owner_id", None)
    if latest_submission.status in INACTIVE_JOB_STATUSES:
        return None
    if latest_submission.status in ACTIVE_JOB_STATUSES:
        return latest_submission.submitted_by_user_id
    return getattr(candidate, "candidate_owner_id", None)


def recruiter_id(latest_submission) -> Optional[str]:
    """The recruiter: who submitted the candidate to a job (the latest submission)."""
    return latest_submission.submitted_by_user_id if latest_submission is not None else None


def latest_submission(db, candidate_id: str):
    """The candidate's most recent Submission, or None."""
    from app.models.submission import Submission

    return (db.query(Submission).filter(Submission.candidate_id == candidate_id)
            .order_by(Submission.submitted_at.desc()).first())


THUNDER_RECIPIENT = "THUNDER"


def onboarding_incentive_recipient(*, onboarding_job_id, applied_job_id, submitter_id, converted_by_thunder: bool):
    """Who receives the recruitment incentive when a candidate is onboarded (E8).

    - Thunder converted the candidate on the job they applied to: Thunder receives it.
    - Otherwise the recruiter who submitted the candidate to the onboarding job receives it,
      even when that job is not the one the candidate applied to online (CEO).
    - None when nobody submitted the candidate to the onboarding job.
    """
    if converted_by_thunder and onboarding_job_id is not None and onboarding_job_id == applied_job_id:
        return THUNDER_RECIPIENT
    return submitter_id


def is_rotation_exempt(db, user) -> bool:
    """Senior roles are never picked by the automatic rotation (#763 rule R10). Role templates only."""
    from app.core import authority

    return any(
        check(db, user)
        for check in (authority.is_partner, authority.is_bu_leader, authority.is_ceo, authority.is_finance_leader)
    )
