"""Each attendee's reply to an interview's Teams invitation (#684 step 1, CEO 2026-12-10: "I have accepted this
meeting but it still says pending"). Read from the HRMS mailbox's event (its attendees' responseStatus) by the
interview check job and when the interview card is opened (meeting_response_service). One row per (interview, email)."""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, func

from app.models.base import Base


class InterviewAttendeeResponse(Base):
    __tablename__ = "interview_attendee_responses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    interview_id = Column(Integer, ForeignKey("interviews.id", ondelete="CASCADE"), nullable=False, index=True)
    email = Column(String(320), nullable=False)
    # Microsoft's responseStatus.response: none, notResponded, accepted, tentativelyAccepted, declined, organizer
    response = Column(String(32), nullable=False)
    responded_at = Column(DateTime(timezone=False), nullable=True)  # when the person replied (Microsoft's time)
    checked_at = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)

    __table_args__ = (UniqueConstraint("interview_id", "email", name="uq_interview_attendee_response"),)
