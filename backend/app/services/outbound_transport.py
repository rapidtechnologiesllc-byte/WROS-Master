"""The one way out: every email, calendar invite, Teams meeting change, WhatsApp and SMS HRMS sends leaves through this
module (client contact confidentiality, step 2: docs/CLIENT_CONTACT_CONFIDENTIALITY_DESIGN.md 3.2(b)).

Before anything leaves, the FINAL recipients are matched against the clients (a draft is read back; a calendar event's
attendees are read before it is moved or cancelled). A send that reaches a client contact goes only when:
- it carries a decision (the queue payload's client_contact_decision_id, or the context) that is CLEARED or RELEASED
  and covers exactly those recipients, or
- client_contact_guard.decide allows it now (the actor is privileged for every client, or standing approvals cover it):
  a CLEARED row is written as the audit trail.
Otherwise a PENDING held message is written (the approver gets a task) and ClientContactHeld is raised: nothing is sent.
In the queue that keeps the message PENDING (it is a DeliveryDeferred) until the hold is decided; in a request it
answers 409 with what happened (it is also an HTTPException).

Who is acting comes from the signed-in request (set by the auth middleware) or the queue payload (_outbound_actor,
copied by MessageQueueService.enqueue from the request that queued it). A queued message started by a job, Flash or
Thunder has no actor. The static scan (tests/test_outbound_transport.py) fails the build if any other module calls a
send API.
"""
import contextvars
import logging
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote, urlsplit

import requests
from fastapi import HTTPException

from app.services.delivery_errors import DeliveryDeferred
from app.models.client import Client

logger = logging.getLogger(__name__)

HOLD_EXPIRY_DAYS = 5
GRAPH_TIMEOUT_SECONDS = 15
DECISION_KEY = "client_contact_decision_id"
ACTOR_KEY = "_outbound_actor"
PURPOSE_KEY = "_outbound_purpose"

# Queue task -> purpose (an unknown task's purpose is its own name; a name about money counts as financial)
TASK_PURPOSES = {
    "send_invoice_email": "INVOICE",
    "send_payment_reminder": "PAYMENT_REMINDER",
    "send_client_timesheet_approval": "TIMESHEET_APPROVAL",
    "interview_meeting_flash": "INTERVIEW",
    "send_pipeline_email": "INTERVIEW",
}

# the entity a queued message is about (shown on the approval screen; the release re-checks an invoice)
ENTITY_KEYS = (("invoice_id", "invoice"), ("request_id", "client_timesheet_approval"), ("interview_id", "interview"),
               ("candidate_id", "candidate"))

_request_actor: contextvars.ContextVar = contextvars.ContextVar("outbound_request_actor", default=None)
_request_tenant: contextvars.ContextVar = contextvars.ContextVar("outbound_request_tenant", default=None)
_context: contextvars.ContextVar = contextvars.ContextVar("outbound_context", default=None)

# Purposes a standing approval may cover (CEO Q1). Anything else (financial, unknown, unspecified) needs an approval
# every time: the stricter answer.
STANDING_PURPOSES = frozenset({"TIMESHEET_APPROVAL", "INTERVIEW", "NEWSLETTER", "CLIENT_UPDATE", "ROLE_OUTREACH"})
# Purposes whose message holds a live credential or money: on release it is rebuilt by its own flow, never replayed
NO_STORED_BODY = frozenset({"TIMESHEET_APPROVAL", "INVOICE", "PAYMENT_REMINDER", "STATEMENT", "UNSPECIFIED"})


class ClientContactHeld(DeliveryDeferred, HTTPException):
    """Not sent: it reaches a client contact and waits for approval (held_message_id)."""

    def __init__(self, held_id: str, reason: str, retry_at: Optional[datetime] = None):
        DeliveryDeferred.__init__(self, f"Held for approval ({reason}): held message {held_id}", retry_at)
        self.status_code = 409
        self.headers = None
        self.held_message_id = held_id
        self.detail = {"held_for_approval": True, "held_message_id": held_id,
                       "message": f"Not sent yet: {reason}. It waits in Client contact approvals."}


# ---------------------------------------------------------------- context

def set_request_actor(user_id: Optional[str], tenant_id: Optional[int] = None):
    """The auth middleware: the signed-in staff member of this request (and their tenant)."""
    _request_tenant.set(tenant_id)
    return _request_actor.set(user_id)


def request_actor() -> Optional[str]:
    return _request_actor.get()


def current() -> Dict[str, Any]:
    ctx = dict(_context.get() or {})
    if "actor" not in ctx:
        ctx["actor"] = _request_actor.get()
    if ctx.get("tenant_id") is None:
        ctx["tenant_id"] = _request_tenant.get()
    return ctx


