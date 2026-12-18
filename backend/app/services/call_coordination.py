"""Agreeing a call time with a candidate (#733; CEO 2026-12-11: "it didnt look at my calendar ... didnt reply to the
candidate with time slots based on the panel calendar ... after i manually scheduled the call it didnt mark the task
complete").

- A candidate who wants to talk, or asks to move a call, is offered OFFER_COUNT times read from the calendars of the
  people on the call (the interview being moved: its panel; else their recruiter), each on a different day, in the
  candidate's own time zone. No reply names a time that was not read from a calendar.
- Their reply choosing one ("2", "the second", "Tuesday works") books it, or moves the call they asked to move; the
  invite goes and Thunder confirms. Any other answer (another time) leaves the task, which says what they wrote.
- Booking, moving or logging a call for the candidate, by anyone, closes the open call-time task and discards a
  queued reply about a call time that the booking has overtaken.

External candidates are never booked without their own confirmation (#659): offering times and booking the one they
pick is the coordination.
"""
import json
import logging
import re
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.reply_draft import ReplyDraft
from app.models.user import Interview, InterviewPanel, PanelMember, Users

logger = logging.getLogger(__name__)

OFFER_COUNT = 3
OFFER_VALID_DAYS = 7
CALL_INTENTS = ("INTERESTED",)
MOVE_WORDS = re.compile(r"(?i)\b(reschedul\w*|postpone\w*|another (time|day)|move (the|our) (call|meeting|interview)|"
                        r"can(no|')t (make|attend|join)|cannot (make|attend|join)|unable to (make|attend|join)|"
                        r"not (be )?able to (make|attend|join))\b")
BOOKED_NOTE = "Reports the call Thunder booked"
CALL_EVENTS = ("Interview Scheduled", "Interview Rescheduled", "Interview Logged")
ORDINALS = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2}
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def wants_call_time(intent: str, words: str) -> bool:
    return intent in CALL_INTENTS or bool(MOVE_WORDS.search(words or ""))


def call_to_move(db: Session, candidate_id: str, now: Optional[datetime] = None) -> Optional[Interview]:
    """Their next call still on (or one that just passed: they write after missing it), newest first."""
    now = now or datetime.utcnow()
    return (db.query(Interview).filter(Interview.candidate_id == candidate_id, Interview.status == "Scheduled",
                                       Interview.start_time >= now - timedelta(days=2))
            .order_by(Interview.start_time.desc()).first())


def call_people(db: Session, interview: Optional[Interview], recruiter: Users) -> List[Users]:
    if interview is not None:
        ids = [m for (m,) in db.query(PanelMember.interviewer_id).filter(PanelMember.panel_id == interview.panel_id)]
        people = [u for u in db.query(Users).filter(Users.UserID.in_(ids), Users.terminated_at.is_(None))] if ids else []
        if people:
            return people
    return [recruiter]


def _zone(candidate: Candidate) -> str:
    from app.core.config import settings

    return candidate.timezone or settings.INTERVIEW_DEFAULT_TIMEZONE


def _local(candidate: Candidate, value: datetime) -> datetime:
    from datetime import timezone
    from zoneinfo import ZoneInfo

    return value.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(_zone(candidate)))


def _label(candidate: Candidate, value: datetime) -> str:
    return f"{_local(candidate, value):%A %d %B, %I:%M %p}".replace(", 0", ", ")


def offer_times(db: Session, candidate: Candidate, recruiter: Users, draft: ReplyDraft, *, moving: bool,
                now: Optional[datetime] = None, graph_call=None) -> List[Tuple[datetime, datetime]]:
    """Replace the draft's text with times read from the calendars; [] when none could be read (the draft is left)."""
    from app.core.config import settings
    from app.services.interview_slot_service import free_slots
    from app.services.reply_draft_service import _paragraphs_html

    now = now or datetime.utcnow()
    from app.services.candidate_location import ready_for_times

    if not ready_for_times(db, candidate):  # #734: no times in a guessed zone; Thunder has asked where they are
        logger.info(f"[CallCoordination] {candidate.candidateID}: location unknown, times not offered yet")
        return []
    interview = call_to_move(db, candidate.candidateID, now) if moving else None
    try:
        slots = free_slots(db, call_people(db, interview, recruiter), candidate, now=now, count=OFFER_COUNT,
                           graph_call=graph_call, skip_interview_id=interview.id if interview is not None else None)
    except Exception as exc:  # the calendar could not be read: Thunder asks them for a time instead
        logger.error(f"[CallCoordination] {candidate.candidateID}: free times not read: {exc}", exc_info=True)
        return []
    if not slots:
        return []
    opening = ("No problem at all, let's find a new time for our call." if interview is not None
               else "Great to hear from you. Let's set up a short call.")
    lines = "\n".join(f"{n}. {_label(candidate, start)}" for n, (start, _) in enumerate(slots, 1))
    text = (f"{opening}\n\nThese times are free on our side (your time, {_zone(candidate)}):\n{lines}\n\n"
            f"Reply with 1, 2 or 3 and I will send the invite, or tell me another time that suits you.")
    draft.body_html = _paragraphs_html(text, candidate, recruiter.UserName or settings.OUTREACH_SENDER_NAME, db)
    draft.offered_slots = json.dumps([{"start": s.isoformat(), "end": e.isoformat(),
                                       "interview_id": interview.id if interview is not None else None}
                                      for s, e in slots])
    return slots


