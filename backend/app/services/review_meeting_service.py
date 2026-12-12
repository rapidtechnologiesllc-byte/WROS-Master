"""Performance review meetings: when to hold them, booking, moving and cancelling them (#755, CEO 2026-12-12).

"All the reporting manager tasks are for the same day and time, it has to be round robin, first see the manager and
employee time zones, then check their calendar for availability then schedule ... we are a global team and based on
employee location we need to drive this."

- Working hours come from where each person works: their company's country (employees.company_id ->
  locations.country) and its work_hours_rules row (India 13:00-22:00 IST, US 08:00-17:00 Eastern, editable). Someone
  without an employee record (a leader's login) is placed by their own time zone. A pair in India and the US meets in
  the overlap of both working days; a pair in one country inside their shared hours.
- Both calendars are checked: review meetings and interviews already in WROS, and each person's Outlook busy times
  when Microsoft Graph is set up. A calendar that cannot be read stops the booking (it is recorded and tried again),
  never a blind booking.
- Spread out: a reviewer has at most PERF_REVIEW_MAX_PER_DAY review meetings a day (their own day), never two at
  once; the job books pairs round robin across reviewers.
- One meeting per employee and reviewer: the latest open review. Older missed periods are covered by it.
- A person can cancel, move or change a meeting in WROS; Outlook tells the attendees. One a person cancelled is not
  booked again automatically until someone books it.

Times are naive UTC (the storage convention); Graph is told the zone is UTC and shows each attendee their own time.
"""
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.employee import Employee
from app.models.location import Location
from app.models.performance import PerformanceReview
from app.models.user import Users
from app.models.work_hours import WorkHoursRule

logger = logging.getLogger(__name__)

Span = Tuple[datetime, datetime]


class MeetingRefused(ValueError):
    """The request cannot be done as asked (a time in the past, a clash, nothing booked): the message says why."""


class CalendarUnreadable(RuntimeError):
    """Someone's Outlook calendar could not be read, so no time is offered or booked blind."""


@dataclass
class Hours:
    zone: str
    start: time
    end: time
    country: Optional[str]

    @property
    def label(self) -> str:
        return f"{self.start:%H:%M}-{self.end:%H:%M} {self.zone}"


def _clock(text: str) -> time:
    hour, minute = (text or "0:0").split(":")
    return time(int(hour), int(minute))


def _zone_country(zone: Optional[str]) -> Optional[str]:
    if not zone:
        return None
    import pytz

    for code, zones in pytz.country_timezones.items():
        if zone in zones:
            return code.upper()
    return None


def _company_country(db: Session, employee: Optional[Employee]) -> Optional[str]:
    if employee is None or not employee.company_id:
        return None
    company = db.query(Location).filter(Location.id == employee.company_id).first()
    if company is None or not company.country:
        return None
    from app.services.candidate_timezone import country_for_location

    code = country_for_location(company.country)
    return code if code and code != "OTHER" else None


def hours_for(db: Session, tenant_id: int, user: Optional[Users] = None,
              employee: Optional[Employee] = None) -> Hours:
    """When this person works: their company's country rule; a time zone of their own in that same country (e.g. a US
    employee on the west coast) keeps the rule's hours in their zone. Without a company, their own zone decides."""
    if employee is None and user is not None:
        employee = db.query(Employee).filter(Employee.wros_user_id == user.UserID).first()
    if user is None and employee is not None and employee.wros_user_id:
        user = db.query(Users).filter(Users.UserID == employee.wros_user_id).first()
    own_zone = user.timezone if user is not None else None
    country = _company_country(db, employee) or _zone_country(own_zone)
    rule = None
    if country:
        rule = db.query(WorkHoursRule).filter(WorkHoursRule.tenant_id == tenant_id, WorkHoursRule.enabled.is_(True),
                                              WorkHoursRule.country_code == country).first()
    if rule is None:
        return Hours(own_zone or settings.INTERVIEW_DEFAULT_TIMEZONE, time(settings.INTERVIEW_WORKDAY_START_HOUR),
                     time(settings.INTERVIEW_WORKDAY_END_HOUR), country)
    zone = own_zone if own_zone and own_zone != rule.timezone and _zone_country(own_zone) == country else rule.timezone
    return Hours(zone, _clock(rule.start_time), _clock(rule.end_time), country)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=dt_timezone.utc)