@contextmanager
def context(**values):
    """Set who/why for the sends inside: actor, purpose, entity_type, entity_id, decision_id, queue_message_id,
    tenant_id, summary."""
    merged = {**(_context.get() or {}), **{k: v for k, v in values.items() if v is not None or k == "actor"}}
    token = _context.set(merged)
    try:
        yield merged
    finally:
        _context.reset(token)


def queue_context(message):
    """The context a queued message's handler runs in."""
    payload = message.payload or {}
    purpose = payload.get(PURPOSE_KEY) or TASK_PURPOSES.get(message.type) or (message.type or "UNKNOWN").upper()
    entity_type, entity_id = next(((kind, payload[key]) for key, kind in ENTITY_KEYS if payload.get(key)), (None, None))
    return context(actor=payload.get(ACTOR_KEY), purpose=purpose, decision_id=payload.get(DECISION_KEY),
                   entity_type=entity_type, entity_id=entity_id,
                   queue_message_id=message.id, tenant_id=getattr(message, "tenant_id", None),
                   summary=f"{purpose.replace('_', ' ').title()} ({message.type})")


def stamp_payload(data: Dict) -> Dict:
    """MessageQueueService.enqueue: the request's actor travels with the work it queued."""
    actor = _request_actor.get()
    if actor and ACTOR_KEY not in data:
        data[ACTOR_KEY] = actor
    return data


# ---------------------------------------------------------------- the check

def _session():
    from app.core.database import SessionLocal

    return SessionLocal()


def authorize(recipients: Iterable[str], channel: str, replay: Optional[Dict] = None, db=None) -> Optional[str]:
    """Raise ClientContactHeld unless these final recipients may be reached now. Returns the decision id used (None when
    no client contact is among them)."""
    recipients = [r for r in recipients if r]
    if not recipients:
        return None
    own = db is None
    db = db or _session()
    try:
        return _authorize(db, recipients, channel, replay)
    finally:
        if own:
            db.close()


def _authorize(db, recipients: List[str], channel: str, replay: Optional[Dict], own_replay: bool = False) -> Optional[str]:
    from app.models.client_contact_hold import ClientContactHeldMessage
    from app.services import client_contact_guard as guard

    ctx = current()
    tenant_id = ctx.get("tenant_id")
    matched = guard.match(db, recipients, tenant_id)
    if not matched:
        return None
    wanted = set().union(*matched.values())
    decision_id = ctx.get("decision_id")
    if decision_id:
        row = db.get(ClientContactHeldMessage, decision_id)
        if row is not None and row.status in ("CLEARED", "RELEASED") and wanted <= set(row.recipients or []):
            return row.id
    purpose = ctx.get("purpose") or "UNSPECIFIED"
    if _same_conversation(db, ctx, wanted, purpose):
        return None  # a move or cancel of an event these contacts were already approved for
    allowed, why = guard.decide(db, ctx.get("actor"), matched, purpose)
    if tenant_id is None:
        tenants = {c.tenant_id for c in db.query(Client).filter(Client.id.in_(list(matched))).all()}
        tenant_id = tenants.pop() if len(tenants) == 1 else None
    row = ClientContactHeldMessage(
        id=str(uuid.uuid4()), tenant_id=tenant_id, requested_by=ctx.get("actor"), channel=channel, purpose=purpose,
        entity_type=ctx.get("entity_type"), entity_id=_text(ctx.get("entity_id")), summary=(ctx.get("summary") or "")[:300],
        recipients=sorted(wanted), client_ids=sorted(matched), reason=why,
        status="CLEARED" if allowed else "PENDING",
    )
    if allowed:
        row.decided_at = datetime.utcnow()
        db.add(row)
        db.commit()
        live = _context.get()
        if live is not None:
            live["decision_id"] = row.id  # the rest of this send (draft, then send) uses the same decision
        return row.id
    queue_id = None if own_replay else ctx.get("queue_message_id")
    single = _storable(replay or {"kind": "none"}, purpose)
    waiting = db.query(ClientContactHeldMessage).filter(ClientContactHeldMessage.status == "PENDING")
    if queue_id:
        candidates = waiting.filter(ClientContactHeldMessage.queue_message_id == queue_id).all()
    else:  # the same send asked again (a job's next run, a retried request): one hold, one task
        candidates = waiting.filter(ClientContactHeldMessage.tenant_id == tenant_id,
                                    ClientContactHeldMessage.channel == channel,
                                    ClientContactHeldMessage.purpose == purpose,
                                    ClientContactHeldMessage.queue_message_id.is_(None)).all()
        candidates = [h for h in candidates if set(h.recipients or []) == wanted
                      and _fingerprint((h.replay or {}).get("single", h.replay)) == _fingerprint(single)]
    existing = candidates[0] if candidates else None
    now = datetime.utcnow()
    if existing is not None and existing.expires_at and existing.expires_at <= now:
        from app.services import client_contact_holds

        client_contact_holds.expire(db, existing)  # expired: closed here, not raised again until the sweep runs
        db.commit()
        existing = None
    if existing is None:
        from app.services import client_contact_holds

        row.tenant_id = tenant_id
        row.queue_message_id = queue_id
        row.replay = {"kind": "queue", "message_id": queue_id, "single": single} if queue_id else single
        row.expires_at = now + timedelta(days=HOLD_EXPIRY_DAYS)
        db.add(row)
        db.flush()
        try:
            client_contact_holds.ask_approver(db, row)
        except Exception as exc:  # the hold stands without a task; the sweep asks again (never silent)
            logger.error(f"[outbound] held {row.id} but could not open the approval task: {exc}", exc_info=True)
        db.commit()
        existing = row
        logger.info(f"[outbound] held {existing.id}: {channel} {purpose} to {len(wanted)} client recipient(s)")
    # the queue picks it up again only after the hold can have been decided or expired and swept (every 30 minutes)
    retry_at = max(existing.expires_at or now, now) + timedelta(minutes=35)
    raise ClientContactHeld(existing.id, why, retry_at=retry_at)


