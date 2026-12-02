"""
Pydantic schemas — S-220/HRMS-0901 (Create Weekly Timesheet) + S-221
(Timesheet Validation & Submission Lock) + S-222/HRMS-0902 (Manager
Approval) API.
"""

import logging
from datetime import date, datetime
from typing import List, Optional

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

class CreateWeeklyDraftRequest(BaseModel):
    allocation_id: str
    week_starting_date: date

class TimesheetEntryInput(BaseModel):
    entry_date: date
    hours: float = Field(..., ge=0, le=24)  # regular hours; the service caps them at 9 a day
    overtime_hours: float = Field(0, ge=0, le=24)  # overtime on the same day (CEO 2026-12-02)
    entry_type: str = "BILLABLE"  # BILLABLE | NON_BILLABLE | LEAVE | HOLIDAY
    notes: Optional[str] = None

class UpsertEntriesRequest(BaseModel):
    entries: List[TimesheetEntryInput]

class TimesheetEntryItem(BaseModel):
    id: str
    entry_date: date
    hours: float
    overtime_hours: float = 0
    absent: bool = False  # the person is absent that day: greyed out and no hours (CEO 2026-12-02)
    entry_type: str
    notes: Optional[str] = None

class TimesheetItem(BaseModel):
    id: str
    employee_id: str
    employee_name: str
    allocation_id: Optional[str] = None  # None for internal task time (timesheet.task_id set)
    week_starting_date: date
    total_hours: float
    billable_hours: float
    non_billable_hours: float
    status: str
    submitted_at: Optional[datetime] = None
    approved_by: Optional[str] = None
    approved_at: Optional[datetime] = None
    rejection_reason: Optional[str] = None
    entries: List[TimesheetEntryItem] = []
    # on a rejected week: {reason, flagged_dates, revision} from the approval loop
    rejection: Optional[dict] = None
    week_ending_date: Optional[date] = None
    # only the employee enters and submits their own time: true when the caller is that employee
    is_own: bool = False
    # where the time is logged: STAFF_AUG (a client placement), PROJECT, BENCH (a bench work item:
    # accelerator, certification, BU-head-approved work) or INTERNAL_TASK, with its group and name
    work_type: Optional[str] = None
    work_group: Optional[str] = None  # e.g. "Staff Aug", "Project", "Accelerator"
    work_label: Optional[str] = None  # e.g. "Alfa Insurance · Guidewire Business Analyst"
    work_item_id: Optional[str] = None
    # where it stands on the way to the invoice: {stage, text, approver_name, invoice_number, ...}
    pipeline: Optional[dict] = None


class WorkItemRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=300)
    category: str
    business_unit_id: Optional[int] = None  # None = open to every business unit
    description: Optional[str] = None


class WorkItemItem(BaseModel):
    id: str
    name: str
    category: str
    category_label: str
    business_unit_id: Optional[int] = None
    business_unit_name: Optional[str] = None
    description: Optional[str] = None
    status: str
    approved_by_name: Optional[str] = None
    approved_at: Optional[datetime] = None


class WorkItemListResponse(BaseModel):
    work_items: List[WorkItemItem]
    categories: dict = {}
    can_manage: bool = False

class TimesheetListResponse(BaseModel):
    timesheets: List[TimesheetItem]

class RejectTimesheetRequest(BaseModel):
    reason: str = Field(..., min_length=20)
    # days the approver marks as the problem (inside the timesheet's week)
    flagged_dates: List[date] = []

class ApproveTimesheetRequest(BaseModel):
    comment: Optional[str] = None
    # on a resubmission: the approver confirms the earlier rejection is addressed (required then)
    addressed: bool = False

class SubmitTimesheetRequest(BaseModel):
    # the employee's answer to a rejection; required when the entries did not change
    response: Optional[str] = None

class BulkApproveRequest(BaseModel):
    timesheet_ids: List[str]

class BulkApproveFailure(BaseModel):
    id: str
    reason: str

class BulkApproveResponse(BaseModel):
    approved: int
    failed: List[BulkApproveFailure]

# ---------------------------------------------------------------------------
# S-229/HRMS-0910 -- AI Time Entry Anomaly Detection
# ---------------------------------------------------------------------------

class AnomalyFlagItem(BaseModel):
    id: str
    timesheet_entry_id: str
    anomaly_type: str  # WEEKEND | OVER_12H | COMPLETED_PROJECT | DUPLICATE
    detected_at: Optional[datetime] = None

class AnomalyFlagsResponse(BaseModel):
    flags: List[AnomalyFlagItem]

# ---------------------------------------------------------------------------
# Timesheet Dispute Resolution
# ---------------------------------------------------------------------------

class RaiseDisputeRequest(BaseModel):
    raised_by: str  # RM | EMPLOYEE | CLIENT -- matches DISPUTE_RAISED_BY
    reason: str = Field(..., min_length=50)
    disputed_date: Optional[date] = None
    disputed_hours: Optional[float] = None

class ResolveDisputeRequest(BaseModel):
    resolution: str  # ADJUSTED | CONFIRMED
    resolution_notes: str
    adjusted_hours: Optional[float] = None

class DisputeItem(BaseModel):
    id: str
    timesheet_id: str
    raised_by: str
    raised_by_user_id: Optional[str] = None
    disputed_date: Optional[date] = None
    disputed_hours: Optional[float] = None
    original_hours: float
    reason: str
    status: str
    resolved_by: Optional[str] = None
    resolved_at: Optional[datetime] = None
    resolution_notes: Optional[str] = None
    adjusted_hours: Optional[float] = None

class DisputeListResponse(BaseModel):
    disputes: List[DisputeItem]
