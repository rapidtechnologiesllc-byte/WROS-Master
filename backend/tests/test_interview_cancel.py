"""#642 (CEO 2026-12-10): a cancelled interview stays on record with its reason, the history says so, and each
candidate's interviews are numbered in the order they were booked."""
import datetime as dt
import uuid

import pytest
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.candidate_history import CandidateHistory
from app.models.tenant import Tenant
from app.models.user import Interview, InterviewPanel
from app.services import interview_scheduling_service as scheduling
from tests.scope_fixtures import ApiClient, two_bu_world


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
def outbound(monkeypatch):
    sent = []
    monkeypatch.setattr("app.services.thunder_mail.cadence_service.enqueue_once",
                        lambda *a, **k: sent.append(("queue", a[1])) or True)
    monkeypatch.setattr("app.services.action_emails.interviews.send", lambda *a, **k: sent.append(("team", k["key"])) or 1)
    monkeypatch.setattr("app.services.interview_meeting_service.queue_meeting_change",
                        lambda interview, tenant_id, action, *a, **k: sent.append(("teams", action)) or True)
    return sent


@pytest.fixture
def w(db):
    if not db.get(Tenant, 1):
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    return two_bu_world(db)


@pytest.fixture
def api(db):
    client = ApiClient(db)
    yield client
    client.close()


def _candidate(db):
    candidate = Candidate(candidateID=f"C-{uuid.uuid4().hex[:8]}", candidateFirstName="Asha", candidateLastName="Rao",
                          candidateEmail=f"{uuid.uuid4().hex[:8]}@example.com", candidatePassword="x", tenant_id=1,
                          timezone="UTC")
    db.add(candidate)
    db.flush()
    return candidate


def _booked(db, candidate, *, days_ahead=2, round_name="Screening"):
    panel = InterviewPanel(candidate_id=candidate.candidateID, round_name=round_name)
    db.add(panel)
    db.flush()
    start = dt.datetime.utcnow() + dt.timedelta(days=days_ahead)
    interview = Interview(panel_id=panel.id, candidate_id=candidate.candidateID, start_time=start,
                          end_time=start + dt.timedelta(hours=1), status="Scheduled", mode="ONLINE")
    db.add(interview)
    db.commit()
    return interview


def test_cancelling_needs_a_reason_and_keeps_the_interview_with_it(api, db, w, outbound):
    candidate = _candidate(db)
    interview = _booked(db, candidate)

    refused = api.put(w.org_user, f"/api/v1/interviews/{interview.id}", json={"status": "Cancelled"})
    assert refused.status_code == 400 and "why" in refused.text
    db.expire_all()
    assert db.get(Interview, interview.id).status == "Scheduled"

    done = api.put(w.org_user, f"/api/v1/interviews/{interview.id}",
                   json={"status": "Cancelled", "reason": "Booked by mistake"})
    assert done.status_code == 200, done.text
    db.expire_all()
    kept = db.get(Interview, interview.id)
    assert (kept.status, kept.cancel_reason) == ("Cancelled", "Booked by mistake")
    entry = db.query(CandidateHistory).filter_by(candidateID=candidate.candidateID,
                                                 event_type="Interview Cancelled").one()
    assert entry.interview_id == interview.id and "Reason: Booked by mistake" in entry.note
    assert ("teams", "cancel") in outbound  # the candidate keeps no live Teams invite

    tab = api.get(w.org_user, f"/api/v1/interviews/candidate-history/{candidate.candidateID}").json()
    assert tab["cancelled_interviews"] == 1
    assert tab["interviews"][0]["cancel_reason"] == "Booked by mistake" and tab["interviews"][0]["number"] == 1


def test_a_deleted_interview_still_leaves_its_cancellation_in_the_history(api, db, w):
    candidate = _candidate(db)
    interview = _booked(db, candidate)
    gone = api.delete(w.org_user, f"/api/v1/interviews/{interview.id}")
    assert gone.status_code == 200, gone.text
    entry = db.query(CandidateHistory).filter_by(candidateID=candidate.candidateID,
                                                 event_type="Interview Cancelled").one()
    assert entry.interview_id == interview.id and "deleted" in entry.note


def test_interviews_are_numbered_in_booking_order_counting_ones_only_the_history_remembers(api, db, w):
    candidate = _candidate(db)
    first = _booked(db, candidate, days_ahead=5)
    # an interview the old cancel deleted: only its history entry is left
    db.add(CandidateHistory(candidateID=candidate.candidateID, event_type="Interview Scheduled",
                            note="Technical scheduled", interview_id=first.id + 100000))
    second = _booked(db, candidate, days_ahead=1, round_name="Technical")  # booked later, held earlier
    numbers = scheduling.interview_numbers(db, candidate.candidateID)
    assert numbers[first.id] == 1 and numbers[second.id] == 2 and numbers[first.id + 100000] == 3

    history = api.get(w.org_user, f"/api/v1/history/{candidate.candidateID}").json()["events"]
    assert {e["interview_number"] for e in history if e["interview_id"]} == {3}
    tab = api.get(w.org_user, f"/api/v1/interviews/candidate-history/{candidate.candidateID}").json()
    assert [(i["id"], i["number"]) for i in tab["interviews"]] == [(first.id, 1), (second.id, 2)]
