"""Emails staff forward to the HRMS mailbox (settings.THUNDER_MAILBOX) become HR records.

poll_thunder_mailbox stores every email from an active staff member that is not a Thunder reply
(store_forward) and queues THUNDER_FORWARD_TASK. The handler (process_intake) reads the whole
message and its attachments from Graph and acts on what it is about:
- a candidate's resume or profile: creates the candidate through the create_candidate queue
  (deduplicated by email or phone; an existing candidate is updated instead), then attaches the
  resume and saves the email as a note on the candidate;
- news about a candidate, a job or an employee: a note on that record;
- anything unclear, or a record the forwarder may not change: a task for the forwarder.
Nothing is dropped silently, and the (mailbox, Graph message id) key means no email is acted on twice.

Compensation: every write is in the row's own transaction; a failure rolls back and the queue
retries from the row's status (RECEIVED re-reads the email; CANDIDATE_QUEUED re-attaches, skipping
the note and resume already saved). Upstream: the forwarder (users), Graph Mail.Read on the mailbox.
Downstream: create_candidate (Thunder engagement of the new candidate), SharePoint for the resume.
"""
import base64
import logging
import uuid
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional

from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.mailbox_intake import MailboxIntakeMessage
from app.models.user import Users
from app.services import candidate_resume_intake as resume_intake
from app.services.delivery_errors import DeliveryDeferred
from app.services.thunder_mail.forward_classifier import ForwardReading, read_forward

logger = logging.getLogger(__name__)

THUNDER_FORWARD_TASK = "thunder_process_forwarded_email"
CANDIDATE_SOURCE = "Email Forward"
NOTE_CATEGORY = "Forwarded Email"
ATTACH_DELAY_SECONDS = 30
CREATION_WAIT = timedelta(minutes=1)
MAX_NOTE_CHARS = 8000


# CEO 2026-11-09: an email set aside as about nobody we know is looked at again while the person may still be
# added (by hand, by another email): once an address in it is someone we know, it is filed there, once.
RECHECK_WINDOW = timedelta(days=14)
SET_ASIDE_REASON = "About nobody we know and no recognisable request"
RECHECK_STAGE = "recheck"


def forward_task_id(intake_id: str, stage: str) -> str:
    return f"thunder_forward:{intake_id}:{stage}"


def forwarding_user(db: Session, sender: str) -> Optional[Users]:
    """The active staff member who sent (forwarded) the email, if any."""
    return db.query(Users).filter(func.lower(Users.UserEmail) == sender.lower(),
                                  Users.terminated_at.is_(None)).first()


def store_forward(db: Session, message: Dict, user: Users, mailbox_address: str,
                  received: datetime) -> Optional[str]:
    """Insert the intake row for one Graph message; None if an earlier run already stored it.
    Caller commits and queues THUNDER_FORWARD_TASK after the commit."""
    if db.query(MailboxIntakeMessage.id).filter_by(mailbox=mailbox_address,
                                                   graph_message_id=message["id"]).first():
        return None
    row = MailboxIntakeMessage(
        id=str(uuid.uuid4()), tenant_id=user.tenant_id, mailbox=mailbox_address,
        graph_message_id=message["id"], internet_message_id=message.get("internetMessageId"),
        from_address=user.UserEmail.lower(), forwarded_by_user_id=user.UserID,
        subject=(message.get("subject") or "")[:998], received_at=received, status="RECEIVED",
    )
    savepoint = db.begin_nested()
    try:
        db.add(row)
        savepoint.commit()
    except IntegrityError:
        savepoint.rollback()  # stored by an overlapping run
        return None
    return row.id


def store_direct(db: Session, message: Dict, owner: Users, mailbox_address: str, sender: str,
                 received: datetime) -> Optional[str]:
    """An email in the owner's own Outlook, read as if they had forwarded it (mailbox_signals). None if
    already stored. Caller commits and queues THUNDER_FORWARD_TASK after the commit."""
    if db.query(MailboxIntakeMessage.id).filter_by(mailbox=mailbox_address, graph_message_id=message["id"]).first():
        return None
    row = MailboxIntakeMessage(
        id=str(uuid.uuid4()), tenant_id=owner.tenant_id, mailbox=mailbox_address, direct=True,
        graph_message_id=message["id"], internet_message_id=message.get("internetMessageId"),
        from_address=sender.lower(), forwarded_by_user_id=owner.UserID,
        subject=(message.get("subject") or "")[:998], received_at=received, status="RECEIVED",
    )
    savepoint = db.begin_nested()
    try:
        db.add(row)
        savepoint.commit()
    except IntegrityError:
        savepoint.rollback()
        return None
    return row.id


