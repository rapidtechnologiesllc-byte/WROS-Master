"""#801: Flash approves every Thunder email; approval releases the send and queues the in-house intelligence refresh.
#817: approve and reject are queued decisions; each outcome is recorded as SUCCESS or FAILURE on the queue."""
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.api.v1.endpoints import thunder_approvals as endpoints
from app.core.config import settings
from app.models.candidate import Candidate
from app.models.candidate_intelligence import CandidateIntelligenceProfile
from app.models.channel_queue import ChannelQueueItem
from app.models.tenant import Tenant
from app.models.thunder_email import ThunderCadenceState, ThunderEmailMessage, ThunderSendApproval
from app.services.flash_brain import llm as flash_llm
from app.services.flash_brain.llm import BrainUnavailable, TieredJsonBrain
from app.services.message_handlers import candidate_intelligence_handler as intel
from app.services.message_handlers import thunder_approval_decision_handler as decisions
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
    """Records every queue enqueue (decision, send, intelligence) without a live queue."""
    sent = []
    monkeypatch.setattr(cadence, "enqueue_once",
                        lambda task, task_id, data, tenant, **k: sent.append((task, task_id, data)) or True)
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


def _proposal(db, candidate, state, out, step="2"):
    send_approval.hold_for_approval(db, candidate, state, cadence_seq=1, step=step, out=out,
                                    subject="Hello", body="<p>Hi</p>", signal="s")
    db.commit()
    return db.query(ThunderSendApproval).filter_by(candidate_id=candidate.candidateID).one()


def _run_decision(db, queued):
    """The worker's step: run the queued thunder_approval_decision message (the last one enqueued)."""
    task, task_id, data = [q for q in queued if q[0] == "thunder_approval_decision"][-1]
    return decisions.ThunderApprovalDecisionHandler.apply_decision(SimpleNamespace(id=task_id, payload=data), db)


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


def test_approve_is_queued_then_releases_once_and_queues_intelligence(db, user, queued):
    candidate = _candidate(db)
    state, out = _held(db, candidate)
    approval = _proposal(db, candidate, state, out)

    receipt = endpoints.approve_thunder_send(approval.id, db=db, current_user=user)
    assert receipt["decision"] == "APPROVE" and receipt["queued"] is True
    assert receipt["queue_id"] == f"thunder_approval_decision:{approval.id}"
    assert [task for task, _, _ in queued] == ["thunder_approval_decision"]  # queued, not yet applied
    db.refresh(approval)
    assert approval.status == "PENDING"

    result = _run_decision(db, queued)
    assert result["status"] == "approved"
    db.refresh(approval)
    assert approval.status == "APPROVED" and approval.decided_by_name == "Flash Approver"
    assert [task for task, _, _ in queued] == [
        "thunder_approval_decision", "thunder_send_email", "candidate_intelligence_refresh"]

    with pytest.raises(Exception) as again:
        endpoints.approve_thunder_send(approval.id, db=db, current_user=user)
    assert "not PENDING" in str(again.value.detail)  # a second approval does not send again


def test_reject_is_queued_and_does_not_send_or_plan_the_step(db, user, queued):
    candidate = _candidate(db)
    state, out = _held(db, candidate)
    approval = _proposal(db, candidate, state, out)

    endpoints.reject_thunder_send(approval.id, db=db, current_user=user)
    result = _run_decision(db, queued)
    db.refresh(state)
    db.refresh(approval)
    assert result["status"] == "rejected"
    assert approval.status == "REJECTED"
    assert state.next_step is None and state.next_action_at is None
    assert [task for task, _, _ in queued] == ["thunder_approval_decision"]  # rejected emails are never queued to send


def test_approve_is_refused_by_the_queue_as_a_failure_when_plan_moved_on(db, user, queued):
    candidate = _candidate(db)
    state, out = _held(db, candidate, step="2", next_step="3")  # the cadence has moved to step 3
    approval = ThunderSendApproval(candidate_id=candidate.candidateID, cadence_seq=1, step="2", tenant_id=1,
                                   subject="s", body_html="b", status="PENDING")
    db.add(approval)
    db.commit()
    endpoints.approve_thunder_send(approval.id, db=db, current_user=user)
    with pytest.raises(ValueError, match="moved on"):  # the worker records this as FAILED with the reason
        _run_decision(db, queued)
    assert [task for task, _, _ in queued] == ["thunder_approval_decision"]


def test_conflicting_decision_is_refused_while_one_is_queued(db, user, queued):
    candidate = _candidate(db)
    state, out = _held(db, candidate)
    approval = _proposal(db, candidate, state, out)
    db.add(ChannelQueueItem(id=f"thunder_approval_decision:{approval.id}", message_id=f"thunder_approval_decision:{approval.id}",
                            tenant_id=1, type="thunder_approval_decision", channel_type="THUNDER", status="PENDING",
                            payload={"approval_id": approval.id, "decision": "APPROVE"}, retry_count=0, created_at=NOW))
    db.flush()
    with pytest.raises(Exception) as clash:
        endpoints.reject_thunder_send(approval.id, db=db, current_user=user)
    assert "already queued" in str(clash.value.detail)


