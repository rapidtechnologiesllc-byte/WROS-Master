"""Every ONLINE interview gets one recorded Teams meeting (CEO 2026-11-28: recorded, transcript analysed, a decision
on every interview; recording mandatory). Graph is faked: what HRMS sends and how often is what is checked."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from urllib.parse import quote

from app.models.interview_invite import InterviewInvite
from app.models.user import Interview, InterviewPanel, PanelMember
from app.services import interview_meeting_service as meetings
from app.services.interview_transcript_service import analysis_for
from tests import factories as f


class FakeGraph:
    def __init__(self, status=201, shared=None):
        self.status, self.posts, self.patches, self.gets, self.deletes = status, [], [], [], []
        self.made, self.shared = 0, shared  # shared: the attendees of an old shared event (before #718)

    def _response(self, status, body):
        return SimpleNamespace(status_code=status, json=lambda: body, text=str(body))

    def delete(self, url, headers=None, timeout=None):
        self.deletes.append(url)
        return self._response(204, {})

    def invites(self):
        """The per-person invitations sent: (transactionId, [attendee emails])."""
        return [(body["transactionId"], [a["emailAddress"]["address"] for a in body["attendees"]])
                for url, body in self.posts if body and str(body.get("transactionId", "")).startswith("wros-invite-")]

    def post(self, url, headers=None, json=None, timeout=None):
        self.posts.append((url, json))
        if url.endswith("/cancel"):
            return self._response(202, {})
        if self.status >= 300:
            return self._response(self.status, {"error": {"code": "Forbidden"}})
        self.made += 1
        event_id = "AAMk/evt==" if self.made == 1 else f"AAMk/inv-{self.made}=="
        return self._response(self.status, {"id": event_id, "onlineMeeting": {
            "joinUrl": "https://teams.microsoft.com/l/meetup-join/abc"}})

    def patch(self, url, headers=None, json=None, timeout=None):
        self.patches.append((url, json))
        return self._response(200, {})

    def get(self, url, headers=None, params=None, timeout=None):
        self.gets.append(url)
        if "/onlineMeetings" in url:
            return self._response(200, {"value": [{"id": "m1"}]})
        if "attendees" in url and self.shared is not None:
            return self._response(200, {"attendees": [{"emailAddress": {"address": a}} for a in self.shared]})
        return self._response(200, {"id": "mailbox-id"})


def _interview(db, mode="ONLINE", start_in=timedelta(days=2), interviewer_email=None):
    candidate = f.candidate(db)
    panel = InterviewPanel(candidate_id=candidate.candidateID, round_name="L1 Interview")
    db.add(panel)
    db.flush()
    member = f.user(db, UserEmail=interviewer_email or f"iv-{f.uid()}@blitzenx.com")
    db.add(PanelMember(panel_id=panel.id, interviewer_id=member.UserID))
    start = datetime.utcnow() + start_in
    interview = Interview(panel_id=panel.id, candidate_id=candidate.candidateID, start_time=start,
                          end_time=start + timedelta(hours=1), status="Scheduled", mode=mode)
    db.add(interview)
    db.commit()
    return interview


def test_modes_are_a_fixed_set():
    assert meetings.normalize_mode("faceToFace") == "IN_PERSON"
    assert meetings.normalize_mode("online") == "ONLINE"
    with pytest.raises(ValueError):
        meetings.normalize_mode("carrier pigeon")


def test_one_recorded_meeting_even_when_asked_twice(db):
    interview = _interview(db)
    graph = FakeGraph()
    link = meetings.ensure_online_meeting(db, interview.id, http=graph, token="t")
    again = meetings.ensure_online_meeting(db, interview.id, http=graph, token="t")
    assert link.startswith("https://teams.microsoft.com/") and again is None
    meetings_made = [body for _url, body in graph.posts if body["transactionId"].startswith("wros-interview-")]
    assert len(meetings_made) == 1
    assert meetings_made[0]["transactionId"] == f"wros-interview-{interview.id}"  # Graph dedupes retries too
    assert meetings_made[0]["attendees"] == []  # #718: the mailbox's event holds the meeting, nobody is on it
    assert len(graph.invites()) == 2  # the candidate and the interviewer, each on their own
    assert graph.patches and graph.patches[0][1] == {"recordAutomatically": True, "allowTranscription": True}
    db.refresh(interview)
    assert interview.meeting_link == link and interview.outlook_event_id


def test_in_person_and_phone_interviews_get_no_meeting(db):
    graph = FakeGraph()
    for mode in ("IN_PERSON", "PHONE"):
        assert meetings.ensure_online_meeting(db, _interview(db, mode=mode).id, http=graph, token="t") is None
    assert not graph.posts


def test_a_refused_meeting_keeps_the_interview_and_says_so(db):
    from app.models.candidate_history import CandidateHistory

    interview = _interview(db)
    with pytest.raises(meetings.MeetingNotCreated):
        meetings.ensure_online_meeting(db, interview.id, http=FakeGraph(status=403), token="t")
    assert db.get(Interview, interview.id).status == "Scheduled"
    note = db.query(CandidateHistory).filter(CandidateHistory.interview_id == interview.id).one().note
    assert "could not be created" in note


def test_a_client_interviewer_is_not_invited_directly(db):
    from app.models.client import Client

    f.tenant(db)
    db.add(Client(tenant_id=1, company_name=f"Acme {f.uid()}", website="https://acme-panel.example"))
    interview = _interview(db, interviewer_email="judge@acme-panel.example")
    invited, held, why = meetings.attendees(db, interview)
    assert held == ["judge@acme-panel.example"] and "judge@acme-panel.example" not in invited
    assert "approval" in why


def test_reschedule_moves_and_cancel_cancels_the_mailbox_event(db):
    interview = _interview(db)
    graph = FakeGraph()
    meetings.ensure_online_meeting(db, interview.id, http=graph, token="t")
    graph.patches.clear()
    assert meetings.change_meeting(db, interview.id, "move", http=graph, token="t") == "move"
    assert "%2F" in graph.patches[0][0]  # the event id is URL-encoded
    assert len(graph.patches) == 3  # the meeting and both invitations follow the new time
    graph.posts.clear()
    assert meetings.change_meeting(db, interview.id, "cancel", http=graph, token="t") == "cancel"
    assert len([u for u, _ in graph.posts if u.endswith("/cancel")]) == 2  # each person told on their own invitation
    assert graph.deletes and "evt%3D%3D" in graph.deletes[0]  # the attendee-free meeting is removed


def test_every_interview_has_a_decision_state(db):
    scheduled = _interview(db, mode="IN_PERSON")
    state = analysis_for(db, scheduled)
    assert state["state"] == "SCHEDULED" and "Not recorded" in state["state_text"]
    done = _interview(db, start_in=timedelta(days=-2))
    done.status = "Completed"
    db.commit()
    state = analysis_for(db, done)
    assert state["state"] == "WAITING_FOR_FEEDBACK" and "0 of 1" in state["state_text"]


def test_recording_is_required_and_its_status_is_reported(db):
    status = meetings.recording_status(db)
    assert status["required"] is True
    refused = SimpleNamespace(get=lambda url, **kw: SimpleNamespace(
        status_code=403 if "onlineMeetings" in url else 200, json=lambda: {"id": "x"}))
    assert "refused" in meetings.probe_recording_access(http=refused, token="t")


def test_a_refused_organizer_does_not_stop_the_others_and_plain_text_is_the_fallback():
    """One panel member outside the Teams access policy is skipped; with speaker names switched off in Teams the
    plain transcript is fetched instead of the WebVTT one."""
    from app.services.interview_transcript_service import fetch_transcript

    def get(url, headers=None, params=None, timeout=None):
        if "/users/blocked%40x.com" in url:
            return SimpleNamespace(status_code=403, text="denied", json=lambda: {})
        if url.endswith("?$select=id"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": "u1"}, text="")
        if url.endswith("/onlineMeetings"):
            return SimpleNamespace(status_code=200, json=lambda: {"value": [{"id": "m1"}]}, text="")
        if url.endswith("/transcripts"):
            return SimpleNamespace(status_code=200, json=lambda: {"value": [{"id": "t1"}]}, text="")
        if "$format=text/vtt" in url:
            return SimpleNamespace(status_code=403, text='{"error":{"code":"SpeakerAttributionNotAllowed"}}')
        assert headers["Accept"] == "application/vnd.microsoft.graph.transcript+text"
        return SimpleNamespace(status_code=200, text="Hello, tell me about Guidewire.")

    text = fetch_transcript(["blocked@x.com", "ok@x.com"], "https://teams/join", http=SimpleNamespace(get=get), token="t")
    assert text == "Hello, tell me about Guidewire."


def test_a_renamed_round_updates_the_teams_event_title_and_text(db):
    """#659 (CEO 2026-12-10): Thunder's "Introductory call" for a candidate at offer becomes an "Onboarding touch base":
    the round is no longer a screening, the event's title and text follow, the history says so."""
    from app.models.candidate_history import CandidateHistory
    from app.services import interview_scheduling_service as scheduling
    from app.services.interview_verdict_service import ensure_verdict_row

    interview = _interview(db)
    panel = db.get(InterviewPanel, interview.panel_id)
    panel.round_name = "Screening call"
    ensure_verdict_row(db, panel, "SCREEN")
    db.commit()
    graph = FakeGraph()
    meetings.ensure_online_meeting(db, interview.id, http=graph, token="t")
    assert scheduling.rename_round(db, interview, "Onboarding touch base", by="tester") == "Screening call"
    db.commit()
    assert meetings.change_meeting(db, interview.id, "details", http=graph, token="t") == "details"
    sent = graph.patches[-1][1]
    assert sent["subject"].startswith("Onboarding touch base: ")
    assert "Your Onboarding touch base with" in sent["body"]["content"]
    assert "get to know you" not in sent["body"]["content"]
    notes = [h.note for h in db.query(CandidateHistory).filter_by(candidateID=interview.candidate_id)]
    assert "Round renamed from Screening call to Onboarding touch base." in notes
    assert "Teams meeting title and text updated on every invitation." in notes
    with pytest.raises(ValueError):
        scheduling.rename_round(db, interview, "  ", by="tester")


