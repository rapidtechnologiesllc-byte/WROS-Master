"""
HRMS-0901 -- Timesheet Submission -- and HRMS-0902 -- Timesheet
Approval Workflow.

Scheduled jobs described in both stories (TimesheetCreationJob every
Monday 6 AM, TimesheetApprovalReminderJob daily) are NOT wired to
APScheduler in this pass -- create_weekly_draft() is the idempotent
function a cron would call; wiring the actual cron trigger is follow-up
work, not built here. Likewise HRMS-0902's `timesheet.approved` event
publish and employee/approver email notifications are not built --
no event bus exists in this codebase, and the notification would go
through EmailService directly per this session's established pattern
(see app.services.client_service.assign_account_manager's docstring for
the same caveat re: HRMS-0113 not actually existing yet).

Role gating (HRMS-0902 BR-01: only RM/Admin may approve) is an API-
layer concern -- no REST endpoints exist yet for this domain, matching
every other Phase 2 entity built this session (Employee/Client/Demand/
Submission/Interview). Whoever builds the endpoint must add that check;
these functions trust the caller.
"""
import logging
from datetime import date, datetime, timedelta
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.employee import Employee
from app.models.employee_allocation import EmployeeAllocation
from app.models.task import Task
from app.models.timesheet import (
    DAILY_REGULAR_HOURS,
    MAX_SUBMISSION_LOOKBACK_WEEKS,
    MAX_WEEKLY_HOURS,
    WEEKLY_REGULAR_HOURS,
    Timesheet,
    TimesheetEntry,
)

logger = logging.getLogger(__name__)

class AllocationNotActive(Exception):
    """BR-04: bench employees (no active allocation) don't get timesheets."""

class InvalidTimesheetEntry(Exception):
    pass

class TimesheetNotEditable(Exception):
    """BR-03 of HRMS-0902: an APPROVED timesheet's entries are immutable."""

class InvalidTimesheetTransition(Exception):
    pass

class StaleTimesheetSubmission(Exception):
    """BR-02: no submissions for weeks more than 4 calendar weeks past."""

def create_weekly_draft(
    db: Session, allocation: EmployeeAllocation, week_starting_date: date,
    *, tenant_id: Optional[int] = None,
) -> Timesheet:
    """Idempotent -- returns the existing DRAFT/SUBMITTED/etc. timesheet
    for this employee+allocation+week if one already exists, rather than
    erroring or duplicating (the UNIQUE constraint would catch a
    duplicate insert anyway, but this makes the weekly-cron call site
    trivial: just call this every Monday, no existence check needed)."""
    if allocation.status != "ACTIVE":
        raise AllocationNotActive(
            f"Allocation {allocation.id} is not ACTIVE -- bench employees do not get timesheets."
        )
    if week_starting_date.weekday() != 0:
        raise InvalidTimesheetEntry("week_starting_date must be a Monday.")

    # employee + allocation + week identifies the timesheet; the tenant is the allocation's, so a
    # caller passing a different (or no) tenant never creates a second timesheet for the same week
    existing = db.query(Timesheet).filter(
        Timesheet.employee_id == allocation.employee_id,
        Timesheet.allocation_id == allocation.id,
        Timesheet.week_starting_date == week_starting_date,
    ).first()
    if existing:
        return existing

    timesheet = Timesheet(
        tenant_id=allocation.tenant_id or tenant_id, employee_id=allocation.employee_id, allocation_id=allocation.id,
        week_starting_date=week_starting_date,
    )
    db.add(timesheet)
    return timesheet

def create_weekly_draft_for_task(
    db: Session, task: Task, employee_id: str, week_starting_date: date,
    *, tenant_id: Optional[int] = None,
) -> Timesheet:
    """Backlog item, 2026-08-05 (Task<->Timesheet tie): the
    allocation-less sibling of create_weekly_draft() -- for internal
    Task work (an HR ticket, an IT request) with no client allocation
    to bill against. A separate function rather than an optional
    parameter on create_weekly_draft() so that function's existing
    signature/callers (many unrelated stories' test fixtures) are
    completely untouched. Same idempotent-by-lookup posture as
    create_weekly_draft()."""
    if week_starting_date.weekday() != 0:
        raise InvalidTimesheetEntry("week_starting_date must be a Monday.")

    existing = db.query(Timesheet).filter(
        Timesheet.employee_id == employee_id,
        Timesheet.task_id == task.id,
        Timesheet.week_starting_date == week_starting_date,
    ).first()
    if existing:
        return existing

    timesheet = Timesheet(
        tenant_id=getattr(task, "tenant_id", None) or tenant_id, employee_id=employee_id, task_id=task.id,
        week_starting_date=week_starting_date,
    )
    db.add(timesheet)
    return timesheet

