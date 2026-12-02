"""
Help Desk / IT-HR Ticketing -- built on top of Task (task_type='TICKET'),
not a parallel object. Internal-employees-only.

Real decisions, 2026-08-04 session (see module docstring in
app.models.ticket for the full ServiceNow/Salesforce/Zendesk/Freshdesk
research this was built against):
- Priority is DERIVED from Impact x Urgency (ServiceNow's own real
  pattern), never picked directly -- a more precise anti-inflation
  mechanism for tickets specifically than Task's own Thunder-challenge
  gate (which still applies if a caller manually overrides Priority
  to URGENT after the fact, but the normal ticket-creation path never
  needs it).
- Category routes to a Department via the real, admin-configurable
  TicketCategoryRoute table -- no hardcoded HR/IT/Facilities/Other
  list, covers every department per Avinash's explicit direction.
- Unmatched category: created with department_id=None (unassigned,
  no round-robin fires) rather than guessing a department -- surfaced
  for manual triage, never silently misrouted.
"""
from datetime import datetime, timedelta
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.task import Task
from app.models.ticket import (
    IMPACT_URGENCY_PRIORITY_MATRIX, TICKET_IMPACTS, TICKET_URGENCIES,
    TicketCategoryRoute, TicketDetail, TicketSLAPolicy,
)

def derive_priority_from_impact_urgency(impact: str, urgency: str) -> str:
    if impact not in TICKET_IMPACTS:
        raise ValueError(f"Unknown impact {impact!r}")
    if urgency not in TICKET_URGENCIES:
        raise ValueError(f"Unknown urgency {urgency!r}")
    return IMPACT_URGENCY_PRIORITY_MATRIX[(impact, urgency)]

def resolve_category_department(db: Session, *, category: str, subcategory: Optional[str] = None) -> Optional[int]:
    """Exact (category, subcategory) match first, then a
    (category, NULL) fallback route -- lets an admin configure one
    catch-all route per category without enumerating every
    subcategory."""
    route = db.query(TicketCategoryRoute).filter(
        TicketCategoryRoute.category == category,
        TicketCategoryRoute.subcategory == subcategory,
        TicketCategoryRoute.is_active.is_(True),
    ).first()
    if not route and subcategory is not None:
        route = db.query(TicketCategoryRoute).filter(
            TicketCategoryRoute.category == category,
            TicketCategoryRoute.subcategory.is_(None),
            TicketCategoryRoute.is_active.is_(True),
        ).first()
    return route.department_id if route else None

def list_categories(db: Session) -> List[TicketCategoryRoute]:
    return db.query(TicketCategoryRoute).filter(TicketCategoryRoute.is_active.is_(True)).order_by(TicketCategoryRoute.category).all()