def test_meeting_work_needs_only_graph_not_the_flash_calendar_setting(db, monkeypatch):
    """#675: the Flash free/busy setting was off in production, so every Teams move and cancel waited forever."""
    from app.core.config import settings
    from app.core.graph_auth import GraphServiceAuth

    monkeypatch.setattr(settings, "FLASH_USE_GRAPH_CALENDAR", False)
    monkeypatch.setattr(GraphServiceAuth, "is_configured", staticmethod(lambda: True))
    assert meetings.meetings_enabled()
    interview = _interview(db)
    interview.outlook_event_id = "AAMk/evt=="
    db.commit()
    moved = []
    monkeypatch.setattr(meetings, "change_meeting", lambda _db, iid, action: moved.append((iid, action)) or action)
    message = SimpleNamespace(payload={"interview_id": interview.id, "action": "move"})
    assert meetings.InterviewMeetingHandler.process(message, db)["action"] == "move"
    assert moved == [(interview.id, "move")]


def test_a_stale_move_never_touches_a_cancelled_meeting(db, monkeypatch):
    from app.core.graph_auth import GraphServiceAuth

    monkeypatch.setattr(GraphServiceAuth, "is_configured", staticmethod(lambda: True))
    interview = _interview(db)
    interview.status = "Cancelled"
    db.commit()
    calls = []
    monkeypatch.setattr(meetings, "change_meeting", lambda *a, **k: calls.append(a) or "move")
    result = meetings.InterviewMeetingHandler.process(
        SimpleNamespace(payload={"interview_id": interview.id, "action": "move"}), db)
    assert result["action"].startswith("skipped") and calls == []
    meetings.InterviewMeetingHandler.process(SimpleNamespace(payload={"interview_id": interview.id, "action": "cancel"}), db)
    assert len(calls) == 1  # the cancel itself still runs


