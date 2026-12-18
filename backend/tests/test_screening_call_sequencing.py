"""CEO 2026-11-16: an L1 interview could not be scheduled because Thunder had booked a "Screening call" for a candidate
the hiring pipeline already counted as screened, and every new round waits for the latest one to pass. A pending
screening round no longer blocks once screening is done, and Thunder no longer books one for someone screened."""
import uuid

import pytest
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.hiring_pipeline import HiringPipeline
from app.models.user import InterviewPanel
from app.services import thunder_autonomy_service as autonomy
from app.services.interview_sequencing_service import (
    PriorRoundNotPassed, enforce_interview_sequencing_gate, screening_done,
)
from app.services.interview_verdict_service import ensure_verdict_row
from tests.scope_fixtures import two_bu_world


@pytest.fixture(autouse=True)
def _automatic_booking_on(monkeypatch):
    """These tests cover the automatic path, which is off by default (CEO 2026-12-17): switch it on for them."""
    from app.core.config import settings
    monkeypatch.setattr(settings, "THUNDER_AUTO_BOOK_CALLS", True)


@pytest.fixture
def db(test_db_engine):
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


@pytest.fixture(autouse=True)
def world(db):
    return two_bu_world(db)


def _candidate(db, **pipeline):
    candidate = Candidate(tenant_id=1, candidateID=f"CAN-{uuid.uuid4().hex[:10]}", candidatePassword="h",
                          candidateFirstName="Veera", candidateLastName="K", candidateExperience="10",
                          candidateEmail=f"v{uuid.uuid4().hex[:8]}@example.com", employment_type="FULLTIME")
    db.add(candidate)
    db.flush()
    if pipeline:
        db.add(HiringPipeline(tenant_id=1, candidate_id=candidate.candidateID, **pipeline))
        db.flush()
    return candidate


def _round(db, candidate, name, level, booked=False):
    panel = InterviewPanel(candidate_id=candidate.candidateID, round_name=name)
    db.add(panel)
    db.flush()
    ensure_verdict_row(db, panel, level)
    if booked:  # a pending round is one with an interview on it (#699: an empty round is a leftover)
        from datetime import datetime, timedelta

        from app.models.user import Interview

        start = datetime.utcnow() + timedelta(days=1)
        db.add(Interview(panel_id=panel.id, candidate_id=candidate.candidateID, start_time=start,
                         end_time=start + timedelta(hours=1), status="Scheduled"))
        db.flush()
    return panel


def test_a_pending_screening_call_does_not_block_l1_once_the_pipeline_has_them_screened(db):
    for pipeline in ({"screen_decision": "PASS"}, {"screen_decision": "SKIP"}, {"screen_required": False}):
        candidate = _candidate(db, **pipeline)
        _round(db, candidate, "Screening call", "SCREEN")
        assert screening_done(db, candidate.candidateID)
        enforce_interview_sequencing_gate(db, candidate.candidateID, level="L1")  # no refusal


def test_a_pending_screening_call_still_blocks_while_screening_is_open(db):
    for pipeline in ({"screen_decision": None}, {"screen_decision": "FAIL"}, {}):
        candidate = _candidate(db, **pipeline)
        _round(db, candidate, "Screening call", "SCREEN", booked=True)
        with pytest.raises(PriorRoundNotPassed, match="Screening call"):
            enforce_interview_sequencing_gate(db, candidate.candidateID, level="L1")


def test_any_other_pending_round_still_blocks_the_next(db):
    candidate = _candidate(db, screen_decision="PASS")
    _round(db, candidate, "L1 Technical", "L1", booked=True)
    with pytest.raises(PriorRoundNotPassed, match="L1 Technical"):
        enforce_interview_sequencing_gate(db, candidate.candidateID, level="OTHER")


def test_thunder_books_no_screening_call_for_a_screened_candidate(db, world):
    candidate = _candidate(db, screen_decision="PASS")
    assert autonomy.book_call(db, candidate, world.org_user) is None
    assert db.query(InterviewPanel).filter(InterviewPanel.candidate_id == candidate.candidateID).count() == 0


# #657 (CEO 2026-12-10): a candidate at offer, through L1/L2 with no screen decision recorded, replied "interested"
# and Thunder booked them an introductory screening call.

def test_a_candidate_with_later_rounds_counts_as_screened(db):
    candidate = _candidate(db, stage="SCREEN", screen_required=True)
    _round(db, candidate, "L1 technical", "L1")
    assert screening_done(db, candidate.candidateID)


def test_thunder_books_no_screening_call_for_a_candidate_at_offer(db, world, monkeypatch):
    from datetime import datetime, timedelta

    from app.services import interview_slot_service

    start = datetime.utcnow() + timedelta(days=3)
    monkeypatch.setattr(interview_slot_service, "next_free_slot", lambda *a, **k: (start, start + timedelta(minutes=30)))
    for stage in ("OFFER", "REJECTED"):
        candidate = _candidate(db, stage=stage, screen_required=True)
        assert autonomy.book_call(db, candidate, world.org_user) is None
        assert db.query(InterviewPanel).filter(InterviewPanel.candidate_id == candidate.candidateID).count() == 0


