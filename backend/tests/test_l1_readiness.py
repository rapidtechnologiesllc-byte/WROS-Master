"""#709 (CEO 2026-12-10): every requirement for an L1, checked at every booking path.

Every round: not rejected in the last 90 days, not archived, a real email, an open job. An L1 also: 5+ years, the
screening done, the identity check passed (Aadhaar and PAN against the profile; candidates in India added from the
start date), no second upcoming L1. Plus the candidate's own Aadhaar/PAN forms reach the server and cannot mark
themselves verified."""
import uuid
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models.candidate import Candidate, CandidateAadharForm, CandidatePanForm, CandidateStatus
from app.models.candidate_history import CandidateHistory
from app.models.candidate_identity_check import CandidateIdentityCheck
from app.models.candidate_rejection import CandidateRejection
from app.models.document import CandidateDocument
from app.models.interview_verdict import InterviewRoundVerdict
from app.models.pipeline_email import PipelineEmail
from app.models.tenant import Tenant
from app.models.user import Interview, InterviewPanel, Jobs, Users
from app.services import identity_check_service as identity
from app.services import interview_scheduling_service as scheduling
from app.services import l1_readiness
from tests.hiring_fixtures import full_access_role

AADHAAR = "234567890124"  # passes the Verhoeff check
PAN = "ABCPR1234K"  # a person's PAN; fifth letter R for Ruiz
DOB = date(1990, 5, 17)
ENQUEUE_ONCE = "app.services.thunder_mail.cadence_service.enqueue_once"


def _uid():
    return uuid.uuid4().hex[:8]


@pytest.fixture
def db(test_db_engine):
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    with patch(ENQUEUE_ONCE, return_value=True), patch(
            "app.services.message_queue_service.MessageQueueService.enqueue"):
        yield session
    session.close()
    outer.rollback()
    connection.close()


@pytest.fixture
def world(db):
    if db.query(Tenant).filter_by(id=1).first() is None:
        db.add(Tenant(id=1, name="BlitzenX"))
        db.flush()
    role = full_access_role(db)
    user = Users(UserID=f"U-{_uid()}", UserName="Recruiter", UserEmail=f"r{_uid()}@blitzenx.com", UserPassword="x",
                 UserRole="admin", tenant_id=1, role_template_id=role.id, password_reset_required=False)
    job = Jobs(jobID=f"JOB-{_uid()}", jobTitle="Guidewire Developer", jobDescription="d", jobSkills="Java",
               jobExperience="5", jobLocation="Remote", jobStatus="active", tenant_id=1)
    db.add_all([user, job])
    db.flush()
    return SimpleNamespace(user=user, job=job)


def _candidate(db, *, india=True, new=True, **extra):
    candidate = Candidate(candidateID=f"CAN-{_uid()}", candidateEmail=f"c{_uid()}@gmail.com", candidatePassword="x",
                          candidateFirstName="Ana", candidateLastName="Ruiz", tenant_id=1,
                          total_experience_months=72, candidateDateOfBirth=DOB,
                          candidateMobile="+919876543210" if india else "+15551234567",
                          timezone="Asia/Kolkata" if india else "America/New_York", thunder_enabled=False,
                          candidateCreatedAt=datetime.utcnow() if new else datetime(2026, 11, 1), **extra)
    db.add(candidate)
    db.flush()
    db.add(CandidateStatus(candidateID=candidate.candidateID, status="Active", piplineStatus="Interview"))
    db.flush()
    return candidate


def _screened(db, candidate, job=None):
    panel = InterviewPanel(candidate_id=candidate.candidateID, round_name="Screening", job_id=job.jobID if job else None)
    db.add(panel)
    db.flush()
    db.add(InterviewRoundVerdict(panel_id=panel.id, candidate_id=candidate.candidateID, level="SCREEN",
                                 verdict="PASS", source="MANUAL"))
    db.flush()