def open_offer(db: Session, candidate_id: str, now: Optional[datetime] = None) -> Optional[ReplyDraft]:
    """The latest times we offered them that are still open: sent, recent, not yet overtaken by a booking."""
    now = now or datetime.utcnow()
    draft = (db.query(ReplyDraft).filter(ReplyDraft.candidate_id == candidate_id, ReplyDraft.status == "SENT",
                                         ReplyDraft.offered_slots.isnot(None))
             .order_by(ReplyDraft.id.desc()).first())
    if draft is None or (draft.sent_at and now - draft.sent_at > timedelta(days=OFFER_VALID_DAYS)):
        return None
    return None if booked_since(db, candidate_id, draft.sent_at or draft.created_at) else draft


def _slots(draft: ReplyDraft) -> List[dict]:
    return json.loads(draft.offered_slots or "[]")


def picked(candidate: Candidate, words: str, offered: List[dict]) -> Optional[int]:
    """Which offered time their reply chooses, or None (no clear choice, or another time asked for)."""
    text = " ".join((words or "").lower().split())
    if not text or not offered:
        return None
    match = re.search(r"\b(?:option|slot|number|no\.?|#)\s*([1-9])\b", text) or \
        re.match(r"^\W*([1-9])\b(?!\s*(?:years?|yrs?|hours?|hrs?|days?|weeks?|months?|am|pm|:|\.\d))", text)
    if match:
        index = int(match.group(1)) - 1
        return index if index < len(offered) else None
    for word, index in ORDINALS.items():
        if re.search(rf"\b(the )?{word}\b( one| option| time| slot)?", text) and index < len(offered):
            if re.search(rf"\b{word}\b (one|option|time|slot|works|is (fine|good|great|perfect))|\b(the )?{word}\b\W*$",
                         text):
                return index
    named = [d for d in WEEKDAYS if re.search(rf"\b{d}\b", text)]
    if len(named) == 1:
        hits = [i for i, slot in enumerate(offered)
                if f"{_local(candidate, datetime.fromisoformat(slot['start'])):%A}".lower() == named[0]]
        if len(hits) == 1:
            hour = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text)
            if hour:  # a time named must be the time offered that day, else they ask for another time
                offered_at = _local(candidate, datetime.fromisoformat(offered[hits[0]]["start"]))
                wanted = int(hour.group(1)) % 12 + (12 if hour.group(3) == "pm" else 0)
                if wanted != offered_at.hour or int(hour.group(2) or 0) != offered_at.minute:
                    return None
            return hits[0]
    return None


def book_pick(db: Session, candidate: Candidate, recruiter: Users, slot: dict) -> Optional[Interview]:
    """Book the time they chose: the call they asked to move moves; otherwise a screening call is booked."""
    from app.services import interview_scheduling_service as scheduling

    start, end = datetime.fromisoformat(slot["start"]), datetime.fromisoformat(slot["end"])
    interview = db.get(Interview, slot["interview_id"]) if slot.get("interview_id") else None
    if interview is not None and interview.status == "Scheduled":
        previous = interview.start_time
        interview.start_time, interview.end_time, interview.feedback_status = start, end, "Pending"
        db.commit()
        scheduling.after_move(db, interview, previous, by_id=None, by_name="Thunder",
                              reason="the candidate chose this time")
        return interview
    # CEO 2026-12-10 (#659): auto scheduling is only with employees for now; an external candidate's chosen time is
    # coordinated by the recruiter, never booked by Thunder. The recruiter gets a task with the time they chose.
    if not scheduling.is_employee(db, candidate.candidateID):
        from app.services.task_service import create_task

        person = " ".join(p for p in (candidate.candidateFirstName, candidate.candidateLastName) if p) or "the candidate"
        create_task(
            db, title=f"Book the call {person} chose"[:300], tenant_id=candidate.tenant_id,
            description=f"{person} chose {start:%A %d %B %H:%M} UTC. Thunder does not book external candidates: "
                        "confirm the time with them and book it yourself.",
            priority="HIGH", assigned_to_user_id=recruiter.UserID, candidate_id=candidate.candidateID, task_type="GENERAL",
        )
        logger.info(f"[CallCoordination] {candidate.candidateID}: external candidate's pick handed to recruiter, not booked")
        return None
    from app.services.thunder_autonomy_service import book_call

    return book_call(db, candidate, recruiter, slot=(start, end), confirmed=True)


