"""Every ONLINE interview gets one recorded Teams meeting (CEO 2026-11-28: "schedule interview is working, if it being
recorded and if transcript is being analyzed and a decision is showing on every interview").

Before this, only the candidate screen's "Online" path made a Teams meeting; Thunder's screening calls and Flash's
interviews had none, so nothing could be recorded. Now:
- every path books with a mode (ONLINE | IN_PERSON | PHONE); after the interview commits, after_commit queues
  INTERVIEW_MEETING_TASK (never Graph calls inside a request, a Flash tick or Thunder's reply handling)
- the handler creates the meeting from the service mailbox (settings.THUNDER_MAILBOX, which the transcript job also
  looks under), with a Graph transactionId per interview so a retry or a concurrent run never makes a second event,
  stores the link at once, then switches on automatic recording and transcription
- the invitation email waits (DeliveryDeferred) while the meeting is being made, so it carries the link
- attendees: the candidate only when the candidate may be emailed; panel members at a client's domain are never
  invited directly (client contact confidentiality: they need the account manager's approval) and history says so
- one invitation per person (#718, CEO 2026-12-11): the mailbox's event holds the meeting and has no attendees; the
  candidate and each interviewer get their own event with the join link (InterviewInvite), so the candidate never sees
  the panel's addresses and adding or removing an interviewer writes to that person only. A move, a cancel or a
  rename goes to every invitation. Interviews booked before #718 keep their shared event: a person added later gets
  their own invitation; a person removed from the shared event is taken off it (Graph then updates everyone on it).

Phalanx: this is Flash (Position 1) work, queued as interview_meeting_flash. Flash's neighbour, the transcript job,
depends on it: a meeting that can't be made is written to the candidate's history and retried hourly.
Timeouts: every Graph call is bounded (GRAPH_TIMEOUT_SECONDS); the handler is time-bounded by the queue.
"""
import logging
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import requests
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.interview_invite import InterviewInvite
from app.models.user import Interview, InterviewPanel, PanelMember, Users

logger = logging.getLogger(__name__)

MODES = ("ONLINE", "IN_PERSON", "PHONE")
INTERVIEW_MEETING_TASK = "interview_meeting_flash"
GRAPH = "https://graph.microsoft.com/v1.0"
GRAPH_TIMEOUT_SECONDS = 20
TIMEOUT_SECONDS = 60  # the handler: two Graph calls and the database


class MeetingNotCreated(RuntimeError):
    """Retryable: Graph refused or failed; the interview stands, history says so, the job retries."""


def normalize_mode(mode: Optional[str]) -> Optional[str]:
    if mode is None or mode == "":
        return None
    value = str(mode).strip().upper().replace("-", "_").replace(" ", "_")
    value = {"FACETOFACE": "IN_PERSON", "FACE_TO_FACE": "IN_PERSON", "INPERSON": "IN_PERSON", "TEAMS": "ONLINE",
             "VIDEO": "ONLINE", "CALL": "PHONE"}.get(value, value)
    if value not in MODES:
        raise ValueError(f"Interview mode must be one of {', '.join(MODES)}")
    return value


def needs_meeting(interview: Interview) -> bool:
    return (interview.mode == "ONLINE" and interview.status == "Scheduled" and not interview.meeting_link
            and not interview.outlook_event_id)


def queue_meeting(interview: Interview, tenant_id: Optional[int]) -> bool:
    """Queue the meeting for an ONLINE interview that has none (once per interview and start time)."""
    if not needs_meeting(interview):
        return False
    from app.services.thunder_mail.cadence_service import enqueue_once

    return enqueue_once(INTERVIEW_MEETING_TASK, f"interview-meeting:{interview.id}:{interview.start_time:%Y%m%dT%H%M}",
                        {"interview_id": interview.id}, tenant_id)