def test_approval_list_shows_each_decision_as_success_failure_or_stuck(db, user):
    candidate = _candidate(db)
    state, out = _held(db, candidate)
    approval = _proposal(db, candidate, state, out)
    item = ChannelQueueItem(id=f"thunder_approval_decision:{approval.id}", message_id=f"thunder_approval_decision:{approval.id}",
                            tenant_id=1, type="thunder_approval_decision", channel_type="THUNDER", status="FAILED",
                            payload={"approval_id": approval.id, "decision": "APPROVE"}, retry_count=0,
                            error="The plan has moved on", created_at=datetime.utcnow())
    db.add(item)
    db.flush()
    row = next(r for r in endpoints.list_approvals(status=None, db=db, current_user=user)["approvals"]
               if r["id"] == approval.id)
    assert row["decision_outcome"] == "FAILURE"
    assert row["decision_error"] == "The plan has moved on"
    assert row["decision_stuck"] is False

    item.status, item.error, item.created_at = "PENDING", None, datetime.utcnow() - timedelta(hours=2)
    db.flush()
    row = next(r for r in endpoints.list_approvals(status=None, db=db, current_user=user)["approvals"]
               if r["id"] == approval.id)
    assert row["decision_outcome"] == "PENDING" and row["decision_stuck"] is True

    item.status = "COMPLETED"
    db.flush()
    row = next(r for r in endpoints.list_approvals(status=None, db=db, current_user=user)["approvals"]
               if r["id"] == approval.id)
    assert row["decision_outcome"] == "SUCCESS"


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


def test_intelligence_fails_loudly_when_no_model_is_configured(db, monkeypatch):
    candidate = _candidate(db)
    monkeypatch.setattr(settings, "FLASH_SMALL_LLM_BASE_URL", "")
    monkeypatch.setattr(flash_llm, "_gemini_brain", lambda: None)  # no Gemini key either
    with pytest.raises(ValueError, match="in-house model not configured"):
        intel.CandidateIntelligenceHandler.refresh_profile(_message(candidate.candidateID), db)


def test_intelligence_retries_when_every_model_is_down(db):
    candidate = _candidate(db)
    model = TieredJsonBrain(_FakeModel(error=BrainUnavailable("small model unreachable")),
                            _FakeModel(error=BrainUnavailable("Gemini did not answer")))
    with pytest.raises(RuntimeError, match="models unavailable"):
        intel.CandidateIntelligenceHandler.refresh_profile(_message(candidate.candidateID), db, model=model)


def test_intelligence_uses_gemini_only_when_the_in_house_model_fails(db):
    candidate = _candidate(db)
    in_house = _FakeModel(error=BrainUnavailable("small model unreachable"))
    gemini = _FakeModel(result={"headline": "Data engineer", "summary": "Builds pipelines.", "skills": ["sql"]})
    model = TieredJsonBrain(in_house, gemini)
    out = intel.CandidateIntelligenceHandler.refresh_profile(_message(candidate.candidateID), db, model=model)
    profile = db.query(CandidateIntelligenceProfile).filter_by(candidate_id=candidate.candidateID).one()
    assert out["model"] == "gemini"
    assert profile.profile_json["headline"]["source"] == "gemini"
    assert len(in_house.calls) == 1 and len(gemini.calls) == 1


def test_intelligence_never_calls_gemini_when_the_in_house_model_answers(db):
    candidate = _candidate(db)
    in_house = _FakeModel(result={"headline": "Data engineer", "summary": "Builds pipelines.", "skills": ["python"]})
    gemini = _FakeModel(result={"headline": "x", "summary": "x", "skills": []})
    model = TieredJsonBrain(in_house, gemini)
    out = intel.CandidateIntelligenceHandler.refresh_profile(_message(candidate.candidateID), db, model=model)
    profile = db.query(CandidateIntelligenceProfile).filter_by(candidate_id=candidate.candidateID).one()
    assert out["model"] == "in_house_slm"
    assert profile.profile_json["headline"]["source"] == "in_house_slm"
    assert gemini.calls == []


def test_small_tier_is_the_in_house_model_first_and_gemini_only_as_fallback(monkeypatch):
    gemini = _FakeModel()
    monkeypatch.setattr(settings, "FLASH_SMALL_LLM_BASE_URL", "http://in-house.test")
    monkeypatch.setattr(settings, "FLASH_SMALL_LLM_MODEL", "small")
    brain, reason = flash_llm.small_tier(gemini)
    assert isinstance(brain, TieredJsonBrain) and brain.first is not None and brain.fallback is gemini
    assert reason is None
    monkeypatch.setattr(settings, "FLASH_SMALL_LLM_BASE_URL", "")
    brain, _ = flash_llm.small_tier(gemini)
    assert brain is gemini  # not configured: Gemini alone, as before (#739)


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
