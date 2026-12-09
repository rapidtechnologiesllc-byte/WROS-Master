"""Thunder says in the candidate's History why it held back (CEO 2026-12-09), once per reason, and a
candidate added now is engaged right after it is saved, not by the hourly sweep."""
import os
import uuid
from unittest.mock import patch

import pytest
from sqlalchemy.orm import Session

os.environ.setdefault("JWT_SECRET", "test-secret-0123456789abcdef0123456789abcdef")

from app.models.candidate import Candidate  # noqa: E402
from app.models.candidate_history import CandidateHistory  # noqa: E402
from app.models.tenant import Tenant  # noqa: E402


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


def _candidate(db, **kw):
    c = Candidate(candidateID=f"CAN-{uuid.uuid4().hex[:8]}", candidateFirstName="Asha", candidateLastName="R",
                  candidateEmail=f"{uuid.uuid4().hex[:8]}@candidate.example.com", candidatePassword="x", tenant_id=1,
                  thunder_enabled=kw.pop("thunder_enabled", True), **kw)
    db.add(c)
    db.flush()
    return c


def _notes(db, candidate_id):
    return [n for (n,) in db.query(CandidateHistory.note).filter(CandidateHistory.candidateID == candidate_id,
                                                                  CandidateHistory.event_type == "Thunder")
            .order_by(CandidateHistory.id)]


def test_a_hold_is_written_once_per_reason_and_again_after_a_send(db):
    from app.services.thunder_mail import held_notes

    c = _candidate(db)
    assert held_notes.note(db, c.candidateID, "not contactable: in a no-contact period")
    assert not held_notes.note(db, c.candidateID, "not contactable: in a no-contact period")
    assert not held_notes.note(db, c.candidateID, "outside candidate-local send window")  # pacing, not a hold
    held_notes.note_sent(db, c.candidateID, "Hello")
    assert held_notes.note(db, c.candidateID, "not contactable: in a no-contact period")
    assert _notes(db, c.candidateID) == ["Thunder held back: not contactable: in a no-contact period",
                                         "Thunder emailed the candidate: Hello",
                                         "Thunder held back: not contactable: in a no-contact period"]


def test_the_sweep_and_engage_now_write_why_a_candidate_was_not_contacted(db):
    from app.services import thunder_engagement_sweep as sweep

    c = _candidate(db)
    with patch("app.services.candidate_contact_policy.is_contactable", return_value=(False, "Thunder is off")):
        assert sweep.engage_now(db, c) is False
        sweep.run_sweep(db)
    assert _notes(db, c.candidateID) == ["Thunder held back: not contacted: Thunder is off"]


def test_a_stop_is_written_to_history(db):
    from app.services.thunder_mail import cadence_service

    c = _candidate(db)
    cadence_service.stop(db, None, c, "email consent revoked")
    assert _notes(db, c.candidateID) == ["Thunder held back: outreach stopped: email consent revoked"]


def test_a_new_candidate_is_engaged_after_it_is_committed_not_before():
    from app.services.message_handlers import candidate_creation_unified_handler as handler

    source = open(handler.__file__, encoding="utf-8").read()
    assert "task_name='engage_candidate_with_thunder'" not in source
    assert "engage_now(db, candidate)" in source