def queue_forward(intake_id: str, tenant_id: Optional[int], stage: str = "read", delay_seconds: int = 0) -> bool:
    from app.services.thunder_mail.cadence_service import enqueue_once

    return enqueue_once(THUNDER_FORWARD_TASK, forward_task_id(intake_id, stage),
                        {"intake_id": intake_id, "tenant_id": tenant_id}, tenant_id, delay_seconds=delay_seconds)


def link_created_candidate(db: Session, intake_id: str, candidate_id: str) -> None:
    """Called by the create_candidate handler, in its transaction, for a candidate queued from a
    forwarded email: the attach stage then finds the candidate."""
    row = db.query(MailboxIntakeMessage).filter_by(id=intake_id).first()
    if row is None:
        raise ValueError(f"Mailbox intake {intake_id} not found")
    row.candidate_id = candidate_id
    db.add(row)


# ---- processing -----------------------------------------------------------------------------

def process_intake(db: Session, intake_id: str, mailbox=None, *, llm_call: Optional[Callable] = None) -> Dict:
    row = db.query(MailboxIntakeMessage).filter_by(id=intake_id).first()
    if row is None:
        raise ValueError(f"Mailbox intake {intake_id} not found")
    if row.status in ("PROCESSED", "NEEDS_REVIEW"):
        return {"status": "already_processed", "intake_id": intake_id, "intake_status": row.status}
    forwarder = db.query(Users).filter(Users.UserID == row.forwarded_by_user_id).first()
    if forwarder is None:
        raise ValueError(f"Forwarding user {row.forwarded_by_user_id} of intake {intake_id} not found")
    if mailbox is None:  # the HRMS mailbox, or the person's own Outlook the email was read from
        from app.services.mail_sender import mailbox_for_address
        mailbox = mailbox_for_address(db, row.mailbox)

    if row.status == "CANDIDATE_QUEUED":
        return _attach_to_candidate(db, row, forwarder, mailbox)

    message = mailbox.get_message(row.graph_message_id)
    from app.services.thunder_mail import certification_alert_service as cert_alert
    text = (message.get("body") or {}).get("content") or ""
    if cert_alert.is_certification_alert(row.subject or message.get("subject") or "", text):
        return _certification_alert(db, row, forwarder, mailbox)
    attachments = mailbox.list_attachments(row.graph_message_id) if message.get("hasAttachments") else []
    body = (message.get("body") or {}).get("content") or ""
    if row.direct and forwarding_user(db, row.from_address) is None:
        # read from someone's own mailbox, from outside: the real sender is who it is from (a colleague's
        # email is read like a forward: the person it is about is in the forwarded part)
        sender = (message.get("from") or {}).get("emailAddress") or {}
        body = f"From: {sender.get('name') or ''} <{row.from_address}>\n\n{body}"
    recipients = [((r.get("emailAddress") or {}).get("name"), ((r.get("emailAddress") or {}).get("address") or "").lower())
                  for r in (message.get("toRecipients") or []) + (message.get("ccRecipients") or [])]
    ours = {u.UserEmail.lower(): u for u in db.query(Users).filter(
        func.lower(Users.UserEmail).in_([e for _, e in recipients if e] + [row.from_address]),
        Users.terminated_at.is_(None)).all()}
    reading = read_forward(db, row.tenant_id, row.subject or message.get("subject") or "", body, attachments,
                           [forwarder.UserEmail, row.mailbox, *ours.keys()], llm_call=llm_call,
                           recipients=[{"name": n, "email": e} for n, e in recipients if e and e not in ours],
                           internal_names=[u.UserName for u in ours.values()] + [forwarder.UserName])
    meeting = _meeting(mailbox, row, body, forwarder, ours)
    if meeting and reading.kind == "OTHER" and (reading.candidate or {}).get("email"):
        reading.kind = "NEW_CANDIDATE"  # a meeting with one outside person and a profile: a candidate call
    elif reading.kind == "OTHER" and reading.outreach and _outreach_to_a_new_person(db, row, reading):
        # CEO 2026-11-09: one of our people wrote to one outside person, copying HRMS: reaching out to a candidate
        reading.kind = "NEW_CANDIDATE"
    if reading.from_client and reading.kind == "NEW_CANDIDATE":
        # a client's email is the client's business (CEO 2026-12-09): an update when it is about a candidate we have,
        # else filed on the client, never a new candidate and never Thunder outreach
        reading.kind = "OTHER"
    row.kind, row.confidence, row.classifier_source = reading.kind, reading.confidence, reading.source
    row.extracted = {**_extracted(reading), **({"meeting": meeting} if meeting else {})}
    logger.info(f"[ForwardIntake] read intake={row.id} kind={reading.kind} source={reading.source} "
                f"resume={'yes' if reading.resume else 'no'}")

    if reading.kind in ("NEW_CANDIDATE", "CANDIDATE_UPDATE"):
        return _candidate_email(db, row, forwarder, reading, mailbox)
    if reading.kind == "JOB_REQUIREMENT":
        return _job_email(db, row, forwarder, reading, mailbox)
    if reading.kind == "EMPLOYEE_NOTE":
        return _employee_email(db, row, forwarder, reading, mailbox)
    return _file_by_address(db, row, forwarder, reading, mailbox)


