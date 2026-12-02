from datetime import date, datetime
import logging
from typing import List, Optional

from pydantic import BaseModel

logger = logging.getLogger(__name__)

class ClientSplit(BaseModel):
    """One client's part of a split: by percent, or by amount (every line the same way)."""
    client_id: str
    percent: Optional[float] = None
    amount_usd_cents: Optional[int] = None

class ExpenseCreateRequest(BaseModel):
    purpose: str
    expense_category: str
    amount_usd_cents: int
    expense_date: date
    expense_end_date: Optional[date] = None  # the last day, when it covers several
    # who the spend is on: INTERNAL / CLIENT (client_id) / SPLIT (client_splits)
    spend_for: Optional[str] = None
    client_id: Optional[str] = None
    project_id: Optional[str] = None  # the project the spend is for (its cost against a fixed bid)
    client_splits: Optional[List[ClientSplit]] = None
    event_id: Optional[str] = None  # the shared conference (GET/POST /expense-events)
    investment_label: Optional[str] = None
    travel_type: Optional[str] = None
    trip_label: Optional[str] = None
    location: Optional[str] = None
    description: Optional[str] = None
    receipt_ref: Optional[str] = None
    # The employee it is for (Employee.id); empty = yourself. Anyone else needs the expenses:create
    # grant on a role template (Accounts uploading on the employee's behalf).
    expense_for_employee_id: Optional[str] = None

class ExpenseUpdateRequest(BaseModel):
    """Everything the person said when logging it (the expense's receipts have their own calls)."""
    purpose: str
    expense_category: str
    amount_usd_cents: int
    expense_date: date
    expense_end_date: Optional[date] = None
    spend_for: Optional[str] = None
    client_id: Optional[str] = None
    client_splits: Optional[List[ClientSplit]] = None
    event_id: Optional[str] = None
    investment_label: Optional[str] = None
    travel_type: Optional[str] = None
    trip_label: Optional[str] = None
    location: Optional[str] = None
    description: Optional[str] = None
    receipt_ref: Optional[str] = None

class ExpenseRejectRequest(BaseModel):
    reason: Optional[str] = None

class ExpenseAttributionRequest(BaseModel):
    spend_for: str
    client_id: Optional[str] = None
    client_splits: Optional[List[ClientSplit]] = None
    event_id: Optional[str] = None

class ExpenseShareItem(BaseModel):
    client_id: str
    company_name: Optional[str] = None
    share_bps: int
    amount_usd_cents: int

    class Config:
        from_attributes = True

class ExpenseReceiptItem(BaseModel):
    id: str
    file_name: Optional[str] = None
    content_type: Optional[str] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True

class ExpenseEditItem(BaseModel):
    summary: str
    changed_by_name: Optional[str] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True

class ExpenseItem(BaseModel):
    id: str
    logged_by_user_id: str  # the person the expense is for
    logged_by_name: Optional[str] = None
    uploaded_by_user_id: Optional[str] = None  # Accounts, when they uploaded it for that person
    uploaded_by_name: Optional[str] = None
    business_unit_id: Optional[int]
    purpose: str
    spend_for: Optional[str] = None
    client_id: Optional[str]
    client_name: Optional[str] = None
    client_shares: List[ExpenseShareItem] = []
    event_id: Optional[str] = None
    conference_name: Optional[str]
    investment_label: Optional[str]
    expense_category: str
    travel_type: Optional[str]
    trip_label: Optional[str]
    visit_id: Optional[str] = None  # the visit it is one line of (GET /expenses/visits/{id})
    visit_name: Optional[str] = None
    amount_usd_cents: int
    location: Optional[str]
    description: Optional[str]
    receipt_ref: Optional[str]
    expense_date: date
    expense_end_date: Optional[date] = None
    receipts: List[ExpenseReceiptItem] = []
    edits: List[ExpenseEditItem] = []
    manager_review_note: Optional[str] = None
    manager_approval_status: Optional[str] = None  # PENDING -> APPROVED/REJECTED (counts in P&L once APPROVED)
    manager_approved_by: Optional[str] = None
    payment_status: str
    approved_by: Optional[str]
    created_at: Optional[datetime]
    receipt_check_status: Optional[str] = None  # NOT_ATTACHED / MATCHED / MISMATCH / UNREADABLE
    receipt_check_detail: Optional[str] = None
    receipt_content_type: Optional[str] = None

    class Config:
        from_attributes = True

