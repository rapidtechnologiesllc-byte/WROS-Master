"""
Help Desk / IT-HR Ticketing.
==================================================================
Prefix: /tickets
Tag:    tickets

Internal-employees-only, same auth posture as /tasks -- any
authenticated Users row, every department/function, not HR/IT-only.

POST /tickets                          -- create (Impact x Urgency -> Priority, category routes to department)
GET  /tickets/categories                -- configured categories, for a create-form dropdown
GET  /tickets/templates                 -- standard ticket kinds (onboarding, offboarding, timesheet issue...)
POST /tickets/from-template             -- create a ticket of a standard kind from its filled-in fields
POST /tickets/{id}/first-response       -- assignee marks first response sent
GET  /tickets/{id}/detail               -- SLA detail for one ticket

Admin (category routing + SLA policy config), gated same as
/rbac/departments (rbac.manage):
GET    /tickets/admin/routing
POST   /tickets/admin/routing
GET    /tickets/admin/sla-policies
PATCH  /tickets/admin/sla-policies/{priority}
GET    /tickets/admin/templates            -- all templates, retired included
PATCH  /tickets/admin/templates/{id}
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_internal_user, require_resource_permission
from app.models.task import TASK_PRIORITIES, Task
from app.models.ticket import TicketCategoryRoute, TicketDetail, TicketSLAPolicy
from app.models.user import Users
from app.schemas.task import TaskResponse
from app.schemas.ticket import (
    TicketCategoryResponse, TicketCategoryRouteCreateRequest, TicketCreateRequest,
    TicketDetailResponse, TicketFromTemplateRequest, TicketSLAPolicyResponse, TicketSLAPolicyUpdateRequest,
    TicketTemplateResponse, TicketTemplateUpdateRequest,
)
from app.services.ticket_service import (
    create_ticket, create_ticket_from_template, list_categories, list_templates, record_first_response,
)

router = APIRouter(prefix="/tickets", tags=["tickets"])

# CEO 2026-12-11 (#742): every employee can raise a help desk ticket; my-tasks view is the right every
# signed-in employee holds. Routing administration stays on ticket-routing edit.
@router.post(
    "",
    response_model=TaskResponse,
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def create_ticket_endpoint(
    body: TicketCreateRequest, current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db),
):
    if body.assigned_to_user_id and db.query(Users.UserID).filter(
            Users.UserID == body.assigned_to_user_id, Users.tenant_id == current_user.tenant_id,
            Users.terminated_at.is_(None)).first() is None:
        raise HTTPException(status_code=422, detail="Assign the ticket to an active user of your organization")
    if body.department_id:
        from app.api.v1.endpoints.tasks import function_or_422
        function_or_422(db, current_user, body.department_id)
    try:
        return create_ticket(
            db, title=body.title, description=body.description, impact=body.impact, urgency=body.urgency,
            category=body.category, subcategory=body.subcategory, created_by_user_id=current_user.UserID,
            is_external=body.is_external, assigned_to_user_id=body.assigned_to_user_id or None,
            tenant_id=current_user.tenant_id, department_id=body.department_id or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

@router.get(
    "/categories",
    response_model=list[TicketCategoryResponse],
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def get_categories(current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    return list_categories(db)


# A read: was registered as POST on the same path as create, so creating a
# rule returned the list instead of saving
@router.get("/admin/routing", response_model=list[TicketCategoryResponse], dependencies=[Depends(require_resource_permission("ticket-routing", "view"))])
def list_routing_rules(db: Session = Depends(get_db)):
    return db.query(TicketCategoryRoute).order_by(TicketCategoryRoute.category).all()

@router.post("/admin/routing", response_model=TicketCategoryResponse, dependencies=[Depends(require_resource_permission("ticket-routing", "edit"))])
def create_routing_rule(body: TicketCategoryRouteCreateRequest, db: Session = Depends(get_db)):
    existing = db.query(TicketCategoryRoute).filter(
        TicketCategoryRoute.category == body.category, TicketCategoryRoute.subcategory == body.subcategory,
    ).first()
    if existing:
        raise HTTPException(status_code=409, detail="A route for this category/subcategory already exists.")
    route = TicketCategoryRoute(category=body.category, subcategory=body.subcategory, department_id=body.department_id)
    db.add(route)
    db.commit()
    db.refresh(route)
    return route

@router.get("/admin/sla-policies", response_model=list[TicketSLAPolicyResponse], dependencies=[Depends(require_resource_permission("ticket-routing", "edit"))])
def list_sla_policies(db: Session = Depends(get_db)):
    return db.query(TicketSLAPolicy).all()

@router.patch("/admin/sla-policies/{priority}", response_model=TicketSLAPolicyResponse, dependencies=[Depends(require_resource_permission("ticket-routing", "edit"))])
def update_sla_policy(priority: str, body: TicketSLAPolicyUpdateRequest, db: Session = Depends(get_db)):
    if priority not in TASK_PRIORITIES:
        raise HTTPException(status_code=422, detail=f"Unknown priority {priority!r}")
    policy = db.query(TicketSLAPolicy).filter(TicketSLAPolicy.priority == priority).first()
    if not policy:
        policy = TicketSLAPolicy(priority=priority)
    policy.response_minutes = body.response_minutes
    policy.resolution_minutes = body.resolution_minutes
    db.add(policy)
    db.commit()
    db.refresh(policy)
    return policy


def _check_people(db: Session, user: Users, assigned_to_user_id: Optional[str], department_id: Optional[str]) -> None:
    from app.api.v1.endpoints.tasks import function_or_422

    if assigned_to_user_id and db.query(Users.UserID).filter(
            Users.UserID == assigned_to_user_id, Users.tenant_id == user.tenant_id,
            Users.terminated_at.is_(None)).first() is None:
        raise HTTPException(status_code=422, detail="Assign the ticket to an active user of your organization")
    if department_id:
        function_or_422(db, user, department_id)


@router.get(
    "/templates",
    response_model=list[TicketTemplateResponse],
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def get_templates(current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    return list_templates(db, current_user.tenant_id)


@router.post(
    "/from-template",
    response_model=TaskResponse,
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def create_from_template(body: TicketFromTemplateRequest, current_user: Users = Depends(get_current_internal_user),
                         db: Session = Depends(get_db)):
    from app.models.ticket import TicketTemplate
    from app.services.ticket_automation import raise_ticket
    from app.services.ticket_service import render_template

    from app.models.candidate import Candidate
    from app.models.employee import Employee
    from app.services.thunder_mail.forward_intake_actions import search_targets  # noqa: F401 -- scope rules live there

    _check_people(db, current_user, body.assigned_to_user_id, body.department_id)
    employee = candidate = None
    if body.about_employee_id:
        employee = db.query(Employee).filter(Employee.id == body.about_employee_id,
                                             Employee.tenant_id == current_user.tenant_id).first()
        if employee is None:
            raise HTTPException(status_code=422, detail="Pick the employee the ticket is about")
    if body.about_candidate_id:
        candidate = db.query(Candidate).filter(Candidate.candidateID == body.about_candidate_id,
                                               Candidate.tenant_id == current_user.tenant_id).first()
        if candidate is None:
            raise HTTPException(status_code=422, detail="Pick the candidate the ticket is about")
    fields = dict(body.fields or {})
    if employee is not None and not fields.get("employee_name"):
        fields["employee_name"] = f"{employee.first_name} {employee.last_name}".strip()
    if candidate is not None and not fields.get("employee_name"):
        fields["employee_name"] = " ".join(p for p in (candidate.candidateFirstName, candidate.candidateLastName) if p)
    template = db.query(TicketTemplate).filter(TicketTemplate.tenant_id == current_user.tenant_id,
                                               TicketTemplate.code == body.template_code,
                                               TicketTemplate.is_active.is_(True)).first()
    if template is None:
        raise HTTPException(status_code=404, detail=f"No active ticket template {body.template_code!r}")
    try:
        render_template(template, fields, strict=True)  # the form's required fields, checked here too
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    # Split by owner, the same as the automatic tickets: one task per owner under the ticket
    return raise_ticket(db, template, raised_by_user_id=current_user.UserID, tenant_id=current_user.tenant_id,
                        values=fields, employee=employee, candidate=candidate,
                        candidate_id=candidate.candidateID if candidate is not None else None,
                        impact=body.impact, urgency=body.urgency, strict=True)


@router.get(
    "/people",
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]  # part of raising a ticket (#742)
)
def ticket_people(q: str = "", current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    """Employees and candidates a ticket can be about, by name or email, within the caller's business-unit scope."""
    from app.services.thunder_mail.forward_intake_actions import search_targets

    rows = []
    for kind in ("employee", "candidate"):
        for row in search_targets(db, current_user, kind, q):
            rows.append({**row, "kind": kind})
    return {"results": rows}