TEAMS_LINK_PATTERN = __import__("re").compile(r"https://teams\.microsoft\.com/[^\s<>\"')]+")


def _meeting(mailbox, row, body: str, forwarder: Users, ours: Dict) -> Optional[Dict]:
    """A meeting request one of our people sent (Outlook / Teams): when, the join link, and our attendees."""
    try:
        found = mailbox.get_meeting(row.graph_message_id) if hasattr(mailbox, "get_meeting") else None
    except Exception as exc:  # an ordinary email, or Graph refused: no meeting to record
        logger.warning(f"[ForwardIntake] intake={row.id}: meeting details unavailable: {exc}")
        return None
    if not found or not found.get("start") or not found.get("end"):
        return None
    link = TEAMS_LINK_PATTERN.search(body or "")
    organizer = ours.get(row.from_address) or forwarder
    return {"start": found["start"], "end": found["end"], "location": found.get("location"),
            "link": link.group(0) if link else None, "organizer_id": organizer.UserID,
            "attendee_ids": [u.UserID for u in ours.values() if u.UserID != organizer.UserID]}


def _record_meeting(db: Session, row, candidate: Candidate) -> Optional[int]:
    """The meeting in the email becomes the candidate's Scheduled interview (once)."""
    from app.services.interview_scheduling_service import after_commit_outlook_meeting, record_outlook_meeting

    meeting = (row.extracted or {}).get("meeting")
    if not meeting:
        return None
    organizer = db.query(Users).filter(Users.UserID == meeting["organizer_id"]).first()
    if organizer is None:
        return None
    parse = lambda value: datetime.fromisoformat(value[:19])  # noqa: E731  Graph: UTC, 7 decimals
    interview, created = record_outlook_meeting(
        db, candidate, organizer, meeting.get("attendee_ids") or [], start=parse(meeting["start"]),
        end=parse(meeting["end"]), meeting_link=meeting.get("link"),
        outlook_ref=f"mail:{row.internet_message_id or row.graph_message_id}")
    db.commit()
    if created:
        after_commit_outlook_meeting(db, interview)
        db.commit()
        logger.info(f"[ForwardIntake] intake={row.id}: meeting recorded as interview {interview.id}")
    return interview.id


def _certification_alert(db: Session, row, forwarder: Users, mailbox) -> Dict:
    """A certification-expiry alert: each row on its employee's certificates, with a renewal task."""
    from app.services.thunder_mail import certification_alert_service as cert_alert

    rows = cert_alert.parse_alert(mailbox.get_message_html(row.graph_message_id))
    if not rows:
        return _needs_review(db, row, forwarder, "This looks like a certification-expiry alert, but no rows "
                             "could be read from its table.")
    result = cert_alert.record_alert(db, rows, tenant_id=row.tenant_id, forwarder=forwarder,
                                     received=row.received_at)
    row.kind, row.status, row.processed_at = "CERT_ALERT", "PROCESSED", datetime.utcnow()
    db.commit()
    return {"status": "processed", "intake_id": row.id, **result}


def _outreach_to_a_new_person(db: Session, row, reading: ForwardReading) -> bool:
    """The one outside person is nobody we already know as a client contact or an employee (an existing
    candidate is handled as an update by the filing that follows)."""
    from app.models.employee import Employee
    from app.services.client_email_log_service import match_clients

    address = (reading.candidate or {}).get("email") or reading.original_sender_email
    if not address or _existing_candidate(db, row, reading) is not None or match_clients(db, [address]):
        return False
    return db.query(Employee.id).filter(Employee.tenant_id == row.tenant_id, or_(
        func.lower(Employee.email) == address, func.lower(Employee.personal_email) == address)).first() is None


def _known_address(db: Session, row, reading: ForwardReading) -> bool:
    """An address in the email belongs to a candidate or client we know."""
    from app.services.client_email_log_service import match_clients

    addresses = [e for e in [reading.original_sender_email] + reading.emails if e]
    return _existing_candidate(db, row, reading) is not None or bool(match_clients(db, addresses))