class ExpenseListResponse(BaseModel):
    expenses: list[ExpenseItem]

class ExpenseVisitCreateRequest(BaseModel):
    """What every line of a visit shares (CEO 2026-11-14). A split is by percent."""
    name: str
    purpose: str
    spend_for: Optional[str] = None
    client_id: Optional[str] = None
    client_splits: Optional[List[ClientSplit]] = None
    event_id: Optional[str] = None
    investment_label: Optional[str] = None
    location: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None

class ExpenseVisitUpdateRequest(BaseModel):
    name: Optional[str] = None
    location: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None

class ExpenseVisitDraftSubmitRequest(BaseModel):
    """What one receipt of a visit was for: it becomes its own expense line."""
    description: str
    expense_category: str
    amount_usd_cents: int
    expense_date: date
    expense_end_date: Optional[date] = None
    travel_type: Optional[str] = None

class ExpenseVisitDraftItem(BaseModel):
    id: str
    file_name: Optional[str] = None
    content_type: Optional[str] = None
    read_error: Optional[str] = None
    amount_usd_cents: Optional[int] = None  # what the receipt says, to fill in
    expense_date: Optional[str] = None
    merchant: Optional[str] = None
    currency: Optional[str] = None

class ExpenseVisitDetail(BaseModel):
    id: str
    name: str
    purpose: str
    spend_for: str
    client_id: Optional[str] = None
    client_name: Optional[str] = None
    client_splits: List[ClientSplit] = []
    event_id: Optional[str] = None
    conference_name: Optional[str] = None
    investment_label: Optional[str] = None
    location: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    total_usd_cents: int
    status: str  # NEEDS_DETAILS / PENDING_MANAGER / FINANCE_REVIEW / APPROVED / REIMBURSED / SOME_REJECTED / EMPTY
    lines: List[ExpenseItem] = []
    drafts: List[ExpenseVisitDraftItem] = []

class ClientInvestmentPositionResponse(BaseModel):
    client_id: str
    company_name: str
    status: str
    prospect_since: Optional[datetime]
    converted_on: Optional[datetime]
    total_expense_usd_cents: int
    total_revenue_usd_cents: int
    net_position_usd_cents: int
    breakeven_date: Optional[date]
    expense_count: int

class ExpenseEventCreateRequest(BaseModel):
    name: str
    year: Optional[int] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    location: Optional[str] = None
    confirm_new: bool = False  # "this really is a different event" after a near-match warning

class ExpenseEventItem(BaseModel):
    id: str
    name: str
    year: int
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    location: Optional[str] = None
    match_score: Optional[float] = None
    created: Optional[bool] = None

    class Config:
        from_attributes = True

class ExpenseEventListResponse(BaseModel):
    events: List[ExpenseEventItem]

class ExpenseEventMergeRequest(BaseModel):
    into_event_id: str

class EventClientCost(BaseModel):
    client_id: Optional[str]
    company_name: Optional[str]
    amount_usd_cents: int

class EventPersonCost(BaseModel):
    user_id: str
    name: str
    amount_usd_cents: int

class ExpenseEventSummaryResponse(BaseModel):
    event_id: str
    name: str
    year: int
    start_date: Optional[date]
    end_date: Optional[date]
    location: Optional[str]
    total_usd_cents: int
    approved_usd_cents: int
    pending_usd_cents: int
    expense_count: int
    by_client: List[EventClientCost]
    by_person: List[EventPersonCost]


class ExpenseEmployeeOption(BaseModel):
    id: str
    name: str
    email: Optional[str] = None
    business_unit_id: Optional[int] = None


class ExpenseEmployeeListResponse(BaseModel):
    employees: List[ExpenseEmployeeOption]


class ReceiptUploadResult(BaseModel):
    """One file of a bulk upload: CREATED (receipt matched, manager step approved), NEEDS_REVIEW
    (created, waiting for the manager, with the reasons) or FAILED (nothing created, with the reason)."""
    filename: Optional[str] = None
    status: str
    expense_id: Optional[str] = None
    receipt_check_status: Optional[str] = None
    amount_usd_cents: Optional[int] = None
    expense_date: Optional[date] = None
    reasons: List[str] = []
