"""The earliest interview slot that suits both the interviewer and the candidate (flash spec D).

- Windows: the interviewer's and the candidate's business hours in their own time zones
  (settings.INTERVIEW_WORKDAY_START_HOUR..END_HOUR, weekends excluded), intersected, from
  now + INTERVIEW_MIN_LEAD_HOURS to now + INTERVIEW_HORIZON_DAYS.
- Busy: the interviewer's and the candidate's scheduled interviews in WROS, plus the
  interviewer's Outlook busy times when FLASH_USE_GRAPH_CALENDAR is on and Microsoft Graph is
  configured (or a graph_call is passed). A buffer of INTERVIEW_BUFFER_MINUTES follows each
  busy period.
- The slot lasts INTERVIEW_DURATION_MINUTES and starts on an INTERVIEW_SLOT_STEP_MINUTES mark.

Returns naive UTC (the interview storage convention) or None when nothing fits.
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.candidate import Candidate
from app.models.user import Interview, PanelMember, Users
from app.services.calendar_matching_service import (_business_hour_windows_utc, get_interviewer_busy_events,
                                                    invert_busy_to_free)

logger = logging.getLogger(__name__)

Span = Tuple[datetime, datetime]


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _intersect(a: List[Span], b: List[Span]) -> List[Span]:
    out = []
    for a_start, a_end in a:
        for b_start, b_end in b:
            start, end = max(a_start, b_start), min(a_end, b_end)
            if start < end:
                out.append((start, end))
    return sorted(out)


def _round_up(value: datetime, minutes: int) -> datetime:
    if minutes <= 1:
        return value.replace(second=0, microsecond=0) + (timedelta(minutes=1) if value.second or value.microsecond
                                                         else timedelta())
    base = value.replace(second=0, microsecond=0)
    extra = (-base.minute) % minutes
    if extra == 0 and (value.second or value.microsecond):
        extra = minutes
    return base + timedelta(minutes=extra)


def graph_enabled() -> bool:
    if not settings.FLASH_USE_GRAPH_CALENDAR:
        return False
    from app.core.graph_auth import GraphServiceAuth

    return GraphServiceAuth.is_configured()


def _db_busy(db: Session, interviewer: Users, candidate: Optional[Candidate], start: datetime, end: datetime,
             skip_interview_id: Optional[int] = None) -> List[Span]:
    naive_start, naive_end = start.replace(tzinfo=None), end.replace(tzinfo=None)
    theirs = (db.query(Interview.start_time, Interview.end_time)
              .join(PanelMember, PanelMember.panel_id == Interview.panel_id)
              .filter(PanelMember.interviewer_id == interviewer.UserID, Interview.status == "Scheduled",
                      Interview.end_time > naive_start, Interview.start_time < naive_end))
    candidates = (db.query(Interview.start_time, Interview.end_time)
                  .filter(Interview.candidate_id == (candidate.candidateID if candidate is not None else None),
                          Interview.status == "Scheduled",
                          Interview.end_time > naive_start, Interview.start_time < naive_end))
    if skip_interview_id is not None:  # the call being moved does not block its own new time
        theirs = theirs.filter(Interview.id != skip_interview_id)
        candidates = candidates.filter(Interview.id != skip_interview_id)
    return [(_aware(s), _aware(e)) for s, e in list(theirs) + list(candidates) if s and e]


def free_slots(db: Session, people: List[Users], candidate: Optional[Candidate], *, now: datetime, count: int = 3,
               graph_call: Optional[Callable] = None, skip_interview_id: Optional[int] = None,
               one_per_day: bool = True, until: Optional[datetime] = None,
               minutes: Optional[int] = None) -> List[Span]:
    """Up to `count` times free for everyone in `people` and the candidate (None: staff only, e.g. a performance
    review, #741), earliest first; with one_per_day, on different days, so a candidate offered three times has a
    real choice (#733). until: no later than this (a due date); minutes: the meeting's length."""
    people = [p for p in people if p is not None]
    if not people:
        return []
    start = _aware(now) + timedelta(hours=settings.INTERVIEW_MIN_LEAD_HOURS)
    end = _aware(now) + timedelta(days=settings.INTERVIEW_HORIZON_DAYS)
    if until is not None:
        end = min(end, _aware(until))
    if end <= start:
        return []
    duration = timedelta(minutes=minutes or settings.INTERVIEW_DURATION_MINUTES)
    first_day, last_day = (start - timedelta(days=1)).date(), (end + timedelta(days=1)).date()
    zone = (candidate.timezone if candidate is not None else None) or people[0].timezone \
        or settings.INTERVIEW_DEFAULT_TIMEZONE
    windows = _business_hour_windows_utc(first_day, last_day, zone)
    for person in people:
        windows = _intersect(windows, _business_hour_windows_utc(
            first_day, last_day, person.timezone or settings.INTERVIEW_DEFAULT_TIMEZONE))
    windows = [(max(s, start), min(e, end)) for s, e in windows if max(s, start) < min(e, end)]
    if not windows:
        return []

    busy: List[Span] = []
    for person in people:
        busy += _db_busy(db, person, candidate, start, end, skip_interview_id)
        if graph_call is not None or graph_enabled():
            busy += [(_aware(s), _aware(e)) for s, e in
                     get_interviewer_busy_events(person.UserEmail, start, end, graph_call=graph_call)]

    found: List[Span] = []
    days = set()
    for window_start, window_end in windows:
        for free_start, free_end in invert_busy_to_free(busy, window_start, window_end):
            slot_start = _round_up(free_start, settings.INTERVIEW_SLOT_STEP_MINUTES)
            while slot_start + duration <= free_end and len(found) < count:
                day = slot_start.date()
                if not (one_per_day and day in days):
                    found.append((slot_start.astimezone(timezone.utc).replace(tzinfo=None),
                                  (slot_start + duration).astimezone(timezone.utc).replace(tzinfo=None)))
                    days.add(day)
                if one_per_day:
                    break
                slot_start += duration
            if len(found) >= count:
                return found
    return found


def next_free_slot(db: Session, interviewer: Users, candidate: Candidate, *, now: datetime,
                   graph_call: Optional[Callable] = None) -> Optional[Span]:
    slots = free_slots(db, [interviewer], candidate, now=now, count=1, graph_call=graph_call, one_per_day=False)
    return slots[0] if slots else None
