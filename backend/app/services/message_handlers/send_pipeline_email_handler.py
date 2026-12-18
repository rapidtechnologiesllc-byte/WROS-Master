"""Message Handler: send_pipeline_email  {email_id, candidate_id, kind, ref}

Emails a candidate the next step of their hiring pipeline from the HRMS mailbox, with a
link to their portal. The body (and its portal link) is built here, at send time, so the
link is never stored. Draft-then-send with the draft id on the pipeline_emails row: a
retry re-sends the same draft, never a second email. Anything that stops delivery raises
DeliveryDeferred, so the message stays PENDING ("not sent") until Graph accepts it.

Compensation: none needed; an unsent draft is re-sent by the next attempt.
"""
import html
import logging
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.candidate import Candidate
from app.models.pipeline_email import PipelineEmail
from app.services.message_handlers.base_message_handler import time_bound
from app.services.thunder_mail.graph_mailbox import GraphMailbox

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 45


class Superseded(Exception):
    """The email no longer applies (the interview moved, was cancelled or was deleted)."""


def _onboarding_body(db: Session, candidate: Candidate, company: str, link: str, row: PipelineEmail) -> str:
    from app.models.preboarding_document import PreboardingDocument

    docs = db.query(PreboardingDocument).filter(PreboardingDocument.candidate_id == candidate.candidateID,
                                                PreboardingDocument.status == "PENDING").order_by(PreboardingDocument.id).all()
    items = "".join(f"<li>{html.escape(d.document_label)}</li>" for d in docs)
    return (f"<p>Hello {html.escape(candidate.candidateFirstName or 'there')},</p>"
            f"<p>Welcome to {html.escape(company)}! To complete your joining, please upload these documents "
            f"on your portal:</p><ul>{items}</ul>"
            f"<p><a href=\"{html.escape(link, quote=True)}\">Open my portal</a></p>"
            f"<p>Once they are verified we start your background verification. Reply to this email if you "
            f"have any questions.</p>")


def _interview_for(db: Session, row: PipelineEmail):
    """The interview an INTERVIEW_* email is about, still scheduled at the time in its ref."""
    from app.models.user import Interview, InterviewPanel

    interview_id, _, rest = (row.ref or "").partition(":")
    start_key = rest.split(":")[0]
    interview = db.query(Interview).filter(Interview.id == int(interview_id)).first() if interview_id.isdigit() else None
    if interview is None or interview.status != "Scheduled" or interview.start_time is None \
            or f"{interview.start_time:%Y%m%dT%H%M}" != start_key:
        raise Superseded(f"interview {interview_id} is no longer scheduled at {start_key}")
    panel = db.query(InterviewPanel).filter(InterviewPanel.id == interview.panel_id).first()
    return interview, (panel.round_name if panel and panel.round_name else "interview")


def _interview_invite_body(db: Session, candidate: Candidate, company: str, link: str, row: PipelineEmail) -> str:
    from app.services import interview_wording

    interview, _ = _interview_for(db, row)
    return interview_wording.invite_body(db, interview, candidate, portal_link=link)


def _interview_reminder_body(db: Session, candidate: Candidate, company: str, link: str, row: PipelineEmail) -> str:
    from app.services import interview_wording

    interview, _ = _interview_for(db, row)
    return interview_wording.reminder_body(db, interview, candidate)


def _invite_subject(db: Session, candidate: Candidate, row: PipelineEmail) -> str:
    from app.services import interview_wording

    return interview_wording.invite_subject(db, _interview_for(db, row)[0], candidate)


def _reminder_subject(db: Session, candidate: Candidate, row: PipelineEmail) -> str:
    from app.services import interview_wording

    return interview_wording.reminder_subject(db, _interview_for(db, row)[0], candidate)


# subject: a "{company}" template, or (db, candidate, row) -> str. A screening call reads as a conversation, an
# interview as an interview (interview_wording, CEO 2026-12-09 #621)
COPY = {
    "ONBOARDING_START": ("Welcome to {company} - your joining documents", _onboarding_body),
    # every interview, from the screens or Flash (CEO 2026-10-15); ref = "{interview id}:{start}"
    "INTERVIEW_INVITE": (_invite_subject, _interview_invite_body),
    # ref = "{interview id}:{start}:{minutes before}"
    "INTERVIEW_REMINDER": (_reminder_subject, _interview_reminder_body),
}


MEETING_WAIT_MINUTES = 30  # an invitation waits this long for its Teams link, then says the link follows


def _wait_for_meeting(db: Session, row: PipelineEmail, message: Any) -> None:
    """An ONLINE interview's invitation carries its Teams link: while the meeting is still being made (queued just
    before the invite) it stays PENDING, for up to MEETING_WAIT_MINUTES."""
    from datetime import timedelta

    from app.services.delivery_errors import DeliveryDeferred
    from app.services.interview_meeting_service import meeting_pending

    try:
        interview, _ = _interview_for(db, row)
    except Superseded:
        return
    queued_at = getattr(message, "created_at", None) or datetime.utcnow()
    if meeting_pending(db, interview) and datetime.utcnow() - queued_at < timedelta(minutes=MEETING_WAIT_MINUTES):
        db.rollback()  # release the row lock while waiting
        raise DeliveryDeferred("waiting for the interview's Teams meeting link",
                               retry_at=datetime.utcnow() + timedelta(minutes=2))


