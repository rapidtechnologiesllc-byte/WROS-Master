"""Tickets that raise themselves when the business does something (CEO 2026-12-01: onboarding, moving to a
project, coming on the bench, employment ending and the rest must not depend on someone remembering).

raise_ticket(...) makes one help desk ticket from a standard template and splits its steps by owner:
- the ticket itself is a TICKET task, about the employee or the candidate, assigned to whoever raised it;
- each owner gets ONE TASK of their own under the ticket, holding only their steps:
  - a function (HR, Finance, Project Management, ...): the function's round-robin picks the person;
  - REPORTING_MANAGER / BU_HEAD: the person's manager and BU head, from the org chart and BU leadership;
  - IT: the asset-owning function (settings.ASSET_OWNER_FUNCTION).
  When an owner cannot be found, that task goes to whoever raised the ticket and says so: never nobody's.
- the parent closes itself when every owner's task is done (task_service._close_ticket_when_all_steps_done).

on_event(...) is what the business calls: it raises every standard template that lists the event as a
trigger. Hooks sit after the business action has committed (offer accepted, benched, allocated, notice
given), so a failure here is logged with its stack and never undoes that action, the same posture as the
task e-mails (task_notification_service).
"""
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.org_structure import Department
from app.models.task import Task
from app.models.ticket import TicketTemplate
from app.models.user import Users
from app.core.ticket_template_catalog import ACCOUNT_OWNER, BU_HEAD, IT, PARTNER, REPORTING_MANAGER

logger = logging.getLogger(__name__)

OWNER_LABELS = {REPORTING_MANAGER: "Reporting manager", BU_HEAD: "BU head", ACCOUNT_OWNER: "Account owner",
                PARTNER: "Partner"}
EVENTS = ("OFFER_ACCEPTED", "ALLOCATION_STARTED", "ALLOCATION_ENDED", "BENCHED", "EXIT_STARTED", "TRANSFER_APPROVED",
          "SOW_LOW")


def _function_id(db: Session, tenant_id: int, name: str) -> Optional[str]:
    row = db.query(Department.id).filter(
        Department.tenant_id == tenant_id, Department.active.is_(True),
        func.lower(Department.name) == name.lower()).first()
    return row[0] if row else None


def _owner_label(owner: str) -> str:
    if owner == IT:
        return settings.ASSET_OWNER_FUNCTION
    return OWNER_LABELS.get(owner, owner)


def _partner_of(db: Session, job) -> Optional[str]:
    """The partner of the business unit a job sits in (BusinessUnit.partner_user_id)."""
    from app.models.business_unit import BusinessUnit

    if job is None or not job.business_unit_id:
        return None
    unit = db.query(BusinessUnit).filter(BusinessUnit.id == job.business_unit_id).first()
    return unit.partner_user_id if unit else None


def _resolve_owner(db: Session, tenant_id: int, owner: str, *, employee=None, job=None, client=None) -> Dict:
    """{"department_id", "assignee"} for one owner: a function (round-robin assigns the person), or a
    named person. {} when nobody can be found -- the caller hands that task to the ticket's raiser."""
    if owner in (ACCOUNT_OWNER, PARTNER):
        person_id = getattr(client, "client_owner_user_id", None) if owner == ACCOUNT_OWNER else _partner_of(db, job)
        person = db.query(Users).filter(Users.UserID == person_id).first() if person_id else None
        if person is None or person.terminated_at is not None or person.tenant_id != tenant_id:
            return {}
        return {"assignee": person.UserID}
    if owner in (REPORTING_MANAGER, BU_HEAD):
        if employee is not None:
            if owner == REPORTING_MANAGER:
                from app.services.org_structure_service import manager_user_for
                person = manager_user_for(db, employee)
            else:
                from app.services.bu_leadership import head_user_id
                person = db.query(Users).filter(Users.UserID == head_user_id(
                    db, employee.bu_id, employee.company_id)).first() if employee.bu_id else None
        elif job is not None:
            if owner == REPORTING_MANAGER:
                person = db.query(Users).filter(Users.UserID == job.hiringManagerID).first() \
                    if job.hiringManagerID else None
            else:
                from app.services.bu_leadership import head_for_client
                head = head_for_client(db, job.business_unit_id, job.client_id) if job.business_unit_id else None
                person = db.query(Users).filter(Users.UserID == head).first() if head else None
        else:
            person = None
        if person is None or person.terminated_at is not None or person.tenant_id != tenant_id:
            return {}
        return {"assignee": person.UserID}
    function = _owner_label(owner)
    department_id = _function_id(db, tenant_id, function)
    return {"department_id": department_id} if department_id else {}


def _record_values(employee=None, job=None, candidate_name: Optional[str] = None) -> Dict:
    if employee is not None:
        return {"employee_name": f"{employee.first_name} {employee.last_name}".strip()}
    if candidate_name:
        return {"employee_name": candidate_name}
    if job is not None:
        return {"employee_name": "-"}
    return {}


