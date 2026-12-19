"""#801: Flash approves every Thunder email; approval releases the send and queues the in-house intelligence refresh."""
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.api.v1.endpoints import thunder_approvals as endpoints
from app.core.config import settings
from app.models.candidate import Candidate
from app.models.candidate_intelligence import CandidateIntelligenceProfile
from app.models.tenant import Tenant
from app.models.thunder_email import ThunderCadenceState, ThunderEmailMessage, ThunderSendApproval
from app.services.flash_brain.llm import BrainUnavailable
from app.services.message_handlers import candidate_intelligence_handler as intel
from app.services.thunder_mail import cadence_service as cadence
from app.services.thunder_mail import send_approval

NOW = datetime(2026, 12, 18, 10, 0, 0)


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
def queued(monkeypatch):
    """Records every queue enqueue (send and intelligence) without a live queue."""
    sent = []
    monkeypatch.setattr(cadence, "enqueue_once", lambda task, task_id, data, tenant, **k: sent.append((task, task_id)) or True)
    return sent


@pytest.fixture
def user():
    return SimpleNamespace(tenant_id=1, UserID="U-FLASH-1", UserName="Flash Approver", UserEmail="flash@example.com")


def _candidate(db, **fields):
    if db.query(Tenant).filter_by(id=1).first() is None:
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    candidate = Candidate(tenant_id=1, candidateID=f"CAN-{uuid.uuid4().hex[:10]}", candidatePassword="h",
                          candidateFirstName="Ria", candidateLastName="Das",
                          candidateEmail=f"r{uuid.uuid4().hex[:8]}@example.com", candidateJobTitle="Data Engineer",
                          candidateSkills="python, sql", **fields)
    db.add(candidate)
    db.flush()
    return candidate


def _held(db, candidate, step="2", next_step="2", stage="ACTIVE"):
    state = ThunderCadenceState(candidate_id=candidate.candidateID, tenant_id=1, stage=stage, cadence_seq=1,
                                next_step=next_step, next_action_at=NOW)
    db.add(state)
    out = ThunderEmailMessage(id=str(uuid.uuid4()), candidate_id=candidate.candidateID, tenant_id=1, direction="OUT",
                              status="QUEUED", cadence_seq=1, step=step, mailbox="t@example.com")
    db.add(out)
    db.flush()
    return state, out


def test_unapproved_email_is_held_with_the_text_flash_will_see(db):
    candidate = _candidate(db)
    state, out = _held(db, candidate)
    result = send_approval.hold_for_approval(db, candidate, state, cadence_seq=1, step="2", out=out,
                                             subject="Hello", body="<p>Hi</p>", signal="Follow-up after silence")
    approval = db.query(ThunderSendApproval).filter_by(candidate_id=candidate.candidateID).one()
    assert result["status"] == "awaiting_approval"
    assert (approval.status, approval.subject, approval.body_html, approval.signal) == \
        ("PENDING", "Hello", "<p>Hi</p>", "Follow-up after silence")
    assert out.status == send_approval.HELD
    assert send_approval.approved_for(db, candidate.candidateID, 1, "2") is None  # nothing approved, nothing sent


def test_approve_releases_once_and_queues_intelligence(db, user, queued):
    candidate = _candidate(db)
    state, out = _held(db, candidate)
    send_approval.hold_for_approval(db, candidate, state, cadence_seq=1, step="2", out=out,
                                    subject="Hello", body="<p>Hi</p>", signal="s")
    db.commit()
    approval = db.query(ThunderSendApproval).filter_by(candidate_id=candidate.candidateID).one()

    first = endpoints.approve_thunder_send(approval.id, db=db, current_user=user)
    assert first["status"] == "APPROVED" and first["decided_by_name"] == "Flash Approver"
    tasks = [task for task, _ in queued]
    assert tasks == ["thunder_send_email", "candidate_intelligence_refresh"]

    with pytest.raises(Exception) as again:
        endpoints.approve_thunder_send(approval.id, db=db, current_user=user)
    assert "not PENDING" in str(again.value.detail)  # a second approval does not send again


def test_reject_does_not_send_and_stops_planning_the_step(db, user, queued):
    candidate = _candidate(db)
    state, out = _held(db, candidate)
    send_approval.hold_for_approval(db, candidate, state, cadence_seq=1, step="2", out=out,
                                    subject="Hello", body="<p>Hi</p>", signal="s")
    db.commit()
    approval = db.query(ThunderSendApproval).filter_by(candidate_id=candidate.candidateID).one()

    endpoints.reject_thunder_send(approval.id, db=db, current_user=user)
    db.refresh(state)
    assert approval.status == "REJECTED"
    assert state.next_step is None and state.next_action_at is None
    assert queued == []  # rejected emails are never queued


