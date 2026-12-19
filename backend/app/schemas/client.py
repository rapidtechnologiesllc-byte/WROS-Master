from datetime import date, datetime
import logging
from typing import Optional

from pydantic import BaseModel

logger = logging.getLogger(__name__)

class ClientListItem(BaseModel):
    id: str
    company_name: str
    status: str
    business_unit_id: Optional[int] = None
    # Contracting company (BX-US / BX-IN): which of our companies invoices this client
    contracting_company_id: Optional[str] = None
    # 2026-08-12, Avinash: BU wasn't visible anywhere in Client Management
    # UI despite business_unit_id already being the real P&L-mapping
    # mechanism (every Opportunity/Demand/revenue figure under a client
    # inherits BU by joining through here -- see revenue_visibility_scope.py).
    # Resolved name so the UI doesn't have to show/cross-reference a raw ID.
    business_unit_name: Optional[str] = None
    contracting_company_name: Optional[str] = None
    # Account manager (HRMS-0709); the user pick wins over the legacy employee field
    account_manager_employee_id: Optional[str] = None
    account_manager_user_id: Optional[str] = None
    account_manager_name: Optional[str] = None
    # Client Owner: who owns the relationship (separate from the account manager)
    client_owner_user_id: Optional[str] = None
    client_owner_name: Optional[str] = None
    line_type: Optional[str] = None
    # Not shown/edited anywhere -- exposed only so the Create Job screen
    # can derive Internal (BlitzenX) vs External without a per-client
    # fetch. See JobCreate.js's client-selection effect.
    website: Optional[str] = None

    class Config:
        from_attributes = True

class ClientListResponse(BaseModel):
    clients: list[ClientListItem]

class ClientContactCreateRequest(BaseModel):
    name: str
    email: str
    phone: Optional[str] = None

class ClientCreateRequest(BaseModel):
    company_name: str
    # 2026-08-07 redesign, per Avinash's live-testing feedback (real
    # JobDiva client record shown as reference: contacts are their own
    # tab, not a field that blocks creating the company record):
    # hiring_manager/timesheet_approver are now OPTIONAL at creation.
    # They're still required before a client can go status=ACTIVE --
    # see client_service.STATUSES_REQUIRING_CONTACT / set_client_status()
    # -- captured via POST /clients/{client_id}/contacts as a separate
    # step instead of blocking the create form.
    # 2026-08-07 further: website is now OPTIONAL (prospect clients
    # may not have a website yet). line_type defaults to CORE.
    line_type: str = "CORE"
    country: Optional[str] = None
    website: Optional[str] = None
    billing_currency: str = "USD"
    hiring_manager: Optional[ClientContactCreateRequest] = None
    timesheet_approver: Optional[ClientContactCreateRequest] = None
    # Chosen from the Business Units dropdown (defaults to the creator's BU in the form)
    business_unit_id: Optional[int] = None
    # Contracting company (BX-US / BX-IN): which of our companies invoices this client
    contracting_company_id: Optional[str] = None
    company_short_name: Optional[str] = None
    tier: Optional[str] = None
    notes: Optional[str] = None
    # Picked from the Users & Access Control user list
    account_manager_user_id: Optional[str] = None
    # Client Owner, from the same user list; defaults to the creator
    client_owner_user_id: Optional[str] = None

class ClientCreateResponse(BaseModel):
    id: str
    company_name: str
    business_unit_id: Optional[int]
    # Contracting company (BX-US / BX-IN): which of our companies invoices this client
    contracting_company_id: Optional[str] = None

    class Config:
        from_attributes = True

class ClientContactAddRequest(BaseModel):
    name: str
    email: str
    phone: Optional[str] = None
    role_type: str

class ClientContactResponse(BaseModel):
    id: str
    client_id: str
    name: str
    title: Optional[str] = None
    email: str  # masked (j***@acme.com) unless details_visible
    phone: Optional[str] = None
    role_type: str
    is_primary: bool
    linkedin_url: Optional[str] = None
    # False: the user is not privileged for this client (account manager, client owner, its BU's Partner, CEO), so
    # the email is masked and phone and LinkedIn are hidden (CEO 2026-11-27)
    details_visible: bool = True

    class Config:
        from_attributes = True