def candidate_name(candidate) -> str:
    return " ".join(p for p in (candidate.candidateFirstName, candidate.candidateLastName) if p) \
        or candidate.candidateEmail or candidate.candidateID


LAPTOP_SPEC_LABELS = (("screen_size", "Screen size"), ("processor", "Processor"), ("ram", "RAM"),
                      ("storage", "Storage"), ("os", "Operating system"), ("software", "Software to install"),
                      ("peripherals", "Peripherals"))


def _step_note(item: str, values: Dict) -> Optional[str]:
    """What a particular step needs to be done: a laptop step carries the whole laptop specification."""
    if "laptop" not in item.lower():
        return None
    spec = [f"{label}: {values[key]}" for key, label in LAPTOP_SPEC_LABELS if values.get(key)]
    return "\n".join(["Laptop specification:"] + [f"  {line}" for line in spec]) if spec else None


def _about_lines(db: Session, template: TicketTemplate, values: Dict, *, employee=None, candidate=None,
                 job=None) -> List[str]:
    """Who the ticket is about, from the record, and what the request said (every filled-in field)."""
    lines: List[str] = []
    if employee is not None:
        from app.models.business_unit import BusinessUnit
        from app.services.org_structure_service import manager_user_for

        lines.append(f"About: {employee.first_name} {employee.last_name} (employee)")
        if employee.email:
            lines.append(f"Work email: {employee.email}")
        bu = db.query(BusinessUnit).filter(BusinessUnit.id == employee.bu_id).first() if employee.bu_id else None
        if bu is not None:
            lines.append(f"Business unit: {bu.name}")
        manager = manager_user_for(db, employee)
        if manager is not None:
            lines.append(f"Reporting manager: {manager.UserName or manager.UserEmail}")
    elif candidate is not None:
        lines.append(f"About: {candidate_name(candidate)} (candidate)")
        for label, value in (("Email", candidate.candidateEmail), ("Phone", candidate.candidateMobile),
                             ("Current title", candidate.candidateJobTitle),
                             ("Location", candidate.candidateCurrentLocation)):
            if value:
                lines.append(f"{label}: {value}")
    elif job is not None:
        lines.append(f"Job: {job.jobTitle} ({job.jobID})")
    from app.services.ticket_service import format_field_value
    form = [f"{f['label']}: {format_field_value(values[f['key']])}" for f in template.fields
            if f["key"] != "employee_name" and values.get(f["key"]) not in (None, "", [])]
    if form:
        lines += ["", "Details from the request:"] + form
    return lines


def _line_tasks(db: Session, parent: Task, template: TicketTemplate, values: Dict, *, who: str,
                raised_by_user_id: str, tenant_id: int, employee, candidate_id, link) -> None:
    """Equipment request: each item line is its own task under the request, for the IT function (round-robin),
    with the person it is for, their manager, the delivery address, the specification and the price."""
    from app.services.task_service import create_task

    lines = []
    for field in template.fields:
        if field.get("type") == "lines":
            lines += [line for line in (values.get(field["key"]) or [])
                      if isinstance(line, dict) and (line.get("item") or "").strip()]
    if not lines:
        return
    owner = _resolve_owner(db, tenant_id, IT, employee=employee)
    manager = None
    if employee is not None:
        from app.services.org_structure_service import manager_user_for
        boss = manager_user_for(db, employee)
        manager = (boss.UserName or boss.UserEmail) if boss else None
    due = due_date_from(values.get("needed_by"))
    for index, line in enumerate(lines, start=1):
        qty = int(line.get("qty") or 1)
        description = [f"Request: {parent.title}", f"Item {index} of {len(lines)}: {qty} x {line['item']}",
                       f"Requested for: {who}", f"Manager: {manager or '-'}",
                       f"Delivery address: {values.get('delivery_address') or '-'}", "",
                       f"Specification: {line.get('spec') or 'as per standard'}",
                       f"Price: {line.get('price') or 'n/a'} USD"]
        if not owner:
            description.append("No IT owner is set, so this item was given to whoever raised the request.")
        child = create_task(
            db, title=f"{who}: {qty} x {line['item']}"[:300], description="\n".join(description),
            priority=parent.priority, created_by_user_id=raised_by_user_id,
            department_id=owner.get("department_id"), assigned_to_user_id=owner.get("assignee"),
            due_date=due, tenant_id=tenant_id, category=template.category, parent_task_id=parent.id,
            employee_id=employee.id if employee is not None else None, candidate_id=candidate_id, link=link)
        if child.assigned_to_user_id is None:
            child.assigned_to_user_id = raised_by_user_id
            db.add(child)
            db.commit()


def due_date_from(needed_by, days: int = 3):
    """The date an item is needed by (from the form), else a few days from now."""
    try:
        return datetime.strptime(str(needed_by)[:10], "%Y-%m-%d")
    except ValueError:
        return datetime.utcnow() + timedelta(days=days)


