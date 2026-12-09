"""Before the first email: thin profile -> LinkedIn public lookup -> else a HIGH task to the recruiter (round-robin
when there is none)."""
from types import SimpleNamespace

from app.services.thunder_mail import profile_research as pr


def _cand(**kw):
    base = dict(candidateID="CAN-1", tenant_id=1, candidateFirstName="Ana", candidateLastName="Rao",
                candidateJobTitle="", candidateSkills="", linkedin_url="https://www.linkedin.com/in/ana-rao/",
                assigned_recruiter_id=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _setup(monkeypatch, *, resume=False, open_task=None):
    monkeypatch.setattr("app.services.candidate_resume_intake.has_resume", lambda db, cid: resume)
    monkeypatch.setattr(pr, "_open_task", lambda db, cid: open_task)


def test_enough_details_skip_the_lookup(monkeypatch):
    _setup(monkeypatch, resume=True)
    assert pr.prepare(None, _cand()) == "known"
    _setup(monkeypatch)
    assert pr.prepare(None, _cand(candidateJobTitle="Gosu developer", candidateSkills="Gosu")) == "known"


def test_linkedin_found_fills_the_profile(monkeypatch):
    _setup(monkeypatch)
    monkeypatch.setattr(pr, "_from_linkedin", lambda db, c, s, a: True)
    assert pr.prepare(None, _cand()) == "linkedin"


def test_linkedin_silent_asks_the_recruiter_once(monkeypatch):
    _setup(monkeypatch)
    monkeypatch.setattr(pr, "_from_linkedin", lambda db, c, s, a: False)
    asked = []
    monkeypatch.setattr(pr, "_ask_recruiter", lambda db, c: asked.append(c.candidateID) or "U1")
    assert pr.prepare(None, _cand()) == "asked" and asked == ["CAN-1"]
    _setup(monkeypatch, open_task=object())
    assert pr.prepare(None, _cand()) == "waiting"


def test_no_recruiter_gets_one_in_rotation_and_the_task_is_high(monkeypatch):
    monkeypatch.setattr(pr, "_open_task", lambda db, cid: None)
    monkeypatch.setattr(
        "app.services.recruiter_assignment_service.RecruiterAssignmentServiceForCandidates.assign_recruiter_to_candidate",
        staticmethod(lambda cid, tid, db: {"recruiter_id": "R2"}))
    made = {}
    monkeypatch.setattr("app.services.task_service.create_task",
                        lambda db, **kw: made.update(kw) or SimpleNamespace(assigned_to_user_id=kw["assigned_to_user_id"]))
    assert pr._ask_recruiter(None, _cand()) == "R2"
    assert made["priority"] == "HIGH" and made["category"] == pr.TASK_CATEGORY and made["link"] == "/candidates/CAN-1"
    assert pr._ask_recruiter(None, _cand(assigned_recruiter_id="R9")) == "R9"


def test_no_linkedin_link_or_no_search_source_is_not_found(monkeypatch):
    assert pr._from_linkedin(None, _cand(linkedin_url=None)) is False
    assert pr._from_linkedin(None, _cand(), sources=SimpleNamespace(search=[])) is False
