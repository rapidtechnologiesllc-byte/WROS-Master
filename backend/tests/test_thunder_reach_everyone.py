"""CEO 2026-12-10 (#666): "every 30 minutes thunder runs a check across if the candidate is not manually turned off it
has to reach out and update history, you can maintain manually on/off in history and when user has decided to not be
reached out" -- and "make sure not to send bulk emails as our domain will hit spam filter".

35,706 bulk-imported candidates were created with Thunder off and never contacted."""
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.candidate import Candidate
from app.models.candidate_history import CandidateHistory
from app.models.tenant import Tenant
from app.services import thunder_engagement_sweep as sweep
from app.services.candidate_contact_policy import THUNDER_EVENT, set_thunder


@pytest.fixture
def db(test_db_engine):
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    if session.query(Tenant).filter_by(id=1).first() is None:
        session.add(Tenant(id=1, name="BlitzenX"))
        session.flush()
    yield session
    session.close()
    outer.rollback()
    connection.close()


@pytest.fixture(autouse=True)
def plenty(monkeypatch):
    monkeypatch.setattr(settings, "THUNDER_FIRST_TOUCH_PER_DAY", 480)  # 10 a run


def candidate(db, *, thunder=True, source=None, minutes=0):
    c = Candidate(candidateID=f"CAN-{uuid.uuid4().hex[:8]}", candidateFirstName="Neha", candidateLastName="S",
                  candidateEmail=f"{uuid.uuid4().hex[:8]}@candidate.example.com", candidatePassword="x", tenant_id=1,
                  thunder_enabled=thunder, recruitment_source=source,
                  candidateCreatedAt=datetime.utcnow() - timedelta(days=400) + timedelta(minutes=minutes))
    db.add(c)
    db.flush()
    return c


def run(db):
    queued = []
    with patch("app.services.thunder_mail.cadence_service.enqueue_once",
               side_effect=lambda task, task_id, data, tenant_id: queued.append(data["candidate_id"]) or True):
        sweep.run_sweep(db)
    return queued


def history(db, c):
    return [h.note for h in db.query(CandidateHistory).filter_by(candidateID=c.candidateID, event_type=THUNDER_EVENT)
            .order_by(CandidateHistory.id)]


def test_an_imported_candidate_nobody_turned_off_is_switched_on_and_reached_on_their_history(db):
    c = candidate(db, thunder=False, source=sweep.IMPORT_SOURCE)  # created over a year ago: no look-back any more
    assert c.candidateID in run(db)
    assert c.thunder_enabled
    notes = history(db, c)
    assert notes[0].startswith("Thunder turned on by the system: imported candidate")
    assert notes[1].startswith("Thunder started reaching out")


def test_switched_off_by_a_person_or_by_the_candidate_stays_off(db):
    by_hand = candidate(db, thunder=True, source=sweep.IMPORT_SOURCE)
    set_thunder(db, by_hand, False, "switched by hand on the candidate screen", by_id="U-1", by_name="Avinash")
    asked = candidate(db, thunder=True, source=sweep.IMPORT_SOURCE)
    from app.services.thunder_mail.cadence_service import stop

    stop(db, None, asked, "unsubscribe")
    db.flush()
    queued = run(db)
    assert by_hand.candidateID not in queued and asked.candidateID not in queued
    assert history(db, by_hand) == ["Thunder turned off by Avinash: switched by hand on the candidate screen"]
    assert history(db, asked)[0].startswith("Thunder turned off by the system: the candidate asked not to be contacted")


def test_a_candidate_switched_off_before_any_history_and_not_imported_stays_off(db):
    vendor = candidate(db, thunder=False, source="SUBVENDOR")
    assert vendor.candidateID not in run(db)


def test_a_switch_that_changes_nothing_writes_nothing(db):
    c = candidate(db, thunder=True)
    assert set_thunder(db, c, True, "again") is False
    assert history(db, c) == []


def test_never_a_bulk_send_a_few_per_run_and_never_past_the_day(db, monkeypatch):
    from app.models.channel_queue import ChannelQueueItem

    monkeypatch.setattr(settings, "THUNDER_FIRST_TOUCH_PER_DAY", 96)  # 48 runs a day -> 2 a run
    mine = [candidate(db, thunder=False, source=sweep.IMPORT_SOURCE, minutes=n) for n in range(5)]
    ids = {c.candidateID for c in mine}
    assert len([cid for cid in run(db) if cid in ids]) <= 2
    for n in range(96):  # the day's allowance already queued
        db.add(ChannelQueueItem(id=f"eng-{uuid.uuid4().hex}", message_id=f"m-{n}", tenant_id=1,
                                type=sweep.ENGAGE_TASK, channel_type="THUNDER_QUEUE", status="COMPLETED",
                                payload={"candidate_id": "x"}, retry_count=0, created_at=datetime.utcnow()))
    db.flush()
    assert sweep.per_run_limit(db, datetime.utcnow()) == 0
    assert run(db) == []


def test_employees_and_closed_candidates_are_never_reached(db):
    from app.models.candidate import CandidateStatus

    closed = candidate(db, thunder=False, source=sweep.IMPORT_SOURCE)
    db.add(CandidateStatus(candidateID=closed.candidateID, status="Hired"))
    db.flush()
    assert closed.candidateID not in run(db)
    assert not closed.thunder_enabled and history(db, closed) == []


def test_the_sweep_runs_every_30_minutes():
    from app.core.scheduled_jobs import SWEEP_INTERVAL, _JOBS

    job = next(j for j in _JOBS if j.name == "thunder_engagement_sweep")
    assert job.interval == SWEEP_INTERVAL == timedelta(minutes=30)
