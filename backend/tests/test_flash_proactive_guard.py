"""Flash's own next steps (#738): only reminders run alone; everything else is refused."""
import pytest

from app.services import flash_proactive_guard as guard


@pytest.mark.parametrize("step", sorted(guard.ALLOWED_STEPS))
def test_reminders_run_on_their_own(step):
    ran = []
    assert guard.run_own_step(step, {step: lambda: ran.append(step)}) is True
    assert ran == [step]


@pytest.mark.parametrize("step", sorted(guard.HUMAN_ONLY))
def test_actions_that_need_a_person_are_refused_and_never_run(step):
    ran = []
    assert guard.run_own_step(step, {step: lambda: ran.append(step)}) is False
    assert ran == []
    with pytest.raises(guard.StepRefused, match="needs a person"):
        guard.require_allowed(step)


def test_an_unknown_step_is_refused():
    with pytest.raises(guard.StepRefused, match="not on Flash's list"):
        guard.require_allowed("delete_job")


def test_an_allowed_step_without_a_handler_does_nothing():
    assert guard.run_own_step("remind_missing_feedback", {}) is False


def test_the_details_reminder_is_a_template_that_asks_for_details_and_links_the_portal():
    from app.services.thunder_mail import candidate_notices as notices

    template = notices.all_templates()[notices.DETAILS_MISSING]
    assert "details" in template["subject"].lower()
    assert "reply to this email" in template["body"]
    assert "{{portal_link}}" not in template["body"]
    assert "{{candidate_first_name}}" in template["body"]


def test_queue_details_missing_asks_once_per_candidate_and_job(monkeypatch):
    from app.services.thunder_mail import candidate_notices as notices

    calls = []
    monkeypatch.setattr(notices, "queue_notice", lambda db, c, key, ref, now=None: calls.append((key, ref)) or "e1")
    notices.queue_details_missing(None, object(), 42)
    assert calls == [(notices.DETAILS_MISSING, "job-42-details")]


def test_the_details_reminder_is_not_sent_once_the_details_are_complete(monkeypatch):
    """The real send-time branch in candidate_notices._variables: nothing missing means NotSent."""
    from types import SimpleNamespace

    from app.services import ai_conversation_service as ai
    from app.services.thunder_mail import candidate_notices as notices

    monkeypatch.setattr(ai, "get_missing_fields", lambda candidate, db: [])
    row = SimpleNamespace(kind=notices.DETAILS_MISSING, ref="job-42-details")
    candidate = SimpleNamespace(candidateID="CAN-1", candidateFirstName="Ana")
    with pytest.raises(notices.NotSent, match="complete since"):
        notices._variables(None, candidate, row, "Acme")


def test_the_details_reminder_lists_the_missing_items_for_a_reply(monkeypatch):
    from types import SimpleNamespace

    from app.services import ai_conversation_service as ai
    from app.services.thunder_mail import candidate_notices as notices

    monkeypatch.setattr(ai, "get_missing_fields", lambda candidate, db: [
        {"field": "email", "label": "Email", "source": "candidate"},
        {"field": "notice", "label": "Notice period", "source": "candidate"},
        {"field": "resume", "label": "Resume", "source": "document"}])
    row = SimpleNamespace(kind=notices.DETAILS_MISSING, ref="job-42-details")
    candidate = SimpleNamespace(candidateID="CAN-1", candidateFirstName="Ana")
    variables = notices._variables(None, candidate, row, "Acme")
    assert variables["missing_items"] == "- Email\n- Notice period"


def test_flash_instructs_an_ask_only_for_candidate_items(monkeypatch):
    from types import SimpleNamespace

    from app.services import ai_conversation_service as ai
    from app.services import flash_details_instruction as fdi

    monkeypatch.setattr(ai, "get_missing_fields", lambda candidate, db: [
        {"field": "email", "label": "Email", "source": "candidate"},
        {"field": "resume", "label": "Resume", "source": "document"}])
    out = fdi.instruction_for(None, SimpleNamespace(), reason="test")
    assert out == {"action": fdi.ASK, "items": ["Email"], "reason": "test"}


def test_flash_instructs_nothing_when_no_candidate_items_are_missing(monkeypatch):
    from types import SimpleNamespace

    from app.services import ai_conversation_service as ai
    from app.services import flash_details_instruction as fdi

    monkeypatch.setattr(ai, "get_missing_fields", lambda candidate, db: [
        {"field": "resume", "label": "Resume", "source": "document"}])
    assert fdi.instruction_for(None, SimpleNamespace(), reason="x")["action"] == fdi.NOTHING
