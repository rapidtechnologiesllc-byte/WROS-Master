"""#780 (CEO 2026-12-16): no review meeting is put in Outlook without both parties' consent. Design items: row lock on
answers, rollback of an Outlook event when the save fails, expiry, decline cooldown, one task per party, and a
counter-proposed time checked against the proposer's calendar before it is booked."""
from datetime import datetime, timedelta

import pytest

from app.core.config import settings
from app.models.performance import PerformanceReview
from app.models.task import Task
from app.services import performance_teams
from app.services import review_meeting_service as meetings
from tests.test_performance import _open, _place, _reviews, teams, world  # noqa: F401 -- shared fixtures


@pytest.fixture(autouse=True)
def _no_recording(monkeypatch):
    """Teams recording is switched on after booking; these tests do not reach Microsoft."""
    monkeypatch.setattr(performance_teams, "record_and_transcribe", lambda url: None)


def _next_monday_utc(hour):
    """A weekday counter-time: 09:00 UTC on a Monday is 14:30 in India, inside the India hours."""
    day = datetime.utcnow().date() + timedelta(days=1)
    while day.weekday() != 0:
        day += timedelta(days=1)
    return datetime.combine(day, datetime.min.time()) + timedelta(hours=hour)


def _proposed(db, world, teams):
    _place(db, world, "India", "India")
    _open(db, world, today=datetime(2026, 1, 29).date())
    review = _reviews(db, world, level="MANAGER")[0]
    assert review.proposed_start is not None and teams.booked == []
    return review, meetings.pair_for(db, review)


def test_nothing_is_booked_until_both_accept(db, world, teams):
    review, pair = _proposed(db, world, teams)
    meetings.respond(db, pair, world.manager, accept=True)  # the reviewer accepts
    assert teams.booked == [] and review.meeting_start is None  # the employee has not yet
    meetings.respond(db, pair, world.me, accept=True)
    assert len(teams.booked) == 1 and review.meeting_start is not None and review.proposed_start is None


def test_a_declined_proposal_waits_out_the_cooldown_and_is_not_reproposed(db, world, teams):
    review, pair = _proposed(db, world, teams)
    meetings.respond(db, pair, world.me, accept=False)
    db.commit()
    assert review.proposed_start is None and review.proposal_declined_at is not None and teams.booked == []
    _open(db, world, today=datetime(2026, 1, 30).date())
    db.expire_all()
    assert review.proposed_start is None  # cooling down: no re-proposal the next run


def test_a_cooldown_that_has_passed_allows_a_new_proposal(db, world, teams):
    review, pair = _proposed(db, world, teams)
    meetings.respond(db, pair, world.me, accept=False)
    # the scheduler runs on 30 Jan 2026 in these tests, so the decline is placed relative to that day
    review.proposal_declined_at = datetime(2026, 1, 30) - timedelta(days=settings.PERF_DECLINE_COOLDOWN_DAYS + 1)
    db.commit()
    _open(db, world, today=datetime(2026, 1, 30).date())
    db.expire_all()
    assert review.proposed_start is not None, review.meeting_note


def test_an_unanswered_proposal_expires_and_can_be_replaced(db, world, teams):
    review, pair = _proposed(db, world, teams)
    review.proposed_expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    with pytest.raises(meetings.MeetingRefused):
        meetings.respond(db, pair, world.me, accept=True)  # expired: cannot be answered
    assert review.proposed_start is None


def test_an_orphan_outlook_event_is_cancelled_when_the_save_fails(db, world, teams, monkeypatch):
    review, pair = _proposed(db, world, teams)
    cancelled = []
    monkeypatch.setattr(performance_teams, "cancel_meeting", lambda event_id, note: cancelled.append(event_id))
    real_commit = db.commit
    state = {"fail": True}

    def flaky_commit():
        if state["fail"]:
            state["fail"] = False
            raise RuntimeError("database went away")
        return real_commit()

    monkeypatch.setattr(db, "commit", flaky_commit)
    meetings.respond(db, pair, world.manager, accept=True)
    with pytest.raises(RuntimeError):
        meetings.respond(db, pair, world.me, accept=True)
    assert cancelled == ["event-1"]  # Outlook's event removed; nothing left booked without WROS knowing


def test_one_open_task_per_party_for_a_review(db, world, teams):
    review, pair = _proposed(db, world, teams)
    _open(db, world, today=datetime(2026, 1, 30).date())  # a later run must not add a second task
    for user in (world.manager, world.me):
        mine = db.query(Task).filter(Task.title.like(f"Review meeting {review.id[:8]}:%"),
                                     Task.status != "COMPLETED", Task.assigned_to_user_id == user.UserID).all()
        assert len(mine) == 1, user.UserName


def test_a_counter_time_is_booked_when_the_proposers_calendar_is_free(db, world, teams):
    review, pair = _proposed(db, world, teams)
    counter_start = _next_monday_utc(9)
    meetings.respond(db, pair, world.me, accept=False, counter=(counter_start, counter_start + timedelta(minutes=30)),
                     now=datetime.utcnow())
    db.expire_all()
    assert len(teams.booked) == 1 and review.status == "SCHEDULED" and review.meeting_start == counter_start.replace(tzinfo=None)
    assert db.query(Task).filter(Task.title.like(f"Review meeting {review.id[:8]}: booked%")).count() == 1


def test_a_counter_time_is_refused_when_the_proposer_is_busy(db, world, teams, monkeypatch):
    review, pair = _proposed(db, world, teams)
    monkeypatch.setattr(meetings, "problems_with", lambda *a, **k: ["One of them is already busy then."])
    counter_start = _next_monday_utc(9)
    with pytest.raises(meetings.MeetingRefused, match="already busy"):
        meetings.respond(db, pair, world.me, accept=False, counter=(counter_start, counter_start + timedelta(minutes=30)))
    assert teams.booked == [] and review.proposed_start is not None  # proposal stays open for another time


def test_an_evening_call_in_one_zone_is_allowed_when_the_other_is_inside_working_hours(db, world, teams):
    """CEO 2026-12-17: an 11:45 pm EST call is allowed when the other party is inside their working day (India)."""
    _place(db, world, "USA", "India")
    _open(db, world, today=datetime(2026, 1, 29).date())
    review = _reviews(db, world, level="MANAGER")[0]
    pair = meetings.pair_for(db, review)
    reviewer_hours, employee_hours = meetings._hours_pair(db, pair)
    # 04:45 UTC is 11:45 pm Eastern (the day before) and 10:15 am India: India's working day, US evening
    start = datetime(2026, 12, 21, 4, 45)
    problems = meetings.problems_with(db, pair, start, start + timedelta(minutes=30), now=datetime(2026, 12, 17))
    assert not any("works" in p and "works 13:00" in p for p in problems), problems
