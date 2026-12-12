"""Thunder email cadence: what to send next, when, and how a reply changes the plan.

Silence never ends a cadence: after the 4 active touches a candidate moves to
monthly NURTURE indefinitely. Only an opt-out or a hostile reply stops it.
A candidate who replied while profile details are still missing gets a DETAILS reminder
every THUNDER_DETAILS_REMINDER_DAYS (each asks for what is still missing) until the profile
is complete or THUNDER_MAX_DETAILS_REMINDERS were sent; then monthly nurture.
"""
from app.core.tenant_context import sole_tenant_id
import html
import logging
import re
from datetime import datetime, time, timedelta
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.candidate import Candidate
from app.models.consent import ConsentRecord
from app.models.thunder_email import (
    ThunderCadenceState, ThunderEmailMessage, ThunderMonthlyHighlight, ThunderOutreachVariant,
)
from app.models.user import Jobs

logger = logging.getLogger(__name__)

SEND_TASK = "thunder_send_email"
INBOUND_TASK = "thunder_process_inbound_email"
# Silence after step N -> step N+1 after this many days; after step 4 -> NURTURE
MIN_FIRST_FOLLOWUP_DAYS = 7  # never sooner than a week after the first email, whatever the setting


def silence_delay_days() -> Dict[str, int]:
    """{sent step: days of silence before the next one} from settings.THUNDER_FOLLOWUP_DAYS."""
    raw = settings.THUNDER_FOLLOWUP_DAYS or ""
    try:
        days = [int(part) for part in raw.split(",") if part.strip()]
    except ValueError as exc:
        raise ValueError(f"THUNDER_FOLLOWUP_DAYS must be three whole numbers of days (e.g. 8,14,21), got {raw!r}") from exc
    if len(days) != 3 or any(d <= 0 for d in days):
        raise ValueError(f"THUNDER_FOLLOWUP_DAYS must be three positive numbers of days (e.g. 8,14,21), got {raw!r}")
    days[0] = max(days[0], MIN_FIRST_FOLLOWUP_DAYS)
    return {"1": days[0], "2": days[1], "3": days[2]}

NOT_NOW_PAUSE_DAYS = 90
AUTO_REPLY_PUSH_DAYS = 3
MAX_NURTURE_JOBS = 5
ACK_STEP_FOR_INTENT = {"INTERESTED": "ACK_INTERESTED", "QUESTION_COMP": "ACK_COMP", "QUESTION_ROLE": "ACK_ROLE"}
# Compensation asked but no salary on record: a holding reply (a person answers the pay question)
ACK_HOLD = "ACK_HOLD"
# Any other reply while profile details are still missing: thank them and ask for the rest
ACK_FIELDS = "ACK_FIELDS"
# Each further reply gets its own acknowledgement ("ACK_ROLE#2"...); never more than this many per
# kind in one cadence, so a candidate's mail loop cannot make Thunder answer forever
MAX_ACKS_PER_KIND = 5
# Reminder for the profile details still missing ("DETAILS-<n>")
DETAILS = "DETAILS"


DETAILS_FIRST = "DETAILS_FIRST"


def has_written(db: Session, candidate_id: str) -> bool:
    """Any email between us and the candidate yet (sent by us, or received from them)."""
    return db.query(ThunderEmailMessage.id).filter(
        ThunderEmailMessage.candidate_id == candidate_id,
        ((ThunderEmailMessage.direction == "OUT") & (ThunderEmailMessage.status == "SENT"))
        | (ThunderEmailMessage.direction == "IN"),
    ).first() is not None


def step_family(step: str) -> str:
    if step.startswith("NURTURE"):
        return "NURTURE"
    if step.startswith(DETAILS):
        return DETAILS
    return step.split("#", 1)[0] if step.startswith("ACK_") else step


def next_ack_step(db: Session, candidate_id: str, cadence_seq: int, ack: str) -> Optional[str]:
    """The step id for this acknowledgement: the kind itself the first time, then "<kind>#<n>";
    None once MAX_ACKS_PER_KIND were planned in this cadence. Counted on the inbound rows (each
    records the acknowledgement it was answered with), so replies that arrive before the first
    acknowledgement is sent still get their own."""
    used = db.query(ThunderEmailMessage.step).filter(
        ThunderEmailMessage.candidate_id == candidate_id, ThunderEmailMessage.cadence_seq == cadence_seq,
        ThunderEmailMessage.direction == "IN",
        (ThunderEmailMessage.step == ack) | ThunderEmailMessage.step.like(f"{ack}#%"),
    ).count()
    if used >= MAX_ACKS_PER_KIND:
        return None
    return ack if used == 0 else f"{ack}#{used + 1}"