def test_without_graph_the_meeting_waits(db, monkeypatch):
    from app.core.graph_auth import GraphServiceAuth
    from app.services.delivery_errors import DeliveryDeferred

    monkeypatch.setattr(GraphServiceAuth, "is_configured", staticmethod(lambda: False))
    with pytest.raises(DeliveryDeferred):
        meetings.InterviewMeetingHandler.process(SimpleNamespace(payload={"interview_id": 1, "action": "move"}), db)


def test_an_interviewer_added_or_removed_on_the_round_changes_the_teams_invitation(db, monkeypatch):
    """#704 (CEO 2026-12-10): "I don't see edit invite to add a new recipient". Adding someone to the round invites them
    to each upcoming Teams meeting of the round; removing them takes them off (Exchange sends the cancellation). Each
    edit is its own update; a past interview's meeting is left alone."""
    interview = _interview(db)
    graph = FakeGraph()
    meetings.ensure_online_meeting(db, interview.id, http=graph, token="t")
    past = Interview(panel_id=interview.panel_id, candidate_id=interview.candidate_id, status="Scheduled",
                     start_time=datetime.utcnow() - timedelta(days=1), end_time=datetime.utcnow() - timedelta(hours=23),
                     mode="ONLINE", outlook_event_id="old-event")
    db.add(past)
    added = f.user(db, UserEmail=f"new-{f.uid()}@blitzenx.com")
    member = PanelMember(panel_id=interview.panel_id, interviewer_id=added.UserID)
    db.add(member)
    db.commit()

    queued = []
    monkeypatch.setattr(meetings, "queue_meeting_change",
                        lambda iv, tenant, action, decision_id=None, change=None: queued.append((iv.id, action, change)) or True)
    assert meetings.queue_attendee_update(db, interview.panel_id, f"add-{member.id}") == 1
    assert meetings.queue_attendee_update(db, interview.panel_id, "remove-9") == 1
    assert queued == [(interview.id, "attendees", f"add-{member.id}"), (interview.id, "attendees", "remove-9")]
    monkeypatch.undo()

    graph.posts.clear()
    graph.patches.clear()
    assert meetings.change_meeting(db, interview.id, "attendees", http=graph, token="t") == "attendees"
    assert [people for _tx, people in graph.invites()] == [[added.UserEmail.lower()]]  # only the person added
    assert not graph.patches  # nobody else's invitation was touched
    added_event = [r.event_id for r in db.query(InterviewInvite).filter_by(interview_id=interview.id,
                                                                            email=added.UserEmail.lower())][0]
    db.delete(member)
    db.commit()
    graph.posts.clear()
    meetings.change_meeting(db, interview.id, "attendees", http=graph, token="t")
    cancels = [u for u, _ in graph.posts if u.endswith("/cancel")]
    assert len(cancels) == 1 and quote(added_event, safe="") in cancels[0]  # only the person removed hears
    assert not graph.patches

    # two different edits on the same meeting are two updates, not one swallowed by the once-only queue
    sent = []
    from app.services.thunder_mail import cadence_service
    monkeypatch.setattr(cadence_service, "enqueue_once", lambda task, key, data, tenant: sent.append(key) or True)
    meetings.queue_meeting_change(interview, 1, "attendees", change="add-1")
    meetings.queue_meeting_change(interview, 1, "attendees", change="remove-1")
    assert len(set(sent)) == 2


