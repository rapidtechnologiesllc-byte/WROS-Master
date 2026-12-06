"""Every submission status has a deliberate eval label, and the labels mean what they say."""

import pytest

from evals.resume_match_labels import (
    EXCLUDED, EXTRACT_LABELLED_SUBMISSIONS_SQL, LABEL_BY_STATUS, NEGATIVE, POSITIVE,
    SUBMISSION_STATUSES, label_for_status,
)


def test_every_submission_status_has_a_label():
    missing = set(SUBMISSION_STATUSES) - set(LABEL_BY_STATUS)
    assert not missing, f"statuses with no eval decision: {sorted(missing)}"


def test_no_label_for_a_status_that_does_not_exist():
    stale = set(LABEL_BY_STATUS) - set(SUBMISSION_STATUSES)
    assert not stale, f"labels for statuses that no longer exist: {sorted(stale)}"


@pytest.mark.parametrize("status", ["CLIENT_INTERVIEW_REQUESTED", "OFFER_EXTENDED", "PLACED"])
def test_client_progression_is_positive(status):
    assert label_for_status(status) == POSITIVE


def test_client_rejection_is_negative():
    assert label_for_status("REJECTED_BY_CLIENT") == NEGATIVE


@pytest.mark.parametrize("status", ["SUBMITTED", "SHORTLISTED", "WITHDRAWN"])
def test_undecided_or_withdrawn_is_excluded(status):
    assert label_for_status(status) == EXCLUDED


def test_unknown_status_raises_instead_of_guessing():
    with pytest.raises(KeyError):
        label_for_status("NOT_A_STATUS")


def test_extract_query_only_selects_decided_statuses():
    for status in ("SUBMITTED", "SHORTLISTED", "WITHDRAWN"):
        assert f"'{status}'" not in EXTRACT_LABELLED_SUBMISSIONS_SQL
