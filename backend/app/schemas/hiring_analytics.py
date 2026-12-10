"""Hiring analytics: source of hire, recruiter results, open positions against hires."""
from datetime import date
from typing import List, Optional

from pydantic import BaseModel


class FunnelRow(BaseModel):
    label: str
    recruiter_id: Optional[str] = None
    added: int
    interviewed: int
    offered: int
    accepted: int
    hired: int
    rejected: int
    hire_rate_pct: Optional[float]
    avg_days_to_offer: Optional[float]


class PositionRow(BaseModel):
    job_id: str
    title: Optional[str]
    positions: int
    hired: int
    offers_out: int
    in_progress: int
    still_to_hire: int
    opened_on: Optional[date]


class PositionTotals(BaseModel):
    positions: int
    hired: int
    offers_out: int
    in_progress: int
    still_to_hire: int


class InterviewerRow(BaseModel):
    """#643: one panel member's interviews in the window; each held interview with their feedback is a point."""
    user_id: str
    name: Optional[str] = None
    points: int
    not_attended: int
    rank: int


class InterviewLeadersResponse(BaseModel):
    date_from: date
    date_to: date
    leaders: List[InterviewerRow]


class HiringAnalyticsResponse(BaseModel):
    date_from: date
    date_to: date
    totals: FunnelRow
    sources: List[FunnelRow]
    recruiters: List[FunnelRow]
    positions: List[PositionRow]
    position_totals: PositionTotals
    interviewers: List[InterviewerRow] = []
