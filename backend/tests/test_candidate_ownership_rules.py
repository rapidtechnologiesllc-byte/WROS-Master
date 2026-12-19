"""#813 candidate ownership rules (pure functions, no database; the rotation check uses the role fixtures).

Covers: owner at creation (referrer, else the person who entered the candidate, else the organization),
the recruiter (who submitted), effective owner by submission status, the 90-day stamp at submission,
and the unchanged rotation exemption and onboarding incentive."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.services.candidate_ownership_rules import (
    OWNERSHIP_WINDOW_DAYS,
    effective_owner_id,
    is_submitted_late,
    onboarding_incentive_recipient,
    ownership_at_creation,
    recruiter_id,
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


def _submission(status, by="rec-5"):
    return SimpleNamespace(status=status, submitted_by_user_id=by)


# --- owner at creation -------------------------------------------------------------------------

def test_owner_is_the_person_who_entered_the_candidate():
    fields = ownership_at_creation("creator-1", None, NOW)
    assert fields["candidate_owner_id"] == "creator-1"
    assert fields["owner_since"] == NOW


def test_referrer_is_the_owner_over_the_person_who_entered_the_candidate():
    fields = ownership_at_creation("creator-1", "referrer-2", NOW, source="Employee Referral")
    assert fields["candidate_owner_id"] == "referrer-2"


def test_online_application_with_no_person_belongs_to_the_organization():
    fields = ownership_at_creation(None, None, NOW, source="Online Application")
    assert fields["candidate_owner_id"] is None
    assert fields["owner_since"] is None


def test_form_entry_by_a_recruiter_is_owned_by_that_recruiter():
    fields = ownership_at_creation("uploader-3", None, NOW, source="form_submission")
    assert fields["candidate_owner_id"] == "uploader-3"


def test_creation_stamps_first_hrms_entry():
    assert ownership_at_creation("creator-1", None, NOW)["first_hrms_entry_at"] == NOW


# --- effective owner and recruiter ---------------------------------------------------------------

def test_before_any_submission_the_owner_is_the_uploader():
    candidate = SimpleNamespace(candidate_owner_id="owner-7")
    assert effective_owner_id(candidate, None) == "owner-7"
    assert recruiter_id(None) is None


@pytest.mark.parametrize("status", ["SUBMITTED", "SHORTLISTED", "CLIENT_INTERVIEW_REQUESTED",
                                    "OFFER_EXTENDED", "PLACED"])
def test_while_active_on_the_job_the_recruiter_is_the_owner(status):
    candidate = SimpleNamespace(candidate_owner_id="owner-7")
    assert effective_owner_id(candidate, _submission(status, by="rec-5")) == "rec-5"


@pytest.mark.parametrize("status", ["REJECTED_BY_CLIENT", "WITHDRAWN"])
def test_rejected_or_withdrawn_returns_the_candidate_to_the_organization(status):
    candidate = SimpleNamespace(candidate_owner_id="owner-7")
    assert effective_owner_id(candidate, _submission(status)) is None


def test_the_recruiter_is_whoever_submitted_the_candidate():
    assert recruiter_id(_submission("SUBMITTED", by="rec-9")) == "rec-9"


# --- 90-day stamp at submission -------------------------------------------------------------------

def test_a_submission_within_ninety_days_of_upload_is_not_late():
    assert not is_submitted_late(NOW, NOW + timedelta(days=OWNERSHIP_WINDOW_DAYS))


def test_a_submission_after_ninety_days_of_upload_is_late():
    assert is_submitted_late(NOW, NOW + timedelta(days=OWNERSHIP_WINDOW_DAYS, seconds=1))


def test_a_candidate_never_entered_in_the_hrms_is_not_late():
    assert not is_submitted_late(None, NOW)


# --- unchanged rules ----------------------------------------------------------------------------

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
    assert onboarding_incentive_recipient(onboarding_job_id="J2", applied_job_id="J1",
                                          submitter_id="rec-5", converted_by_thunder=False) == "rec-5"


def test_thunder_conversion_on_other_job_falls_to_that_jobs_submitter():
    assert onboarding_incentive_recipient(onboarding_job_id="J2", applied_job_id="J1",
                                          submitter_id="rec-5", converted_by_thunder=True) == "rec-5"


def test_no_submitter_and_no_thunder_means_no_recipient():
    assert onboarding_incentive_recipient(onboarding_job_id="J2", applied_job_id="J1",
                                          submitter_id=None, converted_by_thunder=False) is None
