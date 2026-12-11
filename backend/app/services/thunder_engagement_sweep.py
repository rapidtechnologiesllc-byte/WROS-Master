"""Thunder first engagement: every candidate is reached unless a person turned Thunder off for them or they asked
not to be contacted (CEO 2026-12-10, #666: "if the candidate is not manually turned off it has to reach out and update
history"). Each switch on or off is on the candidate's history (candidate_contact_policy.set_thunder).

Runs as the thunder_engagement_sweep scheduled job every 30 minutes. Each run queues engage_candidate_with_thunder
(ThunderEngagementHandler: email cadence first, WhatsApp when configured) for candidates who are contactable
(candidate_contact_policy.is_contactable: real email, Thunder on, not archived, outside a post-rejection no-contact
period), are not employees or closed, and have no cadence yet, and writes "Thunder started reaching out" on each one's
history. Never a bulk send: at most THUNDER_FIRST_TOUCH_PER_DAY a day, spread over the runs (the domain's reputation).

Imported candidates: until 2026-12-10 the bulk import created everyone with Thunder off (35,706 never contacted). An
imported candidate whose Thunder is off and whose history shows no switch at all was never turned off by anyone, so
the sweep switches Thunder on for them (on their history) when they are next in line.

Idempotent: the queue task id is deterministic per candidate and attempt. A candidate whose engagement message ended
FAILED is queued again with the next attempt number, never while an engagement for them is still in flight.
Kill switches: THUNDER_ENGAGEMENT_ENABLED and the global queue pause.
"""
import logging
from datetime import datetime, timedelta
from typing import Dict

from sqlalchemy.orm import Session

from app.models.candidate import Candidate

logger = logging.getLogger(__name__)

ENGAGE_TASK = "engage_candidate_with_thunder"
MAX_ENGAGE_ATTEMPTS = 3  # each attempt already retries inside the queue; past this a person looks


def engage_task_id(candidate_id: str, attempt: int = 1) -> str:
    return f"thunder-engage-{candidate_id}" + (f"-{attempt}" if attempt > 1 else "")


def _next_attempt(db: Session, candidate_id: str):
    """The attempt number to queue, or None while an engagement for the candidate is in flight or
    MAX_ENGAGE_ATTEMPTS have failed (each is FAILED on the Message Queue screen with its error)."""
    from app.models.channel_queue import ChannelQueueItem
    from app.services.message_queue_service import IN_FLIGHT_STATUSES

    earlier = db.query(ChannelQueueItem.id, ChannelQueueItem.status).filter(
        ChannelQueueItem.type == ENGAGE_TASK,
        ChannelQueueItem.payload["candidate_id"].as_string() == candidate_id).all()
    if any(status in IN_FLIGHT_STATUSES + ("RETRY",) for _, status in earlier):
        return None
    if len(earlier) >= MAX_ENGAGE_ATTEMPTS:
        logger.error(f"[ThunderSweep] {candidate_id}: {len(earlier)} engagement attempts failed; not queued again")
        return None
    return len(earlier) + 1


IMPORT_SOURCE = "bulk_import"
CLOSED_STATUSES = ("archived", "inactive", "hired", "rejected", "blacklisted", "do not contact", "converted")


def backlog_guard(db: Session, now: datetime) -> None:
    """Nothing to expire: the sweep queues only THUNDER_FIRST_TOUCH_PER_DAY a day, so enabling it can never send a
    backlog in bulk."""
    from app.core.config import settings
    logger.info(f"[ThunderSweep] first run: at most {settings.THUNDER_FIRST_TOUCH_PER_DAY} first emails a day")


def per_run_limit(db: Session, now: datetime) -> int:
    """First emails this run may queue: the day's allowance spread over the runs, never more than is left today."""
    import math

    from app.core.config import settings
    from app.core.scheduled_jobs import SWEEP_INTERVAL
    from app.models.channel_queue import ChannelQueueItem

    per_day = settings.THUNDER_FIRST_TOUCH_PER_DAY
    runs_a_day = max(1, int(timedelta(days=1) / SWEEP_INTERVAL))
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    queued_today = db.query(ChannelQueueItem.id).filter(
        ChannelQueueItem.type == ENGAGE_TASK, ChannelQueueItem.created_at >= today).count()
    return max(0, min(settings.THUNDER_ENGAGEMENT_BATCH, math.ceil(per_day / runs_a_day), per_day - queued_today))


def _never_switched(db: Session, candidate_id: str) -> bool:
    from app.models.candidate_history import CandidateHistory
    from app.services.candidate_contact_policy import THUNDER_EVENT

    return db.query(CandidateHistory.id).filter(CandidateHistory.candidateID == candidate_id,
                                                CandidateHistory.event_type == THUNDER_EVENT).first() is None


def _employee_or_closed(db: Session, candidate_id: str) -> str:
    from app.models.candidate import CandidateStatus
    from app.models.employee import Employee

    if db.query(Employee.id).filter(Employee.candidate_id == candidate_id, Employee.status != "EXITED").first():
        return "already an employee"
    status = db.query(CandidateStatus.status).filter(CandidateStatus.candidateID == candidate_id).scalar()
    if (status or "").strip().lower() in CLOSED_STATUSES:
        return f"closed ({status})"
    return ""


