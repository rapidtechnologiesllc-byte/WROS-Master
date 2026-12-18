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
- Consent (#776, CEO 2026-12-16): Flash never books a review meeting on its own. It proposes a time; the reviewer
  AND the employee must each accept it before it is put in Outlook. A decline clears it.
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


def _extended(hours: Hours, first: date, last: date) -> List[Span]:
    """The person's local day from PERF_EXTENDED_START_HOUR to PERF_EXTENDED_END_HOUR (#780 overnight rule)."""
    zone = ZoneInfo(hours.zone)
    spans, day = [], first
    while day <= last:
        start = datetime.combine(day, time(settings.PERF_EXTENDED_START_HOUR), tzinfo=zone)
        end_day = day + timedelta(days=1) if settings.PERF_EXTENDED_END_HOUR <= settings.PERF_EXTENDED_START_HOUR else day
        end = datetime.combine(end_day, time(settings.PERF_EXTENDED_END_HOUR), tzinfo=zone)
        spans.append((start.astimezone(dt_timezone.utc), end.astimezone(dt_timezone.utc)))
        day += timedelta(days=1)
    return spans


def allowed_windows(reviewer: Hours, employee: Hours, first: date, last: date) -> List[Span]:
    """When a meeting may run: both in working hours, or one in working hours and the other in their extended day."""
    rw, ew = working_windows(reviewer, first, last), working_windows(employee, first, last)
    re_, ee = _extended(reviewer, first, last), _extended(employee, first, last)
    # both in their extended day covers the cross-time-zone evening call (CEO 2026-12-17)
    return sorted(set(_intersect(rw, ew) + _intersect(rw, ee) + _intersect(re_, ew) + _intersect(re_, ee)))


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
    # booked meetings and times still waiting for both to accept (#776) both hold the time
    rows = []
    for start_col, end_col, status_ok in ((PerformanceReview.meeting_start, PerformanceReview.meeting_end, True),
                                          (PerformanceReview.proposed_start, PerformanceReview.proposed_end, False)):
        query = db.query(start_col, end_col).filter(
            PerformanceReview.id != pair.review.id, start_col.isnot(None), start_col < _naive(end),
            end_col > _naive(start),
            PerformanceReview.reviewer_user_id.in_(user_ids) | PerformanceReview.employee_id.in_(employee_ids))
        rows += query.filter(PerformanceReview.status == "SCHEDULED").all() if status_ok else \
            query.filter(PerformanceReview.status.in_(("PENDING", "MISSED"))).all()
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
    whens = []
    for column in (PerformanceReview.meeting_start, PerformanceReview.proposed_start):  # proposals count too (#776)
        whens += [when for (when,) in (db.query(column)
                  .filter(PerformanceReview.reviewer_user_id == pair.review.reviewer_user_id,
                          PerformanceReview.id != pair.review.id,
                          PerformanceReview.status.in_(("SCHEDULED", "PENDING", "MISSED")) if column is PerformanceReview.proposed_start
                          else PerformanceReview.status == "SCHEDULED",
                          column.isnot(None),
                          column >= _naive(start) - timedelta(days=1),
                          column < _naive(end) + timedelta(days=1)))]
    for when in whens:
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
    all_windows = allowed_windows(reviewer_hours, employee_hours, first, last)
    working = _intersect(working_windows(reviewer_hours, first, last), working_windows(employee_hours, first, last))
    # Suggestions stay in working hours; the evening windows fill in only when working hours run out (#780)
    passes = [working, all_windows]
    from app.services.calendar_matching_service import invert_busy_to_free
    from app.services.interview_slot_service import _round_up

    busy = _wros_busy(db, pair, start, end) + _outlook_busy(pair, start, end, graph_call)
    per_day = _per_day(db, pair, reviewer_hours, start, end)
    reviewer_zone = ZoneInfo(reviewer_hours.zone)
    duration = timedelta(minutes=minutes)
    found: List[Span] = []
    days = set()
    for windows in passes:
        windows = [(max(s, start), min(e, end)) for s, e in windows if max(s, start) < min(e, end)]
        for window_start, window_end in windows:
            for free_start, free_end in invert_busy_to_free(busy, window_start, window_end):
                slot = _round_up(free_start, settings.INTERVIEW_SLOT_STEP_MINUTES)
                while slot + duration <= free_end:
                    day = slot.astimezone(reviewer_zone).date()
                    if per_day.get(day, 0) < settings.PERF_REVIEW_MAX_PER_DAY and not (one_per_day and day in days):
                        found.append((_naive(slot), _naive(slot + duration)))
                        days.add(day)
                        per_day[day] = per_day.get(day, 0) + 1  # the cap counts slots found in this search too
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
    first, last = start.date() - timedelta(days=1), end.date() + timedelta(days=1)
    windows = allowed_windows(reviewer_hours, employee_hours, first, last)
    if not any(s <= start and end <= e for s, e in windows):
        issues.append(f"{names[0]} works {reviewer_hours.label} and {names[1]} works {employee_hours.label}: "
                      f"this is {start.astimezone(ZoneInfo(reviewer_hours.zone)):%a %d %b %H:%M} for {names[0]} and "
                      f"{start.astimezone(ZoneInfo(employee_hours.zone)):%a %d %b %H:%M} for {names[1]}.")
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


def _party(pair: Pair, user: Users) -> Optional[str]:
    """Which side of the meeting this person is: the reviewer, the employee (their own login), or neither."""
    if user.UserID == pair.review.reviewer_user_id:
        return "reviewer"
    if pair.person is not None and user.UserID == pair.person.UserID:
        return "employee"
    return None


def _lock(db: Session, review: PerformanceReview) -> PerformanceReview:
    """#780 (design item 1): answers to one proposal are serialised, so two accepts cannot both book."""
    db.flush()  # this transaction's own answers are written first, so the reload below keeps them
    return (db.query(PerformanceReview).filter(PerformanceReview.id == review.id).with_for_update()
            .populate_existing().one())


def _proposal(review: PerformanceReview, now: Optional[datetime] = None) -> Optional[Span]:
    """The time waiting to be answered; None when there is none or it has expired (#780, item 4)."""
    if review.proposed_start is None or review.proposed_end is None:
        return None
    now = now or datetime.utcnow()
    if review.proposed_expires_at is not None and review.proposed_expires_at <= now:
        return None
    return _aware(review.proposed_start), _aware(review.proposed_end)


def _expire(review: PerformanceReview, now: datetime) -> None:
    """A proposal nobody answered in time is dropped so the pair can be proposed again (#780, item 4)."""
    if review.proposed_start is not None and _proposal(review, now) is None:
        review.meeting_note = "The proposed time expired without an answer: a new time will be proposed."
        review.proposed_start = review.proposed_end = review.proposed_by = None
        review.proposed_expires_at = None
        review.reviewer_consent_at = review.employee_consent_at = None


def _tasks_key(review: PerformanceReview) -> str:
    return f"Review meeting {review.id[:8]}:"


def _ask_other_party(db: Session, pair: Pair, proposer: str) -> None:
    """One open task per party for this review (#780, item 5), updated when the time changes."""
    from app.models.task import Task
    from app.services.task_service import create_task

    review = pair.review
    start, _end = _proposal(review) or (None, None)
    when = f"{start:%a %d %b %H:%M} UTC" if start else "(no time)"
    name = f"{pair.employee.first_name} {pair.employee.last_name}".strip() if pair.employee else "the employee"
    for party, user_id in (("reviewer", review.reviewer_user_id),
                           ("employee", pair.person.UserID if pair.person else None)):
        consent = review.reviewer_consent_at if party == "reviewer" else review.employee_consent_at
        if consent is not None or not user_id:
            continue
        title = f"{_tasks_key(review)} accept {name} at {when}"[:300]
        description = (f"A review meeting is proposed for {when} (by {proposer}). It is booked in Outlook only once "
                       "the reviewer and the employee have both accepted, or a counter-proposed time is checked. "
                       "Accept, decline or name another time in WROS.")
        open_task = (db.query(Task).filter(Task.assigned_to_user_id == user_id, Task.status != "COMPLETED",
                                           Task.title.like(f"{_tasks_key(review)}%")).first())
        if open_task is not None:
            open_task.title, open_task.description = title, description
        else:
            create_task(db, title=title, tenant_id=review.tenant_id, description=description, priority="HIGH",
                        assigned_to_user_id=user_id, task_type="GENERAL")


def _close_meeting_tasks(db: Session, review: PerformanceReview) -> None:
    from app.models.task import Task

    for task in db.query(Task).filter(Task.title.like(f"{_tasks_key(review)}%"), Task.status != "COMPLETED"):
        task.status, task.completed_at = "COMPLETED", datetime.utcnow()


def propose(db: Session, pair: Pair, start: datetime, end: datetime, *, by: Optional[Users] = None,
            note: Optional[str] = None) -> PerformanceReview:
    """Put a time forward for both to accept. Nothing is booked yet. The proposer accepts it themselves; a time with
    no proposer (Flash) needs both. When both have accepted it is booked (_confirm)."""
    review = _lock(db, pair.review)
    pair.review = review
    review.proposed_start, review.proposed_end = _naive(start), _naive(end)
    review.proposed_by = by.UserID if by is not None else "WROS"
    review.proposed_expires_at = datetime.utcnow() + timedelta(hours=settings.PERF_PROPOSAL_EXPIRY_HOURS)
    review.reviewer_consent_at = review.employee_consent_at = None
    who = (by.UserName or by.UserEmail) if by is not None else "Flash"
    review.meeting_note = (f"Proposed {_naive(start):%a %d %b %H:%M} UTC by {who}: waiting for the reviewer and "
                           "the employee to accept." + (f" {note}" if note else ""))
    if by is not None:
        party = _party(pair, by)
        if party == "reviewer":
            review.reviewer_consent_at = datetime.utcnow()
        elif party == "employee":
            review.employee_consent_at = datetime.utcnow()
    _ask_other_party(db, pair, who)
    if review.reviewer_consent_at and review.employee_consent_at:
        return _confirm(db, pair)
    return review


def respond(db: Session, pair: Pair, user: Users, *, accept: bool,
            counter: Optional[Span] = None, now: Optional[datetime] = None, graph_call=None) -> PerformanceReview:
    """The reviewer or the employee answers the proposed time. Accept: booked once both have accepted. Decline: the
    pair waits out a cooldown. Counter (#780, item 6): a time they name is checked against the proposer's calendar
    and both working hours; if free it is booked straight away, and the proposer can reschedule it."""
    now = now or datetime.utcnow()
    review = _lock(db, pair.review)
    pair.review = review
    party = _party(pair, user)
    if party is None:
        raise MeetingRefused("Only the reviewer or the employee can answer this proposal")
    _expire(review, now)
    if _proposal(review, now) is None:
        raise MeetingRefused("No time is waiting to be answered (it may have expired)")
    name = user.UserName or user.UserEmail
    if counter is not None:
        start, end = _aware(counter[0]), _aware(counter[1])
        problems = problems_with(db, pair, start, end, now=now, graph_call=graph_call)
        if problems:
            raise MeetingRefused("That time does not suit: " + " ".join(problems))
        review.proposed_start, review.proposed_end = _naive(start), _naive(end)
        review.proposed_by = user.UserID
        review.reviewer_consent_at = review.employee_consent_at = now  # the counter-proposal is both parties' choice
        review.meeting_note = f"{name} chose {_naive(start):%a %d %b %H:%M} UTC; booked. Reschedule it if it does not suit."
        _ask_other_party_about_booking(db, pair, name)
        return _confirm(db, pair)
    if not accept:
        review.proposed_start = review.proposed_end = review.proposed_by = None
        review.proposed_expires_at = None
        review.reviewer_consent_at = review.employee_consent_at = None
        review.proposal_declined_at = now
        review.meeting_note = (f"Declined by {name}: no new time is proposed for "
                               f"{settings.PERF_DECLINE_COOLDOWN_DAYS} days.")
        _close_meeting_tasks(db, review)
        return review
    if party == "reviewer":
        review.reviewer_consent_at = now
    else:
        review.employee_consent_at = now
    if review.reviewer_consent_at and review.employee_consent_at:
        return _confirm(db, pair)
    return review


def _ask_other_party_about_booking(db: Session, pair: Pair, chooser: str) -> None:
    """The proposer is told a counter-proposed time was booked, and can reschedule it (#780, item 6)."""
    from app.services.task_service import create_task

    review = pair.review
    start, _end = _proposal(review, datetime.utcnow() + timedelta(days=0)) or (None, None)
    create_task(db, title=f"Review meeting {review.id[:8]}: booked at {chooser}'s time"[:300], tenant_id=review.tenant_id,
                description=f"{chooser} chose {start:%a %d %b %H:%M} UTC. It is in Outlook now. Reschedule it "
                            "from the review screen if it does not suit.",
                priority="MEDIUM", assigned_to_user_id=review.reviewer_user_id, task_type="GENERAL")


def _confirm(db: Session, pair: Pair) -> PerformanceReview:
    """Both have accepted: put the meeting in Outlook and save it. If the save fails after Outlook booked, the Outlook
    event is cancelled so no orphan meeting is left (#780, item 2)."""
    from app.services import performance_teams

    review = pair.review
    start, end = _proposal(review) or (None, None)
    previous_event = review.meeting_event_id
    book(db, pair, start, end)
    try:
        db.commit()
    except Exception:
        created = review.meeting_event_id
        db.rollback()
        if created and created != previous_event:
            try:
                performance_teams.cancel_meeting(created, "The meeting could not be saved in WROS")
            except performance_teams.GraphError as exc:
                logger.error(f"[ReviewMeeting] orphan Outlook event {created} not cancelled: {exc}")
        raise
    review.proposed_start = review.proposed_end = review.proposed_by = None
    review.proposed_expires_at = None
    review.reviewer_consent_at = review.employee_consent_at = None
    review.proposal_declined_at = None
    _close_meeting_tasks(db, review)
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
    """Propose a time for the reviews that need a meeting (both must accept), one per employee and reviewer, round robin. Each pair's
    failure is recorded on its review and tried again next run. Returns how many were proposed. dry_run: the times are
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
    now_utc = now
    for review in latest.values():  # #780: an expired proposal is dropped; a declined pair waits out the cooldown
        _expire(review, now_utc)
    cooling = {(r.employee_id, r.reviewer_user_id) for r in latest.values()
               if r.proposal_declined_at is not None
               and now_utc - r.proposal_declined_at < timedelta(days=settings.PERF_DECLINE_COOLDOWN_DAYS)}
    upcoming = {(e, r) for e, r in db.query(PerformanceReview.employee_id, PerformanceReview.reviewer_user_id).filter(
        PerformanceReview.status == "SCHEDULED", PerformanceReview.meeting_start >= _naive(now))}
    due = [r for key, r in latest.items() if key not in upcoming and r.meeting_cancelled_at is None and (
        key in overdue or r.due_date - timedelta(days=AUTO_BOOK_DAYS_BEFORE_DUE) <= today)
        and r.proposed_start is None and (r.employee_id, r.reviewer_user_id) not in cooling]
    # round robin: everyone's first review before anyone's second, the most overdue first within a round
    by_reviewer: Dict[str, List[PerformanceReview]] = {}
    for review in sorted(due, key=lambda r: r.due_date):
        by_reviewer.setdefault(review.reviewer_user_id, []).append(review)
    order = [queue[i] for i in range(max((len(q) for q in by_reviewer.values()), default=0))
             for queue in by_reviewer.values() if i < len(queue)]
    proposed = 0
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
                                       "and are free: not proposed yet.")
            elif pair.person is None:
                review.meeting_note = "The employee has no WROS login to accept a time: arrange it with them."
            else:
                propose(db, pair, *times[0])  # #776: proposed for both to accept, never booked on its own
                proposed += 1
            db.flush() if dry_run else db.commit()
        except (performance_teams.GraphError, CalendarUnreadable) as exc:
            # raised before anything on the review changed (Outlook is asked first), so only the reason is kept
            review.meeting_note = f"Could not book the review meeting: {exc}"
            db.flush() if dry_run else db.commit()
            logger.error(f"[ReviewMeeting] review {review.id}: {review.meeting_note}")
    return proposed
