"""Message Handler: thunder_process_inbound_email

A candidate emailed the Thunder mailbox (reply or new thread). Classify it,
credit the A/B variant of the touch that earned it, re-plan the cadence, open
a recruiter task where a human must act, and queue any acknowledgement.

A reply that keeps the conversation going also completes the profile: any missing
details it contains are read out (the profile-completion extractor) and saved, and
the acknowledgement asks for whatever is still missing (the resume included). A resume
attached to the reply is parsed into the profile's empty sections (skills, education,
experience, certifications) and stored on the candidate's documents. Reading details and
attachments is best effort: when it fails the recruiter task says so and the reply is
still handled.

Compensation: classification runs before any state write; a failure in the
write phase rolls back and the message is retried with the same input.
"""
import logging
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.thunder_email import ThunderCadenceState, ThunderEmailMessage
from app.models.user import Jobs
from app.services import candidate_resume_intake as resume_intake
from app.services.ai_conversation_service import extract_fields_from_reply, get_missing_fields, merge_fields_to_db
from app.services.message_handlers.base_message_handler import time_bound
from app.services.thunder_mail import cadence_service as cadence
from app.services.thunder_mail.forward_classifier import Attachment, looks_like_resume, pick_resume, read_attachments
from app.services.thunder_mail.reply_classifier import classify_reply

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 90
# Replies that end or pause the conversation: no details are read and none are asked for
STOP_INTENTS = ("UNSUBSCRIBE", "HOSTILE", "AUTO", "NOT_NOW", "NOT_INTERESTED")


THUNDER_UPLOADER = "Thunder (attached to the candidate's email)"


def profile_note(saved: List[str], missing: List[Dict[str, str]], error: Optional[str],
                 ack_step: Optional[str], resume_lines: Tuple[str, ...] = ()) -> str:
    """What the reply did to the profile, for the recruiter's task."""
    lines = list(resume_lines)
    if saved:
        lines.append("Saved from this reply: " + ", ".join(saved))
    if error:
        lines.append(f"Profile details in this reply could not be read automatically ({error}): check the email.")
    if missing:
        asked = " (Thunder asked for them in its reply)" if ack_step else ""
        lines.append("Still missing: " + ", ".join(m["label"] for m in missing) + asked)
    return "\n".join(lines)


