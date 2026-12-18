"""CEO 2026-11-05: "the transcript of the recording is not there, it is no AI based post interview recommendation"."""
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.interview_log import InterviewLog
from app.models.user import Interview, InterviewFeedback, InterviewPanel, Jobs
from app.services import interview_transcript_service as service
from tests.scope_fixtures import ApiClient, two_bu_world

VTT = """WEBVTT

00:00:01.000 --> 00:00:04.000
<v Avinash Mukundan>Tell me about Guidewire BillingCenter.</v>

00:00:05.000 --> 00:00:09.000
<v Jane Doe>I led BillingCenter programmes for twelve years across three carriers.</v>
"""
JOIN = "https://teams.microsoft.com/meet/123?p=abc"


class Reply:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self._body, self.text = status, body or {}, text

    def json(self):
        return self._body


class FakeGraph:
    def __init__(self, refuse=False, transcripts=True):
        self.refuse, self.transcripts, self.patched = refuse, transcripts, []

    def get(self, url, headers=None, timeout=None, params=None):
        if self.refuse and "onlineMeetings" in url:
            return Reply(403, text="No application access policy found")
        if url.endswith("?$select=id"):
            return Reply(body={"id": "user-1"})
        if url.endswith("/onlineMeetings"):
            return Reply(body={"value": [{"id": "meeting-1"}]})
        if url.endswith("/transcripts"):
            return Reply(body={"value": [{"id": "t1"}] if self.transcripts else []})
        return Reply(text=VTT)

    def patch(self, url, headers=None, json=None, timeout=None):
        self.patched.append(json)
        return Reply(200)


@pytest.fixture
def db(test_db_engine, monkeypatch):
    monkeypatch.setattr(service, "_token", lambda: "token")
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


@pytest.fixture
def w(db):
    world = two_bu_world(db)
    tenant = world.org_user.tenant_id
    world.candidate = Candidate(tenant_id=tenant, candidateID=f"CAN-{uuid.uuid4().hex[:10]}", candidatePassword="h",
                                candidateFirstName="Jane", candidateLastName="Doe",
                                candidateEmail=f"j{uuid.uuid4().hex[:6]}@example.com")
    world.job = Jobs(jobTitle="Developer", jobDescription="d", jobSkills="BillingCenter, PolicyCenter", jobExperience="5",
                     jobLocation="Remote", tenant_id=tenant)
    db.add_all([world.candidate, world.job])
    db.flush()
    world.panel = InterviewPanel(candidate_id=world.candidate.candidateID, job_id=world.job.jobID, round_name="L1")
    db.add(world.panel)
    db.flush()
    world.interview = Interview(panel_id=world.panel.id, candidate_id=world.candidate.candidateID, status="Completed",
                                start_time=datetime.utcnow() - timedelta(hours=3), end_time=datetime.utcnow() - timedelta(hours=2),
                                meeting_link=JOIN)
    db.add(world.interview)
    db.commit()
    return world


@pytest.fixture
def api(db):
    client = ApiClient(db)
    yield client
    client.close()


def _feedback(db, w, recommendation, score=8):
    db.add(InterviewFeedback(interview_id=w.interview.id, interviewer_id=w.org_user.UserID, recommendation=recommendation,
                             technical_score=score, communication_score=score, problem_solving_score=score, culture_fit_score=score))
    db.commit()


def test_teams_vtt_becomes_speaker_lines():
    assert service.vtt_to_text(VTT).splitlines()[1].startswith("Jane Doe: I led BillingCenter")


def test_the_job_keeps_the_transcript_once(db, w):
    first = service.run_interview_transcripts_job(db, http=FakeGraph())
    assert first["fetched"] >= 1
    log = db.get(InterviewLog, w.interview.id)
    assert "BillingCenter" in log.transcript_text and log.meeting_platform == "Teams"
    again = FakeGraph()
    service.run_interview_transcripts_job(db, http=again)
    assert db.get(InterviewLog, w.interview.id).transcript_text == log.transcript_text


def test_a_microsoft_refusal_is_reported_not_hidden(db, w):
    with pytest.raises(service.TranscriptAccessDenied, match="access policy"):  # a failed run, not a "success"
        service.run_interview_transcripts_job(db, http=FakeGraph(refuse=True))
    assert db.get(InterviewLog, w.interview.id) is None