def fields_request_html(fields: List[Dict[str, str]]) -> str:
    """The profile details still missing, as the paragraph an acknowledgement ends with."""
    if not fields:
        return ""
    items = "".join(f"<li>{html.escape(f['label'])}</li>" for f in fields)
    return f"<p>To move things forward, could you reply with these details?</p><ul>{items}</ul>"


def with_fields_request(template: str) -> str:
    """The template with a {fields_request} slot before the signature: approved copy written
    before the slot existed has none, and an empty request renders as nothing."""
    if "{fields_request}" in template:
        return template
    at = template.find("<p>Regards,")
    return template + "{fields_request}" if at < 0 else template[:at] + "{fields_request}" + template[at:]


def nurture_step(when: datetime) -> str:
    # Day-level key: two nurture touches can never collide on (candidate, seq, step)
    return f"NURTURE-{when:%Y%m%d}"


def details_step(number: int) -> str:
    """The nth reminder of the cadence: numbered, so no two reminders share a step."""
    return f"{DETAILS}-{number}"


def plan_after_engagement(db: Session, state: ThunderCadenceState, now: datetime,
                          missing_fields: Optional[List[Dict[str, str]]]) -> None:
    """After a reply or a details reminder: the next DETAILS reminder while details are missing
    and reminders remain, otherwise monthly nurture."""
    sent = db.query(ThunderEmailMessage.id).filter(
        ThunderEmailMessage.candidate_id == state.candidate_id, ThunderEmailMessage.cadence_seq == state.cadence_seq,
        ThunderEmailMessage.direction == "OUT", ThunderEmailMessage.status == "SENT",
        ThunderEmailMessage.step.like(f"{DETAILS}-%"),
    ).count()
    if missing_fields and sent < settings.THUNDER_MAX_DETAILS_REMINDERS:
        when = now + timedelta(days=settings.THUNDER_DETAILS_REMINDER_DAYS)
        state.next_step, state.next_action_at = details_step(sent + 1), when
    else:
        when = now + timedelta(days=settings.THUNDER_NURTURE_INTERVAL_DAYS)
        state.next_step, state.next_action_at = nurture_step(when), when


def send_task_id(candidate_id: str, cadence_seq: int, step: str) -> str:
    return f"thunder_send:{candidate_id}:{cadence_seq}:{step}"


def enqueue_once(task_name: str, task_id: str, data: Dict, tenant_id: Optional[int], delay_seconds: int = 0) -> bool:
    """Deterministic task_id is the queue's primary key, so this is idempotent."""
    from app.core.database import SessionLocal
    from app.models.channel_queue import ChannelQueueItem
    from app.services.message_queue_service import MessageQueueService

    check = SessionLocal()
    try:
        if check.query(ChannelQueueItem.id).filter(ChannelQueueItem.id == task_id).first():
            return False
    finally:
        check.close()
    try:
        MessageQueueService.enqueue(task_name=task_name, task_id=task_id, data=data,
                                    delay_seconds=delay_seconds, tenant_id=tenant_id)
        return True
    except RuntimeError as exc:
        check = SessionLocal()
        try:
            if check.query(ChannelQueueItem.id).filter(ChannelQueueItem.id == task_id).first():
                return False  # lost a race with another enqueuer: already queued
        finally:
            check.close()
        raise RuntimeError(f"Could not enqueue {task_id}: {exc}") from exc


def enqueue_send(state: ThunderCadenceState) -> bool:
    return enqueue_once(
        SEND_TASK, send_task_id(state.candidate_id, state.cadence_seq, state.next_step),
        {"candidate_id": state.candidate_id, "cadence_seq": state.cadence_seq,
         "step": state.next_step, "tenant_id": state.tenant_id},
        state.tenant_id,
    )


def start_cadence(db: Session, candidate: Candidate, *, job_id: Optional[str] = None,
                  now: Optional[datetime] = None) -> ThunderCadenceState:
    """Idempotent. Caller commits, then calls enqueue_send(state)."""
    now = now or datetime.utcnow()
    state = db.query(ThunderCadenceState).filter_by(candidate_id=candidate.candidateID).first()
    if state is not None:
        return state
    state = ThunderCadenceState(
        candidate_id=candidate.candidateID, tenant_id=candidate.tenant_id, job_id=job_id or candidate.job_id,
        cadence_seq=1, stage="ACTIVE", next_step="1", next_action_at=now, touches_sent=0,
    )
    db.add(state)
    return state