def attendees(db: Session, interview: Interview) -> Tuple[List[str], List[str], str]:
    """(invited, held back, why): the candidate when they may be emailed; internal panel members; a client interviewer
    only when the person who booked it is privileged for the client, a standing INTERVIEW approval covers them, or this
    send carries an approval for them (client contact confidentiality); the rest wait for approval."""
    from app.services import client_contact_guard, outbound_transport
    from app.services.candidate_contact_policy import can_receive_transactional

    invited, held, notes = [], [], []
    candidate = db.query(Candidate).filter(Candidate.candidateID == interview.candidate_id).first()
    allowed, reason = can_receive_transactional(db, candidate) if candidate is not None else (False, "no candidate")
    if allowed and candidate.candidateEmail:
        invited.append(candidate.candidateEmail)
    else:
        notes.append(f"the candidate is not invited ({reason})")
    panel = [e for (e,) in db.query(Users.UserEmail).join(PanelMember, PanelMember.interviewer_id == Users.UserID)
             .filter(PanelMember.panel_id == interview.panel_id) if e]
    ctx = outbound_transport.current()
    approved = []
    if ctx.get("decision_id"):
        from app.models.client_contact_hold import ClientContactHeldMessage

        decision = db.get(ClientContactHeldMessage, ctx["decision_id"])
        approved = decision.recipients if decision is not None and decision.status in ("CLEARED", "RELEASED") else []
    tenant_id = candidate.tenant_id if candidate is not None else None
    allowed_panel, held = client_contact_guard.allowed_recipients(
        db, ctx.get("actor"), list(dict.fromkeys(panel)), "INTERVIEW", tenant_id, approved)
    invited += allowed_panel
    if held:
        notes.append(f"{len(held)} client interviewer(s) not invited yet: waiting for the account manager's approval")
    return invited, held, "; ".join(notes)


def _history(db: Session, interview: Interview, note: str) -> None:
    from app.models.candidate_history import CandidateHistory

    db.add(CandidateHistory(candidateID=interview.candidate_id, event_type="Interview Meeting", interview_id=interview.id,
                            event_at=datetime.utcnow(), note=note[:1900]))


def _event_payload(db: Session, interview: Interview, invited: List[str]) -> Dict:
    from app.services import interview_wording

    candidate = db.query(Candidate).filter(Candidate.candidateID == interview.candidate_id).first()
    return {
        "subject": interview_wording.calendar_subject(db, interview, candidate),
        "body": {"contentType": "HTML", "content": interview_wording.calendar_body(db, interview, candidate)},
        "start": {"dateTime": interview.start_time.isoformat(), "timeZone": "UTC"},
        "end": {"dateTime": interview.end_time.isoformat(), "timeZone": "UTC"},
        "attendees": [{"emailAddress": {"address": a}, "type": "required"} for a in invited],  # [] since #718
        "isOnlineMeeting": True,
        "onlineMeetingProvider": "teamsForBusiness",
        "allowNewTimeProposals": False,
        "transactionId": f"wros-interview-{interview.id}",
    }


