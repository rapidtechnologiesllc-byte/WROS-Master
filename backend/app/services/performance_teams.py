"""Microsoft Graph calls for performance reviews: book the Teams meeting (recorded automatically) and
fetch its recording afterwards. The organizer is the service mailbox, as for interview invites.

Permissions the Graph app needs (granted by an Azure / Teams admin):
- booking: Calendars.ReadWrite, OnlineMeetings.ReadWrite.All
- recordings: OnlineMeetingRecording.Read.All, plus a Teams application access policy that lets the
  app act for the service mailbox (New-CsApplicationAccessPolicy / Grant-CsApplicationAccessPolicy)

Every failure raises GraphError with Microsoft's message, so the caller records why on the review.
"""
import logging
from datetime import datetime, timedelta
from typing import Optional, Tuple
from urllib.parse import quote

import requests

from app.services.email_service import EmailService

GRAPH = "https://graph.microsoft.com/v1.0"
logger = logging.getLogger(__name__)
TIMEOUT_SECONDS = 30


class GraphError(RuntimeError):
    pass


def _headers() -> dict:
    return {"Authorization": f"Bearer {EmailService._get_token()}", "Content-Type": "application/json"}


def _check(response: requests.Response, what: str) -> requests.Response:
    if response.status_code >= 400:
        try:
            message = response.json().get("error", {}).get("message", response.text[:300])
        except ValueError:
            message = response.text[:300]
        raise GraphError(f"{what}: HTTP {response.status_code} {message}")
    return response


def _organizer() -> str:
    return quote(EmailService.SERVICE_EMAIL)


_organizer_ids: dict = {}


def _organizer_id() -> str:
    """The organizer's account id: Microsoft's onlineMeetings paths take the id, not the address (#741: "The userId
    in request URL is not a valid GUID" stopped every review meeting)."""
    email = EmailService.SERVICE_EMAIL
    if email not in _organizer_ids:
        response = _check(requests.get(f"{GRAPH}/users/{quote(email)}?$select=id", headers=_headers(),
                                       timeout=TIMEOUT_SECONDS), "Finding the HRMS mailbox account")
        _organizer_ids[email] = response.json()["id"]
    return _organizer_ids[email]