def booked_since(db: Session, candidate_id: str, since: Optional[datetime]) -> bool:
    from app.models.candidate_history import CandidateHistory

    if since is None:
        return False
    return db.query(CandidateHistory.id).filter(CandidateHistory.candidateID == candidate_id,
                                                CandidateHistory.event_type.in_(CALL_EVENTS),
                                                CandidateHistory.createdAt > since).first() is not None


def overtaken(db: Session, draft: ReplyDraft) -> bool:
    """A reply about a call time, approved before a call was booked or moved for them: sending it would contradict
    the booking."""
    return draft.intent in CALL_INTENTS and draft.note != BOOKED_NOTE and booked_since(db, draft.candidate_id, draft.decided_at or draft.created_at)


def call_booked(db: Session, candidate_id: str, when: datetime, by: str) -> None:
    """A call was booked or moved for them (by anyone): the call-time task closes, and a queued reply about a call
    time that this booking overtook is not sent. Commits. Never raises."""
    from app.models.task import Task

    try:
        now = datetime.utcnow()
        drafts = db.query(ReplyDraft).filter(ReplyDraft.candidate_id == candidate_id,
                                             ReplyDraft.intent.in_(CALL_INTENTS)).all()
        for draft in drafts:
            if draft.status == "APPROVED" and draft.note != BOOKED_NOTE:
                draft.status, draft.note = "DISCARDED", "A call was booked; this reply about a time was not sent"
        task_ids = {d.task_id for d in drafts if d.task_id}
        tasks = db.query(Task).filter(Task.candidate_id == candidate_id, Task.category == "THUNDER_REPLY",
                                      Task.status.notin_(("COMPLETED", "CANCELLED")))
        for task in tasks:
            if task.id in task_ids or (task.title or "").startswith(("Coordinate a call time", "Confirm a call time")):
                task.status, task.completed_at = "COMPLETED", now
                task.description = (f"Closed: call booked for {when:%d %b %Y %H:%M} UTC by {by}.\n\n"
                                    f"{task.description or ''}")[:8000]
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.error(f"[CallCoordination] {candidate_id}: call-time task not closed: {exc}", exc_info=True)


def act_on_pick(db: Session, candidate: Candidate, in_row, words: str, task) -> Optional[str]:
    """Their reply to the times we offered. Books the one they chose and confirms; None when no clear choice."""
    from types import SimpleNamespace

    from app.core.config import settings
    from app.services.interview_wording import local_time
    from app.services.reply_draft_service import _paragraphs_html, approve_draft
    from app.services.thunder_autonomy_service import _recruiter

    offer = open_offer(db, candidate.candidateID)
    if offer is None:
        return None
    offered = _slots(offer)
    choice = picked(candidate, words, offered)
    if choice is None:
        if task is not None:
            task.title = f"Confirm a call time with {candidate.candidateFirstName or 'the candidate'}"[:300]
            task.description = ("They answered the times Thunder offered without choosing one of them; agree the time "
                                f"and book it on their Interview tab.\n\n{task.description or ''}")[:8000]
            db.commit()
        return None
    try:
        recruiter = _recruiter(db, candidate)
        if recruiter is None:
            return None
        interview = book_pick(db, candidate, recruiter, offered[choice])
        if interview is None:
            return None
        name = recruiter.UserName or settings.OUTREACH_SENDER_NAME
        draft = ReplyDraft(tenant_id=candidate.tenant_id, candidate_id=candidate.candidateID,
                           task_id=task.id if task is not None else None, in_message_id=in_row.id, intent="CONFIRMED",
                           subject=(in_row.subject if re.match(r"(?i)^re:", in_row.subject or "")
                                    else f"Re: {in_row.subject or 'our call'}")[:998],
                           body_html=_paragraphs_html(
                               f"Thank you, that is booked for {local_time(candidate, interview.start_time)}. "
                               "The invite is on its way.", candidate, name, db),
                           composed_by="rules", status="DRAFT")
        db.add(draft)
        db.commit()
        approve_draft(db, draft, SimpleNamespace(UserID=None, UserName=name))
        if task is not None:
            from app.models.task import Task

            row = db.get(Task, task.id)
            row.status, row.completed_at = "COMPLETED", datetime.utcnow()
            db.commit()
        logger.info(f"[CallCoordination] {candidate.candidateID}: booked their choice {choice + 1}")
        return "call booked"
    except Exception as exc:
        db.rollback()
        logger.error(f"[CallCoordination] {candidate.candidateID}: their choice was not booked: {exc}", exc_info=True)
        return None