@router.get("/admin/templates", response_model=list[TicketTemplateResponse],
            dependencies=[Depends(require_resource_permission("ticket-routing", "edit"))])
def list_all_templates(current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    return list_templates(db, current_user.tenant_id, include_retired=True)


@router.patch("/admin/templates/{template_id}", response_model=TicketTemplateResponse,
              dependencies=[Depends(require_resource_permission("ticket-routing", "edit"))])
def update_template(template_id: int, body: TicketTemplateUpdateRequest,
                    current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    from app.models.ticket import TicketTemplate
    from app.services.ticket_service import derive_priority_from_impact_urgency

    template = db.query(TicketTemplate).filter(TicketTemplate.id == template_id,
                                               TicketTemplate.tenant_id == current_user.tenant_id).first()
    if template is None:
        raise HTTPException(status_code=404, detail="Ticket template not found")
    changes = body.model_dump(exclude_unset=True)
    if changes.get("department_id"):
        _check_people(db, current_user, None, changes["department_id"])
    try:
        derive_priority_from_impact_urgency(changes.get("impact", template.impact), changes.get("urgency", template.urgency))
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"Unknown impact or urgency: {exc}")
    for key, value in changes.items():
        setattr(template, key, value)
    db.commit()
    db.refresh(template)
    return template
