"""#657 (CEO 2026-12-10): a Teams calendar invite went to the candidate and was in no thread on the Messages tab. The
thread lists every email the candidate was sent, each labelled, and the calendar invite carries no "link will follow"
line (Teams adds the join link to the event itself)."""
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.candidate_history import CandidateHistory
from app.models.pipeline_email import PipelineEmail
from app.models.user import Interview, InterviewPanel
from app.services import interview_wording
from app.services.ai_conversation_service import get_thunder_email_thread
from app.services.interview_verdict_service import ensure_verdict_row
from tests.scope_fixtures import two_bu_world


@pytest.fixture
def db(test_db_engine):
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    two_bu_world(session)
    yield session
    session.close()
    outer.rollback()
    connection.close()


def _interview(db, level="SCREEN", link=None):
    candidate = Candidate(tenant_id=1, candidateID=f"CAN-{uuid.uuid4().hex[:10]}", candidatePassword="h",
                          candidateFirstName="Bharat", candidateEmail=f"b{uuid.uuid4().hex[:8]}@example.com",
                          timezone="Asia/Kolkata")
    db.add(candidate)
    db.flush()
    panel = InterviewPanel(candidate_id=candidate.candidateID, round_name="Screening call")
    db.add(panel)
    db.flush()
    ensure_verdict_row(db, panel, level)
    start = datetime(2026, 12, 14, 3, 30)
    interview = Interview(panel_id=panel.id, candidate_id=candidate.candidateID, start_time=start,
                          end_time=start + timedelta(hours=1), status="Scheduled", meeting_link=link)
    db.add(interview)
    db.flush()
    return candidate, interview


def test_the_calendar_invite_and_the_invitation_email_are_in_the_thread(db):
    candidate, interview = _interview(db)
    sent = datetime.utcnow()
    db.add(PipelineEmail(id=f"pe:INTERVIEW_INVITE:{candidate.candidateID}:{interview.id}", tenant_id=1,
                         candidate_id=candidate.candidateID, kind="INTERVIEW_INVITE",
                         ref=f"{interview.id}:20261214T0330", sent_at=sent))
    db.add(PipelineEmail(id=f"pe:BGV:{candidate.candidateID}", tenant_id=1, candidate_id=candidate.candidateID,
                         kind="BACKGROUND_CHECK_CONSENT", ref="x"))  # never sent: not shown
    db.add(CandidateHistory(candidateID=candidate.candidateID, event_type="Interview Meeting", interview_id=interview.id,
                            event_at=sent - timedelta(minutes=1), note="Teams meeting created; it is recorded and transcribed."))
    db.flush()
    items = get_thunder_email_thread(candidate.candidateID, db)["items"]
    assert [(i["label"], i["subject"]) for i in items] == [
        ("Calendar invitation sent", f"Teams meeting (interview {interview.id})"),
        ("Email sent", f"Interview invitation (interview {interview.id})"),
    ]
    assert all(i["direction"] == "OUT" for i in items)


def test_the_calendar_invite_has_no_link_will_follow_line(db):
    candidate, interview = _interview(db)
    body = interview_wording.calendar_body(db, interview, candidate)
    assert "will follow" not in body and "Join the call" not in body
    assert "Monday 14 December 2026, 9:00 AM (Asia/Kolkata)" in body


def test_the_invitation_email_keeps_its_join_line(db):
    candidate, interview = _interview(db, link="https://teams.microsoft.com/meet/1")
    assert "Join the call" in interview_wording.invite_body(db, interview, candidate)
    candidate, interview = _interview(db, level="L1")
    assert "will follow in a separate email" in interview_wording.invite_body(db, interview, candidate)
