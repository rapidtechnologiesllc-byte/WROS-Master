"""An absence (CEO 2026-12-02): a person is away for a range of days (leave, sickness, travel, other). On an absent day
the timesheet cannot take hours, and an approver who is absent is passed over in the approval chain."""
from sqlalchemy import CheckConstraint, Column, DateTime, Date, ForeignKey, Integer, String, Text, func

from app.models.base import Base

ABSENCE_REASONS = ("LEAVE", "SICK", "TRAVEL", "OTHER")


class UserAbsence(Base):
    __tablename__ = "user_absences"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    user_id = Column(String(512), ForeignKey("users.UserID", ondelete="CASCADE"), nullable=False, index=True)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    reason = Column(String(20), nullable=False)
    note = Column(Text, nullable=True)
    recorded_by_user_id = Column(String(512), nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    __table_args__ = (CheckConstraint("end_date >= start_date", name="ck_user_absence_range"),)
