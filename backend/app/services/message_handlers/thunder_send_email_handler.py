"""Message Handler: thunder_send_email

Sends one cadence step (1-4, NURTURE-*, ACK_*) from the Thunder mailbox, or one personal email:
an upcoming-role email (ROLE-<id>, role_outreach_service) or a reply a person approved (REPLY-<id>,
reply_draft_service, threaded under the candidate's email). A personal email has its own subject and
body, no template, and leaves the cadence plan untouched.
Anything that prevents sending (credentials, permission, send window, caps,
cooldown) raises DeliveryDeferred: the queue keeps the message PENDING as
"not sent". Draft-then-send is idempotent across retries: the draft id is
committed before sending and checked with is_draft before any resend.

Compensation: nothing is deleted on failure. A draft created but never sent
stays in the mailbox's Drafts folder and is re-used by the next attempt.
"""
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.candidate import Candidate
from app.models.thunder_email import ThunderCadenceState, ThunderEmailMessage, ThunderOutreachVariant
from app.models.user import Jobs
from app.services.candidate_contact_policy import is_contactable, rejection_cooldown_until
from app.services.thunder_mail import held_notes
from app.services.thunder_mail import send_approval
from app.services.delivery_errors import DeliveryDeferred
from app.services.mail_sender import connected_mailbox, mailbox_for_address
from app.services.message_handlers.base_message_handler import time_bound
from app.services.thunder_mail import cadence_service as cadence
from app.services.thunder_mail import first_contact as first_contact_mod
from app.services.thunder_mail import preflight
from app.services.thunder_mail.graph_mailbox import GraphMailbox
from app.services.thunder_mail.variant_selector import choose_variant

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 55
THREADED_STEPS = ("2", "3", "4")


def _done(status: str, candidate_id: str, step: str, **extra) -> Dict[str, Any]:
    return {"status": status, "candidate_id": candidate_id, "step": step, **extra}