def _file_by_address(db: Session, row, forwarder: Users, reading: ForwardReading, mailbox) -> Dict:
    """An email the reading could not name (no model, or a model unsure) is still about someone we
    know when one of its addresses is ours: a candidate's (their profile), an employee's (their
    record) or a client contact's / the client's domain (the client's History). Only an email that
    matches nobody becomes a task (CEO 2026-11-02: the system has to process these emails itself)."""
    from app.models.employee import Employee
    from app.services.client_email_log_service import log_forwarded_email, match_clients

    if _existing_candidate(db, row, reading) is not None:
        reading.kind = row.kind = "CANDIDATE_UPDATE"
        return _candidate_email(db, row, forwarder, reading, mailbox)
    addresses = [e for e in [reading.original_sender_email] + reading.emails if e]
    if addresses and db.query(Employee.id).filter(Employee.tenant_id == row.tenant_id, or_(
            func.lower(Employee.email).in_(addresses), func.lower(Employee.personal_email).in_(addresses))).first():
        reading.kind = row.kind = "EMPLOYEE_NOTE"
        reading.employee_email = reading.employee_email or addresses[0]
        return _employee_email(db, row, forwarder, reading)
    clients = match_clients(db, addresses)
    if clients:
        for client in clients:
            log_forwarded_email(db, client, row, forwarder, reading.original_sender_email, reading.summary)
        row.kind, row.status, row.processed_at = "CLIENT_EMAIL", "PROCESSED", datetime.utcnow()
        db.commit()
        logger.info(f"[ForwardIntake] intake={row.id} processed: logged on client(s) {[c.id for c in clients]}")
        return {"status": "processed", "intake_id": row.id, "client_ids": [c.id for c in clients]}
    # about nobody we know and no recognisable request (a newsletter, a notice): set aside, not a task for anyone;
    # recheck_set_aside() files it later if one of its addresses becomes someone we know
    row.status, row.review_reason, row.processed_at = "IGNORED", SET_ASIDE_REASON, datetime.utcnow()
    db.commit()
    logger.info(f"[ForwardIntake] intake={row.id} about nobody we know: set aside")
    return {"status": "ignored", "intake_id": row.id, "reason": row.review_reason}


def _addresses_in(extracted: Optional[Dict]) -> List[str]:
    extracted = extracted or {}
    found = [(extracted.get("candidate") or {}).get("email"), extracted.get("original_sender_email"),
             *(extracted.get("emails") or [])]
    return list(dict.fromkeys(e.strip().lower() for e in found if e and "@" in e))


def _someone_we_know(db: Session, tenant_id: Optional[int], addresses: List[str]) -> bool:
    """A candidate, an employee or a client contact of this tenant has one of these addresses."""
    from app.models.employee import Employee
    from app.services.candidate_service import find_duplicate_candidate
    from app.services.client_email_log_service import match_clients

    for address in addresses:
        hit = find_duplicate_candidate(db, email=address)[0]
        if hit is not None and hit.tenant_id == tenant_id:
            return True
    if db.query(Employee.id).filter(Employee.tenant_id == tenant_id, or_(
            func.lower(Employee.email).in_(addresses), func.lower(Employee.personal_email).in_(addresses))).first():
        return True
    return bool(match_clients(db, addresses))


def recheck_set_aside(db: Session, now: Optional[datetime] = None) -> Dict:
    """Emails set aside in the last RECHECK_WINDOW whose addresses now belong to someone we know go back
    through the normal filing (a note on the candidate, the employee or the client), each at most once:
    the queue key is the email's own, so a second run never files it twice. Run every mail sync."""
    now = now or datetime.utcnow()
    rows = db.query(MailboxIntakeMessage).filter(
        MailboxIntakeMessage.status == "IGNORED", MailboxIntakeMessage.review_reason == SET_ASIDE_REASON,
        func.coalesce(MailboxIntakeMessage.received_at, MailboxIntakeMessage.created_at) >= now - RECHECK_WINDOW).all()
    refiled = []
    for row in rows:
        addresses = _addresses_in(row.extracted)
        if addresses and _someone_we_know(db, row.tenant_id, addresses) \
                and queue_forward(row.id, row.tenant_id, stage=RECHECK_STAGE):
            row.status, row.review_reason = "RECEIVED", None  # the filing that follows marks it done
            refiled.append(row.id)
    db.commit()
    for intake_id in refiled:
        logger.info(f"[ForwardIntake] intake={intake_id} set aside earlier, now about someone we know: filing it")
    return {"set_aside_checked": len(rows), "refiled": len(refiled)}