def _naive(value: datetime) -> datetime:
    return _aware(value).astimezone(dt_timezone.utc).replace(tzinfo=None)


def working_windows(hours: Hours, first: date, last: date) -> List[Span]:
    """Each working day's hours in UTC (weekends left out), first..last in the person's own days."""
    zone = ZoneInfo(hours.zone)
    windows, day = [], first
    while day <= last:
        if day.weekday() not in settings.INTERVIEW_WEEKEND_DAYS:
            start = datetime.combine(day, hours.start, tzinfo=zone)
            end = datetime.combine(day + timedelta(days=1) if hours.end <= hours.start else day, hours.end, tzinfo=zone)
            windows.append((start.astimezone(dt_timezone.utc), end.astimezone(dt_timezone.utc)))
        day += timedelta(days=1)
    return windows


def _intersect(a: List[Span], b: List[Span]) -> List[Span]:
    out = [(max(s1, s2), min(e1, e2)) for s1, e1 in a for s2, e2 in b if max(s1, s2) < min(e1, e2)]
    return sorted(out)


@dataclass
class Pair:
    review: PerformanceReview
    employee: Employee
    reviewer: Optional[Users]
    person: Optional[Users]  # the employee's login, when they have one


def pair_for(db: Session, review: PerformanceReview) -> Pair:
    employee = db.query(Employee).filter(Employee.id == review.employee_id).first()
    reviewer = db.query(Users).filter(Users.UserID == review.reviewer_user_id).first()
    person = (db.query(Users).filter(Users.UserID == employee.wros_user_id).first()
              if employee is not None and employee.wros_user_id else None)
    return Pair(review, employee, reviewer, person)


def _emails(pair: Pair) -> List[str]:
    found = []
    for email in ((pair.reviewer.UserEmail if pair.reviewer else None), pair.employee.email if pair.employee else None):
        if email and email.lower() not in {e.lower() for e in found}:
            found.append(email)
    return found


def _wros_busy(db: Session, pair: Pair, start: datetime, end: datetime) -> List[Span]:
    """Review meetings and interviews already booked in WROS for either person (this review's own meeting left out)."""
    from app.services.interview_slot_service import _db_busy

    user_ids = {u.UserID for u in (pair.reviewer, pair.person) if u is not None}
    reviewer_employee = (db.query(Employee.id).filter(Employee.wros_user_id == pair.review.reviewer_user_id).first()
                         if pair.review.reviewer_user_id else None)
    employee_ids = {pair.employee.id} | ({reviewer_employee[0]} if reviewer_employee else set())
    rows = (db.query(PerformanceReview.meeting_start, PerformanceReview.meeting_end)
            .filter(PerformanceReview.id != pair.review.id, PerformanceReview.status == "SCHEDULED",
                    PerformanceReview.meeting_start.isnot(None), PerformanceReview.meeting_start < _naive(end),
                    PerformanceReview.meeting_end > _naive(start),
                    PerformanceReview.reviewer_user_id.in_(user_ids) | PerformanceReview.employee_id.in_(employee_ids))
            .all())
    busy = [(_aware(s), _aware(e)) for s, e in rows if s and e]
    for user in (pair.reviewer, pair.person):
        if user is not None:
            busy += _db_busy(db, user, None, start, end)
    return busy


