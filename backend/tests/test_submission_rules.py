"""#762 submission and placement rules (pure functions, no database)."""
from datetime import date, datetime, timedelta

import pytest

from app.services.submission_rules import (
    can_submit_to_client,
    client_start_date_allowed,
    hiring_manager_answer_status,
    link_is_usable,
    onboarding_can_start,
)

NOW = datetime(2026, 12, 16, 9, 0, 0)


def test_external_submission_needs_bench():
    assert can_submit_to_client(on_bench=True) is True
    assert can_submit_to_client(on_bench=False) is False


def test_yes_answer_is_record_only_until_interview_accepted_by_both():
    assert hiring_manager_answer_status("SUBMITTED", "YES", interview_accepted_by_both=False) == "SUBMITTED"
    assert hiring_manager_answer_status("SUBMITTED", "YES", interview_accepted_by_both=True) == "CLIENT_INTERVIEW_REQUESTED"


def test_no_answer_never_changes_status():
    assert hiring_manager_answer_status("SUBMITTED", "NO", interview_accepted_by_both=True) == "SUBMITTED"


def test_unknown_answer_rejected():
    with pytest.raises(ValueError):
        hiring_manager_answer_status("SUBMITTED", "MAYBE", interview_accepted_by_both=True)


def test_link_usable_once_within_seven_days():
    assert link_is_usable(NOW, None, NOW + timedelta(days=7)) is True
    assert link_is_usable(NOW, None, NOW + timedelta(days=7, seconds=1)) is False


def test_link_not_usable_after_it_was_used():
    assert link_is_usable(NOW, NOW + timedelta(minutes=5), NOW + timedelta(hours=1)) is False


def test_onboarding_needs_internal_start_date():
    assert onboarding_can_start(None) is False
    assert onboarding_can_start(date(2027, 1, 4)) is True


@pytest.mark.parametrize("kwargs", [{"is_bu_leader": True, "has_hr_permission": False},
                                    {"is_bu_leader": False, "has_hr_permission": True}])
def test_client_start_date_by_bu_leader_or_hr_after_client_interview(kwargs):
    assert client_start_date_allowed(**kwargs, client_interview_passed=True) is True
    assert client_start_date_allowed(**kwargs, client_interview_passed=False) is False


def test_recruiter_cannot_set_client_start_date():
    assert client_start_date_allowed(is_bu_leader=False, has_hr_permission=False,
                                     client_interview_passed=True) is False
