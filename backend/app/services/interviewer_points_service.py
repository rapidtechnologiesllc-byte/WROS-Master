"""Interviewer points (#643, CEO 2026-12-10): every interview a person takes is a workforce investment, worth a point,
so the top interviewers can be recognised each month and quarter.

A point is one interview the person sat on as a panel member and gave feedback for, where the interview was held:
not Cancelled, not a No Show, and their own entry is not "did not attend". Counted by the interview's date.
"""
from datetime import date, datetime, time, timedelta
from typing import Dict, List, Optional

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.user import Interview, InterviewFeedback, Users

NOT_ATTENDED_PREFIX = "[NOT_ATTENDED]"  # how the Interview tab records "did not attend" (InterviewsTab.js)
NOT_HELD = ("Cancelled", "No Show")
LEADERS_SHOWN = 3


def month_window(today: date) -> tuple:
    start = today.replace(day=1)
    end = (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    return start, end


def interviewer_points(db: Session, tenant_id: Optional[int], start: date, end: date, scope=None) -> List[Dict]:
    """One row per panel member with at least one interview in the window, most points first.
    `scope` is an extra WHERE clause on the interviews (the viewer's data scope); None counts the whole tenant."""
    if end < start:
        raise ValueError("The end date is before the start date")
    attended = or_(InterviewFeedback.comments.is_(None),
                   ~InterviewFeedback.comments.startswith(NOT_ATTENDED_PREFIX))
    in_window = and_(Interview.start_time >= datetime.combine(start, time.min),
                     Interview.start_time < datetime.combine(end + timedelta(days=1), time.min))
    query = (db.query(InterviewFeedback.interviewer_id,
                      func.count(func.distinct(Interview.id)).filter(
                          and_(attended, or_(Interview.status.is_(None), ~Interview.status.in_(NOT_HELD)))
                      ).label("points"),
                      func.count(func.distinct(Interview.id)).filter(
                          ~attended).label("not_attended"))
             .join(Interview, Interview.id == InterviewFeedback.interview_id)
             .join(Candidate, Candidate.candidateID == Interview.candidate_id)
             .filter(in_window, InterviewFeedback.interviewer_id.isnot(None)))
    if tenant_id is not None:
        query = query.filter(Candidate.tenant_id == tenant_id)
    if scope is not None:
        query = query.filter(scope)
    counts = query.group_by(InterviewFeedback.interviewer_id).all()
    ids = [row.interviewer_id for row in counts]
    people = {u.UserID: u for u in db.query(Users).filter(Users.UserID.in_(ids)).all()} if ids else {}
    rows = []
    for row in counts:
        if not row.points and not row.not_attended:
            continue
        person = people.get(row.interviewer_id)
        rows.append({"user_id": row.interviewer_id,
                     "name": (person.UserName or person.UserEmail) if person else row.interviewer_id,
                     "points": int(row.points or 0), "not_attended": int(row.not_attended or 0)})
    rows.sort(key=lambda r: (-r["points"], r["not_attended"], r["name"] or ""))
    rank, previous = 0, None
    for position, row in enumerate(rows, start=1):
        if row["points"] != previous:  # equal points share a rank: ties are ties
            rank, previous = position, row["points"]
        row["rank"] = rank
    return rows


def leaders_of_the_month(db: Session, tenant_id: Optional[int], today: Optional[date] = None) -> Dict:
    """The home screen's board: everyone within the top three ranks this month (a tie at third shows all of them)."""
    start, end = month_window(today or datetime.utcnow().date())
    rows = [r for r in interviewer_points(db, tenant_id, start, end) if r["points"] > 0]
    return {"date_from": start, "date_to": end,
            "leaders": [r for r in rows if r["rank"] <= LEADERS_SHOWN]}
