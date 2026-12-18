"""
#763 candidate ownership rules (pure functions, no database).

Covers: owner at creation (referrer or creator), sourcing recruiter fixed at creation,
the 90-day window from first HRMS entry, and the owner used inside the window only.
"""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.services.candidate_ownership_rules import (
    OWNERSHIP_WINDOW_DAYS,
    effective_owner_id,
    is_in_owner_window,
    onboarding_incentive_recipient,
    ownership_at_creation,
)

NOW = datetime(2026, 12, 16, 9, 0, 0)


@pytest.fixture
def db(test_db_engine):
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


def test_owner_is_creator_without_referral():
    fields = ownership_at_creation("creator-1", None, NOW)
    assert fields["candidate_owner_id"] == "creator-1"
    assert fields["sourcing_recruiter_id"] == "creator-1"


def test_online_applicant_belongs_to_organization():
    fields = ownership_at_creation(None, None, NOW, source="form_submission")
    assert fields["candidate_owner_id"] is None
    assert fields["owner_since"] is None
    assert fields["sourcing_recruiter_id"] is None


def test_recruiter_uploaded_resume_is_owned_by_the_uploader():
    # Default form source, but a recruiter uploaded the resume: the uploader owns and sources it
    fields = ownership_at_creation("uploader-3", None, NOW, source="form_submission")
    assert fields["candidate_owner_id"] == "uploader-3"
    assert fields["sourcing_recruiter_id"] == "uploader-3"


def test_referral_belongs_to_organization_with_no_sourcing_recruiter():
    # Referred candidates belong to the organization (CEO), with no sourcing recruiter (CEO: none)
    fields = ownership_at_creation("creator-1", None, NOW, source="Employee Referral")
    assert fields["candidate_owner_id"] is None
    assert fields["sourcing_recruiter_id"] is None


def test_window_stamps_first_hrms_entry_and_owner_since():
    fields = ownership_at_creation("creator-1", None, NOW)
    assert fields["first_hrms_entry_at"] == NOW
    assert fields["owner_since"] == NOW


def test_window_open_on_day_zero_and_day_ninety():
    assert is_in_owner_window(NOW, NOW)
    assert is_in_owner_window(NOW, NOW + timedelta(days=OWNERSHIP_WINDOW_DAYS))


def test_window_closed_after_day_ninety():
    assert not is_in_owner_window(NOW, NOW + timedelta(days=OWNERSHIP_WINDOW_DAYS, seconds=1))


def test_window_closed_when_never_entered_in_hrms():
    assert not is_in_owner_window(None, NOW)


def test_effective_owner_inside_window_and_none_after():
    candidate = SimpleNamespace(first_hrms_entry_at=NOW, candidate_owner_id="owner-7")
    assert effective_owner_id(candidate, NOW + timedelta(days=10)) == "owner-7"
    assert effective_owner_id(candidate, NOW + timedelta(days=91)) is None


def test_senior_role_is_rotation_exempt_but_junior_is_not(db):
    # #763 R10: Partner / BU Head / CEO / CFO are never picked by the rotation.
    from tests.scope_fixtures import person, scoped_role
    from app.services.candidate_ownership_rules import is_rotation_exempt

    senior = scoped_role(db)  # hierarchy 16: partner-level
    junior_role = scoped_role(db)
    junior_role.hierarchy_level = 3
    senior_user = person(db, senior, "Partner")
    junior_user = person(db, junior_role, "Recruiter")
    db.flush()
    assert is_rotation_exempt(db, senior_user) is True
    assert is_rotation_exempt(db, junior_user) is False


def test_thunder_converts_on_applied_job_gets_incentive():
    assert onboarding_incentive_recipient(onboarding_job_id="J1", applied_job_id="J1",
                                          submitter_id=None, converted_by_thunder=True) == "THUNDER"


def test_recruiter_submission_to_other_job_gets_incentive_even_for_online_applicant():
    # Applied online to J1; a recruiter submitted to J2, and J2 converted to onboarding
    assert onboarding_incentive_recipient(onboarding_job_id="J2", applied_job_id="J1",
                                          submitter_id="rec-5", converted_by_thunder=False) == "rec-5"


def test_thunder_conversion_on_other_job_falls_to_that_jobs_submitter():
    assert onboarding_incentive_recipient(onboarding_job_id="J2", applied_job_id="J1",
                                          submitter_id="rec-5", converted_by_thunder=True) == "rec-5"


def test_no_submitter_and_no_thunder_means_no_recipient():
    assert onboarding_incentive_recipient(onboarding_job_id="J2", applied_job_id="J1",
                                          submitter_id=None, converted_by_thunder=False) is None


def test_reentry_does_not_restart_window():
    # The window is anchored to first_hrms_entry_at; a later edit must not move it.
    candidate = SimpleNamespace(first_hrms_entry_at=NOW, candidate_owner_id="owner-7")
    later = NOW + timedelta(days=91)
    assert effective_owner_id(candidate, later) is None