def _ready(db: Session, candidate: Candidate):
    """(ok, reason). An imported candidate nobody ever switched off is switched on here, on their history."""
    from app.services.candidate_contact_policy import is_contactable, set_thunder

    closed = _employee_or_closed(db, candidate.candidateID)
    if closed:
        return False, closed
    if candidate.thunder_enabled:
        return is_contactable(db, candidate)
    candidate.thunder_enabled = True  # would they be contactable with Thunder on?
    ok, reason = is_contactable(db, candidate)
    candidate.thunder_enabled = False
    if ok:
        set_thunder(db, candidate, True, "imported candidate; nobody turned Thunder off")
    return ok, reason


def run_sweep(db: Session, now: datetime = None) -> Dict:
    from app.core.config import settings
    from app.models.candidate_history import CandidateHistory
    from app.services.candidate_contact_policy import THUNDER_EVENT
    from app.services.thunder_mail.cadence_service import enqueue_once
    from app.services.thunder_pause_service import is_thunder_paused

    if not settings.THUNDER_ENGAGEMENT_ENABLED:
        return {"status": "disabled"}
    if is_thunder_paused(db):
        return {"status": "paused"}
    now = now or datetime.utcnow()
    limit = per_run_limit(db, now)
    queued = skipped = considered = 0
    after = None
    # Walks every not-yet-engaged candidate, oldest first, until `limit` are queued (until 2026-11-10 it looked at
    # the oldest batch only, so once that many could not be engaged nobody newer was ever reached).
    while queued < limit:
        page = _not_engaged(db, after).limit(settings.THUNDER_ENGAGEMENT_BATCH).all()
        if not page:
            break
        after = (page[-1].candidateCreatedAt, page[-1].candidateID)
        for candidate in page:
            if queued >= limit:
                break
            if not candidate.thunder_enabled and not _never_switched(db, candidate.candidateID):
                continue  # switched off by a person, the candidate or the system: stays off
            considered += 1
            ok, reason = _ready(db, candidate)
            if not ok:
                from app.services.thunder_mail import held_notes
                held_notes.note(db, candidate.candidateID, f"not contacted: {reason}")
                skipped += 1
                continue
            attempt = _next_attempt(db, candidate.candidateID)
            if attempt is None:
                continue
            if enqueue_once(ENGAGE_TASK, engage_task_id(candidate.candidateID, attempt),
                            {"candidate_id": candidate.candidateID, "trigger": "engagement_sweep",
                             "tenant_id": candidate.tenant_id}, candidate.tenant_id):
                db.add(CandidateHistory(
                    candidateID=candidate.candidateID, event_type=THUNDER_EVENT, performed_by_name="Thunder",
                    note="Thunder started reaching out: first email queued. It goes out inside the candidate's "
                         "send window and the daily sending limit."))
                queued += 1
    logger.info(f"[ThunderSweep] queued {queued} of {limit} allowed, skipped {skipped} (of {considered} not yet engaged)")
    return {"status": "ok", "queued": queued, "allowed": limit, "skipped": skipped, "considered": considered}


def _not_engaged(db: Session, after):
    """Candidates with a real email and no cadence yet, oldest first, whose Thunder is on or who were imported with
    it off; `after` = (created at, id) of the last one already looked at."""
    from sqlalchemy import or_, tuple_

    from app.models.thunder_email import ThunderCadenceState
    from app.services.linkedin_pipeline_task_service import PLACEHOLDER_EMAIL_DOMAIN

    query = db.query(Candidate).filter(
        or_(Candidate.thunder_enabled.is_(True), Candidate.recruitment_source == IMPORT_SOURCE),
        Candidate.tenant_id.isnot(None), Candidate.candidateEmail.isnot(None), Candidate.candidateEmail != "",
        ~Candidate.candidateEmail.like(f"%@{PLACEHOLDER_EMAIL_DOMAIN}"),
        ~Candidate.candidateID.in_(db.query(ThunderCadenceState.candidate_id)))
    if after is not None:
        query = query.filter(tuple_(Candidate.candidateCreatedAt, Candidate.candidateID) > after)
    return query.order_by(Candidate.candidateCreatedAt, Candidate.candidateID)


def engage_now(db: Session, candidate: Candidate) -> bool:
    """Queue the first engagement for one candidate now (a real email was just added), with the
    same rules as the sweep: Thunder on, contactable, not yet in a cadence, no engagement in flight.
    Returns whether it was queued."""
    from app.core.config import settings
    from app.models.thunder_email import ThunderCadenceState
    from app.services.candidate_contact_policy import is_contactable
    from app.services.thunder_mail.cadence_service import enqueue_once
    from app.services.thunder_pause_service import is_thunder_paused

    if not settings.THUNDER_ENGAGEMENT_ENABLED or candidate.tenant_id is None or is_thunder_paused(db, candidate.tenant_id):
        return False
    if db.query(ThunderCadenceState.candidate_id).filter_by(candidate_id=candidate.candidateID).first():
        return False
    from app.services.thunder_mail import held_notes

    contactable, reason = is_contactable(db, candidate)
    if not contactable:
        held_notes.note(db, candidate.candidateID, f"not contacted: {reason}")
        return False
    attempt = _next_attempt(db, candidate.candidateID)
    if attempt is None:
        return False
    return enqueue_once(ENGAGE_TASK, engage_task_id(candidate.candidateID, attempt),
                        {"candidate_id": candidate.candidateID, "trigger": "email_added",
                         "tenant_id": candidate.tenant_id}, candidate.tenant_id)