def create_ticket(
    db: Session,
    *,
    title: str,
    description: Optional[str],
    impact: str,
    urgency: str,
    category: str,
    subcategory: Optional[str] = None,
    created_by_user_id: str,
    is_external: bool = False,
    assigned_to_user_id: Optional[str] = None,
    tenant_id: Optional[int] = None,
    department_id: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Task:
    from app.services.task_service import create_task

    now = now or datetime.utcnow()
    priority = derive_priority_from_impact_urgency(impact, urgency)
    # The function picked on the form wins; otherwise the category's route
    department_id = department_id or resolve_category_department(db, category=category, subcategory=subcategory)

    task = create_task(
        db, title=title, description=description, priority=priority,
        created_by_user_id=created_by_user_id, department_id=department_id,
        is_external=is_external, task_type="TICKET", category=category, subcategory=subcategory,
        assigned_to_user_id=assigned_to_user_id, tenant_id=tenant_id,
    )
    if task.assigned_to_user_id is None:
        # No route for the category, or nobody in its function yet: a ticket nobody owns is never
        # worked, so it stays with whoever raised it until they assign it
        task.assigned_to_user_id = created_by_user_id

    policy = db.query(TicketSLAPolicy).filter(TicketSLAPolicy.priority == priority).first()
    response_minutes = policy.response_minutes if policy else 24 * 60
    resolution_minutes = policy.resolution_minutes if policy else 7 * 24 * 60

    detail = TicketDetail(
        task_id=task.id, impact=impact, urgency=urgency,
        response_due_at=now + timedelta(minutes=response_minutes),
        resolution_due_at=now + timedelta(minutes=resolution_minutes),
    )
    db.add(detail)

    # Response-SLA due date IS the ticket's own due_date for the daily-
    # list ranking (Task.due_date drives Layer 1's hard filter) -- a
    # ticket with no due_date would never surface on anyone's daily
    # list, silently defeating the SLA it just committed to.
    task.due_date = detail.response_due_at
    db.add(task)
    db.commit()
    db.refresh(task)
    return task

def record_first_response(db: Session, task: Task, *, now: Optional[datetime] = None) -> Optional[TicketDetail]:
    """Once responded to, the ticket's relevant deadline shifts from
    Response SLA to Resolution SLA -- Task.due_date (which drives the
    daily-list Layer 1 hard filter) moves with it, so the ticket keeps
    surfacing correctly until actually resolved instead of looking
    perpetually overdue against a response deadline it already met."""
    detail = db.query(TicketDetail).filter(TicketDetail.task_id == task.id).first()
    if detail and detail.first_response_at is None:
        detail.first_response_at = now or datetime.utcnow()
        db.add(detail)
        task.due_date = detail.resolution_due_at
        task.is_escalated = False  # a response-SLA escalation shouldn't linger once resolution becomes the live deadline
        db.add(task)
        db.commit()
        db.refresh(detail)
    return detail


def list_templates(db: Session, tenant_id: Optional[int], *, include_retired: bool = False) -> list:
    from app.models.ticket import TicketTemplate

    query = db.query(TicketTemplate).filter(TicketTemplate.tenant_id == tenant_id)
    if not include_retired:
        query = query.filter(TicketTemplate.is_active.is_(True))
    return query.order_by(TicketTemplate.sort_order, TicketTemplate.name).all()


def _is_blank(value) -> bool:
    return value in (None, "") or value == []


def format_field_value(value) -> str:
    """A form answer as text: a list of item lines becomes one line each (qty x item, spec, price)."""
    if isinstance(value, list):
        out = []
        for line in value:
            if not isinstance(line, dict) or not (line.get("item") or "").strip():
                continue
            spec = f" -- {line['spec']}" if line.get("spec") else ""
            price = f" (USD {line['price']})" if line.get("price") else ""
            out.append(f"{line.get('qty') or 1} x {line['item']}{spec}{price}")
        return "; ".join(out)
    return str(value)


def render_template(template, values: dict, *, strict: bool = True) -> tuple:
    """(title, description) of a ticket made from a template: every required field filled, select
    answers one of the template's options, the checklist appended. Raises ValueError naming what is
    missing or wrong."""
    values = {k: (v.strip() if isinstance(v, str) else v) for k, v in (values or {}).items()}
    missing = [f["label"] for f in template.fields if f.get("required") and _is_blank(values.get(f["key"]))]
    if "{employee_name}" in template.title_template and not values.get("employee_name")             and not any(f["key"] == "employee_name" for f in template.fields):
        missing.insert(0, "Person (name)")  # the title names the person; the form asks for them
    if missing and strict:
        raise ValueError(f"Fill in: {', '.join(missing)}")
    for f in template.fields:
        answer = values.get(f["key"])
        if not strict:  # automatic tickets carry system values; the form's own rules apply to people only
            continue
        if answer not in (None, "") and f.get("options") and answer not in f["options"]:
            raise ValueError(f"{f['label']} must be one of: {', '.join(f['options'])}")
        if answer not in (None, "") and f.get("type") == "yesno" and answer not in ("Yes", "No"):
            raise ValueError(f"{f['label']} must be Yes or No")

    class _Blank(dict):
        def __missing__(self, key):
            return "-"

    title = template.title_template.format_map(_Blank({k: v for k, v in values.items() if v not in (None, "")}))
    lines = [f"{f['label']}: {format_field_value(values[f['key']])}" for f in template.fields
             if not _is_blank(values.get(f["key"]))]
    if template.checklist:
        lines += ["", "Checklist:"] + [f"[ ] {item}" for item in template.checklist]
    if template.steps:
        lines += ["", "Steps (each owner has their own task under this ticket):"]
        lines += [f"[ ] {step['item']} -- {step['owner'].replace('_', ' ').title()}" for step in template.steps]
    return title[:300], "\n".join(lines)


def create_ticket_from_template(db: Session, *, template_code: str, values: dict, created_by_user_id: str,
                                tenant_id: Optional[int], impact: Optional[str] = None, urgency: Optional[str] = None,
                                department_id: Optional[str] = None, assigned_to_user_id: Optional[str] = None,
                                is_external: bool = False, strict: bool = True) -> Task:
    """A ticket of a standard kind: the template sets category, function, impact and urgency (the form
    may change impact, urgency, function and assignee), its title and its description."""
    from app.models.ticket import TicketTemplate

    template = db.query(TicketTemplate).filter(TicketTemplate.tenant_id == tenant_id, TicketTemplate.code == template_code,
                                               TicketTemplate.is_active.is_(True)).first()
    if template is None:
        raise LookupError(f"No active ticket template {template_code!r}")
    title, description = render_template(template, values, strict=strict)
    return create_ticket(
        db, title=title, description=description, impact=impact or template.impact, urgency=urgency or template.urgency,
        category=template.category, subcategory=template.name, created_by_user_id=created_by_user_id,
        is_external=is_external, assigned_to_user_id=assigned_to_user_id, tenant_id=tenant_id,
        department_id=department_id or template.department_id,
    )