def test_the_candidate_never_sees_the_panel(db):
    """#718 (CEO 2026-12-11): the candidate's invitation must not carry the interviewers' addresses (a candidate would
    chase them for feedback). Each invitation names its one person and carries the join link."""
    interview = _interview(db)
    graph = FakeGraph()
    meetings.ensure_online_meeting(db, interview.id, http=graph, token="t")
    from app.models.candidate import Candidate

    candidate = db.query(Candidate).filter_by(candidateID=interview.candidate_id).one()
    sent = dict((people[0], body) for (_tx, people), (_u, body) in zip(
        graph.invites(), [p for p in graph.posts if p[1] and p[1].get("transactionId", "").startswith("wros-invite-")]))
    assert all(len(people) == 1 for _tx, people in graph.invites())
    assert "https://teams.microsoft.com/l/meetup-join/abc" in sent[candidate.candidateEmail.lower()]["body"]["content"]
    rows = db.query(InterviewInvite).filter_by(interview_id=interview.id).all()
    assert sorted(r.role for r in rows) == ["CANDIDATE", "PANEL"] and all(r.event_id for r in rows)


def test_an_interview_booked_before_718_keeps_its_shared_invitation(db):
    """Before #718 everyone was on one event. Someone added later gets their own invitation; someone removed is taken
    off the shared event (the only way Graph offers)."""
    interview = _interview(db)
    interview.outlook_event_id = "AAMk/old=="
    interview.meeting_link = "https://teams.microsoft.com/l/meetup-join/old"
    db.commit()
    member = db.query(PanelMember).filter_by(panel_id=interview.panel_id).one()
    from app.models.candidate import Candidate
    from app.models.user import Users

    old_email = db.get(Users, member.interviewer_id).UserEmail.lower()
    candidate_email = db.query(Candidate).filter_by(candidateID=interview.candidate_id).one().candidateEmail.lower()
    graph = FakeGraph(shared=[candidate_email, old_email])
    added = f.user(db, UserEmail=f"late-{f.uid()}@blitzenx.com")
    db.add(PanelMember(panel_id=interview.panel_id, interviewer_id=added.UserID))
    db.delete(member)
    db.commit()
    assert meetings.change_meeting(db, interview.id, "attendees", http=graph, token="t") == "attendees"
    assert [people for _tx, people in graph.invites()] == [[added.UserEmail.lower()]]
    shared_patch = [body for url, body in graph.patches if "old%3D%3D" in url]
    assert [a["emailAddress"]["address"] for a in shared_patch[-1]["attendees"]] == [candidate_email]