def book_meeting(*, subject: str, body_html: str, start: datetime, end: datetime, timezone: str,
                 attendee_emails: list) -> Tuple[str, Optional[str]]:
    """Create the Teams calendar event on every attendee's calendar. Returns (event id, join url)."""
    payload = {
        "subject": subject,
        "body": {"contentType": "HTML", "content": body_html},
        "start": {"dateTime": start.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": timezone},
        "end": {"dateTime": end.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": timezone},
        "attendees": [{"emailAddress": {"address": e}, "type": "required"} for e in attendee_emails],
        "isOnlineMeeting": True,
        "onlineMeetingProvider": "teamsForBusiness",
    }
    from app.services import outbound_transport  # invites attendees: the one way out
    response = _check(outbound_transport.graph("POST", f"{GRAPH}/users/{_organizer()}/events",
                                               token=EmailService._get_token(), json=payload,
                                               timeout=TIMEOUT_SECONDS), "Booking the Teams meeting")
    event = response.json()
    return event["id"], (event.get("onlineMeeting") or {}).get("joinUrl")


def _online_meeting_id(join_url: str) -> str:
    response = _check(requests.get(f"{GRAPH}/users/{_organizer_id()}/onlineMeetings", headers=_headers(),
                                   params={"$filter": f"JoinWebUrl eq '{join_url}'"}, timeout=TIMEOUT_SECONDS),
                      "Finding the Teams meeting")
    meetings = response.json().get("value") or []
    if not meetings:
        raise GraphError("Finding the Teams meeting: no meeting has this join link")
    return meetings[0]["id"]


def record_automatically(join_url: str) -> None:
    """Turn on automatic recording, so the session is recorded without anyone pressing Record."""
    meeting_id = _online_meeting_id(join_url)
    _check(requests.patch(f"{GRAPH}/users/{_organizer_id()}/onlineMeetings/{meeting_id}", headers=_headers(),
                          json={"recordAutomatically": True}, timeout=TIMEOUT_SECONDS),
           "Turning on automatic recording")


def fetch_recording(join_url: str, max_bytes: int) -> Optional[bytes]:
    """The meeting's first recording, or None when Teams has none yet (still processing, or the
    meeting did not happen)."""
    meeting_id = _online_meeting_id(join_url)
    base = f"{GRAPH}/users/{_organizer_id()}/onlineMeetings/{meeting_id}/recordings"
    recordings = _check(requests.get(base, headers=_headers(), timeout=TIMEOUT_SECONDS),
                        "Listing the meeting recordings").json().get("value") or []
    if not recordings:
        return None
    content = _check(requests.get(f"{base}/{recordings[0]['id']}/content", headers=_headers(),
                                  timeout=TIMEOUT_SECONDS * 10, stream=True), "Downloading the recording")
    data = bytearray()
    for chunk in content.iter_content(chunk_size=1024 * 1024):
        data.extend(chunk)
        if len(data) > max_bytes:
            raise GraphError(f"The recording is larger than {max_bytes // (1024 * 1024)} MB")
    return bytes(data)




def record_and_transcribe(join_url: str) -> Optional[str]:
    """Switch on automatic recording and transcription. Returns why it could not be done, or None. The meeting is
    already on everyone's calendar, so a failure here never loses it (#741)."""
    try:
        meeting_id = _online_meeting_id(join_url)
        _check(requests.patch(f"{GRAPH}/users/{_organizer_id()}/onlineMeetings/{meeting_id}", headers=_headers(),
                              json={"recordAutomatically": True, "allowTranscription": True}, timeout=TIMEOUT_SECONDS),
               "Turning on automatic recording and transcription")
    except GraphError as exc:
        logger.error(f"[PerformanceTeams] recording not switched on for {join_url[:60]}: {exc}")
        return str(exc)
    return None


def update_meeting(event_id: str, *, start: datetime, end: datetime, timezone: str,
                   body_html: Optional[str] = None) -> None:
    """Move a booked meeting or change its length or text (#755); every attendee gets Outlook's update."""
    payload = {"start": {"dateTime": start.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": timezone},
               "end": {"dateTime": end.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": timezone}}
    if body_html is not None:
        payload["body"] = {"contentType": "HTML", "content": body_html}
    from app.services import outbound_transport  # tells attendees: the one way out

    _check(outbound_transport.graph("PATCH", f"{GRAPH}/users/{_organizer()}/events/{quote(event_id, safe='')}",
                                    token=EmailService._get_token(), json=payload, timeout=TIMEOUT_SECONDS),
           "Moving the Teams meeting")


def cancel_meeting(event_id: str, note: str) -> None:
    """Cancel a meeting, single or recurring; the attendees are told, with the note. One already gone is fine."""
    from app.services import outbound_transport

    response = outbound_transport.graph("POST", f"{GRAPH}/users/{_organizer()}/events/{quote(event_id, safe='')}/cancel",
                                        token=EmailService._get_token(), json={"comment": note},
                                        timeout=TIMEOUT_SECONDS)
    if response.status_code not in (202, 204, 404):
        _check(response, "Cancelling the Teams meeting")


def _in_window(item: dict, start: datetime, end: datetime) -> bool:
    raw = item.get("createdDateTime") or ""
    try:
        created = datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return False
    return start - timedelta(hours=1) <= created <= end + timedelta(days=1)


def fetch_occurrence_recording(join_url: str, start: datetime, end: datetime, max_bytes: int) -> Optional[bytes]:
    """The recording made at this occurrence of a recurring meeting (by its time), or None."""
    meeting_id = _online_meeting_id(join_url)
    base = f"{GRAPH}/users/{_organizer_id()}/onlineMeetings/{meeting_id}/recordings"
    recordings = [r for r in _check(requests.get(base, headers=_headers(), timeout=TIMEOUT_SECONDS),
                                    "Listing the meeting recordings").json().get("value") or []
                  if _in_window(r, start, end)]
    if not recordings:
        return None
    content = _check(requests.get(f"{base}/{recordings[-1]['id']}/content", headers=_headers(),
                                  timeout=TIMEOUT_SECONDS * 10, stream=True), "Downloading the recording")
    data = bytearray()
    for chunk in content.iter_content(chunk_size=1024 * 1024):
        data.extend(chunk)
        if len(data) > max_bytes:
            raise GraphError(f"The recording is larger than {max_bytes // (1024 * 1024)} MB")
    return bytes(data)


def fetch_occurrence_transcript(join_url: str, start: datetime, end: datetime) -> Optional[str]:
    """The transcript of this occurrence as text (WebVTT read to text; plain text when Teams speaker names are off),
    or None when Teams has none for it."""
    from app.services.interview_transcript_service import vtt_to_text

    meeting_id = _online_meeting_id(join_url)
    base = f"{GRAPH}/users/{_organizer_id()}/onlineMeetings/{meeting_id}/transcripts"
    transcripts = [t for t in _check(requests.get(base, headers=_headers(), timeout=TIMEOUT_SECONDS),
                                     "Listing the meeting transcripts").json().get("value") or []
                   if _in_window(t, start, end)]
    if not transcripts:
        return None
    url = f"{base}/{transcripts[-1]['id']}/content"
    content = requests.get(f"{url}?$format=text/vtt", headers=_headers(), timeout=TIMEOUT_SECONDS)
    if content.status_code == 403 and "SpeakerAttributionNotAllowed" in (content.text or ""):
        content = _check(requests.get(url, headers={**_headers(), "Accept": "application/vnd.microsoft.graph.transcript+text"},
                                      timeout=TIMEOUT_SECONDS), "Downloading the transcript")
        return (content.text or "").strip() or None
    _check(content, "Downloading the transcript")
    return vtt_to_text(content.text) or None
