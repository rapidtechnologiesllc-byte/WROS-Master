"""
Candidate ownership rules (#763, India Recruiter Incentive Addendum sections 3-4).

Rules, in plain terms:
  - Owner at creation = the referrer when a referral is recorded, otherwise the creator.
  - The 90-day owner window runs from the candidate's FIRST HRMS entry. Re-adds do not restart it.
  - Days 0-90: the owner is the recruiter the HRMS recognizes. After day 90 the candidate is an
    organization-wide resource that any recruiter may work.
  - The sourcing recruiter is the creator, set once, never changed. A referrer is never the sourcing
    recruiter (addendum E3). Sourcing attribution is permanent after onboarding.
  - Senior roles (Partner, BU Head, CEO, CFO) can be recruiters, but the automatic rotation never picks
    them. Manual assignment is still allowed.

Pure functions where possible so the rules are testable without a database.
"""
from datetime import datetime, timedelta
from typing import Optional

OWNERSHIP_WINDOW_DAYS = 90


# Sources that belong to the organization, not to one recruiter: online applications and referrals.
ORGANIZATION_SOURCES = frozenset({"Employee Referral", "EMPLOYEE_REFERRAL"})


def is_organization_sourced(source: Optional[str]) -> bool:
    return (source or "") in ORGANIZATION_SOURCES


def ownership_at_creation(creator_id: Optional[str], referrer_id: Optional[str], now: datetime,
                          source: Optional[str] = None) -> dict:
    """The ownership fields to store when a candidate is first entered in the HRMS.

    Online applicants and referrals belong to the organization: no individual owner (owner NULL).
    Otherwise the owner is the creator. A referrer never owns the candidate or counts as the
    sourcing recruiter (addendum E3)."""
    # Organization-owned: an employee referral, or a self-application with no recruiter who uploaded it.
    # A recruiter who uploads a resume (creator set) owns the candidate, even on the default form source.
    if is_organization_sourced(source) or not creator_id:
        # Organization-sourced: no owner and no sourcing recruiter, so no individual incentive attaches.
        return {
            "candidate_owner_id": None,
            "owner_since": None,
            "first_hrms_entry_at": now,
            "sourcing_recruiter_id": None,
        }
    return {
        "candidate_owner_id": creator_id,
        "owner_since": now if creator_id else None,
        "first_hrms_entry_at": now,
        "sourcing_recruiter_id": creator_id,
    }


def is_in_owner_window(first_hrms_entry_at: Optional[datetime], now: datetime) -> bool:
    """True while the candidate is inside the 90-day owner window (days 0-90 inclusive)."""
    if first_hrms_entry_at is None:
        return False
    return now - first_hrms_entry_at <= timedelta(days=OWNERSHIP_WINDOW_DAYS)


def effective_owner_id(candidate, now: datetime) -> Optional[str]:
    """The owner the candidate is assigned to right now, or None once the window has closed."""
    if is_in_owner_window(getattr(candidate, "first_hrms_entry_at", None), now):
        return getattr(candidate, "candidate_owner_id", None)
    return None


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
