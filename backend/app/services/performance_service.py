"""Employee performance (CEO 2026-10-24; models in app.models.performance).

Reviews
- Who is reviewed: everyone employed or on leave (bench and HTD included); not before joining, not
  while serving notice, not after exit.
- Who reviews and how often (CEO 2026-12-01): the reporting manager monthly; the BU head every 2 months and the
  partner quarterly, each only for people in their own reporting tree (above the employee in the org chart), never
  org- or BU-wide. One reviewer is one touch point: when the BU head or partner is also the reporting manager, the
  monthly one stands. Periods are calendar months, pairs of months and quarters (PERF_REVIEW_MONTHS).
- Meetings: each reviewer-employee pair has one recurring Teams meeting (PerformanceReviewSeries) on both
  calendars, on the last PERF_REVIEW_WEEKDAY of each period, recorded and transcribed automatically; after each
  occurrence its recording and transcript are kept with that period's review, on the employee's record.
- The daily job (run_performance_reviews) opens the current period's review with a task for the
  reviewer (due at the period end), books the Teams meeting in the period's last working days
  (PERF_REVIEW_TEAMS_ENABLED; recorded automatically), pulls the recording from Teams after the
  meeting (PERF_REVIEW_FETCH_RECORDINGS) and marks reviews not written up by their due date MISSED.

Who sees what (authority from the org chart and the role template's function only)
- the reporting chain: every manager above the employee in the org chart, their BU head and partner
- HR: anyone in the HR function
- a review: its chain and HR; the employee only once it is completed and shared with them
  (visibility EMPLOYEE_AND_CHAIN). Peers never see reviews.
- peer feedback: praise -- everyone; feedback -- the employee, the chain and HR. An anonymous
  author is shown to HR only (and to the author).
- internal notes: the chain and HR only.
"""
import logging
import os
from calendar import monthrange
from datetime import date, datetime, timedelta
from typing import Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from app.core import authority
from app.core.config import settings
from app.models.employee import Employee
from app.models.performance import PeerFeedback, PerformanceNote, PerformanceReview
from app.models.user import Users

logger = logging.getLogger(__name__)

REVIEWED_STATUSES = ("ACTIVE", "BENCH", "ALLOCATED", "ON_LEAVE", "SPECIALITY_READY", "PERFORMANCE_MANAGED")
LEVEL_LABEL = {"MANAGER": "Reporting manager", "BU_HEAD": "BU head", "PARTNER": "Partner"}
MAX_CHAIN_DEPTH = 20


class PerformanceRefused(ValueError):
    pass


# --- periods and reviewers ---------------------------------------------------------------------

def months_for(level: str) -> int:
    """Months between reviews at this level (PERF_REVIEW_MONTHS: manager 1, BU head 2, partner 3)."""
    pairs = dict(p.split("=") for p in settings.PERF_REVIEW_MONTHS.replace(" ", "").split(",") if "=" in p)
    return max(1, int(pairs.get(level, {"MANAGER": 1, "BU_HEAD": 2, "PARTNER": 3}[level])))