def _ids(db, candidate, *, aadhaar=AADHAAR, pan=PAN, aadhaar_name="Ana Ruiz", pan_name="ANA RUIZ", docs=True,
         verified=None):
    doc_ids = {}
    if docs:
        for kind in ("aadhar", "pan"):
            doc = CandidateDocument(candidate_id=candidate.candidateID, document_type=kind,
                                    original_filename=f"{kind}.jpg", stored_filename=f"{kind}-{_uid()}.jpg",
                                    file_size=10, file_extension=".jpg", mime_type="image/jpeg",
                                    uploaded_by=candidate.candidateID, is_verified=verified or "Pending")
            db.add(doc)
            db.flush()
            doc_ids[kind] = doc.id
    db.add(CandidateAadharForm(candidateID=candidate.candidateID, aadhar=aadhaar, name_in_aadhar=aadhaar_name,
                               document_id=doc_ids.get("aadhar")))
    db.add(CandidatePanForm(candidateID=candidate.candidateID, pan=pan, name_in_pan=pan_name,
                            document_id=doc_ids.get("pan")))
    db.flush()


def _model(cards):
    """A stand-in for the AI read of each card."""
    calls = []

    def model(content, mime, kind):
        calls.append(kind)
        if isinstance(cards.get(kind), Exception):
            raise cards[kind]
        return dict(cards[kind])

    model.calls = calls
    return model


GOOD = {"aadhar": {"number": AADHAAR, "name": "Ana Ruiz", "date_of_birth": "1990-05-17"},
        "pan": {"number": PAN, "name": "ANA RUIZ", "date_of_birth": "1990-05-17"}}


def _check(db, candidate, model):
    return identity.run_identity_check(db, candidate, loader=lambda doc: b"image", model=model)


# --------------------------------------------------------------------------- the rules

def test_aadhaar_numbers_need_the_uidai_check_digit():
    assert identity.aadhaar_valid(AADHAAR)
    assert identity.aadhaar_valid("2345 6789 0124")
    assert not identity.aadhaar_valid("234567890123")  # wrong check digit
    assert not identity.aadhaar_valid("134567890124")  # never starts with 0 or 1
    assert not identity.aadhaar_valid("23456789012")


def test_a_pan_must_be_a_persons_pan():
    assert identity.pan_valid(PAN)
    assert not identity.pan_valid("ABCCR1234K")  # fourth letter C: a company
    assert not identity.pan_valid("ABCPR12345")


def test_names_match_in_any_order_with_initials_but_not_a_different_person():
    assert identity.names_match("RUIZ ANA", "Ana Ruiz")
    assert identity.names_match("Ana M Ruiz", "Ana Maria Ruiz")
    assert identity.names_match("Mr. Ana Ruiz", "Ana Ruiz")
    assert not identity.names_match("Ravi Shah", "Ana Ruiz")
    assert not identity.names_match("A R", "Ana Ruiz")  # initials alone are not a name


# --------------------------------------------------------------------------- the identity check

def test_a_genuine_candidate_passes_with_full_marks(db, world):
    candidate = _candidate(db)
    _ids(db, candidate)
    row = _check(db, candidate, _model(GOOD))
    assert (row.status, row.score, row.reasons) == ("PASS", 100, [])
    stored = str(row.card_reads)
    assert AADHAAR not in stored and PAN not in stored  # only the last four digits and a hash are kept


def test_nothing_provided_is_incomplete_with_what_to_give(db, world):
    candidate = _candidate(db)
    row = _check(db, candidate, _model(GOOD))
    assert row.status == "INCOMPLETE"
    assert any("Aadhaar number" in r for r in row.reasons) and any("copy of the PAN card" in r for r in row.reasons)


def test_a_name_that_does_not_match_the_profile_fails_whatever_the_score(db, world):
    candidate = _candidate(db)
    _ids(db, candidate, pan_name="Ravi Shah")
    row = _check(db, candidate, _model(GOOD))
    assert row.status == "FAIL"
    assert any("name on the PAN card (Ravi Shah) does not match" in r for r in row.reasons)


def test_a_card_showing_another_date_of_birth_fails(db, world):
    candidate = _candidate(db)
    _ids(db, candidate)
    cards = {**GOOD, "aadhar": {**GOOD["aadhar"], "date_of_birth": "1994-01-02"}}
    row = _check(db, candidate, _model(cards))
    assert row.status == "FAIL"
    assert any("date of birth on the Aadhaar card (02 Jan 1994)" in r for r in row.reasons)


def test_a_card_with_another_number_or_a_bad_checksum_fails(db, world):
    candidate = _candidate(db)
    _ids(db, candidate, aadhaar="234567890123")
    row = _check(db, candidate, _model(GOOD))
    assert row.status == "FAIL"
    assert any("check digit" in r for r in row.reasons)
    assert any("number on the Aadhaar card (ending 0124) is not the number typed" in r for r in row.reasons)