def _extracted(reading: ForwardReading) -> Dict:
    resume = reading.resume
    return {
        "summary": reading.summary, "forwarder_note": reading.forwarder_note,
        "original_sender_name": reading.original_sender_name,
        "original_sender_email": reading.original_sender_email,
        "candidate": reading.candidate, "job_reference": reading.job_reference,
        "employee_email": reading.employee_email, "emails": reading.emails, "phones": reading.phones,
        "resume": {"attachment_id": resume.attachment_id, "name": resume.name, "size": resume.size,
                   "text": resume.text} if resume else None,
        "unreadable_attachments": reading.unreadable_attachments,
        "outreach": reading.outreach,
    }


def _allowed(db: Session, user: Users, permission: str) -> bool:
    from app.core.authority import has_permission

    return has_permission(db, user, permission)


def _existing_candidate(db: Session, row: MailboxIntakeMessage, reading: ForwardReading) -> Optional[Candidate]:
    from app.services.candidate_merge_service import resolve_merged
    from app.services.candidate_service import find_duplicate_candidate

    details = reading.candidate
    emails = [e for e in [details.get("email")] + reading.emails if e]
    phones = [p for p in [details.get("phone")] + reading.phones if p]
    for email in dict.fromkeys(emails):
        hit, _ = find_duplicate_candidate(db, email=email)
        if hit is not None and hit.tenant_id == row.tenant_id:
            return resolve_merged(db, hit)
    for phone in dict.fromkeys(phones):
        hit, _ = find_duplicate_candidate(db, mobile=phone)
        if hit is not None and hit.tenant_id == row.tenant_id:
            return hit
    return None


def _is_our_own_address(address: Optional[str], company_domains) -> bool:
    from app.core.email_policy import is_non_person_email
    return bool(address) and (address.rsplit("@", 1)[-1].lower() in company_domains or is_non_person_email(address))


def _company_domains(db: Session, tenant_id) -> set:
    """The domains our own people's logins are on: nobody at one of them is a candidate."""
    rows = db.query(Users.UserEmail).filter(Users.tenant_id == tenant_id, Users.terminated_at.is_(None)).all()
    return {r[0].rsplit("@", 1)[-1].lower() for r in rows if r[0] and "@" in r[0]}


def _candidate_email(db: Session, row, forwarder: Users, reading: ForwardReading, mailbox) -> Dict:
    from app.services.candidate_email_guard import client_reason, refuses_test_data, test_data_reason

    details = reading.candidate or {}
    refused = refuses_test_data() and test_data_reason(details.get("email"), details.get("first_name"), details.get("last_name"))
    if refused:
        row.status, row.review_reason, row.processed_at = "IGNORED", f"Test data: {refused}"[:500], datetime.utcnow()
        db.commit()
        logger.info(f"[ForwardIntake] intake={row.id} is test data: set aside")
        return {"status": "ignored", "intake_id": row.id, "reason": refused}
    if client_reason(db, details.get("email"), row.tenant_id) and _existing_candidate(db, row, reading) is None:
        reading.kind = row.kind = "OTHER"
        return _file_by_address(db, row, forwarder, reading, mailbox)  # filed on the client
    if _is_our_own_address((reading.candidate or {}).get("email"), _company_domains(db, row.tenant_id)):
        # an internal meeting or a mailing list (employees@...): nobody to recruit, and nothing for anyone to do
        row.status, row.review_reason, row.processed_at = "IGNORED", "Internal address: not a candidate", datetime.utcnow()
        db.commit()
        logger.info(f"[ForwardIntake] intake={row.id} is internal: set aside")
        return {"status": "ignored", "intake_id": row.id, "reason": "internal address"}
    existing = _existing_candidate(db, row, reading)
    if existing is not None:
        if not _allowed(db, forwarder, "candidates.edit"):
            return _needs_review(db, row, forwarder, "Your role cannot edit candidates, so this email about "
                                 f"{_name(existing)} was not added to their profile.", candidate_id=existing.candidateID)
        row.kind, row.candidate_id, row.status = "CANDIDATE_UPDATE", existing.candidateID, "CANDIDATE_QUEUED"
        db.commit()
        return _attach_to_candidate(db, row, forwarder, mailbox)
    if reading.kind == "CANDIDATE_UPDATE":
        return _needs_review(db, row, forwarder, "No candidate in the system matches the email addresses "
                             "or phone numbers in this email.")

    details = reading.candidate
    missing = [label for key, label in (("email", "email address"), ("first_name", "first name"),
                                        ("last_name", "last name")) if not details.get(key)]
    if missing:
        return _needs_review(db, row, forwarder, f"The candidate's {', '.join(missing)} could not be found "
                             "in the email or resume, so no candidate was created.")
    if not _allowed(db, forwarder, "candidates.create"):
        return _needs_review(db, row, forwarder, "Your role cannot create candidates, so no candidate was created.")

    from app.services.candidate_creation_wrapper import queue_candidate_creation

    years = details.get("total_experience_years")
    result = queue_candidate_creation(
        db=db, email=details["email"], first_name=details["first_name"], last_name=details["last_name"],
        tenant_id=row.tenant_id, source=CANDIDATE_SOURCE, mobile=details.get("phone"),
        created_by_user_id=forwarder.UserID, created_by_name=forwarder.UserName or forwarder.UserEmail,
        candidate_job_title=details.get("current_title"),
        candidate_current_location=details.get("current_location"),
        candidate_skills=details.get("skills") or None,
        candidate_experience=f"{years:g}" if isinstance(years, (int, float)) else None,
        mailbox_intake_id=row.id,
    )
    row.status, row.creation_message_id = "CANDIDATE_QUEUED", result["message_id"]
    db.commit()
    queue_forward(row.id, row.tenant_id, stage="attach", delay_seconds=ATTACH_DELAY_SECONDS)
    logger.info(f"[ForwardIntake] intake={row.id} queued candidate creation {result['message_id']}")
    return {"status": "candidate_queued", "intake_id": row.id, "creation_message_id": result["message_id"]}


