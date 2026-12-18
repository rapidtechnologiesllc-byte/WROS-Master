"""One recruiter's day on the daily dashboard (#728 learning loop): the points and the effort recorded for that day.

Recorded only. Nothing reads these rows to change score weights; any weight change needs the CEO's approval.
"""
from sqlalchemy import Column, Date, Float, Integer, String, UniqueConstraint

from app.models.base import Base


class DailyDashboardSnapshot(Base):
    __tablename__ = "daily_dashboard_snapshots"
    __table_args__ = (UniqueConstraint("tenant_id", "day", "recruiter_id", name="uq_daily_snapshot_day_recruiter"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    day = Column(Date, nullable=False, index=True)
    recruiter_id = Column(String(512), nullable=False, index=True)
    day_points = Column(Integer, nullable=False, default=0)
    week_points = Column(Integer, nullable=False, default=0)
    month_points = Column(Integer, nullable=False, default=0)
    active_minutes = Column(Float, nullable=False, default=0.0)
    actions = Column(Integer, nullable=False, default=0)