def _storable(replay: Dict, purpose: str) -> Dict:
    """What a hold may keep to send it again: never a body holding a live link or money (it is rebuilt by its flow),
    never attachments."""
    if replay.get("kind") != "graph":
        return replay
    if purpose in NO_STORED_BODY:
        return {"kind": "none"}
    body = replay.get("json")
    if isinstance(body, dict) and isinstance(body.get("message"), dict) and body["message"].get("attachments"):
        return {"kind": "none"}
    return replay


def _fingerprint(replay) -> str:
    import hashlib
    import json as json_lib

    return hashlib.sha256(json_lib.dumps(replay, sort_keys=True, default=str).encode()).hexdigest()


def _same_conversation(db, ctx: Dict, wanted, purpose: str) -> bool:
    """An event these exact contacts were already approved for (invitation CLEARED or RELEASED), being moved or
    cancelled: the update belongs to that approval."""
    from app.models.client_contact_hold import ClientContactHeldMessage

    if not ctx.get("event_update") or not ctx.get("entity_type") or ctx.get("entity_id") is None:
        return False
    approved = set()
    for row in db.query(ClientContactHeldMessage).filter(
            ClientContactHeldMessage.entity_type == ctx["entity_type"],
            ClientContactHeldMessage.entity_id == str(ctx["entity_id"]),
            ClientContactHeldMessage.purpose == purpose,
            ClientContactHeldMessage.status.in_(("CLEARED", "RELEASED"))):
        approved |= set(row.recipients or [])
    return set(wanted) <= approved


def _text(value) -> Optional[str]:
    return None if value is None else str(value)


def hold_intent(db, recipients: Iterable[str], channel: str, replay: Dict) -> Optional[str]:
    """Hold part of a send that otherwise goes (client interviewers held back from an interview meeting): a PENDING
    row for these recipients, unless one for the same entity and recipients is already waiting. Never raises."""
    try:
        _authorize(db, list(recipients), channel, replay, own_replay=True)
    except ClientContactHeld as held:
        return held.held_message_id
    return None


def pending_for_entity(db, entity_type: str, entity_id) -> List:
    from app.models.client_contact_hold import ClientContactHeldMessage

    return (db.query(ClientContactHeldMessage).filter(ClientContactHeldMessage.entity_type == entity_type,
                                                      ClientContactHeldMessage.entity_id == str(entity_id),
                                                      ClientContactHeldMessage.status == "PENDING").all())


# ---------------------------------------------------------------- Microsoft Graph

def _addresses(items) -> List[str]:
    return [((i.get("emailAddress") or {}).get("address") or "") for i in items or [] if isinstance(i, dict)]


def recipients_in(payload: Optional[Dict]) -> List[str]:
    """To, cc, bcc of a sendMail body or a message; attendees of an event."""
    if not isinstance(payload, dict):
        return []
    message = payload.get("message") if isinstance(payload.get("message"), dict) else payload
    found = []
    for key in ("toRecipients", "ccRecipients", "bccRecipients", "attendees"):
        found += _addresses(message.get(key))
    return [a for a in found if a]


def _event_url(url: str) -> Optional[str]:
    path = urlsplit(url).path
    if "/events/" not in path:
        return None
    base = url.split("?")[0]
    return base[:-len("/cancel")] if base.endswith("/cancel") else base


def _event_attendees(http, url: str, headers: Dict) -> List[str]:
    """Who an event change reaches. Not readable: not sent (DeliveryDeferred), except an event that is gone (404)."""
    response = http.get(url, headers=headers, params={"$select": "attendees"}, timeout=GRAPH_TIMEOUT_SECONDS)
    status = getattr(response, "status_code", 500)
    if status == 404:
        return []
    if status != 200:
        raise DeliveryDeferred(f"Could not read the event's attendees before changing it (Microsoft {status})")
    try:
        return _addresses((response.json() or {}).get("attendees"))
    except ValueError as exc:
        raise DeliveryDeferred("Could not read the event's attendees before changing it") from exc