class ThunderSendEmailHandler:
    TIMEOUT_SECONDS = TIMEOUT_SECONDS
    MAX_RETRIES = 6

    @staticmethod
    @time_bound(timeout_seconds=TIMEOUT_SECONDS)
    def process(message: Any, db: Session, mailbox: Optional[GraphMailbox] = None, rng=None) -> Dict[str, Any]:
        payload = message.payload or {}
        candidate_id, step = payload.get("candidate_id"), payload.get("step")
        seq = int(payload.get("cadence_seq") or 1)
        if not candidate_id or not step:
            raise ValueError(f"Message {message.id} missing candidate_id/step")
        now = datetime.utcnow()
        is_ack = step.startswith("ACK_")
        is_details = step.startswith(cadence.DETAILS)
        from app.services import reply_draft_service as personal_mail
        # ROLE-<id> (upcoming-role email) and REPLY-<id> (an approved reply): their own text, no template
        role_outreach = personal_mail.personal_email_for(db, step)
        if personal_mail.is_personal_step(step) and role_outreach is None:
            raise ValueError(f"Message {message.id}: no personal email for step {step}")
        if role_outreach is not None and not personal_mail.ready_to_send(role_outreach):
            return _done("superseded" if role_outreach.status != "SENT" else "already_sent", candidate_id, step)
        is_reply = role_outreach is not None and personal_mail.is_reply(role_outreach)
        if is_reply and personal_mail.newer_reply_exists(db, role_outreach):
            # the candidate wrote again and a newer approved reply answers them: send only that one
            role_outreach.status, role_outreach.note = "DISCARDED", "Superseded by a newer approved reply"
            db.commit()
            return _done("superseded", candidate_id, step)
        from app.services.call_coordination import overtaken

        if is_reply and overtaken(db, role_outreach):
            # a reply about a call time, overtaken by a call booked or moved since: it would contradict it (#733)
            role_outreach.status, role_outreach.note = "DISCARDED", "A call was booked; this reply about a time was not sent"
            db.commit()
            return _done("superseded", candidate_id, step)
        if role_outreach is not None and getattr(role_outreach, "job_id", None) and cadence.job_is_closed(
                db, role_outreach.job_id):
            # a role email held (window, gap, a refused mailbox) past the role's close never goes out (#680)
            role_outreach.status, role_outreach.note = "SKIPPED", "the role closed before it could be sent"
            db.commit()
            return _done("skipped_role_closed", candidate_id, step)
        logger.info(f"[ThunderSend] handler_start candidate={candidate_id} seq={seq} step={step}")

        state = db.query(ThunderCadenceState).filter_by(candidate_id=candidate_id).first()
        candidate = db.query(Candidate).filter(Candidate.candidateID == candidate_id).first()
        if state is None or candidate is None:
            raise ValueError(f"No cadence/candidate for {candidate_id}")

        # validation 1: still the planned step (a reply or newer plan supersedes it)
        if state.stage == "STOPPED" or state.cadence_seq != seq or (
                not is_ack and role_outreach is None and state.next_step != step):
            logger.info(f"[ThunderSend] superseded candidate={candidate_id} step={step} plan={state.next_step}")
            return _done("superseded", candidate_id, step)

        # validation 2: permission to contact -- the organisation's Thunder kill switch first
        # (deferred, not dropped: the step goes out when Thunder is switched back on)
        from app.services.tenant_ai_config_service import is_thunder_enabled
        if not is_thunder_enabled(db, candidate.tenant_id):
            held_notes.note(db, candidate_id, "Thunder is switched off for this organisation")
            raise DeliveryDeferred("Thunder is switched off for this organisation", now + timedelta(hours=1))
        if cadence.email_consent_revoked(db, candidate_id):
            if role_outreach is not None:
                role_outreach.status, role_outreach.note = "DISCARDED" if hasattr(role_outreach, "in_message_id")                     else "SKIPPED", "email consent revoked"
            cadence.stop(db, state, candidate, "email consent revoked")
            db.commit()
            return _done("stopped", candidate_id, step, reason="email consent revoked")
        contactable, reason = is_contactable(db, candidate)
        if not contactable:
            until = rejection_cooldown_until(db, candidate_id)
            held_notes.note(db, candidate_id, f"not contactable: {reason}")
            raise DeliveryDeferred(f"not contactable: {reason}", until or now + timedelta(days=1))

        # validation 3: timing and volume
        if not is_ack:
            slot = cadence.next_send_slot(candidate, now)
            if slot is not None:
                raise DeliveryDeferred("outside candidate-local send window", slot)
            # the gap paces Thunder's own emails; an answer to the candidate's own email is not held by it
            if not is_reply and state.last_outbound_at and \
                    now - state.last_outbound_at < timedelta(hours=settings.THUNDER_MIN_GAP_HOURS):
                raise DeliveryDeferred("minimum gap between emails",
                                       state.last_outbound_at + timedelta(hours=settings.THUNDER_MIN_GAP_HOURS))
        cap_retry = cadence.send_cap_retry_at(db, now)
        if cap_retry:
            held_notes.note(db, candidate_id, "the mailbox's daily send limit was reached; it goes out when it resets")
            raise DeliveryDeferred("mailbox send cap reached", cap_retry)

        job_id = state.job_id or candidate.job_id
        job = db.query(Jobs).filter(Jobs.jobID == job_id).first() if job_id else None
        # the first email to this person: researched before it is written (#726)
        first_contact = role_outreach is None and (step == "1" or (is_details and not cadence.has_written(
            db, candidate_id)))
        if job is not None and first_contact and not first_contact_mod.role_fits(candidate.candidateJobTitle,
                                                                                 job.jobTitle):
            job = None  # a linked role of another kind is not put to them
        if first_contact and job is None:
            # No job linked: Thunder picks the open role that best fits their skills and title itself,
            # and keeps it for the follow-ups and the answers to their questions
            matched = cadence.matching_open_jobs(db, candidate, limit=1)
            if matched:
                job = matched[0]
                state.job_id = job.jobID
                logger.info(f"[ThunderSend] {candidate_id}: no job linked; matched to {job.jobID} ({job.jobTitle})")
        if role_outreach is None and preflight.is_cold(step):
            # Thunder's check before a cold email: what do we already know about them? (preflight)
            decision = preflight.check(db, candidate, step, job, now)
            preflight.record(db, candidate, step, decision)
            db.commit()
            if decision.action == "WARM":
                return ThunderSendEmailHandler._go_warm(db, state, candidate, step, now)
            if decision.action == "WAIT":
                raise DeliveryDeferred("; ".join(decision.reasons), decision.retry_at)
            if step == "1":
                ThunderSendEmailHandler._withdraw_brief_requests(db, candidate_id)
        out = db.query(ThunderEmailMessage).filter_by(
            candidate_id=candidate_id, cadence_seq=seq, step=step, direction="OUT").first()
        if out is not None and out.status == "SENT":
            return _done("already_sent", candidate_id, step, thunder_message_id=out.id)
        # #801: cadence emails need Flash's approval; the approved text is sent verbatim, never recomposed
        approved = None if role_outreach is not None else send_approval.approved_for(db, candidate_id, seq, step)

        if step == "1" and role_outreach is None:
            # know who we write to: no resume and thin details -> LinkedIn, else the recruiter is asked (#631)
            from app.services.thunder_mail import profile_research

            profile_research.prepare(db, candidate)
        # validation 4: real content (nurture never sends an empty email)
        extra = {"source_note": cadence.source_note(db, candidate)}
        if step == "1":
            extra["hook"] = cadence.personal_hook(db, candidate)
        brief = None
        if first_contact and approved is None:
            brief = first_contact_mod.build(db, candidate, job, now)
            first_contact_mod.record(db, candidate, brief)
            extra["job_intro"] = first_contact_mod.job_intro(job)
        if is_ack or is_details:
            from app.services.ai_conversation_service import get_missing_fields
            from app.services.flash_details_instruction import NOTHING, instruction_for

            missing = get_missing_fields(candidate, db, include_documents=True)
            if is_details:  # #738: Flash instructs Thunder; a details reminder goes only when Flash asks for items
                instruction = instruction_for(db, candidate, reason=f"details reminder {step}")
                if instruction["action"] == NOTHING:
                    missing = []
            if is_details and not missing:
                cadence.plan_after_engagement(db, state, now, missing)
                db.commit()
                logger.info(f"[ThunderSend] details reminder skipped for {candidate_id}: profile complete; "
                            f"next {state.next_step}")
                return _done("skipped_profile_complete", candidate_id, step, next_step=state.next_step)
            extra["fields_request"] = cadence.fields_request_html(missing)
        if step.startswith("NURTURE"):
            content = cadence.nurture_content(db, candidate, now)
            if content is None:
                cadence.schedule_after_send(state, step, now)
                db.commit()
                logger.info(f"[ThunderSend] nurture skipped for {candidate_id}: nothing new; next {state.next_step}")
                return _done("skipped_no_content", candidate_id, step, next_step=state.next_step)
            extra.update(content)

        try:
            if role_outreach is not None:
                variant = None
                if out is None:
                    out = ThunderEmailMessage(
                        id=str(uuid.uuid4()), tenant_id=candidate.tenant_id, candidate_id=candidate_id,
                        direction="OUT", status="QUEUED", cadence_seq=seq, step=step, variant_id=None,
                        mailbox=settings.THUNDER_MAILBOX,
                    )
                    db.add(out)
                    db.commit()
                subject, body = role_outreach.subject, role_outreach.body_html
                out.subject, out.body_text = subject, cadence.plain_text(body)
            elif approved is not None:
                if out is None:
                    out = ThunderEmailMessage(
                        id=str(uuid.uuid4()), tenant_id=candidate.tenant_id, candidate_id=candidate_id,
                        direction="OUT", status="QUEUED", cadence_seq=seq, step=step, variant_id=None,
                        mailbox=settings.THUNDER_MAILBOX,
                    )
                    db.add(out)
                # the variant the proposal was written from stays on the OUT row (set when it was held)
                variant = db.query(ThunderOutreachVariant).filter_by(id=out.variant_id).first() \
                    if out.variant_id else None
                out.status, out.composed_by = "QUEUED", "flash_approved"
                subject, body = approved.subject, approved.body_html
                out.subject, out.body_text = subject, cadence.plain_text(body)
                db.commit()
            elif out is None:
                family = cadence.step_family(step)
                if is_details and not cadence.has_written(db, candidate_id):
                    family = cadence.DETAILS_FIRST  # nothing to follow up on yet: introduce, then ask
                variant = choose_variant(db, family, rng=rng, job_available=job is not None, role_first=step == "1")
                out = ThunderEmailMessage(
                    id=str(uuid.uuid4()), tenant_id=candidate.tenant_id, candidate_id=candidate_id,
                    direction="OUT", status="QUEUED", cadence_seq=seq, step=step, variant_id=variant.id,
                    mailbox=settings.THUNDER_MAILBOX,
                )
                db.add(out)
                db.commit()
            if role_outreach is None and approved is None:
                variant = db.query(ThunderOutreachVariant).filter_by(id=out.variant_id).one()
                subject, body = cadence.render(variant, candidate, job, extra)
                out.composed_by = "template"
                if not step.startswith("NURTURE"):  # a nurture email lists new jobs verbatim: the template stays
                    from app.services.thunder_mail import ai_composer

                    written = ai_composer.compose(
                        db, candidate, step, cadence.step_family(step), subject, body, extra.get("fields_request", ""),
                        (job.salaryRange or "") if job else "", job.jobTitle if job else "",
                        brief=brief.prompt() if brief is not None else "")
                    if written:
                        subject, body = written
                        out.composed_by = "ai"
                    elif first_contact and ai_composer.available() and out.created_at is not None and \
                            now - out.created_at < timedelta(hours=settings.THUNDER_FIRST_EMAIL_AI_WAIT_HOURS):
                        # a first impression is not spent on a stock template while the AI is briefly down
                        db.commit()
                        held_notes.note(db, candidate_id, "the first email waits for the AI to write it from "
                                                          "Thunder's research")
                        raise DeliveryDeferred("waiting for the AI to write the first email",
                                               now + timedelta(minutes=30))
                out.subject, out.body_text = subject, cadence.plain_text(body)
        except (ValueError, DeliveryDeferred):
            db.rollback()
            raise
        except Exception as exc:
            db.rollback()
            raise RuntimeError(f"Could not prepare {step} for {candidate_id}: {exc}") from exc

        if role_outreach is None and approved is None:
            # #801: nothing leaves without Flash's approval. The proposal keeps this exact text for Flash.
            signal = send_approval.signal_for(db, candidate, step, job,
                                              missing_count=len(missing or []) if (is_ack or is_details) else 0)
            proposal = send_approval.hold_for_approval(db, candidate, state, cadence_seq=seq, step=step, out=out,
                                                       subject=subject, body=body, signal=signal)
            db.commit()
            return proposal
        return ThunderSendEmailHandler._deliver(db, out, state, candidate, step, subject, body, now, mailbox,
                                                variant, is_details, missing if is_details else None, role_outreach)

    @staticmethod
    def _deliver(db: Session, out: ThunderEmailMessage, state: ThunderCadenceState, candidate: Candidate,
                 step: str, subject: str, body: str, now: datetime, mailbox: Optional[GraphMailbox], variant,
                 is_details: bool, missing, role_outreach) -> Dict[str, Any]:
        """Draft (once), send, record and move the plan on. An upcoming-role email leaves the
        cadence plan as it was and marks its RoleOutreach sent."""
        candidate_id = candidate.candidateID
        seq = out.cadence_seq
        if out.graph_message_id is None:
            if role_outreach is not None:
                from app.services.reply_draft_service import thread_parent_of
                parent = thread_parent_of(db, role_outreach)
            else:
                parent = ThunderSendEmailHandler._thread_parent(db, candidate_id, seq, step)
            mailbox = mailbox or ThunderSendEmailHandler._sender(db, candidate, parent)
            out.mailbox = getattr(mailbox, "mailbox", None) or settings.THUNDER_MAILBOX
            # a reply goes in the thread, which lives in the mailbox it started in
            in_thread = parent is not None and (parent.mailbox or "").lower() == out.mailbox.lower()
            if in_thread:
                ids = mailbox.create_reply_draft(parent.graph_message_id, body)
            else:
                ids = mailbox.create_draft(candidate.candidateEmail, subject, body, out.id)
            out.graph_message_id, out.conversation_id, out.internet_message_id = ids
            out.status = "DRAFTED"
            db.commit()
            logger.info(f"[ThunderSend] drafted candidate={candidate_id} step={step} graph_id={out.graph_message_id}")

        else:
            mailbox = mailbox or mailbox_for_address(db, out.mailbox or settings.THUNDER_MAILBOX)
        if mailbox.is_draft(out.graph_message_id):
            mailbox.send(out.graph_message_id)

        out.status, out.sent_at = "SENT", now
        held_notes.note_sent(db, candidate_id, out.subject)
        state.touches_sent += 1
        state.last_outbound_at = now
        if role_outreach is not None:
            from app.services.reply_draft_service import mark_personal_sent
            mark_personal_sent(db, role_outreach, out.id, now)
        else:
            cadence.schedule_after_send(state, step, now)
        if is_details:
            db.flush()  # this reminder counts towards the cap
            cadence.plan_after_engagement(db, state, now, missing)
        db.commit()
        logger.info(
            f"[ThunderSend] handler_complete candidate={candidate_id} step={step} "
            f"variant={variant.key if variant else 'personal'} next={state.next_step}@{state.next_action_at}"
        )
        try:
            from app.services.candidate_activity_service import log_thunder_operation
            log_thunder_operation(db, candidate_id, "MESSAGE_SENT", metadata={
                "channel": "email", "step": step, "variant": variant.key if variant else "personal",
                "thunder_message_id": out.id, "mailbox": out.mailbox,
            })
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.warning(f"[ThunderSend] timeline log failed for {candidate_id} (email was sent): {exc}")

        return _done("sent", candidate_id, step, thunder_message_id=out.id, variant=variant.key if variant else "personal",
                     message_sent=True, delivery_confirmed=True)

    @staticmethod
    def _go_warm(db: Session, state: ThunderCadenceState, candidate: Candidate, step: str, now: datetime) -> Dict:
        from app.services.ai_conversation_service import get_missing_fields

        missing = get_missing_fields(candidate, db, include_documents=True)
        state.stage = "HANDOFF"
        if missing:
            cadence.plan_after_engagement(db, state, now, missing)
            state.next_action_at = now
        else:
            state.next_step, state.next_action_at = None, None
        db.commit()
        if missing:
            cadence.enqueue_send(state)
        logger.info(f"[ThunderSend] {candidate.candidateID}: in conversation, no cold {step}; "
                    f"next {state.next_step or 'none'}")
        return _done("skipped_in_conversation", candidate.candidateID, step, next_step=state.next_step)

    @staticmethod
    def _withdraw_brief_requests(db: Session, candidate_id: str) -> None:
        """Thunder no longer waits for a person to name the role: the open "which role?" requests
        raised for this candidate before 2026-11-10 are closed as it writes the first email."""
        from app.models.task import Task

        closed = db.query(Task).filter(Task.category == "THUNDER_BRIEF", Task.candidate_id == candidate_id,
                                       Task.status.in_(("NEW", "IN_PROGRESS", "ON_HOLD")))             .update({Task.status: "CANCELLED"}, synchronize_session=False)
        if closed:
            db.commit()
            logger.info(f"[ThunderSend] {candidate_id}: {closed} role request task(s) withdrawn")

    @staticmethod
    def _sender(db: Session, candidate: Candidate, parent: Optional[ThunderEmailMessage]) -> GraphMailbox:
        """The thread's own mailbox when it can still be reached; else (a new thread) the
        candidate's recruiter's Outlook when connected, helpdesk copied; else the HRMS mailbox."""
        if parent is not None and parent.mailbox:
            try:
                return mailbox_for_address(db, parent.mailbox)
            except DeliveryDeferred as exc:  # that person disconnected Outlook: a new thread instead
                logger.warning(f"[ThunderSend] {candidate.candidateID}: thread mailbox unavailable ({exc}); "
                               "starting a new thread")
        return connected_mailbox(db, candidate.assigned_recruiter_id) or GraphMailbox(settings.THUNDER_MAILBOX)

    @staticmethod
    def _thread_parent(db: Session, candidate_id: str, seq: int, step: str) -> Optional[ThunderEmailMessage]:
        """Follow-ups reply in our thread; acks and details reminders reply to the candidate's email."""
        if step.startswith("ACK_") or step.startswith(cadence.DETAILS):
            direction = "IN"
        elif step in THREADED_STEPS:
            direction = "OUT"
        else:
            return None
        latest = db.query(ThunderEmailMessage).filter(
            ThunderEmailMessage.candidate_id == candidate_id, ThunderEmailMessage.cadence_seq == seq,
            ThunderEmailMessage.direction == direction, ThunderEmailMessage.graph_message_id.isnot(None),
            ThunderEmailMessage.status.in_(("SENT", "RECEIVED", "PROCESSED")),
        ).order_by(ThunderEmailMessage.created_at.desc()).first()
        return latest
