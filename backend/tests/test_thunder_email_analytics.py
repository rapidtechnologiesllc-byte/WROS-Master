"""11 Dec 2026: Thunder Analytics read only the old chat tables, so it showed nothing while Thunder sent dozens of
emails a day. It now counts Thunder's emails, replies, held emails and bounces."""
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.channel_queue import ChannelQueueItem
from app.models.tenant import Tenant
from app.models.thunder_email import ThunderCadenceState, ThunderEmailMessage
from app.services.thunder_analytics_service import get_thunder_analytics


@pytest.fixture
def db(test_db_engine):
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    with patch("app.core.database.SessionLocal", return_value=session):
        yield session
    session.close()
    outer.rollback()
    connection.close()


def _candidate(db):
    person = Candidate(tenant_id=1, candidateID=f"CAN-{uuid.uuid4().hex[:10]}",
                       candidateEmail=f"c{uuid.uuid4().hex[:6]}@example.com", candidatePassword="h",
                       candidateFirstName="Test", candidateLastName="Person")
    db.add(person)
    db.flush()
    return person


def _email(db, person, direction, when, status, step="1"):
    db.add(ThunderEmailMessage(id=str(uuid.uuid4()), tenant_id=1, candidate_id=person.candidateID,
                               direction=direction, status=status, cadence_seq=1, step=step, mailbox="t@bx.com",
                               sent_at=when if direction == "OUT" else None,
                               received_at=when if direction == "IN" else None))


def test_the_page_counts_thunders_emails_replies_and_held_emails(db):
    if db.get(Tenant, 1) is None:
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    # #745: all on today's UTC date, so a run just after midnight still finds them on today's trend row
    now = datetime.combine(datetime.utcnow().date(), datetime.min.time()) + timedelta(seconds=4)
    first, second = _candidate(db), _candidate(db)
    _email(db, first, "OUT", now - timedelta(seconds=3), "SENT")
    _email(db, second, "OUT", now - timedelta(seconds=2), "SENT")
    _email(db, first, "IN", now - timedelta(seconds=1), "PROCESSED")
    _email(db, second, "OUT", now, "QUEUED", step="2")  # not sent: not counted
    db.add(ThunderCadenceState(candidate_id=first.candidateID, tenant_id=1, cadence_seq=1, stage="ACTIVE",
                               job_id=None, next_step="2"))
    db.add(ChannelQueueItem(id=f"thunder_send:{second.candidateID}:1:2", message_id=f"m-{uuid.uuid4().hex[:6]}",
                            tenant_id=1, type="thunder_send_email", channel_type="EMAIL", status="PENDING",
                            error="NOT_SENT: outside candidate-local send window", payload={}))
    db.commit()

    data = get_thunder_analytics(db, "1", date_from=now.date() - timedelta(days=1), date_to=now.date())
    email = data["email"]
    assert email["emails_sent"] >= 2 and email["replies_received"] >= 1
    assert data["summary"]["candidates_reached"] >= 2 and data["summary"]["candidates_responded"] >= 1
    assert any(r["reason"] == "outside candidate-local send window" for r in email["held_now"])
    today = next(p for p in data["trends"] if p["date"] == now.date().isoformat())
    assert today["emails_sent"] >= 2 and today["replies"] >= 1
    actions = data["agent_actions_breakdown"]
    assert actions["thunder_actions"] + actions["human_actions"] >= 2