def _outlook_busy(pair: Pair, start: datetime, end: datetime, graph_call=None) -> List[Span]:
    """Each person's Outlook busy times. Raises CalendarUnreadable when a calendar cannot be read."""
    from app.core.graph_auth import GraphServiceAuth
    from app.services.calendar_matching_service import get_interviewer_busy_events

    if graph_call is None and not GraphServiceAuth.is_configured():
        return []
    own = ((_aware(pair.review.meeting_start), _aware(pair.review.meeting_end))
           if pair.review.meeting_start and pair.review.meeting_end else None)
    busy = []
    for email in _emails(pair):
        try:
            spans = get_interviewer_busy_events(email, start, end, graph_call=graph_call)
        except Exception as exc:
            raise CalendarUnreadable(f"{email}'s Outlook calendar could not be read: {exc}") from exc
        busy += [(_aware(s), _aware(e)) for s, e in spans if (_aware(s), _aware(e)) != own]  # its own meeting moves
    return busy


def _per_day(db: Session, pair: Pair, hours: Hours, start: datetime, end: datetime) -> Dict[date, int]:
    """How many review meetings the reviewer already has on each of their own days."""
    zone = ZoneInfo(hours.zone)
    counts: Dict[date, int] = {}
    for (when,) in (db.query(PerformanceReview.meeting_start)
                    .filter(PerformanceReview.reviewer_user_id == pair.review.reviewer_user_id,
                            PerformanceReview.id != pair.review.id, PerformanceReview.status == "SCHEDULED",
                            PerformanceReview.meeting_start >= _naive(start) - timedelta(days=1),
                            PerformanceReview.meeting_start < _naive(end) + timedelta(days=1))):
        day = _aware(when).astimezone(zone).date()
        counts[day] = counts.get(day, 0) + 1
    return counts


def _hours_pair(db: Session, pair: Pair) -> Tuple[Hours, Hours]:
    tenant = pair.review.tenant_id
    return (hours_for(db, tenant, user=pair.reviewer),
            hours_for(db, tenant, user=pair.person, employee=pair.employee))


def find_times(db: Session, pair: Pair, *, now: datetime, count: int = 3, until: Optional[datetime] = None,
               minutes: Optional[int] = None, one_per_day: bool = True, graph_call=None) -> List[Span]:
    """Up to `count` times both are working and free, earliest first, the reviewer's daily limit kept."""
    minutes = minutes or settings.PERF_REVIEW_MEETING_MINUTES
    start = _aware(now) + timedelta(hours=settings.PERF_REVIEW_MIN_LEAD_HOURS)
    end = _aware(now) + timedelta(days=settings.PERF_REVIEW_HORIZON_DAYS)
    if until is not None:
        end = min(end, _aware(until))
    if end <= start:
        return []
    reviewer_hours, employee_hours = _hours_pair(db, pair)
    first, last = (start - timedelta(days=1)).date(), (end + timedelta(days=1)).date()
    windows = _intersect(working_windows(reviewer_hours, first, last), working_windows(employee_hours, first, last))
    windows = [(max(s, start), min(e, end)) for s, e in windows if max(s, start) < min(e, end)]
    if not windows:
        return []
    from app.services.calendar_matching_service import invert_busy_to_free
    from app.services.interview_slot_service import _round_up

    busy = _wros_busy(db, pair, start, end) + _outlook_busy(pair, start, end, graph_call)
    per_day = _per_day(db, pair, reviewer_hours, start, end)
    reviewer_zone = ZoneInfo(reviewer_hours.zone)
    duration = timedelta(minutes=minutes)
    found: List[Span] = []
    days = set()
    for window_start, window_end in windows:
        for free_start, free_end in invert_busy_to_free(busy, window_start, window_end):
            slot = _round_up(free_start, settings.INTERVIEW_SLOT_STEP_MINUTES)
            while slot + duration <= free_end:
                day = slot.astimezone(reviewer_zone).date()
                if per_day.get(day, 0) < settings.PERF_REVIEW_MAX_PER_DAY and not (one_per_day and day in days):
                    found.append((_naive(slot), _naive(slot + duration)))
                    days.add(day)
                    if len(found) >= count:
                        return found
                    if one_per_day:
                        break
                slot += duration
    return found