def test_an_unscreened_candidate_still_gets_the_call(db, world, monkeypatch):
    from datetime import datetime, timedelta

    from app.services import interview_scheduling_service, interview_slot_service

    monkeypatch.setattr(interview_scheduling_service, "is_employee", lambda db, candidate_id: True)  # #659

    start = datetime.utcnow() + timedelta(days=3)
    monkeypatch.setattr(interview_slot_service, "next_free_slot", lambda *a, **k: (start, start + timedelta(minutes=30)))
    candidate = _candidate(db, stage="SCREEN", screen_required=True)
    assert autonomy.book_call(db, candidate, world.org_user) is not None


def test_a_cancelled_round_does_not_block_the_next_booking(db):
    """#673 (CEO 2026-12-10): after cancelling a screening, no new meeting could be booked for the candidate."""
    from datetime import datetime, timedelta

    from app.models.user import Interview

    candidate = _candidate(db)
    cancelled = _round(db, candidate, "Screening", "SCREEN")
    start = datetime.utcnow() + timedelta(days=1)
    db.add(Interview(panel_id=cancelled.id, candidate_id=candidate.candidateID, start_time=start,
                     end_time=start + timedelta(hours=1), status="Cancelled", cancel_reason="moved"))
    db.flush()
    enforce_interview_sequencing_gate(db, candidate.candidateID, level="SCREEN")  # a new screening may be booked

    held = _round(db, candidate, "Screening", "SCREEN")
    db.add(Interview(panel_id=held.id, candidate_id=candidate.candidateID, start_time=start,
                     end_time=start + timedelta(hours=1), status="Scheduled"))
    db.flush()
    with pytest.raises(PriorRoundNotPassed):  # a round that is on still has to pass first
        enforce_interview_sequencing_gate(db, candidate.candidateID, level="L1")


def test_a_round_with_no_interview_left_does_not_block_the_next_booking(db):
    """#699 (CEO 2026-12-10): Parbeen's screening interview was deleted, leaving an empty round, and his L1 was refused
    as 'Screening has not been recorded as passed'. A round that never held an interview is not in the way; one that
    holds a live interview, or was recorded as passed, still counts."""
    from datetime import datetime, timedelta

    from app.models.user import Interview

    candidate = _candidate(db)
    _round(db, candidate, "Screening", "SCREEN")  # its interview was deleted
    enforce_interview_sequencing_gate(db, candidate.candidateID, level="L1")

    live = _round(db, candidate, "Screening", "SCREEN")
    start = datetime.utcnow() + timedelta(days=1)
    db.add(Interview(panel_id=live.id, candidate_id=candidate.candidateID, start_time=start,
                     end_time=start + timedelta(hours=1), status="Scheduled"))
    db.flush()
    _round(db, candidate, "L1 Interview", "L1")  # a failed booking left an empty round after the live one
    with pytest.raises(PriorRoundNotPassed):  # the live screening still has to pass first
        enforce_interview_sequencing_gate(db, candidate.candidateID, level="L1")


def _completed_round(db, candidate, name, level, recommendations):
    from datetime import datetime, timedelta

    from app.models.user import Interview, InterviewFeedback

    panel = _round(db, candidate, name, level)
    start = datetime.utcnow() - timedelta(days=1)
    for recommendation in recommendations:
        interview = Interview(panel_id=panel.id, candidate_id=candidate.candidateID, start_time=start,
                              end_time=start + timedelta(hours=1), status="Completed")
        db.add(interview)
        db.flush()
        db.add(InterviewFeedback(interview_id=interview.id, interviewer_id=world_user_id(db),
                                 recommendation=recommendation))
    db.flush()
    return panel


def world_user_id(db):
    from app.models.user import Users

    return db.query(Users.UserID).first()[0]


def _block_message(db, candidate):
    with pytest.raises(PriorRoundNotPassed) as blocked:
        enforce_interview_sequencing_gate(db, candidate.candidateID, level="L1")
    return str(blocked.value)


def test_mixed_feedback_says_the_hiring_manager_must_decide(db):
    candidate = _candidate(db)
    _completed_round(db, candidate, "Screening", "SCREEN", ["Hire", "Hold"])

    message = _block_message(db, candidate)

    assert "Waiting for the hiring manager to decide Screening" in message
    assert "mixed (Hire, Hold)" in message


def test_a_failed_round_says_it_was_not_passed(db):
    candidate = _candidate(db)
    _completed_round(db, candidate, "Screening", "SCREEN", ["Reject"])

    assert "Screening (panel" in _block_message(db, candidate) and "was not passed" in _block_message(db, candidate)


def test_a_round_with_no_feedback_yet_says_it_is_waiting_for_feedback(db):
    candidate = _candidate(db)
    _round(db, candidate, "Screening", "SCREEN", booked=True)

    assert "Waiting for panel feedback on Screening" in _block_message(db, candidate)
