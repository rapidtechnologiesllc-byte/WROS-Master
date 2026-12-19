"""#811: a rescheduled interview's feedback task follows the new time (no duplicate); a cancelled interview's
feedback tasks are deleted, completed ones included."""
import datetime as dt
import uuid

import pytest
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.task import FEEDBACK_TASK_CATEGORY, Task
from app.models.user import Interview, InterviewPanel, PanelMember
from app.services import interview_feedback_task_service as tasks
from tests.scope_fixtures import person, scoped_role, two_bu_world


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
def no_queue(monkeypatch):
    from app.services.message_queue_service import MessageQueueService

    monkeypatch.setattr(MessageQueueService, "enqueue", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr("app.services.thunder_mail.cadence_service.enqueue_once", lambda *a, **k: True)


@pytest.fixture
def w(db):
    from app.models.tenant import Tenant

    if not db.get(Tenant, 1):
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    return two_bu_world(db)


def _round(db, interviewer):
    """A round that ended two hours ago, with one feedback task for the interviewer."""
    candidate = Candidate(candidateID=f"C-{uuid.uuid4().hex[:8]}", candidateFirstName="Asha", candidateLastName="Rao",
                          candidateEmail=f"{uuid.uuid4().hex[:8]}@example.com", candidatePassword="x", tenant_id=1)
    db.add(candidate)
    db.flush()
    panel = InterviewPanel(candidate_id=candidate.candidateID, round_name="Screening")
    db.add(panel)
    db.flush()
    db.add(PanelMember(panel_id=panel.id, interviewer_id=interviewer.UserID))
    start = dt.datetime.utcnow() - dt.timedelta(hours=3)
    interview = Interview(panel_id=panel.id, candidate_id=candidate.candidateID, start_time=start,
                          end_time=start + dt.timedelta(hours=1), status="Completed")
    db.add(interview)
    db.commit()
    tasks.sync_pending_feedback_tasks_for_interview(db, interview)
    return interview


def _feedback_tasks(db, interview):
    return db.query(Task).filter(Task.category == FEEDBACK_TASK_CATEGORY, Task.interview_id == interview.id).all()


def test_a_reschedule_moves_the_open_task_and_creates_no_duplicate(db, w):
    interviewer = person(db, scoped_role(db), "Panel", w.bu_a.id)
    db.commit()
    interview = _round(db, interviewer)
    assert len(_feedback_tasks(db, interview)) == 1

    new_start = dt.datetime.utcnow() - dt.timedelta(hours=1)
    interview.start_time, interview.end_time = new_start, new_start + dt.timedelta(hours=1)
    db.commit()
    assert tasks.retime_feedback_tasks(db, interview) == 1
    tasks.sync_pending_feedback_tasks_for_interview(db, interview)  # sync must not add a second one
    db.commit()

    rows = _feedback_tasks(db, interview)
    assert len(rows) == 1
    assert rows[0].due_date == interview.end_time + tasks.FEEDBACK_AFTER_END


def test_a_cancel_deletes_the_open_task(db, w):
    interviewer = person(db, scoped_role(db), "Panel", w.bu_a.id)
    db.commit()
    interview = _round(db, interviewer)
    assert tasks.delete_feedback_tasks_for_interview(db, interview.id) == 1
    db.commit()
    assert _feedback_tasks(db, interview) == []


def test_a_cancel_deletes_a_task_already_completed(db, w):
    interviewer = person(db, scoped_role(db), "Panel", w.bu_a.id)
    db.commit()
    interview = _round(db, interviewer)
    task = _feedback_tasks(db, interview)[0]
    task.status = "COMPLETED"
    task.completed_at = dt.datetime.utcnow()
    db.commit()

    assert tasks.delete_feedback_tasks_for_interview(db, interview.id) == 1
    db.commit()
    assert _feedback_tasks(db, interview) == []
    assert db.get(Task, task.id) is None