def test_an_unreadable_card_is_incomplete_until_hr_verifies_it(db, world):
    candidate = _candidate(db)
    _ids(db, candidate)
    cards = {**GOOD, "aadhar": RuntimeError("Gemini 503")}
    row = _check(db, candidate, _model(cards))
    assert row.status == "INCOMPLETE"
    assert any("could not be read" in r and "mark it Verified" in r for r in row.reasons)
    doc = db.query(CandidateDocument).filter_by(candidate_id=candidate.candidateID, document_type="aadhar").one()
    doc.is_verified = "Verified"
    db.flush()
    assert _check(db, candidate, _model(cards)).status == "PASS"


def test_a_card_hr_rejected_fails(db, world):
    candidate = _candidate(db)
    _ids(db, candidate, verified="Rejected")
    row = _check(db, candidate, _model(GOOD))
    assert row.status == "FAIL" and any("HR rejected" in r for r in row.reasons)


def test_each_card_is_read_once_and_the_check_is_reused_until_something_changes(db, world):
    candidate = _candidate(db)
    _ids(db, candidate)
    model = _model(GOOD)
    _check(db, candidate, model)
    _check(db, candidate, model)
    assert sorted(model.calls) == ["aadhar", "pan"]
    candidate.candidateLastName = "Ruiz Lopez"  # the inputs changed: checked again, cards not read again
    db.flush()
    assert _check(db, candidate, model).status == "PASS"
    assert len(model.calls) == 2


def test_only_new_candidates_in_india_need_it(db, world):
    assert identity.identity_required(_candidate(db))
    assert not identity.identity_required(_candidate(db, new=False))  # already in the pipeline: not asked
    assert not identity.identity_required(_candidate(db, india=False))


# --------------------------------------------------------------------------- readiness

def _rules(db, candidate, level="L1", job=None):
    with patch.object(identity, "_ask_model", _model(GOOD)), patch.object(identity, "_load", lambda doc: b"x"):
        return [b["rule"] for b in l1_readiness.blockers(db, candidate, level, job.jobID if job else None)]


def test_a_ready_candidate_has_no_blockers(db, world):
    candidate = _candidate(db)
    _screened(db, candidate, world.job)
    _ids(db, candidate)
    assert _rules(db, candidate, job=world.job) == []


def test_every_missing_l1_requirement_is_listed(db, world):
    candidate = _candidate(db)
    candidate.total_experience_months = 30
    db.flush()
    assert _rules(db, candidate, job=world.job) == ["experience", "not_screened", "identity"]


def test_a_rejection_in_the_last_90_days_blocks_every_round(db, world):
    candidate = _candidate(db, new=False)
    db.add(CandidateRejection(candidate_id=candidate.candidateID, rejection_status="ACTIVE",
                              rejected_at=datetime.utcnow() - timedelta(days=30), rejection_reason="No Hire", tenant_id=candidate.tenant_id or 1))
    db.flush()
    assert "rejected_recently" in _rules(db, candidate, level="SCREEN")
    assert "rejected_recently" in _rules(db, candidate, level="L1")


def test_archived_no_email_and_a_closed_job_block_booking(db, world):
    candidate = _candidate(db, new=False)
    db.query(CandidateStatus).filter_by(candidateID=candidate.candidateID).update({"status": "Inactive"})
    from app.services.linkedin_pipeline_task_service import PLACEHOLDER_EMAIL_DOMAIN

    candidate.candidateEmail = f"x-{candidate.candidateID.lower()}@{PLACEHOLDER_EMAIL_DOMAIN}"  # imported with no email
    world.job.jobStatus = "Closed"
    db.flush()
    assert _rules(db, candidate, level="SCREEN", job=world.job) == ["archived", "no_email", "job_closed"]


def test_a_second_upcoming_l1_for_the_same_job_is_refused(db, world):
    candidate = _candidate(db, new=False)
    _screened(db, candidate, world.job)
    panel = InterviewPanel(candidate_id=candidate.candidateID, round_name="L1 Technical", job_id=world.job.jobID)
    db.add(panel)
    db.flush()
    db.add(InterviewRoundVerdict(panel_id=panel.id, candidate_id=candidate.candidateID, level="L1"))
    db.add(Interview(panel_id=panel.id, candidate_id=candidate.candidateID, status="Scheduled",
                     start_time=datetime.utcnow() + timedelta(days=1), end_time=datetime.utcnow() + timedelta(days=1, hours=1)))
    db.flush()
    assert _rules(db, candidate, job=world.job) == ["l1_already_booked"]


