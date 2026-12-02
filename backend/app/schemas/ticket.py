"""Pydantic schemas -- Help Desk/IT-HR Ticketing."""
from datetime import datetime
import logging
from typing import Optional

from pydantic import BaseModel

logger = logging.getLogger(__name__)

class TicketCreateRequest(BaseModel):
    title: str
    description: Optional[str] = None
    impact: str
    urgency: str
    category: str
    subcategory: Optional[str] = None
    is_external: bool = False
    # Who works it; empty = the category's function picks (round-robin), else whoever raised it
    assigned_to_user_id: Optional[str] = None
    # The function that works it; empty = the category's route decides
    department_id: Optional[str] = None

class TicketCategoryResponse(BaseModel):
    category: str
    subcategory: Optional[str]
    department_id: str

    class Config:
        from_attributes = True

class TicketCategoryRouteCreateRequest(BaseModel):
    category: str
    subcategory: Optional[str] = None
    department_id: str

class TicketSLAPolicyUpdateRequest(BaseModel):
    response_minutes: int
    resolution_minutes: int

class TicketSLAPolicyResponse(BaseModel):
    priority: str
    response_minutes: int
    resolution_minutes: int

    class Config:
        from_attributes = True

class TicketDetailResponse(BaseModel):
    task_id: int
    impact: str
    urgency: str
    response_due_at: datetime
    resolution_due_at: datetime
    first_response_at: Optional[datetime]
    response_breached: bool
    resolution_breached: bool

    class Config:
        from_attributes = True

class TicketTemplateResponse(BaseModel):
    id: int
    code: str
    name: str
    group_name: str
    category: str
    department_id: Optional[str]
    impact: str
    urgency: str
    title_template: str
    checklist: list
    fields: list
    sort_order: int
    is_active: bool

    class Config:
        from_attributes = True

class TicketFromTemplateRequest(BaseModel):
    template_code: str
    fields: dict = {}
    # The employee or candidate the ticket is about (picked from search, not typed)
    about_employee_id: Optional[str] = None
    about_candidate_id: Optional[str] = None
    impact: Optional[str] = None
    urgency: Optional[str] = None
    department_id: Optional[str] = None
    assigned_to_user_id: Optional[str] = None
    is_external: bool = False

class TicketTemplateUpdateRequest(BaseModel):
    name: Optional[str] = None
    category: Optional[str] = None
    department_id: Optional[str] = None
    impact: Optional[str] = None
    urgency: Optional[str] = None
    title_template: Optional[str] = None
    checklist: Optional[list] = None
    fields: Optional[list] = None
    is_active: Optional[bool] = None