def period(level: str, employee: Employee, today: date) -> Tuple[date, date]:
    """The review period containing today for this level: a calendar month, pair of months or quarter."""
    months = months_for(level)
    first = months * ((today.month - 1) // months) + 1
    last = first + months - 1
    return date(today.year, first, 1), date(today.year, last, monthrange(today.year, last)[1])


def meeting_day(period_end: date) -> date:
    """The last PERF_REVIEW_WEEKDAY of the period's last month (where the recurring meeting falls)."""
    names = ("monday", "tuesday", "wednesday", "thursday", "friday")
    target = names.index(settings.PERF_REVIEW_WEEKDAY.lower()) if settings.PERF_REVIEW_WEEKDAY.lower() in names else 3
    day = period_end
    while day.weekday() != target:
        day -= timedelta(days=1)
    return day


def reviewer_for(db: Session, level: str, employee: Employee) -> Optional[Users]:
    from app.models.business_unit import BusinessUnit
    from app.services.bu_leadership import head_user_id
    from app.services.org_structure_service import manager_user_for

    if level == "MANAGER":
        return manager_user_for(db, employee)
    if not employee.bu_id:
        return None
    if level == "BU_HEAD":
        user_id = head_user_id(db, employee.bu_id, employee.company_id)
    else:
        unit = db.query(BusinessUnit).filter(BusinessUnit.id == employee.bu_id).first()
        user_id = unit.partner_user_id if unit else None
    if not user_id or user_id == employee.wros_user_id:
        return None
    return db.query(Users).filter(Users.UserID == user_id, Users.terminated_at.is_(None)).first()


def management_chain(db: Session, employee: Employee) -> List[Users]:
    """The people above the employee in the org chart, nearest first."""
    from app.services.org_structure_service import manager_user_for

    chain: List[Users] = []
    current = employee
    for _ in range(MAX_CHAIN_DEPTH):
        boss = manager_user_for(db, current)
        if boss is None or boss.UserID in {u.UserID for u in chain} or boss.UserID == employee.wros_user_id:
            break
        chain.append(boss)
        current = db.query(Employee).filter(Employee.wros_user_id == boss.UserID).first()
        if current is None:
            break
    return chain


def review_plan(db: Session, employee: Employee) -> List[Tuple[str, Users]]:
    """[(level, reviewer)]: the reporting manager (monthly); the BU head and the partner only when they are in the
    employee's reporting tree (above them in the org chart) and not already a reviewer (CEO 2026-12-01)."""
    chain = management_chain(db, employee)
    if not chain:
        return []
    plan = [("MANAGER", chain[0])]
    above = {u.UserID for u in chain}
    for level in ("BU_HEAD", "PARTNER"):
        leader = reviewer_for(db, level, employee)
        if leader is not None and leader.UserID in above and leader.UserID not in {r.UserID for _, r in plan}:
            plan.append((level, leader))
    return plan


def chain_user_ids(db: Session, employee: Employee) -> Set[str]:
    """Everyone above the employee: managers up the org chart, the BU head and the partner."""
    from app.services.org_structure_service import manager_user_for

    chain: Set[str] = set()
    current = employee
    for _ in range(MAX_CHAIN_DEPTH):
        boss = manager_user_for(db, current)
        if boss is None or boss.UserID in chain:
            break
        chain.add(boss.UserID)
        current = db.query(Employee).filter(Employee.wros_user_id == boss.UserID).first()
        if current is None:
            break
    for level in ("BU_HEAD", "PARTNER"):
        person = reviewer_for(db, level, employee)
        if person is not None:
            chain.add(person.UserID)
    chain.discard(employee.wros_user_id)
    return chain


def is_hr(db: Session, viewer: Users) -> bool:
    return authority.in_function(db, viewer, "HR")


class Access:
    """What one viewer may see and do about one employee's performance."""

    def __init__(self, db: Session, viewer: Users, employee: Employee):
        self.viewer = viewer
        self.employee = employee
        self.is_self = bool(employee.wros_user_id) and employee.wros_user_id == viewer.UserID
        self.in_chain = viewer.UserID in chain_user_ids(db, employee)
        self.is_hr = is_hr(db, viewer)
        self.oversees = self.in_chain or self.is_hr

    def can_see_review(self, review: PerformanceReview) -> bool:
        if self.oversees or review.reviewer_user_id == self.viewer.UserID:
            return True
        return self.is_self and review.status == "COMPLETED" and review.visibility == "EMPLOYEE_AND_CHAIN"

    def can_see_feedback(self, item: PeerFeedback) -> bool:
        return item.kind == "PRAISE" or self.oversees or self.is_self or item.author_user_id == self.viewer.UserID

    def sees_author(self, item: PeerFeedback) -> bool:
        return not item.anonymous or self.is_hr or item.author_user_id == self.viewer.UserID


# --- reading -----------------------------------------------------------------------------------

def _names(db: Session, ids: Iterable[str]) -> Dict[str, str]:
    ids = {i for i in ids if i}
    return {u.UserID: u.UserName or u.UserEmail for u in db.query(Users).filter(Users.UserID.in_(ids))} if ids else {}


def review_item(review: PerformanceReview, names: Dict[str, str], access: Access) -> dict:
    is_reviewer = review.reviewer_user_id == access.viewer.UserID
    has_recording = bool(review.recording_path or review.recording_url)
    return {
        "id": review.id, "level": review.level, "level_label": LEVEL_LABEL[review.level],
        "reviewer_user_id": review.reviewer_user_id, "reviewer_name": names.get(review.reviewer_user_id),
        "period_start": review.period_start.isoformat(), "period_end": review.period_end.isoformat(),
        "due_date": review.due_date.isoformat(), "status": review.status,
        "meeting_start": review.meeting_start.isoformat() if review.meeting_start else None,
        "meeting_join_url": review.meeting_join_url, "meeting_note": review.meeting_note,
        "recording_source": review.recording_source, "has_recording": has_recording,
        "recording_url": review.recording_url,
        "transcript": review.transcript_text if (is_reviewer or access.oversees) else None,
        "recording_fetch_error": review.recording_fetch_error if (is_reviewer or access.oversees) else None,
        "rating": review.rating, "summary": review.summary, "strengths": review.strengths,
        "improvements": review.improvements, "goals": review.goals, "visibility": review.visibility,
        "completed_at": review.completed_at.isoformat() if review.completed_at else None,
        "can_write": is_reviewer and review.status in ("PENDING", "SCHEDULED", "MISSED"),
    }


def performance_for(db: Session, viewer: Users, employee: Employee) -> dict:
    access = Access(db, viewer, employee)
    reviews = [r for r in db.query(PerformanceReview).filter(PerformanceReview.employee_id == employee.id)
               .order_by(PerformanceReview.period_end.desc()).all() if access.can_see_review(r)]
    feedback = [f for f in db.query(PeerFeedback).filter(PeerFeedback.employee_id == employee.id)
                .order_by(PeerFeedback.created_at.desc()).all() if access.can_see_feedback(f)]
    notes = db.query(PerformanceNote).filter(PerformanceNote.employee_id == employee.id) \
        .order_by(PerformanceNote.created_at.desc()).all() if access.oversees else []
    names = _names(db, [r.reviewer_user_id for r in reviews] + [f.author_user_id for f in feedback]
                   + [n.author_user_id for n in notes])
    return {
        "reviews": [review_item(r, names, access) for r in reviews],
        "feedback": [{
            "id": f.id, "kind": f.kind, "body": f.body, "anonymous": f.anonymous,
            "author_name": names.get(f.author_user_id) if access.sees_author(f) else None,
            "created_at": f.created_at.isoformat() if f.created_at else None,
        } for f in feedback],
        "notes": [{"id": n.id, "body": n.body, "author_name": names.get(n.author_user_id),
                   "created_at": n.created_at.isoformat() if n.created_at else None} for n in notes],
        "can_add_note": access.oversees,
        "can_give_feedback": not access.is_self,
        "rating_max": settings.PERF_REVIEW_RATING_MAX,
        "visibilities": ["EMPLOYEE_AND_CHAIN", "CHAIN_ONLY"],
    }


# --- writing -----------------------------------------------------------------------------------

def write_review(db: Session, review: PerformanceReview, viewer: Users, data: dict, *, complete: bool) -> None:
    from app.models.performance import REVIEW_VISIBILITIES

    if review.reviewer_user_id != viewer.UserID:
        raise PermissionError("Only the reviewer writes this review")
    if review.status in ("COMPLETED", "CANCELLED"):
        raise PerformanceRefused(f"This review is {review.status.lower()}")
    if "rating" in data and data["rating"] is not None and not 1 <= data["rating"] <= settings.PERF_REVIEW_RATING_MAX:
        raise PerformanceRefused(f"Rating is 1 to {settings.PERF_REVIEW_RATING_MAX}")
    if "visibility" in data and data["visibility"] not in REVIEW_VISIBILITIES:
        raise PerformanceRefused(f"Visibility is one of {list(REVIEW_VISIBILITIES)}")
    for field in ("rating", "summary", "strengths", "improvements", "goals", "visibility"):
        if field in data:
            value = data[field]
            setattr(review, field, value.strip() or None if isinstance(value, str) else value)
    if complete:
        if not review.summary or review.rating is None:
            raise PerformanceRefused("A completed review needs a rating and a summary")
        review.status = "COMPLETED"
        review.completed_at = datetime.utcnow()
        _close_task(db, review)


def _close_task(db: Session, review: PerformanceReview) -> None:
    from app.models.task import Task

    if review.task_id:
        db.query(Task).filter(Task.id == review.task_id, Task.status.notin_(("COMPLETED", "CANCELLED"))) \
            .update({Task.status: "COMPLETED"}, synchronize_session=False)


RECORDING_TYPES = {"video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov", "audio/mpeg": ".mp3",
                   "audio/mp4": ".m4a", "audio/x-m4a": ".m4a"}


def recording_dir(tenant_id) -> str:
    path = os.path.join(settings.UPLOAD_DIR, "performance-recordings", str(tenant_id))
    os.makedirs(path, exist_ok=True)
    return path


def store_recording(review: PerformanceReview, data: bytes, extension: str, source: str) -> None:
    if not data:
        raise PerformanceRefused("The recording file is empty")
    if len(data) > settings.PERF_REVIEW_RECORDING_MAX_BYTES:
        raise PerformanceRefused(f"The recording is larger than {settings.PERF_REVIEW_RECORDING_MAX_BYTES // (1024 * 1024)} MB")
    path = os.path.join(recording_dir(review.tenant_id), f"{review.id}{extension}")
    with open(path, "wb") as handle:
        handle.write(data)
    review.recording_path, review.recording_url, review.recording_source = path, None, source
    review.recording_fetch_error = None


def add_feedback(db: Session, viewer: Users, employee: Employee, kind: str, body: str, anonymous: bool) -> PeerFeedback:
    from app.models.performance import FEEDBACK_KINDS

    if kind not in FEEDBACK_KINDS:
        raise PerformanceRefused(f"Kind is one of {list(FEEDBACK_KINDS)}")
    if employee.wros_user_id == viewer.UserID:
        raise PerformanceRefused("You cannot give yourself praise or feedback")
    if len((body or "").strip()) < 3:
        raise PerformanceRefused("Write a few words")
    item = PeerFeedback(tenant_id=employee.tenant_id, employee_id=employee.id, author_user_id=viewer.UserID,
                        kind=kind, body=body.strip(), anonymous=bool(anonymous))
    db.add(item)
    return item


def add_note(db: Session, viewer: Users, employee: Employee, body: str) -> PerformanceNote:
    if not Access(db, viewer, employee).oversees:
        raise PermissionError("Only the reporting chain and HR keep notes on an employee")
    if len((body or "").strip()) < 3:
        raise PerformanceRefused("Write a few words")
    note = PerformanceNote(tenant_id=employee.tenant_id, employee_id=employee.id, author_user_id=viewer.UserID,
                           body=body.strip())
    db.add(note)
    return note


# --- the daily job -----------------------------------------------------------------------------

def _open_review(db: Session, employee: Employee, level: str, reviewer: Users, today: date) -> PerformanceReview:
    from app.services.task_service import create_task

    start, end = period(level, employee, today)
    review = PerformanceReview(tenant_id=employee.tenant_id, employee_id=employee.id, level=level,
                               reviewer_user_id=reviewer.UserID, period_start=start, period_end=end, due_date=end)
    db.add(review)
    db.flush()
    name = f"{employee.first_name} {employee.last_name}".strip()
    task = create_task(
        db, title=f"{LEVEL_LABEL[level]} review: {name} ({start:%d %b} - {end:%d %b})",
        description=(f"Meet {name}, then write up the review (rating, summary, strengths, improvements, goals) "
                     f"by {end:%d %b %Y} and choose who sees it: {employee.first_name} and the reporting chain, "
                     "or the reporting chain only."
                     + ("" if settings.PERF_REVIEW_TEAMS_ENABLED else
                        " Set up the Teams meeting with them and record it.")),
        priority="MEDIUM", tenant_id=employee.tenant_id, assigned_to_user_id=reviewer.UserID,
        category="PERFORMANCE", due_date=datetime.combine(end, datetime.min.time()),
        link=f"/employees/{employee.id}?tab=performance&review={review.id}",
    )
    review.task_id = task.id
    return review


def _series(db: Session, review: PerformanceReview, employee: Employee):
    """The pair's recurring Teams meeting, booked when there is none (and the old one cancelled when the reviewer
    changed). None with review.meeting_note when it could not be booked."""
    from app.models.performance import PerformanceReviewSeries
    from app.services import performance_teams

    active = (db.query(PerformanceReviewSeries).filter(PerformanceReviewSeries.employee_id == employee.id,
                                                       PerformanceReviewSeries.level == review.level,
                                                       PerformanceReviewSeries.cancelled_at.is_(None)).all())
    for series in active:
        if series.reviewer_user_id == review.reviewer_user_id and series.join_url:
            return series
        if series.event_id:
            try:
                performance_teams.cancel_series(series.event_id, "The reviewer changed; a new series replaces this one.")
            except performance_teams.GraphError as exc:
                logger.error(f"[Performance] series {series.id} not cancelled: {exc}")
        series.cancelled_at = datetime.utcnow()
    reviewer = db.query(Users).filter(Users.UserID == review.reviewer_user_id).first()
    months = months_for(review.level)
    first = datetime.combine(meeting_day(review.period_end), datetime.min.time()).replace(
        hour=settings.PERF_REVIEW_MEETING_HOUR)
    name = f"{employee.first_name} {employee.last_name}".strip()
    for stale in active:  # a series whose booking failed before (no event id) is replaced, not kept
        stale.cancelled_at = stale.cancelled_at or datetime.utcnow()
    series = PerformanceReviewSeries(tenant_id=employee.tenant_id, employee_id=employee.id,
                                     reviewer_user_id=review.reviewer_user_id, level=review.level,
                                     interval_months=months)
    db.add(series)
    subject = f"{LEVEL_LABEL[review.level]} touch point: {name}"
    try:
        # #741: a series booked before its id was lost (the recording step failed) is on the calendars already:
        # adopted, never booked twice
        adopted = performance_teams.find_series(subject)
        if adopted is not None:
            series.event_id, series.join_url = adopted
            if series.join_url:
                performance_teams.record_and_transcribe(series.join_url)
            return series
        series.event_id, series.join_url = performance_teams.book_series(
            subject=subject,
            body_html=(f"<p>{LEVEL_LABEL[review.level]} touch point with {name}, every "
                       f"{'month' if months == 1 else f'{months} months'}. It is recorded and transcribed; the "
                       "recording and transcript are kept with the review on the employee's record.</p>"),
            first_start=first, minutes=settings.PERF_REVIEW_MEETING_MINUTES,
            timezone=(reviewer.timezone if reviewer is not None else None) or "UTC",
            attendee_emails=[e for e in (reviewer.UserEmail if reviewer is not None else None, employee.email) if e],
            interval_months=months, weekday=settings.PERF_REVIEW_WEEKDAY)
    except performance_teams.GraphError as exc:
        series.note = str(exc)
        review.meeting_note = f"Could not book the recurring meeting: {exc}"
        logger.error(f"[Performance] review {review.id}: {review.meeting_note}")
        return None
    return series


AUTO_BOOK_DAYS_BEFORE_DUE = 2  # CEO 2026-12-11: "start at due date - 2 and try to auto schedule"


def _schedule(db: Session, review: PerformanceReview, employee: Employee, now: Optional[datetime] = None) -> None:
    """This period's review sits on its occurrence of the pair's recurring meeting. Without one, from 2 days before
    the due date a one-off meeting is booked at the first time free in both calendars (#741)."""
    now = now or datetime.utcnow()
    series = _series(db, review, employee)
    if series is None:
        if review.due_date - timedelta(days=AUTO_BOOK_DAYS_BEFORE_DUE) <= now.date():
            _book_one_off(db, review, employee, now)
        return
    start = datetime.combine(meeting_day(review.period_end), datetime.min.time()).replace(
        hour=settings.PERF_REVIEW_MEETING_HOUR)
    if start.date() > review.due_date or start < now:  # the series' day misses this review: a free time instead
        _book_one_off(db, review, employee, now)
        return
    review.meeting_start, review.meeting_end = start, start + timedelta(minutes=settings.PERF_REVIEW_MEETING_MINUTES)
    review.meeting_event_id, review.meeting_join_url = series.event_id, series.join_url
    review.status, review.meeting_note = "SCHEDULED", None


def _book_one_off(db: Session, review: PerformanceReview, employee: Employee, now: datetime) -> None:
    """The first time free for the reviewer and the employee before the due date (else the next free time),
    booked as a recorded Teams meeting. Why it could not be booked is kept on the review."""
    from app.services import performance_teams
    from app.services.interview_slot_service import free_slots

    reviewer = db.query(Users).filter(Users.UserID == review.reviewer_user_id).first()
    person = db.query(Users).filter(Users.UserID == employee.wros_user_id).first() if employee.wros_user_id else None
    minutes = settings.PERF_REVIEW_MEETING_MINUTES
    due_end = datetime.combine(review.due_date, datetime.max.time())
    slots = (free_slots(db, [reviewer, person], None, now=now, count=1, until=due_end, minutes=minutes)
             or free_slots(db, [reviewer, person], None, now=now, count=1, minutes=minutes))
    if not slots:
        review.meeting_note = "No time free for both before the due date or in the next weeks: not booked yet."
        return
    start, end = slots[0]
    name = f"{employee.first_name} {employee.last_name}".strip()
    try:
        event_id, join_url = performance_teams.book_meeting(
            subject=f"{LEVEL_LABEL[review.level]} review: {name}",
            body_html=(f"<p>{LEVEL_LABEL[review.level]} review with {name} for {review.period_start:%d %b} - "
                       f"{review.period_end:%d %b}. It is recorded and transcribed; the recording and transcript "
                       "are kept with the review on the employee's record.</p>"),
            start=start, end=end, timezone="UTC",
            attendee_emails=[e for e in (reviewer.UserEmail if reviewer else None, employee.email) if e])
    except performance_teams.GraphError as exc:
        review.meeting_note = f"Could not book the review meeting: {exc}"
        logger.error(f"[Performance] review {review.id}: {review.meeting_note}")
        return
    if join_url:
        performance_teams.record_and_transcribe(join_url)
    review.meeting_start, review.meeting_end = start, end
    review.meeting_event_id, review.meeting_join_url = event_id, join_url
    review.status, review.meeting_note = "SCHEDULED", None


def _fetch_transcript(review: PerformanceReview) -> None:
    from app.services import performance_teams

    try:
        text = performance_teams.fetch_occurrence_transcript(review.meeting_join_url, review.meeting_start,
                                                             review.meeting_end)
    except performance_teams.GraphError as exc:
        review.recording_fetch_error = f"Transcript: {exc}"
        logger.error(f"[Performance] review {review.id} transcript: {exc}")
        return
    if text:
        review.transcript_text, review.transcript_fetched_at = text, datetime.utcnow()


def _fetch_recording(review: PerformanceReview) -> None:
    from app.services import performance_teams

    try:
        data = performance_teams.fetch_occurrence_recording(review.meeting_join_url, review.meeting_start,
                                                            review.meeting_end, settings.PERF_REVIEW_RECORDING_MAX_BYTES)
    except performance_teams.GraphError as exc:
        review.recording_fetch_error = str(exc)
        logger.error(f"[Performance] review {review.id} recording: {exc}")
        return
    if data is None:
        review.recording_fetch_error = "Teams has no recording for this meeting yet"
        return
    store_recording(review, data, ".mp4", "TEAMS")


def run_performance_reviews(db: Session, today: Optional[date] = None, now: Optional[datetime] = None) -> Dict:
    """Scheduled job performance_reviews. Idempotent per employee, level and period."""
    today = today or date.today()
    now = now or datetime.utcnow()
    result = {"opened": 0, "no_reviewer": 0, "booked": 0, "recordings": 0, "missed": 0, "failed": 0}

    for employee in db.query(Employee).filter(Employee.status.in_(REVIEWED_STATUSES),
                                              Employee.joining_date <= today).all():
        plan = review_plan(db, employee)
        if not plan:
            result["no_reviewer"] += 1
            continue
        for level, reviewer in plan:
            start, _end = period(level, employee, today)
            if db.query(PerformanceReview.id).filter(
                    PerformanceReview.employee_id == employee.id, PerformanceReview.level == level,
                    PerformanceReview.period_start == start).first():
                continue
            try:
                _open_review(db, employee, level, reviewer, today)
                db.commit()
                result["opened"] += 1
            except Exception as exc:  # one employee must not stop the others; logged and counted
                db.rollback()
                logger.error(f"[Performance] {employee.id} {level}: {exc}", exc_info=True)
                result["failed"] += 1

    # reviews of people no longer reviewed (notice, exit) are cancelled with their tasks
    for review in db.query(PerformanceReview).join(Employee, Employee.id == PerformanceReview.employee_id).filter(
            PerformanceReview.status.in_(("PENDING", "SCHEDULED")), Employee.status.notin_(REVIEWED_STATUSES)).all():
        review.status = "CANCELLED"
        _close_task(db, review)
    db.commit()
    # open reviews by someone who is not (or no longer) the person's reporting manager are cancelled with their
    # tasks: a BU head or partner keeps only their direct reports (CEO 2026-12-01)
    result["withdrawn"] = 0
    for review in db.query(PerformanceReview).filter(PerformanceReview.status.in_(("PENDING", "SCHEDULED"))).all():
        employee = db.query(Employee).filter(Employee.id == review.employee_id).first()
        if employee is None or employee.status not in REVIEWED_STATUSES:
            continue
        if (review.level, review.reviewer_user_id) not in {(lv, r.UserID) for lv, r in review_plan(db, employee)}:
            review.status = "CANCELLED"
            _close_task(db, review)
            result["withdrawn"] += 1
    db.commit()

    if settings.PERF_REVIEW_TEAMS_ENABLED:
        # every review still without a meeting is tried again each run (a failure is recorded, never final), the
        # missed ones too: the review still has to happen (#741)
        for review in db.query(PerformanceReview).filter(PerformanceReview.status.in_(("PENDING", "MISSED")),
                                                         PerformanceReview.meeting_start.is_(None)).all():
            employee = db.query(Employee).filter(Employee.id == review.employee_id).first()
            try:
                _schedule(db, review, employee, now)
                db.commit()
            except Exception as exc:  # one pair's booking must not stop the others; recorded on the review
                db.rollback()
                logger.error(f"[Performance] review {review.id}: {exc}", exc_info=True)
            result["booked"] += int(review.status == "SCHEDULED")

    if settings.PERF_REVIEW_FETCH_RECORDINGS:
        for review in db.query(PerformanceReview).filter(
                PerformanceReview.meeting_join_url.isnot(None), PerformanceReview.meeting_end < now,
                (PerformanceReview.recording_path.is_(None) & PerformanceReview.recording_url.is_(None))
                | PerformanceReview.transcript_text.is_(None)).all():
            if review.recording_path is None and review.recording_url is None:
                _fetch_recording(review)
            if review.transcript_text is None:
                _fetch_transcript(review)
            db.commit()
            result["recordings"] += int(review.recording_path is not None)
            result["transcripts"] = result.get("transcripts", 0) + int(review.transcript_text is not None)

    for review in db.query(PerformanceReview).filter(PerformanceReview.status.in_(("PENDING", "SCHEDULED")),
                                                     PerformanceReview.due_date < today).all():
        review.status = "MISSED"
        result["missed"] += 1
    db.commit()
    logger.info(f"[Performance] {result}")
    return result