def test_the_booking_refuses_with_every_reason_and_asks_the_candidate_for_the_documents(db, world):
    candidate = _candidate(db)
    with pytest.raises(HTTPException) as refused, patch.object(identity, "_ask_model", _model(GOOD)):
        scheduling.create_panel(db, world.user, candidate_id=candidate.candidateID, job_id=world.job.jobID,
                                round_name="L1 Technical")
    detail = refused.value.detail
    assert refused.value.status_code == 400 and detail.startswith("Can't book the L1 yet:")
    assert "screening call is not done" in detail and "Identity not verified (incomplete" in detail
    asked = db.query(PipelineEmail).filter_by(candidate_id=candidate.candidateID, kind="CANDIDATE_ID_DOCUMENTS").all()
    assert len(asked) == 1
    with pytest.raises(HTTPException):  # asked once, not on every try
        scheduling.create_panel(db, world.user, candidate_id=candidate.candidateID, job_id=world.job.jobID,
                                round_name="L1 Technical")
    assert db.query(PipelineEmail).filter_by(candidate_id=candidate.candidateID,
                                             kind="CANDIDATE_ID_DOCUMENTS").count() == 1


def test_a_candidate_already_in_the_pipeline_books_an_l1_without_the_id_check(db, world):
    candidate = _candidate(db, new=False)
    _screened(db, candidate, world.job)
    created = scheduling.create_panel(db, world.user, candidate_id=candidate.candidateID, job_id=world.job.jobID,
                                      round_name="L1 Technical")
    assert created.level == "L1"


def test_a_logged_interview_is_kept_and_notes_what_was_not_met(db, world):
    from app.services.interview_log_service import log_completed_interview

    candidate = _candidate(db, new=False)
    log_completed_interview(db, world.user, candidate, interview_type="L1 Technical", meeting_platform="Teams",
                            recommendation="Hire", panel_member_ids=[world.user.UserID], summary="Strong",
                            interview_start=datetime.utcnow() - timedelta(days=1), job_id=world.job.jobID)
    note = db.query(CandidateHistory).filter_by(candidateID=candidate.candidateID,
                                                event_type="Interview Completed").one().note
    assert "Requirements not met when it was held:" in note and "screening call is not done" in note


def test_the_readiness_endpoint_lists_the_blockers(db, world):
    from fastapi.testclient import TestClient

    from app.core.database import get_db
    from app.main import app

    candidate = _candidate(db, new=False)
    app.dependency_overrides[get_db] = lambda: db
    try:
        token = create_access_token(data={"sub": world.user.UserID, "type": "user", "tenant_id": 1,
                                           "role_template_id": world.user.role_template_id})
        resp = TestClient(app).get(f"/api/v1/interviews/candidates/{candidate.candidateID}/readiness",
                                   params={"level": "L1", "job_id": world.job.jobID},
                                   headers={"Authorization": f"Bearer {token}"})
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ready"] is False and [b["rule"] for b in body["blockers"]] == ["not_screened"]
    assert body["identity_required"] is False


# --------------------------------------------------------------------------- the candidate's own forms

def test_a_candidate_saves_their_aadhaar_but_cannot_mark_it_verified(db, world):
    from fastapi.testclient import TestClient

    from app.core.database import get_db
    from app.main import app

    candidate = _candidate(db)
    app.dependency_overrides[get_db] = lambda: db
    try:
        token = create_access_token(data={"sub": candidate.candidateID, "type": "candidate", "tenant_id": 1})
        with patch("app.services.identity_check_service.check_in_background") as recheck:
            resp = TestClient(app).post("/api/v1/candidates/aadhar-form/", headers={"Authorization": f"Bearer {token}"},
                                        json={"aadhar": AADHAAR, "name_in_aadhar": "Ana Ruiz", "enrollment_number": "",
                                              "submitted_at": "2026-12-10", "is_verified": True})
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 200, resp.text
    form = db.query(CandidateAadharForm).filter_by(candidateID=candidate.candidateID).one()
    assert form.aadhar == AADHAAR and not form.is_verified
    recheck.assert_called_once_with(candidate.candidateID)
