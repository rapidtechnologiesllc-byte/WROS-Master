"""One Teams invitation per person (#718, CEO 2026-12-11): the candidate and each interviewer get their own calendar
event with the interview's join link, so nobody sees anyone else's address and adding or removing an interviewer
writes to that person only. The service mailbox's own event (Interview.outlook_event_id) holds the meeting, its
recording and transcript, and has no attendees.

event_id equal to the interview's outlook_event_id marks a person on the shared event of an interview booked before
#718 (the old single invitation)."""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, func

from app.models.base import Base


class InterviewInvite(Base):
    __tablename__ = "interview_invites"
    __table_args__ = (UniqueConstraint("interview_id", "email", name="uq_interview_invite_email"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    interview_id = Column(Integer, ForeignKey("interviews.id", ondelete="CASCADE"), nullable=False, index=True)
    email = Column(String(320), nullable=False)  # lower case
    role = Column(String(16), nullable=False)  # CANDIDATE / PANEL
    event_id = Column(String(512), nullable=True)  # the person's own event; None until Graph has made it
    generation = Column(Integer, nullable=False, default=1)  # bumped on a re-invite: a fresh Graph transactionId
    cancelled_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