def raise_ticket(db: Session, template: TicketTemplate, *, raised_by_user_id: str, tenant_id: int,
                 values: Dict, employee=None, job=None, candidate_id: Optional[str] = None, candidate=None,
                 due_date=None, impact: Optional[str] = None, urgency: Optional[str] = None,
                 strict: bool = False, client=None) -> Task:
    from app.services.task_service import create_task
    from app.services.ticket_service import create_ticket_from_template

    link = f"/employees/{employee.id}" if employee is not None else (
        f"/candidates/{candidate_id}" if candidate_id else None)
    parent = create_ticket_from_template(
        db, template_code=template.code, values=values, created_by_user_id=raised_by_user_id, tenant_id=tenant_id,
        assigned_to_user_id=raised_by_user_id, impact=impact, urgency=urgency, strict=strict)
    parent.employee_id = employee.id if employee is not None else None
    parent.candidate_id = candidate_id
    parent.link = link
    if due_date is not None:
        parent.due_date = due_date
    db.commit()

    # Every step is its own task under the ticket, with its own due date and its own details (CEO 2026-12-01)
    if candidate is None and candidate_id:
        from app.models.candidate import Candidate
        candidate = db.query(Candidate).filter(Candidate.candidateID == candidate_id).first()
    who = values.get("employee_name") or (candidate_name(candidate) if candidate is not None else parent.title)
    _line_tasks(db, parent, template, values, who=who, raised_by_user_id=raised_by_user_id, tenant_id=tenant_id,
                employee=employee, candidate_id=candidate_id, link=link)
    about = _about_lines(db, template, values, employee=employee, candidate=candidate, job=job)
    now = datetime.utcnow()
    owners: Dict[str, Dict] = {}
    steps = template.steps or []
    for index, step in enumerate(steps, start=1):
        owner = step["owner"]
        if owner not in owners:
            owners[owner] = _resolve_owner(db, tenant_id, owner, employee=employee, job=job, client=client)
        target = owners[owner]
        step_due = now + timedelta(days=int(step.get("days") or index))
        description = [f"Ticket #{parent.id}: {parent.title}", f"Step owner: {_owner_label(owner)}", ""] + about
        note = _step_note(step["item"], values)
        if note:
            description += ["", note]
        if not target:
            description += ["", f"No {_owner_label(owner)} is set for this step, so it was given to whoever raised "
                                "the ticket. Reassign it to the right person."]
        child = create_task(
            db, title=f"{who}: {step['item']}"[:300], description="\n".join(description),
            priority=parent.priority, created_by_user_id=raised_by_user_id,
            department_id=target.get("department_id"), assigned_to_user_id=target.get("assignee"),
            due_date=step_due, tenant_id=tenant_id, category=template.category, parent_task_id=parent.id,
            employee_id=employee.id if employee is not None else None, candidate_id=candidate_id, link=link,
        )
        if child.assigned_to_user_id is None:  # no person (or no active person in the function): never nobody's
            child.assigned_to_user_id = raised_by_user_id
            child.description = (child.description or "") + (
                f"\nNo active person in {_owner_label(owner)} to take this step, so it was given to whoever raised "
                "the ticket. Reassign it to the right person.")
            db.add(child)
            db.commit()
    logger.info(f"[Tickets] template {template.code} raised ticket #{parent.id} with {len(steps)} step task(s)")
    return parent


def on_event(db: Session, event: str, *, tenant_id: int, raised_by_user_id: Optional[str], employee=None, job=None,
             candidate_id: Optional[str] = None, candidate_name: Optional[str] = None,
             values: Optional[Dict] = None, client=None) -> List[Task]:
    """Raise every standard ticket that lists this lifecycle event as a trigger. Never raises: the business
    action that called it has already committed; a failure is logged with its stack."""
    if event not in EVENTS:
        raise ValueError(f"Unknown lifecycle event {event!r}")
    from app.services.ticket_service import list_templates

    raiser = raised_by_user_id or _system_user(db, tenant_id)
    if raiser is None:
        logger.error(f"[Tickets] {event}: no active user in tenant {tenant_id} to raise the ticket; not raised")
        return []
    raised = []
    for template in list_templates(db, tenant_id):
        if event not in (template.triggers or []):
            continue
        try:
            facts = {**_record_values(employee, job, candidate_name), **(values or {})}
            raised.append(raise_ticket(db, template, raised_by_user_id=raiser, tenant_id=tenant_id, values=facts,
                                       employee=employee, job=job, candidate_id=candidate_id, client=client))
        except Exception as exc:
            db.rollback()
            logger.error(f"[Tickets] {event} ticket {template.code} not raised: {exc}", exc_info=True)
    return raised


def _system_user(db: Session, tenant_id: int) -> Optional[str]:
    row = db.query(Users.UserID).filter(Users.tenant_id == tenant_id, Users.terminated_at.is_(None)).order_by(
        Users.UserID).first()
    return row[0] if row else None
