"""
Submission and placement rules for #762 (answers from the CEO, 2026-12-16).

- An initial submission is internal. The candidate is hired, goes on the bench, and only then can
  be submitted to a client. So an external (client) submission needs the candidate on the bench.
- The hiring manager's Yes/No answer by email is recorded only. The status changes when the
  interview is scheduled and accepted by both sides, not on the answer itself.
- Yes/No email links are single-use and valid for 7 days.
- The HRBP sets the internal start date, and it is mandatory before onboarding. The client start
  date is entered by the BU head or the HRBP, after the client interview.
"""
from datetime import datetime, timedelta
from typing import Optional

HIRING_MANAGER_LINK_TTL = timedelta(days=7)


def can_submit_to_client(*, on_bench: bool) -> bool:
    """An external (client) submission is allowed only once the candidate is on the bench."""
    return bool(on_bench)


def hiring_manager_answer_status(current_status: str, answer: str, *, interview_accepted_by_both: bool,
                                 interview_requested_status: str = "CLIENT_INTERVIEW_REQUESTED") -> str:
    """Record-only: a Yes or No answer never changes the status by itself.

    The status moves to Interview requested only once the interview is scheduled and accepted by both.
    """
    if answer not in ("YES", "NO"):
        raise ValueError(f"answer must be YES or NO, got {answer!r}")
    if answer == "YES" and interview_accepted_by_both:
        return interview_requested_status
    return current_status


def link_is_usable(issued_at: datetime, used_at: Optional[datetime], now: datetime) -> bool:
    """A Yes/No link works once, and only within 7 days of being issued."""
    if used_at is not None:
        return False
    return now - issued_at <= HIRING_MANAGER_LINK_TTL


def onboarding_can_start(internal_start_date) -> bool:
    """A start date is mandatory to onboard a candidate."""
    return internal_start_date is not None


def client_start_date_allowed(*, may_enter_start_date: bool, client_interview_passed: bool) -> bool:
    """The client start date is entered only by someone whose role template grants it (the caller checks the
    permission; authority is never decided by a role's name), and only after the client interview."""
    return bool(may_enter_start_date) and bool(client_interview_passed)
