"""#676: every upcoming interview is checked against its Teams event and invitation, and repaired, for all candidates
at once (CEO 2026-12-10: "we cant keep finding these things 1 at a time"). Graph and the queue are faked."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.graph_auth import GraphServiceAuth
from app.models.pipeline_email import PipelineEmail
from app.models.user import Interview, InterviewPanel
from app.services import interview_consistency_service as sweep
from app.services import interview_meeting_service as meetings
from app.services import interview_scheduling_service as scheduling
from tests import factories as f


class FakeCalendar:
    def __init__(self, events):
        self.events, self.asked = events, []

    def get(self, url, headers=None, params=None, timeout=None):
        self.asked.append(url)
        event = next((e for key, e in self.events.items() if key in url), None)
        if event is None:
            return SimpleNamespace(status_code=404, json=lambda: {}, text="not found")
        return SimpleNamespace(status_code=200, json=lambda: event, text="")


@pytest.fixture
def db(test_db_engine):
    """Each test in a savepoint: the sweep commits and, after a failed check, rolls back only that interview's work."""
    from sqlalchemy.orm import Session

    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


@pytest.fixture
def queued(monkeypatch):
    calls = []
    monkeypatch.setattr(GraphServiceAuth, "is_configured", staticmethod(lambda: True))
    monkeypatch.setattr(meetings, "queue_meeting", lambda iv, t: calls.append(("create", iv.id)) or True)
    monkeypatch.setattr(meetings, "queue_meeting_change", lambda iv, t, a: calls.append((a, iv.id)) or True)
    monkeypatch.setattr(scheduling, "queue_invite", lambda db, iv: calls.append(("invite", iv.id)) or "e1")
    return calls


def _interview(db, status="Scheduled", event_id=None, start=None):
    candidate = f.candidate(db)
    panel = InterviewPanel(candidate_id=candidate.candidateID, round_name="Screening")
    db.add(panel)
    db.flush()
    start = start or (datetime.utcnow() + timedelta(days=1)).replace(second=0, microsecond=0)
    interview = Interview(panel_id=panel.id, candidate_id=candidate.candidateID, start_time=start,
                          end_time=start + timedelta(hours=1), status=status, mode="ONLINE",
                          outlook_event_id=event_id, meeting_link="https://teams/x" if event_id else None)
    db.add(interview)
    db.commit()
    return interview


def _invited(db, interview, sent=True, queued_ago=timedelta(minutes=5)):
    db.add(PipelineEmail(id=f"pe-{f.uid()}", candidate_id=interview.candidate_id, kind="INTERVIEW_INVITE",
                         ref=f"{interview.id}:{interview.start_time:%Y%m%dT%H%M}",
                         sent_at=datetime.utcnow() if sent else None, created_at=datetime.utcnow() - queued_ago))
    db.commit()


def _check(db, interview, calendar):
    return sweep.check_interview(db, interview, datetime.utcnow(), graph=True, http=calendar, token="t")


def test_a_calendar_at_the_old_time_is_moved(db, queued):
    interview = _interview(db, event_id="evt-move")
    _invited(db, interview)
    calendar = FakeCalendar({"evt-move": {"start": {"dateTime": "2020-01-01T10:00:00.0000000"}, "isCancelled": False}})
    found = _check(db, interview, calendar)
    assert ("move", interview.id) in queued and "move queued" in found["repaired"][0]


def test_a_cancelled_interview_with_a_live_invite_is_cancelled(db, queued):
    interview = _interview(db, status="Cancelled", event_id="evt-live")
    calendar = FakeCalendar({"evt-live": {"start": {"dateTime": "2020-01-01T10:00:00"}, "isCancelled": False}})
    found = _check(db, interview, calendar)
    assert queued == [("cancel", interview.id)] and "still live" in found["repaired"][0]


def test_a_cancelled_interview_whose_event_is_gone_is_left_alone(db, queued):
    interview = _interview(db, status="Cancelled", event_id="evt-gone")
    assert _check(db, interview, FakeCalendar({})) == {"repaired": [], "unresolved": []} and queued == []


def test_a_deleted_event_gets_a_new_meeting(db, queued):
    interview = _interview(db, event_id="evt-deleted")
    _invited(db, interview)
    found = _check(db, interview, FakeCalendar({}))
    db.refresh(interview)
    assert interview.outlook_event_id is None and interview.meeting_link is None
    assert ("create", interview.id) in queued and found["repaired"]


def test_a_matching_interview_needs_nothing(db, queued):
    interview = _interview(db, event_id="evt-ok")
    _invited(db, interview)
    start = f"{interview.start_time:%Y-%m-%dT%H:%M}:00.0000000"
    calendar = FakeCalendar({"evt-ok": {"start": {"dateTime": start}, "isCancelled": False}})
    assert _check(db, interview, calendar) == {"repaired": [], "unresolved": []} and queued == []