def _attach_to_candidate(db: Session, row, forwarder: Users, mailbox) -> Dict:
    if row.candidate_id is None:
        from app.models.channel_queue import ChannelQueueItem
        from app.services.message_queue_service import IN_FLIGHT_STATUSES

        creation = db.query(ChannelQueueItem).filter(ChannelQueueItem.id == row.creation_message_id).first()
        if creation is not None and creation.status in IN_FLIGHT_STATUSES + ("RETRY",):
            raise DeliveryDeferred(f"Waiting for candidate creation {row.creation_message_id}",
                                   retry_at=datetime.utcnow() + CREATION_WAIT)
        # The queue folds an identical in-flight request (same email, same source) into one
        # message that does not carry this intake: the candidate it created is found by email
        email = ((row.extracted or {}).get("candidate") or {}).get("email")
        created = db.query(Candidate).filter(func.lower(Candidate.candidateEmail) == email,
                                             Candidate.tenant_id == row.tenant_id).first() \
            if email and creation is not None and creation.status == "COMPLETED" else None
        if created is None:
            reason = (creation.error if creation is not None else None) or "the creation message is missing"
            return _needs_review(db, row, forwarder, f"Creating the candidate failed: {reason}")
        row.candidate_id = created.candidateID

    candidate = db.query(Candidate).filter(Candidate.candidateID == row.candidate_id).first()
    if candidate is None:
        raise ValueError(f"Candidate {row.candidate_id} of intake {row.id} not found")
    extracted = row.extracted or {}
    resume = extracted.get("resume")

    if row.note_id is None:
        if row.kind == "CANDIDATE_UPDATE":
            _fill_blanks(candidate, extracted.get("candidate") or {})
        if resume and resume.get("text"):
            parsed = resume_intake.save_parsed_resume(
                db, candidate, resume["text"], (extracted.get("candidate") or {}).get("total_experience_years"))
            resume_intake.fill_empty_sections(db, candidate, parsed)
        row.note_id = _candidate_note(db, row, forwarder, candidate, extracted)
        db.commit()

    if resume and row.document_id is None:
        problem = _attach_resume(db, row, forwarder, candidate, resume, mailbox)
        if problem:
            return _needs_review(db, row, forwarder, problem, candidate_id=candidate.candidateID)

    interview_id = _record_meeting(db, row, candidate)
    row.status, row.processed_at = "PROCESSED", datetime.utcnow()
    db.commit()
    logger.info(f"[ForwardIntake] intake={row.id} processed: candidate={candidate.candidateID} interview={interview_id} "
                f"note={row.note_id} resume_document={row.document_id}")
    return {"status": "processed", "intake_id": row.id, "candidate_id": candidate.candidateID,
            "note_id": row.note_id, "document_id": row.document_id}


def _fill_blanks(candidate: Candidate, details: Dict) -> None:
    """An existing candidate keeps what recruiters entered; only empty fields are filled."""
    for column, key in (("candidateMobile", "phone"), ("candidateJobTitle", "current_title"),
                        ("candidateCurrentLocation", "current_location")):
        if not getattr(candidate, column) and details.get(key):
            setattr(candidate, column, details[key])
    if not candidate.candidateSkills and details.get("skills"):
        candidate.candidateSkills = ", ".join(details["skills"])


