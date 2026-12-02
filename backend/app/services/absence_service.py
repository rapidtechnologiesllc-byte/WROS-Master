"""Absences (CEO 2026-12-02): recording, reading and the day checks the timesheet and the approval chain use."""
from datetime import date, timedelta
from typing import List, Optional, Set

from sqlalchemy.orm import Session

from app.models.absence import ABSENCE_REASONS, UserAbsence

MAX_RANGE_DAYS = 62


class AbsenceError(ValueError):
    pass


def is_absent(db: Session, user_id: Optional[str], day: date) -> bool:
    if not user_id:
        return False
    return db.query(UserAbsence.id).filter(UserAbsence.user_id == user_id, UserAbsence.start_date <= day,
                                           UserAbsence.end_date >= day).first() is not None


def absent_days(db: Session, user_id: Optional[str], start: date, end: date) -> Set[date]:
    """Every day in [start, end] on which the user is absent."""
    if not user_id:
        return set()
    days: Set[date] = set()
    for row in db.query(UserAbsence).filter(UserAbsence.user_id == user_id, UserAbsence.start_date <= end,
                                            UserAbsence.end_date >= start).all():
        day = max(row.start_date, start)
        while day <= min(row.end_date, end):
            days.add(day)
            day += timedelta(days=1)
    return days


def record(db: Session, *, user_id: str, start: date, end: date, reason: str, note: Optional[str],
           recorded_by: str, tenant_id: Optional[int]) -> UserAbsence:
    """Record an absence for a person. A person's own absence needs no rights; someone else's is recorded by a
    manager with timesheet rights (the caller checks that). Flushes; the caller commits."""
    if reason not in ABSENCE_REASONS:
        raise AbsenceError(f"Reason must be one of {', '.join(ABSENCE_REASONS)}.")
    if end < start:
        raise AbsenceError("The end date is before the start date.")
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise AbsenceError(f"An absence can be recorded for at most {MAX_RANGE_DAYS} days at a time.")
    row = UserAbsence(tenant_id=tenant_id, user_id=user_id, start_date=start, end_date=end, reason=reason,
                      note=(note or "").strip() or None, recorded_by_user_id=recorded_by)
    db.add(row)
    db.flush()
    return row


def cancel(db: Session, absence: UserAbsence) -> None:
    db.delete(absence)
    db.flush()