def graph(method: str, url: str, *, token: str, json: Optional[Dict] = None, http=None,
          timeout: int = GRAPH_TIMEOUT_SECONDS, extra_headers: Optional[Dict] = None, auth: Any = "app",
          recipients: Optional[List[str]] = None):
    """A Microsoft Graph call that sends (sendMail, event create / move / delete / cancel). Returns the response; the
    caller handles its status as before. auth says how to get a token again on release: "app" or {"user": id}."""
    http = http or requests
    method = method.upper()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json", **(extra_headers or {})}
    event = _event_url(url)
    if recipients is None:
        recipients = recipients_in(json)
        if event and method in ("PATCH", "PUT", "DELETE", "POST"):  # a move, cancel or delete tells every attendee
            recipients += _event_attendees(http, event, headers)
    channel = "CALENDAR" if "/events" in url else "EMAIL"
    with context(event_update=bool(event)):
        authorize(recipients, channel, replay={"kind": "graph", "method": method, "url": url, "json": json, "auth": auth})
    call = getattr(http, method.lower())
    if method in ("GET", "DELETE"):
        return call(url, headers=headers, timeout=timeout)
    return call(url, headers=headers, json=json, timeout=timeout)


def send_draft(mailbox, message_id: str) -> None:
    """Send a draft already in a mailbox (GraphMailbox), after reading back who it will really go to."""
    draft = mailbox._call("GET", f"/messages/{message_id}",
                          params={"$select": "toRecipients,ccRecipients,bccRecipients"})
    authorize(recipients_in(draft), "EMAIL", replay={"kind": "draft", "mailbox": mailbox.mailbox,
                                                     "message_id": message_id})
    mailbox._call("POST", f"/messages/{message_id}/send")


# ---------------------------------------------------------------- providers

def twilio_send(client, *, to: str, from_: str, body: str, channel: str = "WHATSAPP"):
    """Twilio WhatsApp / SMS."""
    authorize([to], channel)
    return client.messages.create(from_=from_, body=body, to=to)


def sendgrid_send(client, mail, to: str):
    authorize([to], "EMAIL")
    return client.send(mail)


def acs_send(client, message, to: str):
    """Azure Communication Services email."""
    authorize([to], "EMAIL")
    return client.begin_send(message)


# ---------------------------------------------------------------- release

def replay(db, held) -> str:
    """Send a released message again, under its decision. Returns what happened."""
    how = held.replay or {"kind": "none"}
    kind = how.get("kind")
    if kind == "queue" and how.get("message_id"):
        from app.models.channel_queue import ChannelQueueItem

        item = db.get(ChannelQueueItem, how["message_id"])
        if item is not None and item.status == "PENDING" and (item.error or "").startswith("NOT_SENT"):
            item.payload = {**(item.payload or {}), DECISION_KEY: held.id}
            item.next_retry_at, item.error = datetime.utcnow(), None
            db.commit()
            return "queued to send"
        # the queued work finished without this send (its handler went on): send only the held part
        how = how.get("single") or {"kind": "none"}
        kind = how.get("kind")
    with context(decision_id=held.id, tenant_id=held.tenant_id, actor=held.requested_by, purpose=held.purpose):
        if kind == "graph":
            response = graph(how["method"], how["url"], token=_token_for(db, how.get("auth")), json=how.get("json"))
            if getattr(response, "status_code", 500) >= 300:
                raise RuntimeError(f"Microsoft Graph refused the released message ({response.status_code})")
            return "sent"
        if kind == "draft":
            from app.services.mail_sender import mailbox_for_address

            send_draft(mailbox_for_address(db, how["mailbox"]), how["message_id"])
            return "sent"
        if kind == "interview_attendees":
            from app.models.user import Interview
            from app.services.interview_meeting_service import queue_meeting_change

            interview = db.get(Interview, int(how["interview_id"]))
            if interview is None or not interview.outlook_event_id:
                return "the interview has no meeting any more"
            queue_meeting_change(interview, held.tenant_id, "attendees", decision_id=held.id)
            return "queued to invite"
    return "it could not be sent again automatically, so send it again"


def _token_for(db, auth) -> str:
    if isinstance(auth, dict) and auth.get("user"):
        from app.core.msgraph_session_store import get_access_token

        token = get_access_token(auth["user"], db)
        if not token:
            raise DeliveryDeferred(f"Outlook is no longer connected for user {auth['user']}: they must reconnect it")
        return token
    from app.core.graph_auth import GraphServiceAuth

    return GraphServiceAuth.get_access_token()