class OrganizerOnly(FakeGraph):
    """#740: the meeting is found under a panel member too, but only the organizer (the HRMS mailbox) may change it
    or read its transcript; one upcoming meeting is refused outright."""
    def __init__(self, refused_link=None):
        super().__init__()
        self.refused_link = refused_link

    def get(self, url, headers=None, timeout=None, params=None):
        if url.endswith("?$select=id"):
            return Reply(body={"id": "mailbox" if "thunder" in url.lower() or "hrms" in url.lower() else "panel"})
        if self.refused_link and params and self.refused_link in params.get("$filter", ""):
            return Reply(body={"value": [{"id": "m-refused"}]})
        if "/users/panel/" in url and url.endswith("/transcripts"):
            return Reply(403, text="3003: not the organizer")
        return super().get(url, headers, timeout, params)

    def patch(self, url, headers=None, json=None, timeout=None):
        if "/users/panel/" in url or "m-refused" in url:
            return Reply(403, text='{"error":{"code":"Forbidden","message":"3003: User is not authorized to update meeting"}}')
        return super().patch(url, headers, json, timeout)


def test_the_organizer_is_tried_first(db, w, monkeypatch):
    from app.core.config import settings

    assert service._organizers(db, w.interview)[0] == settings.THUNDER_MAILBOX


def test_one_refused_meeting_does_not_stop_the_others_and_the_run_fails(db, w, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "THUNDER_MAILBOX", "hrms@example.com")
    upcoming = Interview(panel_id=w.panel.id, candidate_id=w.candidate.candidateID, status="Scheduled", mode="ONLINE",
                         start_time=datetime.utcnow() + timedelta(days=1), end_time=datetime.utcnow() + timedelta(days=1, hours=1),
                         meeting_link="https://teams.microsoft.com/meet/refused")
    db.add(upcoming)
    db.commit()
    with pytest.raises(service.TranscriptAccessDenied, match=f"interview {upcoming.id}"):
        service.run_interview_transcripts_job(db, http=OrganizerOnly(refused_link="meet/refused"))
    assert "BillingCenter" in db.get(InterviewLog, w.interview.id).transcript_text  # the finished one still fetched


def test_no_transcript_is_said_once_on_the_history(db, w):
    from app.models.candidate_history import CandidateHistory

    w.interview.end_time = datetime.utcnow() - timedelta(hours=8)
    db.commit()
    for _ in range(2):
        service.run_interview_transcripts_job(db, http=FakeGraph(transcripts=False))
    notes = [h.note for h in db.query(CandidateHistory).filter_by(candidateID=w.candidate.candidateID,
                                                                    event_type="Interview Transcript")]
    assert len(notes) == 1 and "not transcribed" in notes[0]


def test_upcoming_teams_interviews_get_transcription_on(db, w):
    w.interview.status, w.interview.start_time = "Scheduled", datetime.utcnow() + timedelta(days=1)
    w.interview.end_time = w.interview.start_time + timedelta(hours=1)
    db.commit()
    graph = FakeGraph()
    assert service.run_interview_transcripts_job(db, http=graph)["prepared"] >= 1
    assert graph.patched[0] == {"recordAutomatically": True, "allowTranscription": True}


def test_rules_use_the_panel_and_the_transcript_without_a_key(db, w):
    _feedback(db, w, "Hire", 8)
    service.save_transcript(db, w.interview, service.vtt_to_text(VTT))
    result = service.analysis_for(db, w.interview)
    assert result["source"] == "rules" and result["recommendation"] == "Hire"
    assert result["technical_score"] == 80 and result["confidence_pct"] is None
    assert "Discussed BillingCenter" in result["strengths"]
    assert "PolicyCenter did not come up" in result["concerns"]
    assert "spoke" in result["rationale"]


def test_rules_do_not_invent_a_recommendation_without_the_panel(db, w):
    service.save_transcript(db, w.interview, service.vtt_to_text(VTT))
    assert service.analysis_for(db, w.interview)["recommendation"] is None


def test_a_tied_panel_takes_the_careful_answer(db, w):
    _feedback(db, w, "Hire")
    _feedback(db, w, "Reject", 3)
    result = service.analysis_for(db, w.interview)
    assert result["recommendation"] == "Reject" and "The panel disagreed." in result["concerns"]


def test_a_transcript_can_be_added_to_an_existing_interview(api, db, w):
    added = api.client.post(f"/api/v1/interviews/{w.interview.id}/transcript", headers=ApiClient.headers(w.org_user),
                            data={"transcript_text": "Jane Doe: I know BillingCenter."})
    assert added.status_code == 200, added.text
    shown = api.get(w.org_user, f"/api/v1/interviews/{w.interview.id}/transcript").json()
    assert "BillingCenter" in shown["transcript_text"]
    analysis = api.get(w.org_user, f"/api/v1/flash/interviews/{w.interview.id}/analysis")
    assert analysis.status_code == 200, analysis.text
    assert analysis.json()["data"]["source"] == "rules"