def problems_with(db: Session, pair: Pair, start: datetime, end: datetime, *, now: datetime,
                  graph_call=None) -> List[str]:
    """Why a time someone picked does not suit: past, outside either person's working hours, a clash, or the
    reviewer's daily limit. Empty when it suits."""
    start, end = _aware(start), _aware(end)
    if start <= _aware(now):
        return ["That time has passed."]
    issues = []
    reviewer_hours, employee_hours = _hours_pair(db, pair)
    names = (pair.reviewer.UserName if pair.reviewer else "The reviewer",
             f"{pair.employee.first_name} {pair.employee.last_name}".strip())
    for name, hours in zip(names, (reviewer_hours, employee_hours)):
        local = start.astimezone(ZoneInfo(hours.zone))
        windows = working_windows(hours, local.date() - timedelta(days=1), local.date() + timedelta(days=1))
        if not any(s <= start and end <= e for s, e in windows):
            issues.append(f"{name} works {hours.label}; this is {local:%a %d %b %H:%M} for them.")
    busy = _wros_busy(db, pair, start, end) + _outlook_busy(pair, start, end, graph_call)
    if any(s < end and start < e for s, e in busy):
        issues.append("One of them is already busy then (another meeting or interview).")
    day = start.astimezone(ZoneInfo(reviewer_hours.zone)).date()
    if _per_day(db, pair, reviewer_hours, start, end).get(day, 0) >= settings.PERF_REVIEW_MAX_PER_DAY:
        issues.append(f"{names[0]} already has {settings.PERF_REVIEW_MAX_PER_DAY} review meetings that day.")
    return issues


def _text(pair: Pair, note: Optional[str] = None) -> Tuple[str, str]:
    from app.services.performance_service import LEVEL_LABEL

    review, employee = pair.review, pair.employee
    name = f"{employee.first_name} {employee.last_name}".strip()
    body = (f"<p>{LEVEL_LABEL[review.level]} review with {name} for {review.period_start:%d %b} - "
            f"{review.period_end:%d %b}. It is recorded and transcribed; the recording and transcript are kept with "
            "the review on the employee's record.</p>")
    if note:
        from html import escape

        body += f"<p>{escape(note)}</p>"
    return f"{LEVEL_LABEL[review.level]} review: {name}", body


def _shared(db: Session, review: PerformanceReview) -> bool:
    """The event is also another review's (an old recurring series): it is left alone, not moved or cancelled."""
    return bool(review.meeting_event_id) and db.query(PerformanceReview.id).filter(
        PerformanceReview.id != review.id, PerformanceReview.meeting_event_id == review.meeting_event_id,
        PerformanceReview.status.in_(("PENDING", "SCHEDULED"))).first() is not None


def book(db: Session, pair: Pair, start: datetime, end: datetime, *, note: Optional[str] = None) -> PerformanceReview:
    """Put the meeting at start..end: moved when it has its own meeting, otherwise booked. Raises GraphError."""
    from app.services import performance_teams

    review = pair.review
    subject, body = _text(pair, note)
    if review.meeting_event_id and not _shared(db, review):
        performance_teams.update_meeting(review.meeting_event_id, start=_naive(start), end=_naive(end),
                                         timezone="UTC", body_html=body)
    else:
        review.meeting_event_id, review.meeting_join_url = performance_teams.book_meeting(
            subject=subject, body_html=body, start=_naive(start), end=_naive(end), timezone="UTC",
            attendee_emails=_emails(pair))
        if review.meeting_join_url:
            performance_teams.record_and_transcribe(review.meeting_join_url)
    review.meeting_start, review.meeting_end = _naive(start), _naive(end)
    review.status, review.meeting_note = "SCHEDULED", None
    review.meeting_cancelled_at = review.meeting_cancelled_by = None
    return review


