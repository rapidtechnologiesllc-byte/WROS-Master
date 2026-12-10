"""#643: a point per interview a panel member takes; Hiring Analytics lists them by period, the home screen shows the
month's top three."""
import datetime as dt
import uuid

import pytest
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.tenant import Tenant
from app.models.user import Interview, InterviewFeedback, InterviewPanel
from app.services import interviewer_points_service as points
from tests.scope_fixtures import ApiClient, person, scoped_role, two_bu_world


@pytest.fixture
def db(test_db_engine):
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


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


TODAY = dt.date(2026, 12, 15)


def _interview(db, when, panel, *, status="Completed", skipped=()):
    candidate = Candidate(candidateID=f"C-{uuid.uuid4().hex[:8]}", candidateFirstName="Asha", candidateLastName="Rao",
                          candidateEmail=f"{uuid.uuid4().hex[:8]}@example.com", candidatePassword="x", tenant_id=1)
    db.add(candidate)
    db.flush()
    round_ = InterviewPanel(candidate_id=candidate.candidateID, round_name="Technical")
    db.add(round_)
    db.flush()
    start = dt.datetime.combine(when, dt.time(10))
    interview = Interview(panel_id=round_.id, candidate_id=candidate.candidateID, start_time=start,
                          end_time=start + dt.timedelta(hours=1), status=status)
    db.add(interview)
    db.flush()
    for member in panel:
        db.add(InterviewFeedback(interview_id=interview.id, interviewer_id=member.UserID,
                                 comments="[NOT_ATTENDED] on leave" if member in skipped else "Strong",
                                 recommendation=None if member in skipped else "Hire"))
    db.commit()
    return interview


def _people(db, w, n):
    found = [person(db, scoped_role(db), f"Panel {i}", w.bu_a.id) for i in range(n)]
    db.commit()
    return found


def test_a_point_per_held_interview_with_feedback(db, w):
    a, b, c = _people(db, w, 3)
    _interview(db, TODAY, [a, b])
    _interview(db, TODAY - dt.timedelta(days=3), [a])
    _interview(db, TODAY, [a, c], skipped=[c])                 # c did not attend: no point
    _interview(db, TODAY, [b], status="Cancelled")             # not held
    _interview(db, TODAY, [b], status="No Show")               # not held
    _interview(db, TODAY - dt.timedelta(days=40), [b, c])      # last month
    rows = {r["user_id"]: r for r in points.interviewer_points(db, 1, dt.date(2026, 12, 1), dt.date(2026, 12, 31))}
    assert (rows[a.UserID]["points"], rows[a.UserID]["rank"]) == (3, 1)
    assert (rows[b.UserID]["points"], rows[b.UserID]["rank"]) == (1, 2)
    assert (rows[c.UserID]["points"], rows[c.UserID]["not_attended"]) == (0, 1)
    with pytest.raises(ValueError):
        points.interviewer_points(db, 1, TODAY, TODAY - dt.timedelta(days=1))


def test_the_month_board_shows_the_top_three_ranks_and_keeps_ties(db, w):
    a, b, c, d, e = _people(db, w, 5)
    for _ in range(3):
        _interview(db, TODAY, [a])
    _interview(db, TODAY, [b, c])
    _interview(db, TODAY, [b, c])
    _interview(db, TODAY, [d])
    _interview(db, TODAY - dt.timedelta(days=20), [e, e])      # November: not this month
    board = points.leaders_of_the_month(db, 1, today=TODAY)
    assert (board["date_from"], board["date_to"]) == (dt.date(2026, 12, 1), dt.date(2026, 12, 31))
    ranks = {r["user_id"]: r["rank"] for r in board["leaders"]}
    assert ranks == {a.UserID: 1, b.UserID: 2, c.UserID: 2}  # d is fourth; e's points are November's


def test_hiring_analytics_lists_panel_members_and_every_employee_sees_the_board(api, db, w):
    a, b = _people(db, w, 2)
    today = dt.datetime.utcnow().date()
    _interview(db, today, [a, b])
    _interview(db, today, [a])
    report = api.get(w.org_user, f"/api/v1/analytics/hiring?date_from={today.replace(day=1)}&date_to={today}")
    assert report.status_code == 200, report.text
    got = {r["user_id"]: r["points"] for r in report.json()["interviewers"]}
    assert got[a.UserID] == 2 and got[b.UserID] == 1

    board = api.get(b, "/api/v1/analytics/interview-leaders")
    assert board.status_code == 200, board.text
    assert [r["user_id"] for r in board.json()["leaders"]][:2] == [a.UserID, b.UserID]