# --- #756: the AI's recommendation, not the panel's scores; why there is no transcript ---------------------------

class FakeBrain:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, []

    def extract_json(self, *, purpose, system, user, schema, tenant_id):
        from app.services.flash_brain.llm import BrainUnavailable

        if purpose != "interview_analysis":  # the transcript summary: not what these tests are about
            return {"summary": "Summary.", "suggested_recommendation": None}
        self.calls.append(user)
        if self.fail:
            raise BrainUnavailable("Gemini answered 503")
        return {"recommendation": "Hold", "confidence_pct": 55, "technical_score": 62, "communication_score": 70,
                "problem_solving_score": 58, "culture_fit_score": 66, "strengths": ["BillingCenter depth"],
                "concerns": ["PolicyCenter not shown"], "rationale": "Panel positive; resume thin on PolicyCenter."}


@pytest.fixture
def brain(monkeypatch):
    from types import SimpleNamespace

    from app.services.flash_brain import llm

    fake = FakeBrain()
    monkeypatch.setattr(llm, "get_brains", lambda: SimpleNamespace(large=fake, small=None))
    return fake


def test_the_ai_recommends_from_the_panel_job_and_profile_without_a_transcript(db, w, brain):
    """CEO 2026-12-12: "this is the AI recommendation not the scores we give"."""
    w.candidate.candidateSkills = "BillingCenter"
    _feedback(db, w, "Hire", 8)
    db.query(InterviewFeedback).filter_by(interview_id=w.interview.id).update({"comments": "Strong on billing."})
    db.commit()
    assert service.refresh_ai_recommendations(db) == {"written": 1}
    result = service.analysis_for(db, w.interview)
    assert result["source"] == "ai" and result["recommendation"] == "Hold" and result["technical_score"] == 62
    assert result["based_on"] == ["the job", "the profile", "1 panel feedback"] and result["state"] == "AI"
    sent = brain.calls[0]
    assert "Strong on billing." in sent and "PANELIST 1: recommends Hire" in sent
    assert w.org_user.UserName not in sent  # panelists are numbered, never named
    assert service.refresh_ai_recommendations(db) == {"current": 1}  # nothing changed: not asked again
    _feedback(db, w, "Reject", 3)  # new feedback: written again
    assert service.refresh_ai_recommendations(db) == {"written": 1} and len(brain.calls) == 2


def test_with_the_ai_down_the_panel_scores_are_labelled_and_it_is_retried_hourly(db, w, brain):
    brain.fail = True
    _feedback(db, w, "Hire", 8)
    now = datetime.utcnow()
    assert service.refresh_ai_recommendations(db, now=now) == {"unavailable": 1}
    result = service.analysis_for(db, w.interview)
    assert result["source"] == "rules" and result["ai_pending"] and "asked again" in result["state_text"]
    assert result["rationale"].startswith("The panel's own verdict")
    assert service.refresh_ai_recommendations(db, now=now + timedelta(minutes=10)) == {"waiting": 1}
    brain.fail = False
    assert service.refresh_ai_recommendations(db, now=now + timedelta(minutes=61)) == {"written": 1}
    assert service.analysis_for(db, w.interview)["source"] == "ai"


def test_a_transcript_added_later_rewrites_the_recommendation_with_it(db, w, brain):
    _feedback(db, w, "Hire", 8)
    service.refresh_ai_recommendations(db)
    service.save_transcript(db, w.interview, service.vtt_to_text(VTT))
    result = service.analysis_for(db, w.interview)
    assert "the transcript" in result["based_on"] and "BillingCenter programmes" in brain.calls[-1]


class TranscriptsOff(FakeGraph):
    """Production 2026-12-12: the meeting is found, but Microsoft refuses every transcript read."""
    def get(self, url, headers=None, timeout=None, params=None):
        if url.endswith("/transcripts"):
            return Reply(403, text='{"error":{"message":"Graph API access to transcripts is disabled for this tenant."}}')
        return super().get(url, headers, timeout, params)


def test_why_there_is_no_transcript_is_shown_where_it_would_be(api, db, w):
    with pytest.raises(service.TranscriptAccessDenied):
        service.run_interview_transcripts_job(db, http=TranscriptsOff())
    log = db.get(InterviewLog, w.interview.id)
    assert log.transcript_text is None and "Microsoft refused" in log.transcript_note
    shown = api.get(w.org_user, f"/api/v1/interviews/{w.interview.id}/transcript").json()
    assert "disabled for this tenant" in shown["transcript_note"]
    _feedback(db, w, "Hire", 8)
    assert any("Microsoft refused" in c for c in service.analysis_for(db, w.interview)["concerns"])