def cancel(db: Session, review: PerformanceReview, *, reason: str, by: Optional[Users] = None,
           today: Optional[date] = None) -> PerformanceReview:
    """Cancel its meeting (Outlook tells the attendees) and clear it. A person's cancel stops automatic rebooking."""
    from app.services import performance_teams

    if not review.meeting_start and not review.meeting_event_id:
        raise MeetingRefused("This review has no meeting to cancel.")
    if review.meeting_event_id and not _shared(db, review):
        performance_teams.cancel_meeting(review.meeting_event_id, reason)
    today = today or date.today()
    review.meeting_start = review.meeting_end = None
    review.meeting_event_id = review.meeting_join_url = None
    if review.status == "SCHEDULED":
        review.status = "PENDING" if review.due_date >= today else "MISSED"
    who = (by.UserName or by.UserEmail) if by is not None else "WROS"
    review.meeting_note = f"Meeting cancelled by {who}: {reason}"
    if by is not None:
        review.meeting_cancelled_at, review.meeting_cancelled_by = datetime.utcnow(), by.UserID
    return review


def auto_book(db: Session, *, now: datetime, today: date, graph_call=None, dry_run: bool = False) -> int:
    """Book the reviews that need a meeting, one per employee and reviewer, round robin across reviewers. Each pair's
    failure is recorded on its review and tried again next run. Returns how many were booked. dry_run: the times are
    put on the reviews (so later pairs see them) but nothing is sent or committed; the caller rolls back."""
    from app.services import performance_teams
    from app.services.performance_service import AUTO_BOOK_DAYS_BEFORE_DUE

    open_reviews = (db.query(PerformanceReview)
                    .filter(PerformanceReview.status.in_(("PENDING", "MISSED")), PerformanceReview.meeting_start.is_(None))
                    .order_by(PerformanceReview.period_end.desc()).all())
    latest: Dict[Tuple[str, str], PerformanceReview] = {}
    overdue = set()  # pairs with a missed review: their one meeting is a catch-up, booked now
    for review in open_reviews:
        key = (review.employee_id, review.reviewer_user_id)
        if review.status == "MISSED":
            overdue.add(key)
        if key not in latest:
            latest[key] = review
        elif not (review.meeting_note or "").startswith("Covered by"):
            review.meeting_note = (f"Covered by the meeting for the {latest[key].period_start:%d %b} - "
                                   f"{latest[key].period_end:%d %b} review: one meeting per pair.")
    upcoming = {(e, r) for e, r in db.query(PerformanceReview.employee_id, PerformanceReview.reviewer_user_id).filter(
        PerformanceReview.status == "SCHEDULED", PerformanceReview.meeting_start >= _naive(now))}
    due = [r for key, r in latest.items() if key not in upcoming and r.meeting_cancelled_at is None and (
        key in overdue or r.due_date - timedelta(days=AUTO_BOOK_DAYS_BEFORE_DUE) <= today)]
    # round robin: everyone's first review before anyone's second, the most overdue first within a round
    by_reviewer: Dict[str, List[PerformanceReview]] = {}
    for review in sorted(due, key=lambda r: r.due_date):
        by_reviewer.setdefault(review.reviewer_user_id, []).append(review)
    order = [queue[i] for i in range(max((len(q) for q in by_reviewer.values()), default=0))
             for queue in by_reviewer.values() if i < len(queue)]
    booked = 0
    for review in order:
        pair = pair_for(db, review)
        if pair.employee is None or pair.reviewer is None:
            continue
        try:
            due_end = datetime.combine(review.due_date, time.max)
            times = find_times(db, pair, now=now, count=1, until=due_end, graph_call=graph_call) or find_times(db, pair, now=now, count=1,
                                                                         graph_call=graph_call)
            if not times:
                review.meeting_note = (f"No time in the next {settings.PERF_REVIEW_HORIZON_DAYS} days when both work "
                                       "and are free: not booked yet.")
            elif dry_run:
                review.meeting_start, review.meeting_end = times[0]
                review.status = "SCHEDULED"
                booked += 1
            else:
                book(db, pair, *times[0])
                booked += 1
            db.flush() if dry_run else db.commit()
        except (performance_teams.GraphError, CalendarUnreadable) as exc:
            # raised before anything on the review changed (Outlook is asked first), so only the reason is kept
            review.meeting_note = f"Could not book the review meeting: {exc}"
            db.flush() if dry_run else db.commit()
            logger.error(f"[ReviewMeeting] review {review.id}: {review.meeting_note}")
    return booked