def ensure_online_meeting(db: Session, interview_id: int, *, http=requests, token: Optional[str] = None) -> Optional[str]:
    """Create the interview's Teams meeting if it still needs one. Idempotent (row lock + Graph transactionId).
    Returns the join link (None when nothing was needed). Commits. Raises MeetingNotCreated (retryable)."""
    from app.core.config import settings
    from app.services.interview_transcript_service import TranscriptAccessDenied, _token, prepare_meeting

    interview = db.query(Interview).filter(Interview.id == interview_id).with_for_update().first()
    if interview is None or not needs_meeting(interview):
        db.commit()  # nothing changed: releases the row lock
        return None
    from app.services import outbound_transport

    invited, held, why = attendees(db, interview)
    token = token or _token()
    mailbox = settings.THUNDER_MAILBOX
    try:
        with outbound_transport.context(purpose="INTERVIEW", entity_type="interview", entity_id=interview.id):
            response = outbound_transport.graph("POST", f"{GRAPH}/users/{mailbox}/events", token=token,
                                                json=_event_payload(db, interview, []), http=http,
                                                timeout=GRAPH_TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        db.commit()  # nothing changed: releases the row lock
        raise MeetingNotCreated(f"Microsoft Graph did not answer: {exc}") from exc
    if response.status_code >= 300:
        code = ""
        try:
            code = (response.json().get("error") or {}).get("code") or ""
        except ValueError:
            pass
        _history(db, interview, f"The Teams meeting could not be created (Microsoft {response.status_code} {code}). "
                                "It is retried every hour; until then add the link to the interview by hand.")
        db.commit()
        raise MeetingNotCreated(f"Graph refused the meeting: {response.status_code} {code}")
    event = response.json()
    interview.outlook_event_id = event.get("id")
    interview.meeting_link = (event.get("onlineMeeting") or {}).get("joinUrl")
    _history(db, interview, "Teams meeting created; it is recorded and transcribed." + (f" Note: {why}." if why else ""))
    db.commit()  # the link is kept before anything else can fail
    sync_invites(db, interview, http=http, token=token, seed_shared=False)
    _hold_client_interviewers(db, interview, held)
    if interview.meeting_link:
        try:
            prepare_meeting([mailbox], interview.meeting_link, http=http, token=token)
        except TranscriptAccessDenied as exc:
            logger.error(f"[InterviewMeeting] recording not switched on for interview {interview.id}: {exc}")
    return interview.meeting_link


def _hold_client_interviewers(db: Session, interview: Interview, held: List[str]) -> None:
    """Client interviewers left off the invitation wait for approval; on release they are added (action "attendees")."""
    if not held:
        return
    from app.services import outbound_transport

    with outbound_transport.context(purpose="INTERVIEW", entity_type="interview", entity_id=interview.id,
                                    summary="Interview invitation for a client interviewer"):
        outbound_transport.hold_intent(db, held, "CALENDAR", {"kind": "interview_attendees", "interview_id": interview.id})


def queue_meeting_change(interview: Interview, tenant_id: Optional[int], action: str,
                         decision_id: Optional[str] = None, change: Optional[str] = None) -> bool:
    """A rescheduled ("move") or cancelled ("cancel") interview's Teams event follows it; "attendees" brings the
    invitation's people in line with the round's interviewers: the client interviewers an approval released, or an
    interviewer added or removed on the round (change names that edit, so each one is sent; #704). Queued, never in
    the request."""
    if not interview.outlook_event_id or action not in ("move", "cancel", "attendees", "details"):
        return False
    from app.services.outbound_transport import DECISION_KEY
    from app.services.thunder_mail.cadence_service import enqueue_once

    stamp = {"move": f"{interview.start_time:%Y%m%dT%H%M}", "cancel": "x", "attendees": decision_id or change or "x",
             "details": f"{datetime.utcnow():%Y%m%dT%H%M%S}"}[action]
    data = {"interview_id": interview.id, "action": action}
    if decision_id:
        data[DECISION_KEY] = decision_id
    return enqueue_once(INTERVIEW_MEETING_TASK, f"interview-meeting-{action}:{interview.id}:{stamp}", data, tenant_id)


def _mailbox_url(event_id: str) -> str:
    from urllib.parse import quote

    from app.core.config import settings

    return f"{GRAPH}/users/{quote(settings.THUNDER_MAILBOX)}/events/{quote(event_id, safe='')}"


def _call(interview: Interview, method: str, url: str, *, http, token: str, json: Optional[Dict] = None):
    from app.services import outbound_transport

    try:
        with outbound_transport.context(purpose="INTERVIEW", entity_type="interview", entity_id=interview.id):
            return outbound_transport.graph(method, url, token=token, http=http, timeout=GRAPH_TIMEOUT_SECONDS,
                                            json=json)
    except requests.RequestException as exc:
        raise MeetingNotCreated(f"Microsoft Graph did not answer: {exc}") from exc


def _times(interview: Interview) -> Dict:
    return {"start": {"dateTime": interview.start_time.isoformat(), "timeZone": "UTC"},
            "end": {"dateTime": interview.end_time.isoformat(), "timeZone": "UTC"}}


def _wording(db: Session, interview: Interview) -> Dict:
    """The invitation's title and text, with the join link (a person's own event is not the Teams meeting itself,
    so Teams does not add the link to it)."""
    import html

    from app.services import interview_wording

    candidate = db.query(Candidate).filter(Candidate.candidateID == interview.candidate_id).first()
    body = interview_wording.calendar_body(db, interview, candidate)
    if interview.meeting_link:
        body = (f'<p><a href="{html.escape(interview.meeting_link, quote=True)}">Join the Microsoft Teams meeting</a>'
                f"</p>{body}")
    return {"subject": interview_wording.calendar_subject(db, interview, candidate),
            "body": {"contentType": "HTML", "content": body}}


def _invite_payload(db: Session, interview: Interview, invite: InterviewInvite) -> Dict:
    return {**_wording(db, interview), **_times(interview),
            "attendees": [{"emailAddress": {"address": invite.email}, "type": "required"}],
            "location": {"displayName": "Microsoft Teams meeting"},
            "allowNewTimeProposals": False,
            "transactionId": f"wros-invite-{invite.id}-{invite.generation}"}


def _open_invites(db: Session, interview: Interview) -> List[InterviewInvite]:
    return (db.query(InterviewInvite)
            .filter(InterviewInvite.interview_id == interview.id, InterviewInvite.cancelled_at.is_(None)).all())


def _seed_shared(db: Session, interview: Interview, *, http, token: str) -> None:
    """An interview booked before #718: the people on its shared event are recorded as on that event."""
    response = _call(interview, "GET", _mailbox_url(interview.outlook_event_id) + "?$select=attendees",
                     http=http, token=token)
    if response.status_code >= 300:
        raise MeetingNotCreated(f"Graph did not return the meeting's attendees: {response.status_code}")
    candidate = db.query(Candidate).filter(Candidate.candidateID == interview.candidate_id).first()
    candidate_email = ((candidate.candidateEmail if candidate is not None else "") or "").lower()
    for attendee in response.json().get("attendees") or []:
        email = ((attendee.get("emailAddress") or {}).get("address") or "").lower()
        if email:
            db.add(InterviewInvite(interview_id=interview.id, email=email, event_id=interview.outlook_event_id,
                                   role="CANDIDATE" if email == candidate_email else "PANEL"))
    db.flush()


def sync_invites(db: Session, interview: Interview, *, http=requests, token: Optional[str] = None,
                 seed_shared: bool = True) -> Dict[str, int]:
    """Bring the per-person invitations in line with who should be invited (attendees()): a new person gets their
    own invitation, sent to them alone; a person no longer invited gets a cancellation, sent to them alone. Commits
    after each Graph write, so a retry never sends twice (and each event carries its own transactionId)."""
    from app.services.interview_transcript_service import _token

    token = token or _token()
    rows = db.query(InterviewInvite).filter(InterviewInvite.interview_id == interview.id).all()
    if not rows and seed_shared and interview.outlook_event_id:
        _seed_shared(db, interview, http=http, token=token)
        rows = db.query(InterviewInvite).filter(InterviewInvite.interview_id == interview.id).all()
    invited, _held, _why = attendees(db, interview)
    candidate = db.query(Candidate).filter(Candidate.candidateID == interview.candidate_id).first()
    candidate_email = ((candidate.candidateEmail if candidate is not None else "") or "").lower()
    wanted = list(dict.fromkeys(e.lower() for e in invited if e))
    by_email = {r.email: r for r in rows}
    sent = cancelled = 0
    for email in wanted:
        row = by_email.get(email)
        if row is not None and row.cancelled_at is None:
            continue
        if row is None:
            row = InterviewInvite(interview_id=interview.id, email=email, generation=1,
                                  role="CANDIDATE" if email == candidate_email else "PANEL")
            db.add(row)
        else:
            row.cancelled_at, row.event_id, row.generation = None, None, (row.generation or 1) + 1
        db.flush()
        response = _call(interview, "POST", f"{GRAPH}/users/{_mailbox()}/events", http=http, token=token,
                         json=_invite_payload(db, interview, row))
        if response.status_code >= 300:
            db.rollback()
            raise MeetingNotCreated(f"Graph refused the invitation for {email}: {response.status_code}")
        row.event_id = response.json().get("id")
        db.commit()
        sent += 1
    shared_left = []
    for row in rows:
        if row.cancelled_at is not None or row.email in wanted:
            continue
        if row.event_id and row.event_id == interview.outlook_event_id:
            shared_left.append(row)  # on the old shared event: handled below
            continue
        if row.event_id:
            response = _call(interview, "POST", _mailbox_url(row.event_id) + "/cancel", http=http, token=token,
                             json={"comment": "You are no longer on this interview's panel."})
            if response.status_code >= 300 and response.status_code != 404:
                raise MeetingNotCreated(f"Graph refused to cancel the invitation for {row.email}: "
                                        f"{response.status_code}")
        row.cancelled_at = datetime.utcnow()
        db.commit()
        cancelled += 1
    if shared_left:
        keep = [r.email for r in rows if r.cancelled_at is None and r.event_id == interview.outlook_event_id
                and r not in shared_left]
        response = _call(interview, "PATCH", _mailbox_url(interview.outlook_event_id), http=http, token=token,
                         json={"attendees": [{"emailAddress": {"address": e}, "type": "required"} for e in keep]})
        if response.status_code >= 300 and response.status_code != 404:
            raise MeetingNotCreated(f"Graph refused to update the shared invitation: {response.status_code}")
        for row in shared_left:
            row.cancelled_at = datetime.utcnow()
        db.commit()
        cancelled += len(shared_left)
    return {"sent": sent, "cancelled": cancelled}


def _mailbox() -> str:
    from urllib.parse import quote

    from app.core.config import settings

    return quote(settings.THUNDER_MAILBOX)


def change_meeting(db: Session, interview_id: int, action: str, *, http=requests, token: Optional[str] = None) -> str:
    """Move, rename or cancel the interview: the mailbox's event and every open invitation follow, each person told
    on their own invitation. "attendees" adds and removes people (sync_invites). An event that is not the mailbox's
    (a meeting set up in someone's own Outlook) is left alone (404)."""
    from app.services import outbound_transport
    from app.services.interview_transcript_service import _token

    interview = db.get(Interview, interview_id)
    if interview is None or not interview.outlook_event_id:
        return "no event"
    token = token or _token()
    url = _mailbox_url(interview.outlook_event_id)
    if action == "attendees":
        probe = _call(interview, "GET", url + "?$select=id", http=http, token=token)
        if probe.status_code == 404:
            return "not ours"
        invited, held, _why = attendees(db, interview)
        counts = sync_invites(db, interview, http=http, token=token)
        if not outbound_transport.current().get("decision_id"):
            _hold_client_interviewers(db, interview, held)  # a client interviewer added on the round waits for approval
        _history(db, interview, f"Teams invitations updated: {counts['sent']} sent and {counts['cancelled']} "
                                "cancelled, each only to the person added or removed.")
        db.commit()
        return action
    open_invites = [r for r in _open_invites(db, interview) if r.event_id and r.event_id != interview.outlook_event_id]
    shared = db.query(InterviewInvite).filter(InterviewInvite.interview_id == interview.id,
                                              InterviewInvite.event_id == interview.outlook_event_id).count() > 0
    if action == "cancel":
        changes = [(url + "/cancel", "POST", {"comment": "This interview was cancelled."})] if shared or not (
            db.query(InterviewInvite).filter(InterviewInvite.interview_id == interview.id).count()) else \
            [(url, "DELETE", None)]  # the mailbox's own event has no attendees: removing it tells nobody
        changes += [(_mailbox_url(r.event_id) + "/cancel", "POST", {"comment": "This interview was cancelled."})
                    for r in open_invites]
    elif action == "details":  # the round was renamed: every invitation's title and text follow (#659)
        wording = _wording(db, interview)
        changes = [(url, "PATCH", wording)] + [(_mailbox_url(r.event_id), "PATCH", wording) for r in open_invites]
    else:
        changes = [(url, "PATCH", _times(interview))] + [(_mailbox_url(r.event_id), "PATCH", _times(interview))
                                                          for r in open_invites]
    for index, (target, method, body) in enumerate(changes):
        response = _call(interview, method, target, http=http, token=token, json=body)
        if index == 0 and method == "POST" and response.status_code == 400:
            # an event with nobody on it cannot be "cancelled" in Exchange: it is removed instead
            response = _call(interview, "DELETE", url, http=http, token=token)
        if response.status_code == 404:
            if index == 0:
                return "not ours"
            continue  # that person deleted their copy: nothing to update
        if response.status_code >= 300:
            raise MeetingNotCreated(f"Graph refused to {action} the meeting: {response.status_code}")
    if action == "cancel":
        for row in _open_invites(db, interview):
            row.cancelled_at = datetime.utcnow()
    _history(db, interview, {"cancel": "Teams meeting cancelled; every invitation was cancelled.",
                             "move": "Teams meeting moved to the new time; every invitation was updated.",
                             "details": "Teams meeting title and text updated on every invitation."}[action])
    db.commit()
    return action


def queue_attendee_update(db: Session, panel_id: int, change: str) -> int:
    """The round's interviewers changed (#704): each upcoming interview of the round that has a Teams meeting gets its
    invitation updated. Exchange invites whoever was added and sends a cancellation to whoever was removed. Returns how
    many meetings were queued."""
    candidate_tenant = (db.query(Candidate.tenant_id).join(InterviewPanel, InterviewPanel.candidate_id == Candidate.candidateID)
                        .filter(InterviewPanel.id == panel_id).scalar())
    upcoming = db.query(Interview).filter(Interview.panel_id == panel_id, Interview.status == "Scheduled",
                                          Interview.start_time > datetime.utcnow(),
                                          Interview.outlook_event_id.isnot(None)).all()
    return sum(1 for interview in upcoming
               if queue_meeting_change(interview, candidate_tenant, "attendees", change=change))


class InterviewMeetingHandler:
    TIMEOUT_SECONDS = TIMEOUT_SECONDS
    MAX_RETRIES = 6

    @staticmethod
    def process(message, db: Session, **_kwargs) -> Dict:
        from app.services.delivery_errors import DeliveryDeferred
        interview_id = (message.payload or {}).get("interview_id")
        if not interview_id:
            raise ValueError("interview_meeting_flash needs interview_id")
        if not meetings_enabled():
            raise DeliveryDeferred("Microsoft Graph is not configured: the Teams meeting waits")
        action = (message.payload or {}).get("action") or "create"
        try:
            if action in ("move", "attendees", "details"):
                interview = db.get(Interview, int(interview_id))
                if interview is None or interview.status != "Scheduled":
                    # a stale change (the interview was cancelled since): never touch a cancelled meeting again
                    return {"interview_id": interview_id, "action": "skipped: interview is not scheduled"}
            if action in ("move", "cancel", "attendees", "details"):
                return {"interview_id": interview_id, "action": change_meeting(db, int(interview_id), action)}
            link = ensure_online_meeting(db, int(interview_id))
        except MeetingNotCreated as exc:
            raise RuntimeError(str(exc)) from exc  # retryable
        return {"interview_id": interview_id, "meeting": bool(link)}


def meeting_pending(db: Session, interview: Interview) -> bool:
    """The invitation should wait: an ONLINE interview whose meeting is still being made (only when HRMS can make
    meetings at all: without Microsoft Graph nothing is coming, so it never waits)."""
    return needs_meeting(interview) and meetings_enabled()


def meetings_enabled() -> bool:
    """HRMS can make, move and cancel Teams meetings: Microsoft Graph is configured. Not tied to
    FLASH_USE_GRAPH_CALENDAR, which only switches Flash's free/busy lookups (#675)."""
    from app.core.graph_auth import GraphServiceAuth

    return GraphServiceAuth.is_configured()


RECORDING_REQUIRED = True  # CEO 2026-11-28: every online interview is recorded and transcribed; not a setting to turn off
GRANT_STEPS = ("A Microsoft 365 administrator grants the HRMS app the application permissions "
               "OnlineMeetings.ReadWrite.All and OnlineMeetingTranscript.Read.All (with admin consent), and a Teams "
               "application access policy for the app on the HRMS mailbox (New-CsApplicationAccessPolicy, "
               "Grant-CsApplicationAccessPolicy). The mailbox needs a Teams licence.")


def probe_recording_access(*, http=requests, token: Optional[str] = None) -> Optional[str]:
    """None when Microsoft lets HRMS manage the HRMS mailbox's Teams meetings (recording, transcripts); otherwise
    what refused it."""
    from urllib.parse import quote

    from app.core.config import settings
    from app.services.interview_transcript_service import _token

    headers = {"Authorization": f"Bearer {token or _token()}"}
    user = http.get(f"{GRAPH}/users/{quote(settings.THUNDER_MAILBOX)}?$select=id", headers=headers, timeout=GRAPH_TIMEOUT_SECONDS)
    if user.status_code != 200:
        return f"the HRMS mailbox was not found in Microsoft 365 ({user.status_code})"
    probe = http.get(f"{GRAPH}/users/{user.json()['id']}/onlineMeetings", headers=headers, timeout=GRAPH_TIMEOUT_SECONDS,
                     params={"$filter": "JoinWebUrl eq 'https://teams.microsoft.com/l/meetup-join/probe'"})
    if probe.status_code in (401, 403):
        return (f"Microsoft refused access to Teams meetings ({probe.status_code}): the HRMS app needs the "
                "OnlineMeetings and transcript permissions and a Teams application access policy")
    return None


def recording_status(db: Session) -> Dict:
    """For the scheduling screens: recording is required; whether Microsoft currently allows it (from the hourly job)."""
    from app.models.scheduled_job_run import ScheduledJobRun

    run = db.query(ScheduledJobRun).filter(ScheduledJobRun.name == "interview_transcripts").first()
    result = (run.last_result or {}) if run is not None else {}
    problem = result.get("blocked")
    checked = "blocked" in result
    return {"required": RECORDING_REQUIRED, "ready": (not problem) if checked else None, "problem": problem,
            "how_to_fix": GRANT_STEPS if problem else None,
            "checked_at": run.last_finished_at.isoformat() if run is not None and run.last_finished_at else None}