def test_approve_refused_when_plan_moved_on(db, user, queued):
    candidate = _candidate(db)
    state, out = _held(db, candidate, step="2", next_step="3")  # the cadence has moved to step 3
    approval = ThunderSendApproval(candidate_id=candidate.candidateID, cadence_seq=1, step="2", tenant_id=1,
                                   subject="s", body_html="b", status="PENDING")
    db.add(approval)
    db.commit()
    with pytest.raises(Exception) as moved:
        endpoints.approve_thunder_send(approval.id, db=db, current_user=user)
    assert "moved on" in str(moved.value.detail)
    assert queued == []


def test_approved_text_is_looked_up_only_when_approved(db, user):
    candidate = _candidate(db)
    db.add(ThunderSendApproval(candidate_id=candidate.candidateID, cadence_seq=1, step="2", tenant_id=1,
                               subject="s", body_html="b", status="PENDING"))
    db.flush()
    assert send_approval.approved_for(db, candidate.candidateID, 1, "2") is None


# --- in-house intelligence refresh -------------------------------------------------------------

class _FakeModel:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    def extract_json(self, *, purpose, system, user, schema, tenant_id):
        self.calls.append((purpose, user))
        if self.error:
            raise self.error
        return self.result


def _message(candidate_id):
    return SimpleNamespace(id="m1", payload={"candidate_id": candidate_id})


def test_intelligence_writes_the_profile_from_the_in_house_model(db):
    candidate = _candidate(db)
    model = _FakeModel(result={"headline": "Data engineer", "summary": "Builds pipelines.", "skills": ["python"]})
    out = intel.CandidateIntelligenceHandler.refresh_profile(_message(candidate.candidateID), db, model=model)
    profile = db.query(CandidateIntelligenceProfile).filter_by(candidate_id=candidate.candidateID).one()
    assert out["status"] == "updated"
    assert profile.status == "DONE"
    assert profile.profile_json["headline"]["source"] == "in_house_slm"
    assert "python, sql" in model.calls[0][1]


def test_intelligence_fails_loudly_when_the_in_house_model_is_not_configured(db, monkeypatch):
    candidate = _candidate(db)
    monkeypatch.setattr(settings, "FLASH_SMALL_LLM_BASE_URL", "")
    with pytest.raises(ValueError, match="in-house model not configured"):
        intel.CandidateIntelligenceHandler.refresh_profile(_message(candidate.candidateID), db)


def test_intelligence_retries_when_the_in_house_model_is_down(db):
    candidate = _candidate(db)
    model = _FakeModel(error=BrainUnavailable("small model unreachable"))
    with pytest.raises(RuntimeError, match="in-house model unavailable"):
        intel.CandidateIntelligenceHandler.refresh_profile(_message(candidate.candidateID), db, model=model)


# --- cadence interval and cap ------------------------------------------------------------------

def test_details_reminders_go_every_fifteen_days_then_stop_at_the_cap(db, monkeypatch):
    candidate = _candidate(db)
    state = ThunderCadenceState(candidate_id=candidate.candidateID, tenant_id=1, cadence_seq=1, stage="HANDOFF")
    db.add(state)
    monkeypatch.setattr(settings, "THUNDER_DETAILS_REMINDER_DAYS", 15)
    monkeypatch.setattr(settings, "THUNDER_MAX_DETAILS_REMINDERS", 2)
    missing = [{"label": "Phone"}]

    cadence.plan_after_engagement(db, state, NOW, missing)
    assert state.next_action_at == NOW + timedelta(days=15) and state.next_step == "DETAILS-1"

    for number in (1, 2):  # both reminders went out: the cap is reached
        db.add(ThunderEmailMessage(id=str(uuid.uuid4()), candidate_id=candidate.candidateID, tenant_id=1,
                                   direction="OUT", status="SENT", cadence_seq=1, step=f"DETAILS-{number}",
                                   mailbox="t@example.com"))
    db.flush()
    cadence.plan_after_engagement(db, state, NOW, missing)
    assert state.next_step.startswith("NURTURE")  # after the cap, monthly nurture, not another reminder