# ---- guardrails -----------------------------------------------------------------

def email_consent_revoked(db: Session, candidate_id: str) -> bool:
    latest = db.query(ConsentRecord).filter(
        ConsentRecord.subject_id == candidate_id, ConsentRecord.consent_type == "email_outreach",
    ).order_by(ConsentRecord.id.desc()).first()
    return latest is not None and not latest.consent_given


def next_send_slot(candidate: Candidate, now: datetime) -> Optional[datetime]:
    """None if `now` is inside the candidate-local weekday send window,
    otherwise the next window opening (naive UTC)."""
    start_hour, end_hour = (int(h) for h in settings.THUNDER_SEND_WINDOW.split("-"))
    try:
        from app.services.candidate_timezone import send_zone

        tz = ZoneInfo(send_zone(candidate))  # #734: an unknown zone is timed by the phone's country, not by IST
    except ZoneInfoNotFoundError:
        tz = ZoneInfo("Asia/Kolkata")
    local = now.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    if local.weekday() < 5 and start_hour <= local.hour < end_hour:
        return None
    day = local.date() if local.hour < start_hour else local.date() + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    opening = datetime.combine(day, time(start_hour), tzinfo=tz)
    return opening.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


def send_cap_retry_at(db: Session, now: datetime) -> Optional[datetime]:
    sent_since = lambda delta: db.query(ThunderEmailMessage).filter(  # noqa: E731
        ThunderEmailMessage.direction == "OUT", ThunderEmailMessage.status == "SENT",
        ThunderEmailMessage.mailbox == settings.THUNDER_MAILBOX, ThunderEmailMessage.sent_at >= now - delta,
    ).count()
    if sent_since(timedelta(days=1)) >= settings.THUNDER_MAX_SENDS_PER_DAY:
        return now + timedelta(hours=6)
    if sent_since(timedelta(hours=1)) >= settings.THUNDER_MAX_SENDS_PER_HOUR:
        return now + timedelta(minutes=20)
    return None


# ---- content -------------------------------------------------------------------

class _SafeFields(dict):
    def __missing__(self, key):
        return ""


def _tokens(text: Optional[str]) -> set:
    return {t for t in re.split(r"[^a-z0-9+#.]+", (text or "").lower()) if len(t) > 1}


# A job a candidate can be told about: published and not deleted (drafts, closed and deleted jobs are not)
OPEN_JOB_STATUSES = ("active", "public")


CLOSED_JOB_STATUSES = ("closed", "filled", "cancelled", "canceled", "inactive")
CLOSED_DEMAND_STATUSES = ("FILLED", "CANCELLED")


def job_is_closed(db: Session, job_id: str) -> bool:
    """Gone, deleted, filled or cancelled (an upcoming role that is not yet open is not closed)."""
    job = db.query(Jobs).filter(Jobs.jobID == job_id).first()
    return job is None or job.is_deleted is True or (job.jobStatus or "").lower() in CLOSED_JOB_STATUSES \
        or (job.demand_status or "").upper() in CLOSED_DEMAND_STATUSES


def matching_open_jobs(db: Session, candidate: Candidate, limit: int = MAX_NURTURE_JOBS) -> List[Jobs]:
    """The organisation's open jobs that share skills or title words with the candidate, best first."""
    from sqlalchemy import func, or_

    skills = _tokens(candidate.candidateSkills) | _tokens(candidate.candidateJobTitle)
    location = _tokens(candidate.candidateCurrentLocation)
    jobs = db.query(Jobs).filter(func.lower(Jobs.jobStatus).in_(OPEN_JOB_STATUSES), Jobs.is_deleted.isnot(True))
    if candidate.tenant_id is not None:  # never another organisation's roles
        jobs = jobs.filter(or_(Jobs.tenant_id == candidate.tenant_id, Jobs.tenant_id.is_(None)))
    scored = []
    from app.services.thunder_mail.first_contact import role_fits

    for job in jobs.order_by(Jobs.jobCreatedAt.desc()).limit(200):
        if not role_fits(candidate.candidateJobTitle, job.jobTitle):
            continue  # a Business Analyst is not offered an Architect role because both say Guidewire (#726)
        overlap = len(skills & (_tokens(job.jobSkills) | _tokens(job.jobTitle)))
        if overlap:
            scored.append((overlap + (1 if location & _tokens(job.jobLocation) else 0), job))
    scored.sort(key=lambda pair: -pair[0])
    return [job for _, job in scored[:limit]]


