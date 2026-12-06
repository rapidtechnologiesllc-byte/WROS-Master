"""Ground-truth labels for resume-to-job matching, taken from recruiter and client decisions.

A submission's status is the client's judgment of a candidate for a job. This module turns each
status into one of three outcomes. It is the only place that decides what counts as a correct match,
so changes to the labels are reviewed here and nowhere else.

POSITIVE  - the client moved the candidate forward (interview, offer, or placement).
NEGATIVE  - the client rejected the candidate.
EXCLUDED  - no judgment was made (SUBMITTED), or the recruiter withdrew it (WITHDRAWN), or the
            status is too ambiguous to label (SHORTLISTED: the client has looked but not decided).

Every status in SUBMISSION_STATUSES must appear in LABEL_BY_STATUS. A test enforces that, so a new
status cannot silently enter the eval set without a decision.
"""

from app.models.submission import SUBMISSION_STATUSES

POSITIVE = "positive"
NEGATIVE = "negative"
EXCLUDED = "excluded"

LABEL_BY_STATUS = {
    "SUBMITTED": EXCLUDED,
    "SHORTLISTED": EXCLUDED,
    "CLIENT_INTERVIEW_REQUESTED": POSITIVE,
    "OFFER_EXTENDED": POSITIVE,
    "PLACED": POSITIVE,
    "REJECTED_BY_CLIENT": NEGATIVE,
    "WITHDRAWN": EXCLUDED,
}


def label_for_status(status: str) -> str:
    """Return the eval label for a submission status. Unknown statuses raise rather than guess."""
    if status not in LABEL_BY_STATUS:
        raise KeyError(f"submission status {status!r} has no eval label; decide it in LABEL_BY_STATUS")
    return LABEL_BY_STATUS[status]


# SQL that builds the labelled set. Score at submission time, not later: a score recomputed after
# the client's decision leaks the answer into the input.
EXTRACT_LABELLED_SUBMISSIONS_SQL = """
SELECT s.id AS submission_id,
       s.candidate_id,
       s.demand_id AS job_id,
       s.status,
       s.submitted_at
FROM submissions s
WHERE s.status IN ('CLIENT_INTERVIEW_REQUESTED', 'OFFER_EXTENDED', 'PLACED', 'REJECTED_BY_CLIENT')
ORDER BY s.submitted_at
"""

__all__ = ["POSITIVE", "NEGATIVE", "EXCLUDED", "LABEL_BY_STATUS", "label_for_status",
           "EXTRACT_LABELLED_SUBMISSIONS_SQL", "SUBMISSION_STATUSES"]