def _note_text(row, forwarder: Users, extracted: Dict) -> str:
    when = f" on {row.received_at.strftime('%Y-%m-%d %H:%M UTC')}" if row.received_at else ""
    sender = forwarder.UserName or forwarder.UserEmail
    if extracted.get("outreach"):  # an email we sent them, HRMS copied: not a forward
        lines = [f"Email from {sender} to {extracted.get('original_sender_email') or 'them'}, HRMS copied{when}: "
                 f"\"{row.subject or '(no subject)'}\""]
        if extracted.get("forwarder_note"):
            lines.append(f"Message: {extracted['forwarder_note']}")
    else:
        lines = [f"Forwarded by {sender} to the HRMS mailbox{when}: \"{row.subject or '(no subject)'}\""]
        if extracted.get("forwarder_note"):
            lines.append(f"Their note: {extracted['forwarder_note']}")
    if extracted.get("original_sender_email") and not extracted.get("outreach"):
        lines.append(f"Original sender: {extracted.get('original_sender_name') or ''} "
                     f"<{extracted['original_sender_email']}>".replace("  ", " "))
    if extracted.get("summary"):
        lines.append(f"Summary: {extracted['summary']}")
    if extracted.get("resume"):
        lines.append(f"Resume: {extracted['resume']['name']}")
    for problem in extracted.get("unreadable_attachments") or []:
        lines.append(f"Not read: {problem}")
    return "\n".join(lines)[:MAX_NOTE_CHARS]


def _candidate_note(db: Session, row, forwarder: Users, candidate: Candidate, extracted: Dict) -> int:
    from app.models.internal_note import InternalNote
    from app.services.activity_timeline_service import write_timeline_entry

    note = InternalNote(candidate_id=candidate.candidateID, content=_note_text(row, forwarder, extracted),
                        category=NOTE_CATEGORY, created_by_id=forwarder.UserID,
                        created_by_name=forwarder.UserName or forwarder.UserEmail)
    db.add(note)
    write_timeline_entry(db, entity_type="candidate", entity_id=candidate.candidateID, action="email_forwarded",
                         tenant_id=candidate.tenant_id, actor_id=forwarder.UserID, actor_type="USER",
                         description=f"Email forwarded to the HRMS mailbox: {row.subject or '(no subject)'}")
    db.flush()
    return note.id


def _attach_resume(db: Session, row, forwarder: Users, candidate: Candidate, resume: Dict, mailbox) -> Optional[str]:
    """Upload the resume like the HR resume upload does (SharePoint + candidate_documents). Returns
    why it could not be attached when storage is not set up; raises RuntimeError (retried) when
    Graph or SharePoint fails."""
    if mailbox is None:
        from app.services.thunder_mail.graph_mailbox import GraphMailbox
        mailbox = GraphMailbox(row.mailbox)
    content = base64.b64decode(mailbox.get_attachment(row.graph_message_id, resume["attachment_id"])["contentBytes"])
    document = resume_intake.store_resume_document(db, candidate, resume["name"], content, forwarder.UserID,
                                                   forwarder.UserID, forwarder.UserName)
    if document is None:
        return (f"The resume {resume['name']} could not be attached: document storage (SharePoint) is not "
                "configured. Download it from the email and upload it on the candidate's Documents tab.")
    row.document_id = document.id
    db.commit()
    return None


def _timeline_note(db: Session, row, forwarder: Users, entity_type: str, entity_id: str) -> Dict:
    from app.services.activity_timeline_service import write_timeline_entry

    entry = write_timeline_entry(db, entity_type=entity_type, entity_id=entity_id, action="email_forwarded",
                                 tenant_id=row.tenant_id, actor_id=forwarder.UserID, actor_type="USER",
                                 description=_note_text(row, forwarder, row.extracted or {}))
    db.flush()
    row.note_id, row.status, row.processed_at = entry.id, "PROCESSED", datetime.utcnow()
    db.commit()
    logger.info(f"[ForwardIntake] intake={row.id} processed: note on {entity_type} {entity_id}")
    return {"status": "processed", "intake_id": row.id, entity_type + "_id": entity_id, "note_id": entry.id}