def nurture_content(db: Session, candidate: Candidate, when: datetime) -> Optional[Dict[str, str]]:
    """Real content only: matching open jobs + this month's approved highlight.
    None when there is nothing new, so no empty email is sent."""
    jobs = matching_open_jobs(db, candidate)
    highlight = db.query(ThunderMonthlyHighlight).filter_by(
        tenant_id=candidate.tenant_id if candidate.tenant_id is not None else sole_tenant_id(db), month=f"{when:%Y-%m}").first()
    if not jobs and highlight is None:
        return None
    items = "".join(
        f"<li>{html.escape(job.jobTitle)} &middot; {html.escape(job.jobLocation or '')}</li>" for job in jobs
    )
    return {
        "jobs_list": f"<ul>{items}</ul>" if items else "",
        "highlight": (f"<h3>{html.escape(highlight.title)}</h3>{highlight.body_html}" if highlight else ""),
    }


def _intelligence(db: Session, candidate: Candidate) -> Dict:
    from app.models.candidate_intelligence import CandidateIntelligenceProfile

    profile = db.query(CandidateIntelligenceProfile).filter_by(
        candidate_id=candidate.candidateID).order_by(CandidateIntelligenceProfile.id.desc()).first()
    return (profile.profile_json or {}) if profile else {}


def source_note(db: Session, candidate: Candidate) -> str:
    """Where we found an enriched candidate's address (GDPR Art. 14 / DPDP notice)."""
    source = ((_intelligence(db, candidate).get("contact_source") or {}).get("value") or "")
    site = source.split(":", 1)[-1] if source.startswith("personal_site:") else ""
    return f" We found your contact address on {html.escape(site)}." if site else ""


def personal_hook(db: Session, candidate: Candidate) -> str:
    """One specific, true sentence from enrichment evidence (escaped), or ''."""
    data = _intelligence(db, candidate)
    repos = ((data.get("open_source") or {}).get("value") or {}).get("top_repos") or []
    if repos and repos[0].get("name"):
        return f"I came across your work on {html.escape(repos[0]['name'])}. "
    headline = (data.get("headline") or {}).get("value")
    if headline:
        return f"Your experience as {html.escape(headline)} stood out. "
    title = (candidate.candidateJobTitle or "").strip()
    company = (getattr(candidate, "candidateCurrentCompany", None) or "").strip()
    if title:  # what the profile says they do, never invented
        return f"Your experience as {html.escape(title)}{' at ' + html.escape(company) if company else ''} stood out. "
    return ""


def render(variant: ThunderOutreachVariant, candidate: Candidate, job: Optional[Jobs],
           extra: Optional[Dict[str, str]] = None) -> Tuple[str, str]:
    """Approved template + escaped merge fields. Salary is copied verbatim from
    the job record, never generated."""
    fields = _SafeFields({
        "first_name": html.escape((candidate.candidateFirstName or "").strip() or "there"),
        "sender_name": html.escape(settings.OUTREACH_SENDER_NAME),
        "job_title": html.escape(job.jobTitle) if job else "",
        "job_location": html.escape(job.jobLocation or "") if job else "",
        "job_location_phrase": f" ({html.escape(job.jobLocation)})" if job and job.jobLocation else "",
        "salary_range": html.escape(job.salaryRange or "") if job else "",
        **(extra or {}),
    })
    subject = variant.subject_template.format_map(_SafeFields({k: html.unescape(v) for k, v in fields.items()}))
    return subject, with_fields_request(variant.body_template).format_map(fields)


def plain_text(body_html: str) -> str:
    """An email's HTML as the text the candidate reads (stored on the OUT row for staff)."""
    text = re.sub(r"(?i)<br\s*/?>|</p>|<hr\s*/?>|</li>|</h\d>", "\n", body_html or "")
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


# ---- plan updates ----------------------------------------------------------------

def schedule_after_send(state: ThunderCadenceState, sent_step: str, now: datetime) -> None:
    family = step_family(sent_step)
    delays = silence_delay_days()
    if family in delays:
        state.next_step = str(int(family) + 1)
        state.next_action_at = now + timedelta(days=delays[family])
    elif family in ("4", "NURTURE"):
        state.stage = "NURTURE"
        when = now + timedelta(days=settings.THUNDER_NURTURE_INTERVAL_DAYS)
        state.next_step, state.next_action_at = nurture_step(when), when
    # ACK_* sends leave the HANDOFF fallback (set by apply_reply) untouched