class ClientContactsListResponse(BaseModel):
    contacts: list[ClientContactResponse]

class ClientDetailResponse(BaseModel):
    id: str
    company_name: str
    company_short_name: Optional[str]
    industry: Optional[str]
    country: Optional[str]
    client_type: str
    line_type: Optional[str]
    website: Optional[str]
    tier: str
    technology: str = ""
    status: str
    business_unit_id: Optional[int]
    # Contracting company (BX-US / BX-IN): which of our companies invoices this client
    contracting_company_id: Optional[str] = None
    business_unit_name: Optional[str] = None
    contracting_company_name: Optional[str] = None
    account_manager_employee_id: Optional[str] = None
    account_manager_user_id: Optional[str] = None
    account_manager_name: Optional[str] = None
    client_owner_user_id: Optional[str] = None
    client_owner_name: Optional[str] = None
    billing_address: Optional[str]
    billing_currency: str
    payment_terms_days: int
    # the client approves its own timesheets before they are invoiced (emailed link / VMS evidence)
    requires_client_timesheet_approval: bool = False
    tax_id_client: Optional[str]
    contract_start_date: Optional[date]
    contract_end_date: Optional[date]
    contract_url: Optional[str]
    nda_signed: bool
    nda_url: Optional[str]
    notes: Optional[str]

    class Config:
        from_attributes = True

class ClientUpdateRequest(BaseModel):
    # Routed separately to client_service.assign_account_manager() (real
    # audit-history + notification side effects), not through the generic
    # update_client_details() path -- see update_client_endpoint().
    account_manager_employee_id: Optional[str] = None
    # Preferred over account_manager_employee_id; null clears the account manager
    account_manager_user_id: Optional[str] = None
    # Routed separately to client_service.assign_client_owner(); null clears the client owner
    client_owner_user_id: Optional[str] = None
    # Routed separately to client_service.set_client_status() (BR-01 contact rule + history)
    status: Optional[str] = None
    # Routed separately to client_service.set_client_business_unit()
    business_unit_id: Optional[int] = None
    # Contracting company (BX-US / BX-IN): which of our companies invoices this client
    contracting_company_id: Optional[str] = None
    company_name: Optional[str] = None
    company_short_name: Optional[str] = None
    industry: Optional[str] = None
    country: Optional[str] = None
    client_type: Optional[str] = None
    line_type: Optional[str] = None
    website: Optional[str] = None
    tier: Optional[str] = None
    # #804: the technology the work is in; "" clears it (the location's BU head then owns the client)
    technology: Optional[str] = None
    billing_address: Optional[str] = None
    billing_currency: Optional[str] = None
    payment_terms_days: Optional[int] = None
    requires_client_timesheet_approval: Optional[bool] = None
    tax_id_client: Optional[str] = None
    contract_start_date: Optional[date] = None
    contract_end_date: Optional[date] = None
    contract_url: Optional[str] = None
    nda_signed: Optional[bool] = None
    nda_url: Optional[str] = None
    notes: Optional[str] = None


class ClientHistoryEntry(BaseModel):
    """One line of a client's History tab: a change (kind CHANGE) or an email (kind EMAIL)."""
    kind: str
    at: datetime
    by: Optional[str] = None
    title: str
    lines: list[str] = []
    # emails only: OUT (we wrote to the client), IN (the client wrote to us), TEAM (system email to our team)
    direction: Optional[str] = None
    from_address: Optional[str] = None
    to_addresses: Optional[str] = None
    cc_addresses: Optional[str] = None
    snippet: Optional[str] = None


class ClientHistoryResponse(BaseModel):
    client_id: str
    # the mailbox to CC/BCC so an email to the client is logged here
    logging_mailbox: str
    entries: list[ClientHistoryEntry]


class ClientNextStep(BaseModel):
    title: str
    owner_user_id: str
    due_date: Optional[date] = None


class ClientUpdateCreateRequest(BaseModel):
    """A meeting or conversation with the client; its next steps become tasks."""
    meeting_date: date
    summary: str
    attendees: Optional[str] = None
    decisions: Optional[str] = None
    opportunity_id: Optional[str] = None
    next_steps: list[ClientNextStep] = []


class ClientUpdateCreateResponse(BaseModel):
    id: int
    task_ids: list[int]