def _job_email(db: Session, row, forwarder: Users, reading: ForwardReading, mailbox=None) -> Dict:
    from app.core import data_scope
    from app.models.user import Jobs

    reference = (reading.job_reference or "").strip()
    jobs = db.query(Jobs).filter(Jobs.tenant_id == row.tenant_id, Jobs.is_deleted.is_(False))
    matches = jobs.filter(or_(Jobs.jobID == reference, func.lower(Jobs.jobTitle) == reference.lower())).all() \
        if reference else []
    if len(matches) != 1 and mailbox is not None and _known_address(db, row, reading):
        # job words in a thread with someone we know (a candidate replying about a role): file it there
        return _file_by_address(db, row, forwarder, reading, mailbox)
    if len(matches) != 1:
        return _needs_review(db, row, forwarder, "This looks like a job requirement, but it matches "
                             f"{'no' if not matches else len(matches)} existing job"
                             f"{'s' if len(matches) > 1 else ''}"
                             f"{' (' + reference + ')' if reference else ''}. Create the job or add it to the right one.")
    job = matches[0]
    row.job_id = job.jobID
    if not (_allowed(db, forwarder, "activity-feed.create") and data_scope.can_see_bu(db, forwarder, job.business_unit_id)):
        return _needs_review(db, row, forwarder, f"Your role cannot add notes to the job {job.jobTitle}.")
    return _timeline_note(db, row, forwarder, "job", job.jobID)


def _employee_email(db: Session, row, forwarder: Users, reading: ForwardReading, mailbox=None) -> Dict:
    from app.core import data_scope
    from app.models.employee import Employee

    emails = [e for e in [reading.employee_email, reading.original_sender_email] + reading.emails if e]
    employee = None
    for email in dict.fromkeys(emails):
        employee = db.query(Employee).filter(Employee.tenant_id == row.tenant_id, or_(
            func.lower(Employee.email) == email, func.lower(Employee.personal_email) == email)).first()
        if employee is not None:
            break
    if employee is None and mailbox is not None and _known_address(db, row, reading):
        return _file_by_address(db, row, forwarder, reading, mailbox)
    if employee is None:
        return _needs_review(db, row, forwarder, "This email is about an employee, but no employee in the "
                             "system matches the email addresses in it.")
    row.employee_id = employee.id
    if not (_allowed(db, forwarder, "activity-feed.create") and data_scope.can_see_bu(db, forwarder, employee.bu_id)):
        return _needs_review(db, row, forwarder, f"Your role cannot add notes to {employee.first_name} "
                             f"{employee.last_name}'s record.")
    return _timeline_note(db, row, forwarder, "employee", employee.id)


def _name(candidate: Candidate) -> str:
    return " ".join(filter(None, [candidate.candidateFirstName, candidate.candidateLastName])) or candidate.candidateID


def _needs_review(db: Session, row, forwarder: Users, reason: str, candidate_id: Optional[str] = None) -> Dict:
    """One task for the person who forwarded the email (they know what it was for). An email read
    straight from someone's own Outlook is their own mail: set aside quietly, never a task."""
    from app.services.task_service import create_task

    if row.direct:
        row.status, row.review_reason, row.processed_at = "IGNORED", reason, datetime.utcnow()
        if candidate_id:
            row.candidate_id = candidate_id
        db.commit()
        logger.info(f"[ForwardIntake] intake={row.id} (own mailbox) set aside: {reason}")
        return {"status": "ignored", "intake_id": row.id, "reason": reason}

    extracted = row.extracted or {}
    details = extracted.get("candidate") or {}
    description = "\n".join(filter(None, [
        reason,
        f"Email: \"{row.subject or '(no subject)'}\", forwarded"
        f"{' on ' + row.received_at.strftime('%Y-%m-%d %H:%M UTC') if row.received_at else ''} "
        f"to {row.mailbox} (it is still in that mailbox).",
        f"Read as: {row.kind or 'unknown'}" + (f" - {extracted['summary']}" if extracted.get("summary") else ""),
        f"Original sender: {extracted['original_sender_email']}" if extracted.get("original_sender_email") else None,
        "Details found: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in details.items()
                                       if v and k in ("first_name", "last_name", "email", "phone"))
        if any(details.get(k) for k in ("first_name", "last_name", "email", "phone")) else None,
        f"Resume attached to the email: {extracted['resume']['name']}" if extracted.get("resume") else None,
    ]))
    task = create_task(db, title=f"Forwarded email needs you: {row.subject or '(no subject)'}"[:300],
                       description=description, priority="MEDIUM", tenant_id=row.tenant_id,
                       assigned_to_user_id=forwarder.UserID, created_by_user_id=forwarder.UserID,
                       due_date=datetime.utcnow(), category="MAILBOX_INTAKE", candidate_id=candidate_id,
                       link=f"/candidates/{candidate_id}" if candidate_id else None)
    if candidate_id:
        row.candidate_id = candidate_id
    row.task_id, row.review_reason = task.id, reason
    row.status, row.processed_at = "NEEDS_REVIEW", datetime.utcnow()
    db.commit()
    logger.info(f"[ForwardIntake] intake={row.id} needs review (task {task.id}): {reason}")
    return {"status": "needs_review", "intake_id": row.id, "task_id": task.id, "reason": reason}