class ThunderInboundEmailHandler:
    TIMEOUT_SECONDS = TIMEOUT_SECONDS
    MAX_RETRIES = 6

    @staticmethod
    @time_bound(timeout_seconds=TIMEOUT_SECONDS)
    def process(message: Any, db: Session, llm_call: Optional[Callable] = None,
                field_llm_call: Optional[Callable[[str], str]] = None, mailbox: Any = None) -> Dict[str, Any]:
        payload = message.payload or {}
        row_id = payload.get("thunder_message_id")
        if not row_id:
            raise ValueError(f"Message {message.id} missing thunder_message_id")
        logger.info(f"[ThunderInbound] handler_start message={row_id}")

        row = db.query(ThunderEmailMessage).filter_by(id=row_id, direction="IN").first()
        if row is None:
            raise ValueError(f"Inbound email {row_id} not found")
        if row.status == "PROCESSED":
            return {"status": "already_processed", "thunder_message_id": row_id, "intent": row.intent}

        candidate = db.query(Candidate).filter(Candidate.candidateID == row.candidate_id).first()
        if candidate is None:
            raise ValueError(f"Candidate {row.candidate_id} for inbound {row_id} not found")

        own_texts = [text for (text,) in db.query(ThunderEmailMessage.body_text).filter(
            ThunderEmailMessage.candidate_id == row.candidate_id, ThunderEmailMessage.direction == "OUT",
            ThunderEmailMessage.body_text.isnot(None))]
        result = classify_reply(db, row.tenant_id, row.candidate_id, row.subject, row.body_text,
                                payload.get("headers"), llm_call=llm_call, own_texts=own_texts)
        logger.info(f"[ThunderInbound] classified message={row_id} intent={result.intent} source={result.source} "
                    f"evidence={result.matched_text!r}")
        extracted, extraction_error = ThunderInboundEmailHandler._read_profile_details(
            db, candidate, row, result.intent, field_llm_call)
        resume, attachment_problems = ThunderInboundEmailHandler._read_resume(
            db, candidate, row, result.intent, payload, mailbox)

        try:
            state = db.query(ThunderCadenceState).filter_by(candidate_id=row.candidate_id).with_for_update().one()
            credited = db.query(ThunderEmailMessage).filter(
                ThunderEmailMessage.candidate_id == row.candidate_id, ThunderEmailMessage.direction == "OUT",
                ThunderEmailMessage.status == "SENT", ThunderEmailMessage.sent_at <= row.received_at,
            ).order_by(ThunderEmailMessage.sent_at.desc()).first()
            job = db.query(Jobs).filter(Jobs.jobID == state.job_id).first() if state.job_id else None
            previous_stage = state.stage
            saved = merge_fields_to_db(candidate.candidateID, extracted, db)["updated"] if extracted else []
            resume_lines = list(attachment_problems)
            if resume is not None:
                filled = resume_intake.fill_empty_sections(
                    db, candidate, resume_intake.save_parsed_resume(db, candidate, resume.text)) if resume.text else []
                resume_lines.insert(0, f"Resume attached: {resume.name}"
                                    + (f" (filled {', '.join(filled)} on the profile)" if filled else ""))
            still_missing = get_missing_fields(candidate, db, include_documents=True) \
                if result.intent not in STOP_INTENTS else []
            if resume is not None:  # stored once this commits
                still_missing = [m for m in still_missing if m["field"] != "resume"]
            actions = cadence.apply_reply(db, state, candidate, result.intent, result.erasure_requested,
                                          job, datetime.utcnow(), missing_fields=still_missing)
            # #738: every candidate reply comes to Flash first. Flash decides whether anything still needs asking;
            # when it says nothing, Thunder sends no "please send" acknowledgement.
            from app.services.flash_details_instruction import drops_details_ack, instruction_for
            if drops_details_ack(result.intent, actions["ack_step"],
                                 instruction_for(db, candidate, reason="candidate reply"), STOP_INTENTS):
                actions["ack_step"] = None

            from app.services import thunder_autonomy_service as autonomy
            from app.services.thunder_mail.reply_classifier import candidate_words

            words = candidate_words(row.body_text or "", own_texts)
            if autonomy.needs_nobody(result.intent, words):
                actions["handoff"] = None  # they answered what we asked: Thunder carries on
            elif autonomy.will_answer(result.intent, words):
                actions["ack_step"] = None  # Thunder's answer goes instead of a holding note

            row.intent, row.intent_confidence, row.intent_source = result.intent, result.confidence, result.source
            row.intent_evidence = result.matched_text
            row.credited_out_id = credited.id if credited and result.intent != "AUTO" else None
            row.status, row.processed_at = "PROCESSED", datetime.utcnow()
            row.step = actions["ack_step"]
            task = ThunderInboundEmailHandler._handoff_task(db, candidate, row, actions["handoff"], profile_note(
                saved, still_missing, extraction_error, actions["ack_step"], tuple(resume_lines))) \
                if actions["handoff"] else None
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.error(f"[ThunderInbound] write phase failed for {row_id}: {exc}", exc_info=True)
            raise RuntimeError(f"Inbound processing failed for {row_id}: {exc}") from exc

        logger.info(
            f"[ThunderInbound] handler_complete message={row_id} candidate={row.candidate_id} "
            f"stage {previous_stage}->{state.stage} next={state.next_step}@{state.next_action_at}"
        )
        if resume is not None:
            ThunderInboundEmailHandler._store_resume(db, candidate, resume, task)
        if actions["ack_step"]:
            cadence.enqueue_once(
                cadence.SEND_TASK, cadence.send_task_id(state.candidate_id, state.cadence_seq, actions["ack_step"]),
                {"candidate_id": state.candidate_id, "cadence_seq": state.cadence_seq,
                 "step": actions["ack_step"], "tenant_id": state.tenant_id},
                state.tenant_id,
            )
        try:
            from app.services.candidate_activity_service import log_email_received
            log_email_received(db, row.candidate_id, row.subject, row.body_text)
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.warning(f"[ThunderInbound] timeline log failed for {row_id} (reply was processed): {exc}")
        if result.intent not in ("AUTO", "UNSUBSCRIBE", "HOSTILE"):
            try:  # #734: a reply that says where they are settles their time zone; held invites then go
                from app.services.candidate_location import from_reply

                from_reply(db, candidate, words)
            except Exception as exc:
                db.rollback()
                logger.error(f"[ThunderInbound] {row.candidate_id}: location not read from the reply: {exc}",
                             exc_info=True)
        if result.intent not in ("AUTO", "UNSUBSCRIBE", "HOSTILE"):
            # what the reply says they want feeds the candidate's Intelligence tab (never raises)
            from app.core.tenant_context import conversation_tenant_key
            from app.services.desire_signal_service import record_reply_signals
            from app.services.thunder_mail.reply_classifier import candidate_words
            record_reply_signals(db, conversation_tenant_key(row.tenant_id), row.candidate_id,
                                 candidate_words(row.body_text or "", own_texts))
        done = None
        if result.intent not in STOP_INTENTS:
            from app.services.call_coordination import act_on_pick

            done = act_on_pick(db, candidate, row, words, task)  # they chose one of the times offered (#733)
        if done is None:
            draft = ThunderInboundEmailHandler._draft_reply(db, candidate, row, result.intent, task, job)
            done = autonomy.act_on_reply(db, candidate, result.intent, words, task, draft)
        if done is None and task is not None and autonomy.will_answer(result.intent, words):
            logger.warning(f"[ThunderInbound] {row.candidate_id}: Thunder could not answer; the task stands")

        return {"status": "processed", "thunder_message_id": row_id, "intent": result.intent,
                "stage": state.stage, "ack_step": actions["ack_step"], "handoff": bool(actions["handoff"]),
                "fields_saved": saved, "fields_missing": [f["field"] for f in still_missing]}

    @staticmethod
    def _read_profile_details(db: Session, candidate: Candidate, row: ThunderEmailMessage, intent: str,
                              llm_call: Optional[Callable[[str], str]]) -> Tuple[Dict[str, Any], Optional[str]]:
        """(field -> value read from the reply, error). Runs before the write phase (an LLM call);
        a failure is returned, not raised: the reply is still classified and handed off."""
        if intent in STOP_INTENTS or not (row.body_text or "").strip():
            return {}, None
        missing = get_missing_fields(candidate, db)
        if not missing:
            return {}, None
        try:
            return extract_fields_from_reply(row.body_text, missing, llm_call=llm_call), None
        except Exception as exc:
            logger.error(f"[ThunderInbound] could not read profile details from {row.id}: {exc}", exc_info=True)
            return {}, str(exc)

    @staticmethod
    def _read_resume(db: Session, candidate: Candidate, row: ThunderEmailMessage, intent: str,
                     payload: Dict[str, Any], mailbox: Any) -> Tuple[Optional[Attachment], List[str]]:
        """(the resume attached to the reply, attachments that could not be read). An attachment is
        taken as the resume when its name says so, or when none is on file (Thunder asked for it).
        Runs before the write phase (Graph calls); a failure is returned, not raised."""
        if intent in STOP_INTENTS or not payload.get("has_attachments") or not row.graph_message_id:
            return None, []
        try:
            if mailbox is None:  # the mailbox the reply came to: HRMS's, or a person's connected Outlook
                from app.services.mail_sender import mailbox_for_address
                mailbox = mailbox_for_address(db, row.mailbox)
            attachments, unreadable = read_attachments(mailbox.list_attachments(row.graph_message_id))
        except Exception as exc:
            logger.error(f"[ThunderInbound] could not read the attachments of {row.id}: {exc}", exc_info=True)
            return None, [f"Attachments could not be read automatically ({exc}): check the email."]
        resume = pick_resume(attachments)
        if resume is not None and not looks_like_resume(resume.name) \
                and resume_intake.has_resume(db, candidate.candidateID):
            resume = None  # a resume is on file and this file does not say it is one
        return resume, [f"Attachment not read: {problem}" for problem in unreadable]

    @staticmethod
    def _store_resume(db: Session, candidate: Candidate, resume: Attachment, task: Any) -> None:
        """Store the resume on the candidate's documents (after the reply is processed: it is a
        Graph/SharePoint upload). A failure is logged and written on the recruiter's task."""
        try:
            stored = resume_intake.store_resume_document(db, candidate, resume.name, resume.content,
                                                         candidate.candidateID, None, THUNDER_UPLOADER)
            problem = None if stored is not None else "document storage (SharePoint) is not configured"
        except Exception as exc:
            db.rollback()
            logger.error(f"[ThunderInbound] resume {resume.name} for {candidate.candidateID} not stored: {exc}",
                         exc_info=True)
            problem = str(exc)
        if problem is None:
            return
        logger.error(f"[ThunderInbound] resume {resume.name} for {candidate.candidateID} not stored: {problem}")
        if task is not None:
            task.description = (f"The resume {resume.name} could not be saved to the candidate's documents "
                                f"({problem}): download it from the email and upload it.\n{task.description}")
            db.commit()

    @staticmethod
    def _draft_reply(db: Session, candidate: Candidate, row: ThunderEmailMessage, intent: str, task, job):
        """A handed-off reply gets a drafted answer for the task's owner to approve (never raises)."""
        if task is None:
            return None
        from app.services.reply_draft_service import draft_reply
        from app.services.thunder_mail.reply_classifier import candidate_words

        own = [t for (t,) in db.query(ThunderEmailMessage.body_text).filter(
            ThunderEmailMessage.candidate_id == candidate.candidateID, ThunderEmailMessage.direction == "OUT",
            ThunderEmailMessage.body_text.isnot(None))]
        return draft_reply(db, candidate, row, intent, task, job, candidate_words(row.body_text or "", own))

    @staticmethod
    def _handoff_task(db: Session, candidate: Candidate, row: ThunderEmailMessage, title: str, note: str) -> Any:
        """One open hand-off task per candidate (CEO 2026-11-02: five tasks for one candidate told
        nobody what to do): a new reply updates the open task -- the latest ask as its title, the
        latest email first in its description, due now -- instead of adding another."""
        from app.models.task import Task
        from app.services.task_service import create_task

        name = " ".join(filter(None, [candidate.candidateFirstName, candidate.candidateLastName]))
        full_title = f"{title}: {name or candidate.candidateEmail}"[:255]
        latest = (
            f"{(row.received_at or datetime.utcnow()):%d %b %Y %H:%M} -- Thunder read this email as "
            f"{row.intent} ({row.intent_source}).\n" + (f"{note}\n" if note else "") +
            f"From: {row.from_address}\nSubject: {row.subject}\n\n{(row.body_text or '')[:1500]}"
        )
        open_task = db.query(Task).filter(
            Task.candidate_id == candidate.candidateID, Task.category == "THUNDER_REPLY",
            Task.status.in_(("NEW", "IN_PROGRESS", "ON_HOLD")),
        ).order_by(Task.created_at.desc()).first()
        if open_task is not None:
            open_task.title, open_task.priority, open_task.due_date = full_title, "HIGH", datetime.utcnow()
            open_task.description = (latest + "\n\n---- Earlier ----\n" + (open_task.description or ""))[:8000]
            db.add(open_task)
            logger.info(f"[ThunderInbound] updated open task {open_task.id} for {candidate.candidateID}: {title}")
            return open_task
        return create_task(
            db, title=full_title,
            description=latest,
            priority="HIGH", category="THUNDER_REPLY", tenant_id=candidate.tenant_id,
            assigned_to_user_id=candidate.assigned_recruiter_id, due_date=datetime.utcnow(),
            candidate_id=candidate.candidateID, link=f"/candidates/{candidate.candidateID}",
        )
