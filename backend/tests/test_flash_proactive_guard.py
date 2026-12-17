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