def create_weekly_draft_for_work_item(db: Session, work_item, employee: Employee, week_starting_date: date) -> Timesheet:
    """Bench time (CEO 2026-11-11): the week's timesheet against a bench work item (an accelerator,
    a certification, BU-head-approved work). Idempotent, like create_weekly_draft()."""
    if work_item.status != "ACTIVE":
        raise AllocationNotActive(f"{work_item.name} is closed: no new time can be logged against it.")
    if week_starting_date.weekday() != 0:
        raise InvalidTimesheetEntry("week_starting_date must be a Monday.")
    existing = db.query(Timesheet).filter(
        Timesheet.employee_id == employee.id, Timesheet.work_item_id == work_item.id,
        Timesheet.week_starting_date == week_starting_date,
    ).first()
    if existing:
        return existing
    timesheet = Timesheet(tenant_id=employee.tenant_id or work_item.tenant_id, employee_id=employee.id,
                          work_item_id=work_item.id, week_starting_date=week_starting_date)
    db.add(timesheet)
    return timesheet


def upsert_entries(db: Session, timesheet: Timesheet, entries: List[dict]) -> Timesheet:
    """
    entries: list of {entry_date, hours, entry_type, notes}. Enforces
    BR-01 (60h weekly cap) and "no future dates" at this layer too, not
    just at submit -- matching the doc's own PUT /entries validation.
    """
    # S-221 lock after submission: only a DRAFT is editable. A REJECTED timesheet goes back to
    # DRAFT on the employee's first correction (reason kept); SUBMITTED waits for its approver.
    if timesheet.status == "REJECTED":
        reopen_for_editing(db, timesheet)
    if timesheet.status == "SUBMITTED":
        # editable until the approver decides (CEO 2026-12-02): the edit takes it back to DRAFT, and the employee
        # submits again, which replaces the approval task
        timesheet.status = "DRAFT"
        db.add(timesheet)
    if timesheet.status == "APPROVED":
        raise TimesheetNotEditable("Approved timesheets are immutable -- use the dispute process instead.")
    if timesheet.status != "DRAFT":
        raise TimesheetNotEditable(f"A {timesheet.status} timesheet cannot be edited.")

    today = date.today()
    week_end = timesheet.week_starting_date + timedelta(days=6)
    allocation = db.get(EmployeeAllocation, timesheet.allocation_id) if timesheet.allocation_id else None
    from app.services.absence_service import absent_days

    owner = db.get(Employee, timesheet.employee_id)
    absent = absent_days(db, owner.wros_user_id if owner else None, timesheet.week_starting_date,
                         timesheet.week_starting_date + timedelta(days=6))
    db.flush()  # earlier rows of this session must be visible to the week totals below
    by_date = {e.entry_date: e for e in db.query(TimesheetEntry).filter(
        TimesheetEntry.timesheet_id == timesheet.id
    ).all()}

    for entry in entries:
        entry_date = entry["entry_date"]
        hours = entry["hours"]
        entry_type = entry.get("entry_type", "BILLABLE")
        if allocation is not None and not allocation.billable and entry_type == "BILLABLE":
            entry_type = "NON_BILLABLE"  # internal time is never billable, whatever the form sent
        if timesheet.work_item_id and entry_type == "BILLABLE":
            entry_type = "NON_BILLABLE"  # bench work is never billable

        if entry_date > today:
            raise InvalidTimesheetEntry(f"Cannot log hours for a future date: {entry_date}.")
        overtime = float(entry.get("overtime_hours") or 0)
        if entry_date in absent and (hours or overtime):
            raise InvalidTimesheetEntry(f"{entry_date} is an absent day: no hours can be logged. Set it to 0.")
        if hours < 0 or hours > DAILY_REGULAR_HOURS:
            raise InvalidTimesheetEntry(
                f"Regular hours for {entry_date} are capped at {DAILY_REGULAR_HOURS} a day, got {hours}. "
                f"Enter the rest as overtime.")
        if overtime < 0 or hours + overtime > 24:
            raise InvalidTimesheetEntry(f"Hours for {entry_date} cannot exceed 24 in a day, got {hours + overtime}.")
        if not timesheet.week_starting_date <= entry_date <= week_end:
            raise InvalidTimesheetEntry(
                f"{entry_date} is outside this timesheet's week ({timesheet.week_starting_date} to {week_end}).")
        if allocation is not None and hours and (
                entry_date < allocation.start_date or (allocation.end_date and entry_date > allocation.end_date)):
            raise InvalidTimesheetEntry(
                f"{entry_date} is outside the allocation ({allocation.start_date} to "
                f"{allocation.end_date or 'open'}): hours can only be logged while allocated.")

        existing = by_date.get(entry_date)
        if existing:
            existing.hours = hours
            existing.overtime_hours = overtime
            existing.entry_type = entry_type
            existing.notes = entry.get("notes")
            db.add(existing)
        else:
            new_entry = TimesheetEntry(
                timesheet_id=timesheet.id, entry_date=entry_date,
                hours=hours, overtime_hours=overtime, entry_type=entry_type, notes=entry.get("notes"),
            )
            db.add(new_entry)
            by_date[entry_date] = new_entry

    regular = sum(float(e.hours) for e in by_date.values())
    if regular > WEEKLY_REGULAR_HOURS:
        raise InvalidTimesheetEntry(
            f"Regular hours for the week ({regular}) exceed the {WEEKLY_REGULAR_HOURS}-hour weekly limit. "
            f"Enter the rest as overtime.")
    total = sum(float(e.hours) + float(e.overtime_hours or 0) for e in by_date.values())
    if total > MAX_WEEKLY_HOURS:
        raise InvalidTimesheetEntry(
            f"Total hours for the week ({total}) exceed the {MAX_WEEKLY_HOURS}-hour weekly maximum."
        )

    billable = sum(float(e.hours) + float(e.overtime_hours or 0)
                   for e in by_date.values() if e.entry_type == "BILLABLE")
    timesheet.total_hours = total
    timesheet.billable_hours = billable
    timesheet.non_billable_hours = total - billable
    db.add(timesheet)
    return timesheet