def stop(db: Session, state: Optional[ThunderCadenceState], candidate: Candidate, reason: str,
         captured_by: str = "candidate_email_reply") -> None:
    """End outreach: the cadence (when there is one) stops and email consent is withdrawn.
    captured_by names where the opt-out came from (shown on the candidate's Messages tab)."""
    from app.services.thunder_mail import held_notes

    held_notes.note(db, candidate.candidateID, f"outreach stopped: {reason}")
    if state is not None:
        state.stage, state.stop_reason = "STOPPED", reason
        state.next_step, state.next_action_at = None, None
    from app.services.candidate_contact_policy import set_thunder

    set_thunder(db, candidate, False, f"the candidate asked not to be contacted ({reason})"[:300])
    db.add(ConsentRecord(
        subject_type="candidate", subject_id=candidate.candidateID, tenant_id=candidate.tenant_id,
        consent_type="email_outreach", consent_given=False, captured_by=captured_by,
        captured_at=datetime.utcnow(),  # Thunder's clock (UTC), so it sorts among the emails it ends
    ))
    db.add(candidate)


PROVIDER_OPT_OUT_EVENTS = ("unsubscribed", "complained")


def stop_for_provider_opt_out(db: Session, candidate_id: str, event: str, provider: str) -> bool:
    """An email provider reported the candidate unsubscribed (list-unsubscribe click) or marked
    our email as spam: that is an opt-out like a "remove me" reply. Returns False when the
    candidate is unknown. The caller commits."""
    candidate = db.query(Candidate).filter(Candidate.candidateID == candidate_id).first()
    if candidate is None:
        return False
    state = db.query(ThunderCadenceState).filter_by(candidate_id=candidate_id).with_for_update().first()
    stop(db, state, candidate, f"{provider} {event}"[:255], captured_by=f"provider_{event}:{provider}"[:512])
    return True


def apply_reply(db: Session, state: ThunderCadenceState, candidate: Candidate, intent: str,
                erasure_requested: bool, job: Optional[Jobs], now: datetime,
                missing_fields: Optional[List[Dict[str, str]]] = None) -> Dict:
    """Re-plan after an inbound email. Returns the actions for the caller to
    execute after commit: {'ack_step', 'handoff', 'erasure'}."""
    actions = {"ack_step": None, "handoff": None, "erasure": False}
    if intent == "AUTO":
        if state.next_action_at:
            state.next_action_at = max(state.next_action_at, now + timedelta(days=AUTO_REPLY_PUSH_DAYS))
        return actions

    state.last_inbound_at = now
    if intent in ("UNSUBSCRIBE", "HOSTILE"):
        stop(db, state, candidate, f"candidate {intent.lower()}")
        actions["erasure"] = erasure_requested
        if erasure_requested:
            actions["handoff"] = "Data erasure requested by candidate (DPDP/GDPR) — action within statutory deadline"
        return actions

    if intent == "NOT_NOW":
        when = now + timedelta(days=NOT_NOW_PAUSE_DAYS)
        state.stage, state.next_step, state.next_action_at = "NURTURE", nurture_step(when), when
        return actions
    if intent == "NOT_INTERESTED":
        when = now + timedelta(days=settings.THUNDER_NURTURE_INTERVAL_DAYS)
        state.stage, state.next_step, state.next_action_at = "NURTURE", nurture_step(when), when
        return actions

    # Positive or unclear: a recruiter takes the conversation. Thunder keeps asking for missing
    # details every few days; with nothing missing (or nobody following up) the candidate falls
    # back to monthly nurture instead of being left.
    state.stage = "HANDOFF"
    plan_after_engagement(db, state, now, missing_fields)
    ack = ACK_STEP_FOR_INTENT.get(intent)
    if ack == "ACK_COMP" and not (job and job.salaryRange):
        ack = ACK_HOLD  # never quote pay we don't have on record; never leave them unanswered
    if ack is None and missing_fields:
        ack = ACK_FIELDS
    actions["ack_step"] = next_ack_step(db, state.candidate_id, state.cadence_seq, ack) if ack else None
    actions["handoff"] = {
        "INTERESTED": "Candidate is interested — book a call",
        "QUESTION_COMP": "Candidate asked about compensation" + ("" if ack != ACK_HOLD else " (no salary on record — answer personally)"),
        "QUESTION_ROLE": "Candidate asked about the role — follow up",
    }.get(intent, "Candidate replied — review and respond")
    return actions
