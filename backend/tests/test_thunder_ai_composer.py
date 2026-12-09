"""#629: Thunder's emails are written by the AI for each candidate; the required parts stay verbatim; anything
wrong sends the approved template."""
import json
from types import SimpleNamespace

from app.services.thunder_mail import ai_composer

CAND = SimpleNamespace(candidateID="CAN-x", tenant_id=1, candidateFirstName="Ana", candidateJobTitle="Guidewire Developer",
                       candidateExperience="8 years", candidateCurrentLocation="Pune", candidateSkills="PolicyCenter, Gosu")
REQUEST = "<p>Could you send: notice period, expected salary. <a href='https://p/x'>Your portal</a></p>"
TEMPLATE = "<p>Hi Ana, we have roles that fit.</p>" + REQUEST + "<p>Regards,<br>Sam</p>"


class _Db:
    """Just enough of a session for the thread and winners queries: nothing found."""
    def query(self, *a, **k):
        return self

    def filter(self, *a, **k):
        return self

    def order_by(self, *a):
        return self

    def limit(self, n):
        return self

    def all(self):
        return []


def _llm(subject, body):
    return lambda *a: json.dumps({"subject": subject, "body_html": body})


def _compose(llm, salary=""):
    return ai_composer.compose(_Db(), CAND, "2", "2", "Roles for you", TEMPLATE, REQUEST, salary, "", llm_call=llm)


def test_the_ai_writes_the_email_and_the_details_request_stays_verbatim(monkeypatch):
    monkeypatch.setattr("app.services.prompt_framework_service._write_log", lambda *a, **k: None)
    subject, body = _compose(_llm("Ana, PolicyCenter roles in Pune", "<p>Hi Ana, your PolicyCenter work stands out.</p>"))
    assert subject == "Ana, PolicyCenter roles in Pune"
    assert body.startswith("<p>Hi Ana, your PolicyCenter") and body.endswith(REQUEST + "<p>Regards,<br>Sam</p>")


def test_an_invented_salary_or_a_merge_slot_sends_the_template(monkeypatch):
    monkeypatch.setattr("app.services.prompt_framework_service._write_log", lambda *a, **k: None)
    assert _compose(_llm("Hi", "<p>We pay $95/hr for this.</p>")) is None
    assert _compose(_llm("Hi", "<p>Hi {first_name}</p>")) is None
    assert _compose(_llm("Hi", "<p>The role pays $95/hr.</p>"), salary="$90/hr") is None


def test_the_model_down_or_unreadable_sends_the_template(monkeypatch):
    monkeypatch.setattr("app.services.prompt_framework_service._write_log", lambda *a, **k: None)
    monkeypatch.setattr("app.services.prompt_framework_service.time.sleep", lambda s: None, raising=False)

    def down(*a):
        raise RuntimeError("503")

    assert _compose(down) is None
    assert _compose(lambda *a: "Sure! Here is an email...") is None


def test_no_key_sends_the_template_at_once(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert ai_composer.compose(_Db(), CAND, "2", "2", "Roles", TEMPLATE, REQUEST, "", "") is None