def test_a_missing_invitation_is_queued_and_a_late_one_is_reported(db, queued):
    missing = _interview(db, event_id="evt-a")
    late = _interview(db, event_id="evt-b")
    _invited(db, late, sent=False, queued_ago=timedelta(hours=3))
    calendar = FakeCalendar({key: {"start": {"dateTime": f"{iv.start_time:%Y-%m-%dT%H:%M}"}, "isCancelled": False}
                             for key, iv in (("evt-a", missing), ("evt-b", late))})
    assert _check(db, missing, calendar)["repaired"] and ("invite", missing.id) in queued
    assert "still not sent" in _check(db, late, calendar)["unresolved"][0]


def test_one_failing_interview_does_not_stop_the_sweep(db, queued, monkeypatch):
    bad = _interview(db, event_id="evt-bad")
    good = _interview(db, event_id="evt-missing")
    _invited(db, good)

    class Broken(FakeCalendar):
        def get(self, url, **kw):
            if "evt-bad" in url:
                return SimpleNamespace(status_code=500, json=lambda: {}, text="boom")
            return super().get(url, **kw)

    result = sweep.run(db, http=Broken({}), token="t")
    assert any(f"interview {bad.id}" in line and "check failed" in line for line in result["unresolved"])
    assert ("create", good.id) in queued


def test_the_sweep_is_a_scheduled_job_that_is_on():
    from app.core.scheduled_jobs import JOBS, enabled_names
    from app.workers.scheduled_jobs_worker import enabled_jobs

    assert "interview_consistency" in enabled_names()
    assert JOBS["interview_consistency"] in enabled_jobs(",".join(enabled_names()), JOBS)


def test_a_deployments_own_job_list_adds_to_the_defaults_and_never_drops_one(monkeypatch):
    """Production's list predates the newer jobs: they never ran (#680, found 11 Dec 2026)."""
    from app.core.config import settings
    from app.core.scheduled_jobs import enabled_names

    monkeypatch.setattr(settings, "SCHEDULED_JOBS_ENABLED", "timesheet_reminders,thunder_engagement_sweep")
    names = enabled_names()
    assert "interview_consistency" in names and "client_contact_hold_sweep" in names
    assert "thunder_engagement_sweep" in names
    assert len(names) == len(set(names))


def test_tasks_waiting_over_an_hour_turn_the_queue_degraded(db):
    from app.api.v1.endpoints.flash_queue_metrics import waiting_too_long
    from app.models.channel_queue import ChannelQueueItem

    f.tenant(db)
    kind = f"probe_{f.uid()}"
    db.add(ChannelQueueItem(id=f"q-{f.uid()}", message_id="m", tenant_id=1, type=kind, channel_type="EMAIL",
                            status="PENDING", payload={}, error="NOT_SENT: waits",
                            created_at=datetime.utcnow() - timedelta(hours=2)))
    db.add(ChannelQueueItem(id=f"q-{f.uid()}", message_id="m", tenant_id=1, type=f"{kind}_later",
                            channel_type="EMAIL", status="PENDING", payload={},
                            created_at=datetime.utcnow() - timedelta(hours=2),
                            scheduled_for=datetime.utcnow() + timedelta(days=1)))
    db.add(ChannelQueueItem(id=f"q-{f.uid()}", message_id="m", tenant_id=1, type=f"{kind}_held",
                            channel_type="EMAIL", status="PENDING", payload={}, error="NOT_SENT: send window",
                            created_at=datetime.utcnow() - timedelta(days=1),
                            next_retry_at=datetime.utcnow() + timedelta(hours=3)))
    db.add(ChannelQueueItem(id=f"q-{f.uid()}", message_id="m", tenant_id=1, type=f"{kind}_overdue",
                            channel_type="EMAIL", status="PENDING", payload={}, error="NOT_SENT: send window",
                            created_at=datetime.utcnow() - timedelta(days=1),
                            next_retry_at=datetime.utcnow() - timedelta(hours=2)))
    db.commit()
    stuck = {row["type"]: row for row in waiting_too_long(db)}
    assert f"{kind}_held" not in stuck  # held for a later retry: waiting, not stuck
    assert stuck[f"{kind}_overdue"]["count"] == 1  # its retry time passed long ago: stuck
    assert stuck[kind]["count"] == 1 and stuck[kind]["reason"] == "NOT_SENT: waits"
    assert f"{kind}_later" not in stuck  # a task meant for later is not stuck
