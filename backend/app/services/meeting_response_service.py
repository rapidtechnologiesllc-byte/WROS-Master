"""Each attendee's reply to an interview's Teams invitation (#684 step 1; CEO 2026-12-10: "I have accepted this meeting
but it still says pending"). Exchange keeps the replies on the HRMS mailbox's event (attendees[].status); this reads
them into interview_attendee_responses. The interview check job refreshes every upcoming interview; the interview card
refreshes its own interview when the stored replies are older than FRESH_FOR. A decline goes on the candidate's history
once, so the recruiter sees it without opening the card."""
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional
from urllib.parse import quote

import requests
from sqlalchemy.orm import Session

from app.models.interview_attendee_response import InterviewAttendeeResponse
from app.models.user import Interview

logger = logging.getLogger(__name__)

FRESH_FOR = timedelta(minutes=2)
GRAPH_TIMEOUT_SECONDS = 20
LABELS = {"accepted": "Accepted", "tentativelyAccepted": "Tentative", "declined": "Declined",
          "none": "No reply yet", "notResponded": "No reply yet", "organizer": "Organizer"}


def _when(value: Optional[str]) -> Optional[datetime]:
    """Microsoft's reply time ("2026-12-10T21:40:12.0000000Z"); the year-1 placeholder means no reply."""
    if not value or value.startswith("0001-"):
        return None
    try:
        return datetime.fromisoformat(value.rstrip("Z")[:26])
    except ValueError as exc:
        raise ValueError(f"Unreadable reply time from Microsoft: {value!r}") from exc


def read_event_replies(http, token: str, event_id: str) -> Optional[List[Dict]]:
    """[{email, response, responded_at}] from the HRMS mailbox's event; None when the event is gone. Fails fast."""
    from app.core.config import settings
    from app.services.interview_meeting_service import GRAPH

    url = f"{GRAPH}/users/{quote(settings.THUNDER_MAILBOX)}/events/{quote(event_id, safe='')}"
    response = http.get(url, headers={"Authorization": f"Bearer {token}"}, params={"$select": "attendees"},
                        timeout=GRAPH_TIMEOUT_SECONDS)
    if response.status_code == 404:
        return None
    if response.status_code >= 300:
        raise RuntimeError(f"Graph answered {response.status_code} for the event's replies: {str(response.text)[:200]}")
    replies = []
    for attendee in (response.json() or {}).get("attendees") or []:
        email = ((attendee.get("emailAddress") or {}).get("address") or "").strip().lower()
        if not email:
            continue
        status = attendee.get("status") or {}
        replies.append({"email": email, "response": status.get("response") or "none",
                        "responded_at": _when(status.get("time"))})
    return replies


def store_replies(db: Session, interview: Interview, replies: List[Dict], now: Optional[datetime] = None) -> List[str]:
    """Upsert the replies; returns the emails that newly declined (noted on the candidate's history)."""
    now = now or datetime.utcnow()
    rows = {r.email: r for r in db.query(InterviewAttendeeResponse)
            .filter(InterviewAttendeeResponse.interview_id == interview.id).all()}
    declined: List[str] = []
    for reply in replies:
        row = rows.get(reply["email"])
        before = row.response if row is not None else None
        if row is None:
            row = InterviewAttendeeResponse(interview_id=interview.id, email=reply["email"], response=reply["response"])
            db.add(row)
            rows[reply["email"]] = row
        if reply["response"] == "declined" and before != "declined":
            declined.append(reply["email"])
        row.response = reply["response"]
        row.responded_at = reply["responded_at"]
        row.checked_at = now
    if declined:
        from app.services.interview_meeting_service import _history

        _history(db, interview, f"Declined the Teams invitation: {', '.join(declined)}.")
    db.commit()
    return declined


def refresh(db: Session, interview: Interview, *, http=requests, token: Optional[str] = None) -> bool:
    """Read and store this interview's replies, from each person's own invitation (#718). False when there is nothing
    to read (no Teams event, meetings off)."""
    from app.services.interview_meeting_service import meetings_enabled

    if not interview.outlook_event_id or not meetings_enabled():
        return False
    if token is None:
        from app.services.interview_transcript_service import _token

        token = _token()
    from app.models.interview_invite import InterviewInvite

    # #718: each person has their own invitation; an interview booked before it has one shared event
    events = [event_id for (event_id,) in db.query(InterviewInvite.event_id).filter(
        InterviewInvite.interview_id == interview.id, InterviewInvite.cancelled_at.is_(None),
        InterviewInvite.event_id.isnot(None)).distinct()] or [interview.outlook_event_id]
    replies, found = [], False
    for event_id in events:
        read = read_event_replies(http, token, event_id)
        if read is not None:
            found = True
            replies += read
    if not found:
        return False
    store_replies(db, interview, replies)
    return True


def replies_for(db: Session, interview: Interview, *, http=requests, token: Optional[str] = None) -> Dict:
    """The card's view: {email: {response, label, responded_at}}, refreshed first when older than FRESH_FOR."""
    rows = db.query(InterviewAttendeeResponse).filter(InterviewAttendeeResponse.interview_id == interview.id).all()
    stale = not rows or min(r.checked_at for r in rows) < datetime.utcnow() - FRESH_FOR
    refreshed_error = None
    if stale and interview.status == "Scheduled":
        try:
            if refresh(db, interview, http=http, token=token):
                rows = (db.query(InterviewAttendeeResponse)
                        .filter(InterviewAttendeeResponse.interview_id == interview.id).all())
        except Exception as exc:  # the stored replies are still shown, with why they may be out of date
            db.rollback()
            logger.error(f"[MeetingReplies] interview {interview.id}: {exc}", exc_info=True)
            refreshed_error = f"Could not read the latest replies from Microsoft: {exc}"
    return {
        "replies": {r.email: {"response": r.response, "label": LABELS.get(r.response, r.response),
                              "responded_at": r.responded_at.isoformat() if r.responded_at else None}
                    for r in rows},
        "checked_at": max((r.checked_at for r in rows), default=None),
        "error": refreshed_error,
    }
