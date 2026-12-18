"""Employee performance (CEO 2026-10-24): scheduled reviews by the reporting chain, peer praise and
feedback, and internal notes. Who sees what is decided in app.services.performance_service.

- PerformanceReview: one per employee, reviewer level and period (CEO 2026-12-01): the reporting manager
  monthly, the BU head every 2 months, the partner quarterly, each only for people in their own reporting tree.
  Each has a task for the reviewer, an occurrence of a recurring Teams meeting on both calendars (recorded and
  transcribed automatically), and the recording and transcript kept with it; the reviewer writes it up and
  chooses who sees it: the employee and their chain, or the chain only.
- PerformanceReviewSeries: the recurring Teams meeting of one reviewer with one employee at one level.
- PeerFeedback: praise (everyone sees it) or feedback (the employee, their chain and HR), named or
  anonymous; an anonymous author is visible to HR only.
- PerformanceNote: internal notes, the reporting chain and HR only.
"""
import uuid

from sqlalchemy import (Boolean, Column, Date, DateTime, Enum, ForeignKey, Integer, String, Text,
                        UniqueConstraint, func)

from app.models.base import Base

REVIEW_LEVELS = ("MANAGER", "BU_HEAD", "PARTNER")
REVIEW_STATUSES = ("PENDING", "SCHEDULED", "COMPLETED", "MISSED", "CANCELLED")
REVIEW_VISIBILITIES = ("EMPLOYEE_AND_CHAIN", "CHAIN_ONLY")
RECORDING_SOURCES = ("TEAMS", "UPLOAD", "LINK")
FEEDBACK_KINDS = ("PRAISE", "FEEDBACK")


def _uuid() -> str:
    return str(uuid.uuid4())


class PerformanceReview(Base):
    __tablename__ = "performance_reviews"
    __table_args__ = (UniqueConstraint("employee_id", "level", "period_start", name="uq_performance_review_period"),)

    id = Column(String(64), primary_key=True, default=_uuid)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    employee_id = Column(String(512), ForeignKey("employees.id"), nullable=False, index=True)
    level = Column(Enum(*REVIEW_LEVELS, name="performance_review_level", native_enum=False, create_constraint=True),
                   nullable=False)
    reviewer_user_id = Column(String(512), ForeignKey("users.UserID"), nullable=False, index=True)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    due_date = Column(Date, nullable=False)
    status = Column(Enum(*REVIEW_STATUSES, name="performance_review_status", native_enum=False,
                         create_constraint=True), nullable=False, default="PENDING")
    task_id = Column(Integer, ForeignKey("tasks.id"), nullable=True)
    # the Teams meeting (organized by the service mailbox)
    meeting_start = Column(DateTime, nullable=True)
    meeting_end = Column(DateTime, nullable=True)
    meeting_event_id = Column(Text, nullable=True)
    meeting_join_url = Column(Text, nullable=True)
    meeting_note = Column(Text, nullable=True)  # why no meeting was booked, when one was not
    # #755: a meeting cancelled by a person in WROS is not booked again automatically until someone reschedules it
    meeting_cancelled_at = Column(DateTime, nullable=True)
    meeting_cancelled_by = Column(String(512), nullable=True)
    # #776 (CEO 2026-12-16): a time is only booked when BOTH the reviewer and the employee have accepted it
    proposed_start = Column(DateTime, nullable=True)
    proposed_end = Column(DateTime, nullable=True)
    proposed_by = Column(String(512), nullable=True)
    reviewer_consent_at = Column(DateTime, nullable=True)
    employee_consent_at = Column(DateTime, nullable=True)
    proposed_expires_at = Column(DateTime, nullable=True)
    proposal_declined_at = Column(DateTime, nullable=True)
    # the recording: fetched from Teams, uploaded, or linked
    recording_source = Column(Enum(*RECORDING_SOURCES, name="performance_recording_source", native_enum=False,
                                   create_constraint=True), nullable=True)
    recording_path = Column(Text, nullable=True)  # a stored file (UPLOAD_DIR) for TEAMS / UPLOAD
    recording_url = Column(Text, nullable=True)  # an external link for LINK
    recording_fetch_error = Column(Text, nullable=True)
    transcript_text = Column(Text, nullable=True)  # the occurrence's Teams transcript, kept with the review
    transcript_fetched_at = Column(DateTime, nullable=True)
    # the write-up
    rating = Column(Integer, nullable=True)  # 1..PERF_REVIEW_RATING_MAX
    summary = Column(Text, nullable=True)
    strengths = Column(Text, nullable=True)
    improvements = Column(Text, nullable=True)
    goals = Column(Text, nullable=True)
    visibility = Column(Enum(*REVIEW_VISIBILITIES, name="performance_review_visibility", native_enum=False,
                             create_constraint=True), nullable=False, default="CHAIN_ONLY")
    completed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)


class PeerFeedback(Base):
    __tablename__ = "peer_feedback"

    id = Column(String(64), primary_key=True, default=_uuid)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    employee_id = Column(String(512), ForeignKey("employees.id"), nullable=False, index=True)
    author_user_id = Column(String(512), ForeignKey("users.UserID"), nullable=False)
    kind = Column(Enum(*FEEDBACK_KINDS, name="peer_feedback_kind", native_enum=False, create_constraint=True),
                  nullable=False)
    body = Column(Text, nullable=False)
    anonymous = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)


class PerformanceNote(Base):
    __tablename__ = "performance_notes"

    id = Column(String(64), primary_key=True, default=_uuid)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    employee_id = Column(String(512), ForeignKey("employees.id"), nullable=False, index=True)
    author_user_id = Column(String(512), ForeignKey("users.UserID"), nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)


class PerformanceReviewSeries(Base):
    """A recurring Teams meeting a reviewer and an employee had until #755 (2026-12-12), kept as history: each review
    now gets its own meeting at a time both work and are free. All were cancelled by the perf-meetings ops command."""
    __tablename__ = "performance_review_series"

    id = Column(String(64), primary_key=True, default=_uuid)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    employee_id = Column(String(512), ForeignKey("employees.id"), nullable=False, index=True)
    reviewer_user_id = Column(String(512), ForeignKey("users.UserID"), nullable=False, index=True)
    level = Column(String(20), nullable=False)
    interval_months = Column(Integer, nullable=False)
    event_id = Column(Text, nullable=True)
    join_url = Column(Text, nullable=True)
    note = Column(Text, nullable=True)  # why it could not be booked, when it could not
    created_at = Column(DateTime, server_default=func.now())
    cancelled_at = Column(DateTime, nullable=True)