def _wait_for_location(db: Session, row: PipelineEmail, candidate: Candidate) -> None:
    """An email that quotes a time waits until we know where they are (#734): Thunder works it out (profile, LinkedIn,
    then asks them) and the email goes in their own time once it is known. Checked again every 30 minutes."""
    from datetime import timedelta

    from app.services import candidate_location
    from app.services.delivery_errors import DeliveryDeferred
    from app.services.thunder_mail import candidate_notices

    quotes_time = row.kind in candidate_location.TIME_KINDS or row.kind in (
        candidate_notices.INTERVIEW_CANCELLED, candidate_notices.INTERVIEW_NO_SHOW,
        candidate_notices.INTERVIEW_NO_SHOW_FOLLOWUP)
    if not quotes_time or candidate_location.ready_for_times(db, candidate):
        return
    db.rollback()  # release the row lock while waiting
    raise DeliveryDeferred("waiting for the candidate's location, so the time goes in their own time zone",
                           retry_at=datetime.utcnow() + timedelta(minutes=30))


def _record_invitation(db: Session, row: PipelineEmail, candidate: Candidate, *, sent: bool, why: str = "") -> None:
    """The candidate's history says when an interview invitation actually went, or why it did not (#669: a resend
    and a new booking looked unsent because nothing on the timeline said either way)."""
    if row.kind != "INTERVIEW_INVITE":
        return
    from app.models.candidate_history import CandidateHistory

    interview_id = (row.ref or "").partition(":")[0]
    resent = ":resend-" in (row.ref or "")
    what = "Meeting details sent again" if resent else "Interview invitation"
    note = (f"{what}: emailed to {candidate.candidateEmail}." if sent
            else f"{what} not emailed: {why}.")
    db.add(CandidateHistory(candidateID=candidate.candidateID, event_type="Email Sent" if sent else "Custom",
                            note=note, performed_by_name="System", event_at=datetime.utcnow(),
                            interview_id=int(interview_id) if interview_id.isdigit() else None))


class SendPipelineEmailHandler:
    TIMEOUT_SECONDS = TIMEOUT_SECONDS
    MAX_RETRIES = 6

    @staticmethod
    @time_bound(timeout_seconds=TIMEOUT_SECONDS)
    def process(message: Any, db: Session, mailbox: Optional[GraphMailbox] = None) -> Dict[str, Any]:
        from app.models.tenant import Tenant
        from app.services.candidate_portal_service import generate_portal_link_url

        payload = message.payload or {}
        email_id = payload.get("email_id")
        row = db.query(PipelineEmail).filter(PipelineEmail.id == email_id).with_for_update().first()
        from app.services.thunder_mail import candidate_notices

        if row is None or (row.kind not in COPY and not candidate_notices.is_notice(row.kind)):
            raise ValueError(f"Message {message.id}: pipeline email {email_id!r} not found or unknown kind")
        if row.sent_at is not None:
            return {"status": "already_sent", "email_id": email_id}
        candidate = db.query(Candidate).filter(Candidate.candidateID == row.candidate_id).first()
        if candidate is None or not candidate.candidateEmail:
            raise ValueError(f"Candidate {row.candidate_id} not found or has no email")
        logger.info(f"[PipelineEmail] handler_start {email_id} kind={row.kind}")

        if row.graph_id is None and row.kind == "INTERVIEW_INVITE":
            _wait_for_meeting(db, row, message)
        if row.graph_id is None:
            _wait_for_location(db, row, candidate)
        mailbox = mailbox or GraphMailbox(settings.THUNDER_MAILBOX)
        if row.graph_id is None and candidate_notices.is_notice(row.kind):
            # a notice is paced like every other email to the candidate: never within the minimum gap of the last one
            from app.core.config import settings as _settings
            from app.services.delivery_errors import DeliveryDeferred
            from app.services.thunder_mail.candidate_notices import last_contact_at, notice_gap_until

            until = notice_gap_until(last_contact_at(db, candidate.candidateID), datetime.utcnow(),
                                     _settings.THUNDER_MIN_GAP_HOURS)
            if until is not None:
                raise DeliveryDeferred("minimum gap between emails", until)
        if row.graph_id is None:
            tenant = db.query(Tenant).filter(Tenant.id == candidate.tenant_id).first()
            company = tenant.name if tenant else "BlitzenX"
            try:
                if row.kind in COPY:
                    subject, build = COPY[row.kind]
                    subject = subject(db, candidate, row) if callable(subject) else subject.format(company=company)
                    body = build(db, candidate, company, generate_portal_link_url(db, candidate.candidateID), row)
                else:  # a candidate notice: Thunder's consent, window, caps and the tenant's template
                    subject, body = candidate_notices.render(db, candidate, row, company)
            except (Superseded, candidate_notices.NotSent) as exc:
                logger.info(f"[PipelineEmail] handler_complete {email_id}: not sent, {exc}")
                _record_invitation(db, row, candidate, sent=False, why=str(exc))
                db.commit()
                return {"status": "superseded", "email_id": email_id, "reason": str(exc)}
            row.graph_id, _, _ = mailbox.create_draft(candidate.candidateEmail, subject, body, f"pipeline:{row.id}")
            db.commit()
        if mailbox.is_draft(row.graph_id):
            mailbox.send(row.graph_id)
        row.sent_at = datetime.utcnow()
        _record_invitation(db, row, candidate, sent=True)
        db.commit()
        logger.info(f"[PipelineEmail] handler_complete {email_id}")
        return {"status": "sent", "email_id": email_id, "message_sent": True, "delivery_confirmed": True}
