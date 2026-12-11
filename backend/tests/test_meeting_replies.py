"""#684 step 1: each attendee's reply to an interview's Teams invitation is read from the HRMS mailbox's event and
shown on the interview card (CEO 2026-12-10: "I have accepted this meeting but it still says pending")."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.graph_auth import GraphServiceAuth
from app.models.interview_attendee_response import InterviewAttendeeResponse
from app.models.candidate_history import CandidateHistory
from app.models.user import Interview, InterviewPanel
from app.services import meeting_response_service as replies
from tests import factories as f


class FakeEvent:
    def __init__(self, attendees, status=200):
        self.attendees, self.status, self.asked = attendees, status, []

    def get(self, url, headers=None, params=None, timeout=None):
        self.asked.append(params)
        return SimpleNamespace(status_code=self.status, json=lambda: {"attendees": self.attendees}, text="boom")


def _attendee(email, response, time="2026-12-10T21:40:12.0000000Z"):
    return {"emailAddress": {"address": email}, "status": {"response": response, "time": time}}


@pytest.fixture
def db(test_db_engine):
    from sqlalchemy.orm import Session

    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


@pytest.fixture(autouse=True)
def graph_on(monkeypatch):
    monkeypatch.setattr(GraphServiceAuth, "is_configured", staticmethod(lambda: True))


def _interview(db):
    candidate = f.candidate(db)
    panel = InterviewPanel(candidate_id=candidate.candidateID, round_name="L1 Interview")
    db.add(panel)
    db.flush()
    start = datetime.utcnow() + timedelta(hours=14)
    interview = Interview(panel_id=panel.id, candidate_id=candidate.candidateID, start_time=start,
                          end_time=start + timedelta(hours=1), status="Scheduled", mode="ONLINE",
                          outlook_event_id="evt-1", meeting_link="https://teams/x")
    db.add(interview)
    db.commit()
    return interview


def test_each_reply_is_read_from_the_event_and_labelled(db):
    interview = _interview(db)
    event = FakeEvent([_attendee("Panel.One@Example.org", "accepted"),
                       _attendee("candidate@example.org", "none", "0001-01-01T00:00:00Z")])
    shown = replies.replies_for(db, interview, http=event, token="t")
    assert event.asked == [{"$select": "attendees"}]
    assert shown["replies"]["panel.one@example.org"] == {"response": "accepted", "label": "Accepted",
                                                         "responded_at": "2026-12-10T21:40:12"}
    assert shown["replies"]["candidate@example.org"]["label"] == "No reply yet"
    assert shown["replies"]["candidate@example.org"]["responded_at"] is None
    assert shown["error"] is None


def test_fresh_replies_are_not_read_again(db):
    interview = _interview(db)
    replies.replies_for(db, interview, http=FakeEvent([_attendee("a@example.org", "accepted")]), token="t")
    again = FakeEvent([_attendee("a@example.org", "declined")])
    assert replies.replies_for(db, interview, http=again, token="t")["replies"]["a@example.org"]["label"] == "Accepted"
    assert again.asked == []


def test_a_decline_goes_on_the_history_once(db):
    interview = _interview(db)
    replies.store_replies(db, interview, [{"email": "a@example.org", "response": "accepted", "responded_at": None}])
    for _ in range(2):
        replies.store_replies(db, interview, [{"email": "a@example.org", "response": "declined", "responded_at": None}])
    notes = [h.note for h in db.query(CandidateHistory).filter(CandidateHistory.candidateID == interview.candidate_id)]
    assert sum("Declined the Teams invitation: a@example.org." in (n or "") for n in notes) == 1
    assert db.query(InterviewAttendeeResponse).filter_by(interview_id=interview.id).one().response == "declined"


def test_microsoft_failing_keeps_the_stored_replies_and_says_why(db):
    interview = _interview(db)
    replies.store_replies(db, interview, [{"email": "a@example.org", "response": "accepted", "responded_at": None}],
                          now=datetime.utcnow() - timedelta(minutes=10))
    shown = replies.replies_for(db, interview, http=FakeEvent([], status=503), token="t")
    assert shown["replies"]["a@example.org"]["label"] == "Accepted"
    assert "Graph answered 503" in shown["error"]


def test_the_interview_check_refreshes_the_replies(db, monkeypatch):
    from app.services import interview_consistency_service as sweep
    from app.services import interview_meeting_service as meetings
    from app.services import interview_scheduling_service as scheduling

    monkeypatch.setattr(meetings, "queue_meeting_change", lambda *a: True)
    monkeypatch.setattr(scheduling, "queue_invite", lambda *a: "e1")
    interview = _interview(db)
    event = FakeEvent([_attendee("a@example.org", "tentativelyAccepted")])
    event_start = {"start": {"dateTime": f"{interview.start_time:%Y-%m-%dT%H:%M}:00"}, "isCancelled": False}
    calendar = SimpleNamespace(get=lambda url, headers=None, params=None, timeout=None: (
        event.get(url, headers, params, timeout) if params == {"$select": "attendees"}
        else SimpleNamespace(status_code=200, json=lambda: event_start, text="")))
    sweep.check_interview(db, interview, datetime.utcnow(), graph=True, http=calendar, token="t")
    assert db.query(InterviewAttendeeResponse).filter_by(interview_id=interview.id).one().response == "tentativelyAccepted"


def test_each_persons_own_invitation_is_read(db):
    """#718: the candidate and each interviewer have their own invitation; each one's reply comes from it."""
    from app.models.interview_invite import InterviewInvite

    interview = _interview(db)
    db.add_all([InterviewInvite(interview_id=interview.id, email="panel.one@example.org", role="PANEL", event_id="inv-1"),
                InterviewInvite(interview_id=interview.id, email="candidate@example.org", role="CANDIDATE",
                                event_id="inv-2")])
    db.commit()
    answers = {"inv-1": [_attendee("panel.one@example.org", "accepted")],
               "inv-2": [_attendee("candidate@example.org", "declined")]}
    urls = []

    def get(url, headers=None, params=None, timeout=None):
        urls.append(url)
        event = url.rsplit("/", 1)[-1]
        return SimpleNamespace(status_code=200, json=lambda: {"attendees": answers[event]}, text="")

    shown = replies.replies_for(db, interview, http=SimpleNamespace(get=get), token="t")
    assert sorted(u.rsplit("/", 1)[-1] for u in urls) == ["inv-1", "inv-2"]  # never the attendee-free meeting
    assert shown["replies"]["panel.one@example.org"]["label"] == "Accepted"
    assert shown["replies"]["candidate@example.org"]["label"] == "Declined"