def submit_timesheet(db: Session, timesheet: Timesheet) -> Timesheet:
    # only a DRAFT is submitted. A SUBMITTED week is edited first (upsert_entries returns it to DRAFT), then submitted again
    if timesheet.status != "DRAFT":
        raise InvalidTimesheetTransition(f"Cannot submit a timesheet in status '{timesheet.status}'.")

    entry_count = db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == timesheet.id).count()
    if entry_count == 0 or float(timesheet.total_hours) <= 0:
        raise InvalidTimesheetEntry("Cannot submit a timesheet with no logged hours.")

    weeks_ago = (date.today() - timesheet.week_starting_date).days // 7
    if weeks_ago > MAX_SUBMISSION_LOOKBACK_WEEKS:
        raise StaleTimesheetSubmission(
            f"Timesheet week ({timesheet.week_starting_date}) is more than "
            f"{MAX_SUBMISSION_LOOKBACK_WEEKS} weeks in the past -- cannot submit."
        )

    timesheet.status = "SUBMITTED"
    timesheet.submitted_at = datetime.utcnow()
    db.add(timesheet)
    return timesheet

def approve_timesheet(db: Session, timesheet: Timesheet, approved_by: Optional[str] = None) -> Timesheet:
    if timesheet.status != "SUBMITTED":
        raise InvalidTimesheetTransition(f"Cannot approve a timesheet in status '{timesheet.status}'.")

    timesheet.status = "APPROVED"
    timesheet.approved_by = approved_by
    timesheet.approved_at = datetime.utcnow()
    db.add(timesheet)

    # a client that approves its own timesheets is asked next (CLIENT_PENDING); invoicing waits for it
    from app.services.client_timesheet_approval_service import on_internal_approval

    on_internal_approval(db, timesheet, approved_by)

    # the employee and approver are told by timesheet_approval_service (email + Flash), after commit
    return timesheet

def reject_timesheet(db: Session, timesheet: Timesheet, reason: str) -> Timesheet:
    if timesheet.status != "SUBMITTED":
        raise InvalidTimesheetTransition(f"Cannot reject a timesheet in status '{timesheet.status}'.")
    if len(reason or "") < 20:
        raise InvalidTimesheetEntry("Rejection reason must be at least 20 characters.")

    timesheet.status = "REJECTED"
    timesheet.rejection_reason = reason
    db.add(timesheet)
    return timesheet

def reopen_for_editing(db: Session, timesheet: Timesheet) -> Timesheet:
    """HRMS-0902 BR-02: a REJECTED timesheet returns to DRAFT so the
    employee can correct and re-submit. rejection_reason is preserved,
    not cleared, so it stays visible even once back in DRAFT."""
    if timesheet.status != "REJECTED":
        raise InvalidTimesheetTransition(f"Cannot reopen a timesheet in status '{timesheet.status}'.")

    timesheet.status = "DRAFT"
    db.add(timesheet)
    return timesheet

def create_weekly_draft_batch(db: Session) -> dict:
    """
    Auto-creates weekly timesheet drafts for all active employees.
    Runs weekly (Monday 00:00 UTC) to pre-populate timesheets.
    Idempotent: if a timesheet already exists for an employee+week, it's skipped.

    Returns: dict with counts (created, skipped, errors)
    """
    from datetime import timedelta

    today = date.today()
    # Calculate the Monday of the current week
    week_starting_date = today - timedelta(days=today.weekday())

    created = 0
    skipped = 0
    errors = []

    # Get all active employees with active allocations
    allocations = db.query(EmployeeAllocation).filter(
        EmployeeAllocation.status == "ACTIVE"
    ).all()

    for allocation in allocations:
        try:
            timesheet = create_weekly_draft(
                db, allocation, week_starting_date, tenant_id=allocation.tenant_id
            )
            is_new = timesheet in db.new
            # Commit per allocation: one bad row must not lose the drafts already created
            db.commit()
            if is_new:
                created += 1
            else:
                skipped += 1
        except Exception as exc:
            db.rollback()
            logger.error(f"[TimesheetDraft] allocation {allocation.id} failed: {exc}", exc_info=True)
            errors.append({
                "allocation_id": allocation.id,
                "employee_id": allocation.employee_id,
                "error": str(exc)
            })

    return {
        "created": created,
        "skipped": skipped,
        "errors": len(errors),
        "error_details": errors if errors else None,
        "week_starting": str(week_starting_date)
    }
