"""Every upcoming interview is checked against what the candidate and the panel actually have (#676, CEO 2026-12-10:
"it has to be at global, we cant keep finding these things 1 at a time").

For each interview from now to WINDOW_DAYS ahead:
- Scheduled, online: it has a Teams event; the event is at the interview's time and not cancelled; the candidate's
  invitation for the current time exists, and was sent.
- Cancelled: its Teams event is cancelled too, so nobody keeps a live invite for a call that is not happening.
What can be repaired is queued (the same idempotent tasks the screens queue, so never twice); what cannot is returned
as unresolved, so the job's last run on System > Background Jobs says exactly what is wrong and where.
"""
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional
from urllib.parse import quote

import requests
from sqlalchemy.orm import Session

from app.models.user import Interview

logger = logging.getLogger(__name__)

WINDOW_DAYS = 60
INVITE_LATE_MINUTES = 60  # an invitation queued this long ago and still not sent is reported
GRAPH_TIMEOUT_SECONDS = 20


def _event(http, token: str, event_id: str) -> Optional[Dict]:
    """The HRMS mailbox's event, None when it no longer exists. Raises on any other Graph answer (fail fast)."""
    from app.core.config import settings
    from app.services.interview_meeting_service import GRAPH

    url = f"{GRAPH}/users/{quote(settings.THUNDER_MAILBOX)}/events/{quote(event_id, safe='')}"
    response = http.get(url, headers={"Authorization": f"Bearer {token}", "Prefer": 'outlook.timezone="UTC"'},
                        params={"$select": "start,end,isCancelled"}, timeout=GRAPH_TIMEOUT_SECONDS)
    if response.status_code == 404:
        return None
    if response.status_code >= 300:
        raise RuntimeError(f"Graph answered {response.status_code} for the event: {str(response.text)[:200]}")
    return response.json()


def _event_start(event: Dict) -> Optional[str]:
    start = (event.get("start") or {}).get("dateTime")
    return start[:16] if start else None  # "2026-12-11T18:00" (UTC: asked for with the Prefer header)


def _tenant(db: Session, interview: Interview) -> Optional[int]:
    from app.models.candidate import Candidate

    person = db.get(Candidate, interview.candidate_id)
    return person.tenant_id if person else None


def check_interview(db: Session, interview: Interview, now: datetime, *, graph: bool, http, token: Optional[str]
                    ) -> Dict[str, List[str]]:
    from app.models.pipeline_email import PipelineEmail
    from app.services import interview_scheduling_service as scheduling
    from app.services.interview_meeting_service import needs_meeting, queue_meeting, queue_meeting_change

    label = f"interview {interview.id} ({interview.candidate_id})"
    repaired: List[str] = []
    unresolved: List[str] = []
    if interview.status == "Cancelled":
        if graph and interview.outlook_event_id:
            event = _event(http, token, interview.outlook_event_id)
            if event is not None and not event.get("isCancelled"):
                queued = queue_meeting_change(interview, _tenant(db, interview), "cancel")
                (repaired if queued else unresolved).append(
                    f"{label}: cancelled, but its Teams invite is still live"
                    + (": cancel queued" if queued else ": a cancel was already queued and has not gone through"))
        return {"repaired": repaired, "unresolved": unresolved}
    if interview.status != "Scheduled":
        return {"repaired": repaired, "unresolved": unresolved}

    if graph and interview.mode == "ONLINE" and interview.outlook_event_id:
        event = _event(http, token, interview.outlook_event_id)
        if event is None or event.get("isCancelled"):
            interview.outlook_event_id = None
            interview.meeting_link = None  # the link of a gone meeting would lead nowhere
            db.commit()
            repaired.append(f"{label}: its Teams event was gone; a new meeting is queued")
        else:
            wanted = f"{interview.start_time:%Y-%m-%dT%H:%M}"
            have = _event_start(event)
            if have != wanted:
                queued = queue_meeting_change(interview, _tenant(db, interview), "move")
                (repaired if queued else unresolved).append(
                    f"{label}: calendar says {have} UTC, interview is at {wanted} UTC"
                    + (": move queued" if queued else ": a move was already queued and has not gone through"))
    if graph and interview.outlook_event_id and interview.status == "Scheduled":
        from app.services import meeting_response_service

        meeting_response_service.refresh(db, interview, http=http, token=token)  # attendee replies (#684)
    if graph and needs_meeting(interview):
        db.commit()  # the meeting handler reads the row in its own session
        if queue_meeting(interview, _tenant(db, interview)):
            repaired.append(f"{label}: online interview without a Teams meeting: meeting queued")

    ref = f"{interview.id}:{interview.start_time:%Y%m%dT%H%M}"
    invite = (db.query(PipelineEmail).filter(PipelineEmail.kind == "INTERVIEW_INVITE",
                                             PipelineEmail.ref.like(f"{ref}%"))
              .order_by(PipelineEmail.created_at.desc()).first())
    if invite is None:
        if scheduling.queue_invite(db, interview):
            repaired.append(f"{label}: no invitation for its current time: invitation queued")
    elif invite.sent_at is None and invite.created_at and invite.created_at < now - timedelta(minutes=INVITE_LATE_MINUTES):
        unresolved.append(f"{label}: invitation queued {invite.created_at:%Y-%m-%d %H:%M} UTC and still not sent")
    return {"repaired": repaired, "unresolved": unresolved}


def backlog_guard(db: Session, now: datetime) -> None:
    """Nothing old to expire: run() only looks at interviews from now on, and every repair is the task the booking
    itself should have queued (each idempotent), so the first run reaches nobody who was not already due a message."""
    logger.info(f"[InterviewConsistency] first run: interviews from {now:%Y-%m-%d %H:%M} UTC on are checked")


def run(db: Session, now: Optional[datetime] = None, *, http=requests, token: Optional[str] = None) -> Dict:
    from app.services.interview_meeting_service import meetings_enabled

    now = now or datetime.utcnow()
    graph = meetings_enabled()
    if graph and token is None:
        from app.services.interview_transcript_service import _token

        token = _token()
    interviews = (db.query(Interview)
                  .filter(Interview.start_time >= now, Interview.start_time <= now + timedelta(days=WINDOW_DAYS),
                          Interview.status.in_(("Scheduled", "Cancelled")))
                  .order_by(Interview.start_time).all())
    repaired: List[str] = []
    unresolved: List[str] = []
    for interview in interviews:
        label = f"interview {interview.id} ({interview.candidate_id})"  # read now: a rollback expires the row
        try:
            found = check_interview(db, interview, now, graph=graph, http=http, token=token)
        except Exception as exc:  # one interview's failure is reported, the others are still checked
            db.rollback()
            logger.error(f"[InterviewConsistency] {label}: {exc}", exc_info=True)
            unresolved.append(f"{label}: check failed: {exc}")
            continue
        repaired += found["repaired"]
        unresolved += found["unresolved"]
    for line in repaired:
        logger.warning(f"[InterviewConsistency] repaired: {line}")
    for line in unresolved:
        logger.error(f"[InterviewConsistency] unresolved: {line}")
    return {"checked": len(interviews), "graph": graph, "repaired": repaired, "unresolved": unresolved}
