"""
HRMS-0901 (Timesheet Submission) + HRMS-0902 (Timesheet Approval
Workflow), Phase 2 Domain 4.

Depends on employee_allocations (HRMS-0507) -- a timesheet is always
tied to an active allocation; bench employees never get one (BR-04).
The weekly auto-creation job and the approval-reminder job described in
both stories are NOT wired to a scheduler here -- app.services.
timesheet_service exposes the underlying idempotent functions
(create_weekly_draft, approval reminders would read the same status
field); actually scheduling them (APScheduler, like the existing
interview-reminder jobs in app/api/v1/endpoints/interviews.py) is
follow-up work, not built in this pass.

DISPUTED is included in the status enum for schema completeness (the
doc's own CREATE TABLE lists it) but no code path in this build
transitions a timesheet into it -- that's HRMS-0904's dispute process,
a separate story.
"""
import logging
import uuid

from sqlalchemy import (
    CheckConstraint, Column, Date, DateTime, Enum, ForeignKey, Integer,
    Numeric, String, Text, UniqueConstraint, func,
)

from app.models.base import Base

def _new_uuid() -> str:
    return str(uuid.uuid4())

TIMESHEET_STATUSES = ("DRAFT", "SUBMITTED", "APPROVED", "REJECTED", "DISPUTED")
TIMESHEET_ENTRY_TYPES = ("BILLABLE", "NON_BILLABLE", "LEAVE", "HOLIDAY")

MAX_WEEKLY_HOURS = 60  # BR-01: regular + overtime hours in a week
# CEO 2026-12-02: regular time is capped at 9 hours a day and 45 a week. Anything more is entered as overtime
# (its own button), which is still capped by MAX_WEEKLY_HOURS and by 24 hours in a day.
DAILY_REGULAR_HOURS = 9
WEEKLY_REGULAR_HOURS = 45
MAX_SUBMISSION_LOOKBACK_WEEKS = 4  # BR-02

logger = logging.getLogger(__name__)

class Timesheet(Base):
    __tablename__ = "timesheets"

    id = Column(String(512), primary_key=True, default=_new_uuid)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)

    employee_id = Column(String(512), ForeignKey("employees.id"), nullable=False, index=True)
    # Backlog item, 2026-08-05 (Task<->Timesheet tie): allocation_id is
    # now nullable -- a timesheet backed by internal Task work (an HR
    # ticket, an IT request) has no client allocation to bill against.
    # task_id is the alternative source. Exactly one of the two must be
    # set, enforced by ck_timesheet_allocation_or_task below -- a real
    # structural invariant, not a soft conditional-field rule, so this
    # one IS a DB CHECK constraint (unlike si_partner/business_type on
    # Project, which are service-layer only).
    allocation_id = Column(String(512), ForeignKey("employee_allocations.id"), nullable=True, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id"), nullable=True, index=True)
    # Bench time (CEO 2026-11-11): the accelerator, certification or BU-head-approved work item the
    # week was spent on (bench_work_items). Never billable, never invoiced. The third source.
    work_item_id = Column(String(512), ForeignKey("bench_work_items.id"), nullable=True, index=True)

    week_starting_date = Column(Date, nullable=False)  # always a Monday
    total_hours = Column(Numeric(6, 2), nullable=False, default=0)
    billable_hours = Column(Numeric(6, 2), nullable=False, default=0)
    non_billable_hours = Column(Numeric(6, 2), nullable=False, default=0)

    status = Column(
        Enum(*TIMESHEET_STATUSES, name="timesheet_status", native_enum=False, create_constraint=True),
        nullable=False, default="DRAFT",
    )
    submitted_at = Column(DateTime, nullable=True)
    approved_by = Column(String(512), ForeignKey("users.UserID"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    rejection_reason = Column(Text, nullable=True)
    # Client approval (client_timesheet_approval_service), only for clients that require it:
    # NULL = not asked; CLIENT_PENDING after the internal approval; CLIENT_APPROVED (by the emailed
    # link or uploaded evidence); CLIENT_REJECTED (sent back to the employee). The internal status
    # stays APPROVED while the client decides; invoicing waits for CLIENT_APPROVED.
    client_approval_status = Column(String(20), nullable=True, index=True)
    client_approver_email = Column(String(300), nullable=True)
    client_approved_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "employee_id", "allocation_id", "week_starting_date",
            name="uq_timesheet_per_employee_allocation_week",
        ),
        UniqueConstraint(
            "tenant_id", "employee_id", "task_id", "week_starting_date",
            name="uq_timesheet_per_employee_task_week",
        ),
        UniqueConstraint(
            "tenant_id", "employee_id", "work_item_id", "week_starting_date",
            name="uq_timesheet_per_employee_work_item_week",
        ),
        # every timesheet says where the time went: client work, an internal task or a bench work item
        CheckConstraint(
            "(allocation_id IS NOT NULL) OR (task_id IS NOT NULL) OR (work_item_id IS NOT NULL)",
            name="ck_timesheet_has_source",
        ),
    )

class TimesheetEntry(Base):
    __tablename__ = "timesheet_entries"

    id = Column(String(512), primary_key=True, default=_new_uuid)
    timesheet_id = Column(String(512), ForeignKey("timesheets.id"), nullable=False, index=True)

    entry_date = Column(Date, nullable=False)
    hours = Column(Numeric(4, 2), nullable=False)  # regular hours (at most DAILY_REGULAR_HOURS)
    # overtime submitted for the same day (CEO 2026-12-02): on top of the regular hours, never more than 24 a day
    overtime_hours = Column(Numeric(4, 2), nullable=False, default=0, server_default="0")
    entry_type = Column(
        Enum(*TIMESHEET_ENTRY_TYPES, name="timesheet_entry_type", native_enum=False, create_constraint=True),
        nullable=False, default="BILLABLE",
    )
    notes = Column(Text, nullable=True)

    created_at = Column(DateTime, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("timesheet_id", "entry_date", name="uq_timesheet_entry_per_day"),
        CheckConstraint("hours >= 0 AND hours <= 24", name="ck_timesheet_entry_hours_range"),
        CheckConstraint("overtime_hours >= 0 AND hours + overtime_hours <= 24",
                        name="ck_timesheet_entry_overtime_range"),
    )
