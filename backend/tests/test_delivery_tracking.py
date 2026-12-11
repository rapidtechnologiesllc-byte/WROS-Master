"""#684 step 1: every email sent through Graph is recorded as sent, and a bounce marks it bounced, puts it on the
candidate's timeline and stops Thunder writing to that address."""
import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.candidate_history import CandidateHistory
from app.models.channel_queue import ChannelQueueItem
from app.models.email_delivery import EmailDelivery
from app.models.tenant import Tenant
from app.models.thunder_email import ThunderCadenceState, ThunderEmailMessage
from app.services import delivery_tracking, outbound_transport
from app.services.thunder_mail.graph_mailbox import GraphMailbox


def uid():
    return uuid.uuid4().hex[:8]


@pytest.fixture
def db(test_db_engine):
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    with patch("app.core.database.SessionLocal", return_value=session), patch.object(session, "close"):
        yield session
    session.close()
    outer.rollback()
    connection.close()


@pytest.fixture
def candidate(db):
    if db.get(Tenant, 1) is None:
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    person = Candidate(tenant_id=1, candidateID=f"CAN-{uid()}", candidateEmail=f"c{uid()}@example.com",
                       candidatePassword="h", candidateFirstName="Test", candidateLastName="Person")
    db.add(person)
    db.flush()
    db.add(ThunderCadenceState(candidate_id=person.candidateID, tenant_id=1, cadence_seq=1, stage="ENGAGED",
                               next_step="2"))
    item = ChannelQueueItem(id=f"thunder_send:{person.candidateID}:1:1", message_id=f"m-{uid()}", tenant_id=1,
                            type="thunder_send_email", channel_type="EMAIL", status="PROCESSING",
                            payload={"candidate_id": person.candidateID, "step": "1"})
    db.add(item)
    db.commit()
    return SimpleNamespace(candidate=person, item=item)


def _sent_email(db, candidate, internet_id="<orig@blitzenx.com>", conversation="conv-1"):
    with outbound_transport.context(queue_message_id=candidate.item.id, tenant_id=1):
        delivery_tracking.drafted("helpdesk@blitzenx.com", ("g-1", conversation, internet_id),
                                  candidate.candidate.candidateEmail, "The role")
    delivery_tracking.sent("helpdesk@blitzenx.com", "g-1")
    return db.query(EmailDelivery).filter_by(graph_message_id="g-1").one()


def test_a_drafted_and_sent_email_is_recorded_against_its_queue_message_and_candidate(db, candidate):
    row = _sent_email(db, candidate)
    assert row.status == "SENT" and row.sent_at is not None
    assert row.queue_message_id == candidate.item.id
    assert row.candidate_id == candidate.candidate.candidateID
    assert delivery_tracking.by_queue_message(db, [candidate.item.id])[candidate.item.id]["status"] == "SENT"


def test_graph_mailbox_records_its_drafts_and_sends():
    body = {"id": "g-9", "conversationId": "c", "internetMessageId": "<x@y>"}
    http = SimpleNamespace(request=lambda *a, **k: SimpleNamespace(status_code=201, content=b"x", json=lambda: body,
                                                                   headers={}, text=""))
    box = GraphMailbox("helpdesk@blitzenx.com", http=http, token_provider=lambda: "t")
    with patch.object(outbound_transport, "authorize"), patch.object(delivery_tracking, "drafted") as drafted, \
            patch.object(outbound_transport, "send_draft"), patch.object(delivery_tracking, "sent") as sent:
        box.create_draft("person@example.com", "Hello", "<p>Hi</p>", "ref")
        box.send("g-9")
    drafted.assert_called_once_with("helpdesk@blitzenx.com", ("g-9", "c", "<x@y>"), "person@example.com", "Hello")
    sent.assert_called_once_with("helpdesk@blitzenx.com", "g-9")


def _bounce(**extra):
    return {"id": f"in-{uid()}", "subject": "Undeliverable: The role", "conversationId": "conv-other",
            "uniqueBody": {"content": "<p>The email address couldn't be found.</p>"}, **extra}


def test_a_bounce_marks_the_email_the_timeline_and_stops_thunder(db, candidate):
    row = _sent_email(db, candidate)
    db.add(ThunderEmailMessage(id=str(uuid.uuid4()), tenant_id=1, candidate_id=candidate.candidate.candidateID,
                               direction="OUT", status="SENT", cadence_seq=1, step="1",
                               mailbox="helpdesk@blitzenx.com", internet_message_id="<orig@blitzenx.com>"))
    db.commit()
    handled = delivery_tracking.record_bounce(db, _bounce(), {"in-reply-to": "<orig@blitzenx.com>"},
                                              "postmaster@outlook.com", datetime.utcnow())
    assert handled
    db.refresh(row)
    assert row.status == "BOUNCED" and "couldn't be found" in row.bounce_reason
    assert db.query(ThunderEmailMessage).filter_by(candidate_id=candidate.candidate.candidateID).one().status == "BOUNCED"
    entry = db.query(CandidateHistory).filter_by(candidateID=candidate.candidate.candidateID,
                                                 event_type="Email Bounced").one()
    assert "The role" in entry.note
    state = db.query(ThunderCadenceState).filter_by(candidate_id=candidate.candidate.candidateID).one()
    assert (state.stage, state.stop_reason) == ("STOPPED", "email bounced")
    assert delivery_tracking.by_queue_message(db, [candidate.item.id])[candidate.item.id]["status"] == "BOUNCED"


def test_a_bounce_is_matched_by_its_thread_when_it_names_no_message(db, candidate):
    row = _sent_email(db, candidate, internet_id="<other@blitzenx.com>", conversation="conv-7")
    assert delivery_tracking.record_bounce(db, _bounce(conversationId="conv-7", subject="Delivery has failed"), {},
                                           "mailer-daemon@example.com", datetime.utcnow())
    db.refresh(row)
    assert row.status == "BOUNCED"


def test_an_ordinary_reply_is_not_a_bounce_and_an_unknown_bounce_is_set_aside(db, candidate):
    _sent_email(db, candidate)
    assert not delivery_tracking.record_bounce(db, {"subject": "Re: The role", "conversationId": "conv-1"},
                                               {"in-reply-to": "<orig@blitzenx.com>"}, "c@example.com", datetime.utcnow())
    assert delivery_tracking.record_bounce(db, _bounce(conversationId="nothing"), {}, "postmaster@x.com",
                                           datetime.utcnow())
    assert db.query(EmailDelivery).filter_by(graph_message_id="g-1").one().status == "SENT"
