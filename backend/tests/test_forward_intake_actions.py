"""A forwarded email the system could not file asks the person what to do, and does it on a click
(CEO 2026-12-01); help desk tickets can be assigned, and a task opens from its email link."""
import uuid
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.models.activity_timeline import ActivityTimeline
from app.models.employee import Employee
from app.models.org_structure import Department
from app.models.task_comment import TaskComment
from datetime import date
from app.models.task import Task
from app.models.ticket import TicketCategoryRoute
from app.models.user import Jobs
from app.services.thunder_mail import forward_intake_actions as actions
from tests.test_mailbox_forward_intake import (  # noqa: F401 -- fixtures
    ENQUEUE, ceo, db, docx_bytes, file_attachment, llm_down, llm_returning, received_forward, run_handler, staff,
    uid,
)


def unclear_job_email(db, user):
    row, mailbox = received_forward(db, user, "New req: Duck Creek Architect, 3 positions", subject="Fwd: new req")
    result, _ = run_handler(db, row.id, mailbox, llm_returning(kind="JOB_REQUIREMENT", job_reference="Duck Creek Architect",
                                                                 summary="Client needs 3 architects."))
    assert result["status"] == "needs_review"
    return db.query(Task).filter_by(id=result["task_id"]).one(), row


def function_with_member(db, name):
    department = Department(id=str(uuid.uuid4()), tenant_id=1, name=f"{name} {uid()}", active=True)
    db.add(department)
    db.flush()
    member = staff(db, name=f"{name} person")
    member.department_id = department.id
    db.add(TicketCategoryRoute(category=f"Onboarding {uid()}", department_id=department.id, is_active=True))
    db.commit()
    route = db.query(TicketCategoryRoute).filter_by(department_id=department.id).one()
    return route.category, member


def test_an_unclear_email_offers_choices_with_the_best_guess_first(db, ceo):
    task, row = unclear_job_email(db, ceo)
    choices = actions.email_choices(db, task, ceo)
    assert choices["open"] and choices["read_as"] == "JOB_REQUIREMENT" and choices["job_reference"] == "Duck Creek Architect"
    assert choices["actions"][0]["action"] == "CREATE_JOB" and choices["actions"][0]["recommended"]
    assert {a["action"] for a in choices["actions"]} == set(actions.ACTIONS)
    assert all(a["allowed"] for a in choices["actions"])
    # A task that is not about an email has no choices
    other = Task(title="Call back", priority="LOW", tenant_id=1, assigned_to_user_id=ceo.UserID)
    db.add(other)
    db.commit()
    assert actions.email_choices(db, other, ceo) is None


def test_create_job_opens_the_form_and_saving_it_files_the_email_on_the_job(db, ceo):
    task, row = unclear_job_email(db, ceo)
    opened = actions.resolve(db, task, ceo, "CREATE_JOB")
    assert opened == {"status": "open_job_form", "link": f"/jobs/create?from_task={task.id}"}
    assert task.status != "COMPLETED"
    job = Jobs(jobID=str(uuid.uuid4()), jobTitle="Duck Creek Architect", jobDescription="d", jobSkills="Duck Creek",
               jobExperience="10", jobLocation="Remote", tenant_id=1)
    db.add(job)
    db.commit()
    assert [r["id"] for r in actions.search_targets(db, ceo, "job", "duck creek")] == [job.jobID]
    result = actions.resolve(db, task, ceo, "ADD_TO_JOB", target_id=job.jobID)
    db.refresh(row)
    assert result["status"] == "processed" and row.status == "PROCESSED" and row.job_id == job.jobID
    assert db.query(Task).filter_by(id=task.id).one().status == "COMPLETED"
    entry = db.query(ActivityTimeline).filter_by(entity_type="job", entity_id=job.jobID).one()
    assert "Client needs 3 architects." in entry.description
    with pytest.raises(ValueError, match="already handled"):
        actions.resolve(db, task, ceo, "SET_ASIDE")


def test_create_candidate_uses_the_details_the_person_completes(db, ceo):
    resume = file_attachment("resume.docx", docx_bytes("Anita Desai", "Guidewire BA, 6 years"))
    row, mailbox = received_forward(db, ceo, "Good BA", [resume])
    result, _ = run_handler(db, row.id, mailbox, llm_down)
    task = db.query(Task).filter_by(id=result["task_id"]).one()
    with pytest.raises(ValueError, match="email address"):
        actions.resolve(db, task, ceo, "CREATE_CANDIDATE", candidate={"first_name": "Anita", "last_name": "Desai"})
    with patch(ENQUEUE, return_value={"message_id": f"m-{uid()}", "task_id": "x"}) as enqueue:
        done = actions.resolve(db, task, ceo, "CREATE_CANDIDATE",
                               candidate={"first_name": "Anita", "last_name": "Desai", "email": "anita.desai@example.com"})
    assert done["status"] == "candidate_queued"
    created = next(c.kwargs for c in enqueue.call_args_list if c.kwargs["task_name"] == "create_candidate")
    assert "anita.desai@example.com" in created["idempotency_key"]
    db.refresh(row)
    assert row.status == "CANDIDATE_QUEUED" and row.extracted["candidate"]["first_name"] == "Anita"
    assert db.query(Task).filter_by(id=task.id).one().status == "COMPLETED"


def test_the_email_can_become_a_help_desk_ticket_routed_to_its_function(db, ceo):
    task, row = unclear_job_email(db, ceo)
    category, member = function_with_member(db, "HR")
    with pytest.raises(ValueError, match="category"):
        actions.resolve(db, task, ceo, "OPEN_TICKET", ticket={})
    result = actions.resolve(db, task, ceo, "OPEN_TICKET", ticket={"category": category, "urgency": "CRITICAL"})
    ticket = db.query(Task).filter_by(id=result["ticket_id"]).one()
    assert ticket.task_type == "TICKET" and ticket.category == category and ticket.tenant_id == 1
    assert ticket.assigned_to_user_id == member.UserID and "Fwd: new req" in ticket.description
    db.refresh(row)
    assert row.status == "PROCESSED" and f"#{ticket.id}" in row.review_reason


def test_set_aside_records_who_decided(db, ceo):
    task, row = unclear_job_email(db, ceo)
    assert actions.resolve(db, task, ceo, "SET_ASIDE")["status"] == "set_aside"
    db.refresh(row)
    assert row.status == "IGNORED" and ceo.UserName in row.review_reason


def test_a_choice_the_role_does_not_allow_is_refused(db):
    from app.models.role_template import RoleTemplate
    from tests.hiring_fixtures import full_access_role

    full_access_role(db)
    viewer = RoleTemplate(tenant_id=1, name=f"viewer-{uid()}", display_name="Viewer", enabled=True)
    db.add(viewer)
    db.flush()
    user = staff(db, role=viewer)
    task, _ = unclear_job_email(db, user)
    choices = actions.email_choices(db, task, user)
    assert [a["action"] for a in choices["actions"] if a["allowed"]] == ["SET_ASIDE"]
    with pytest.raises(PermissionError):
        actions.resolve(db, task, user, "CREATE_CANDIDATE", candidate={"email": "x@example.com"})


def test_a_ticket_goes_to_the_chosen_person_or_stays_with_whoever_raised_it(db, ceo):
    from app.services.ticket_service import create_ticket

    colleague = staff(db, name="Colleague")
    chosen = create_ticket(db, title="Laptop", description=None, impact="INDIVIDUAL", urgency="LOW",
                           category="No such route", created_by_user_id=ceo.UserID,
                           assigned_to_user_id=colleague.UserID, tenant_id=1)
    assert chosen.assigned_to_user_id == colleague.UserID
    unrouted = create_ticket(db, title="Badge", description=None, impact="INDIVIDUAL", urgency="LOW",
                             category="No such route", created_by_user_id=ceo.UserID, tenant_id=1)
    assert unrouted.assigned_to_user_id == ceo.UserID  # never nobody's


def test_standard_help_desk_categories_are_added_once_and_never_overwritten(db):
    from app.core import db_contract
    from app.models.tenant import Tenant

    if db.query(Tenant.id).first() is None:
        db.add(Tenant(id=1, name="BlitzenX"))
        db.flush()
    first = db.query(Tenant.id).order_by(Tenant.id).first()[0]
    for name in ("HR", "Finance", "Recruitment", "IT Admin", "Project Management"):
        db.add(Department(id=str(uuid.uuid4()), tenant_id=first, name=f"{name}", active=True))
    db.query(TicketCategoryRoute).delete()
    db.commit()
    retired_dept = db.query(Department).filter(Department.tenant_id == first, Department.name == "HR").first()
    db.add(TicketCategoryRoute(category="Onboarding", department_id=retired_dept.id, is_active=False))
    db.commit()
    db_contract._initialize_ticket_categories(db)
    db_contract._initialize_ticket_categories(db)
    names = [c for (c,) in db.query(TicketCategoryRoute.category).all()]
    assert len(names) == len(set(names)) == len(db_contract.STANDARD_TICKET_CATEGORIES)
    assert {"Offboarding", "Payroll", "Laptop & Hardware"} <= set(names)
    assert db.query(TicketCategoryRoute).filter_by(category="Onboarding").one().is_active is False


def test_a_task_opens_by_id_and_can_be_reassigned(db, ceo):
    from app.api.v1.endpoints.tasks import TaskAssignRequest, assign_task, get_task

    colleague = staff(db, name="Colleague")
    task = Task(title="Ticket due next week", priority="MEDIUM", tenant_id=1, assigned_to_user_id=ceo.UserID,
                created_by_user_id=ceo.UserID)
    db.add(task)
    db.commit()
    assert get_task(task.id, current_user=ceo, db=db).id == task.id
    with patch("app.services.task_notification_service.notify_task_assigned") as notify:
        moved = assign_task(task.id, TaskAssignRequest(assigned_to_user_id=colleague.UserID), current_user=ceo, db=db)
    assert moved.assigned_to_user_id == colleague.UserID and notify.call_args.kwargs["kind"] == "reassigned"
    with pytest.raises(HTTPException) as gone:
        get_task(task.id, current_user=staff(db, role=_no_org_role(db)), db=db)
    assert gone.value.status_code == 404


def _no_org_role(db):
    from app.models.role_template import RoleTemplate

    role = RoleTemplate(tenant_id=1, name=f"plain-{uid()}", display_name="Plain", enabled=True)
    db.add(role)
    db.flush()
    return role



def test_round_robin_rotates_between_equally_loaded_people(db, ceo):
    from app.services.ticket_service import create_ticket

    category, first = function_with_member(db, "Payroll")
    route = db.query(TicketCategoryRoute).filter_by(category=category).one()
    second = staff(db, name="Payroll second")
    second.department_id = route.department_id
    db.commit()
    owners = []
    for n in range(4):
        ticket = create_ticket(db, title=f"Payslip {n}", description=None, impact="INDIVIDUAL", urgency="LOW",
                               category=category, created_by_user_id=ceo.UserID, tenant_id=1)
        owners.append(ticket.assigned_to_user_id)
        db.query(Task).filter_by(id=ticket.id).update({"status": "COMPLETED"})  # equal open load again
        db.commit()
    assert set(owners) == {first.UserID, second.UserID}
    assert owners[0] != owners[1] and owners[1] != owners[2]


def _seed_templates(db):
    from app.core import db_contract
    from app.models.tenant import Tenant

    if db.query(Tenant.id).filter(Tenant.id == 1).first() is None:
        db.add(Tenant(id=1, name="BlitzenX"))
        db.flush()
    db_contract._initialize_ticket_templates(db)


def test_standard_ticket_templates_are_seeded_once_and_render_consistently(db, ceo):
    from app.core.ticket_template_catalog import TEMPLATES
    from app.models.ticket import TicketTemplate
    from app.services.ticket_service import create_ticket_from_template

    _seed_templates(db)
    _seed_templates(db)
    codes = [c for (c,) in db.query(TicketTemplate.code).filter(TicketTemplate.tenant_id == 1).all()]
    assert sorted(codes) == sorted(t["code"] for t in TEMPLATES)
    assert {"ONBOARDING", "OFFBOARDING", "TIMESHEET_ISSUE", "PROJECT_ASSIGNMENT", "PROJECT_ROLL_OFF"} <= set(codes)

    with pytest.raises(ValueError, match="Roll-off date"):
        create_ticket_from_template(db, template_code="PROJECT_ROLL_OFF", values={"employee_name": "Saravanan Plani"},
                                    created_by_user_id=ceo.UserID, tenant_id=1)
    with pytest.raises(ValueError, match="must be one of"):
        create_ticket_from_template(db, template_code="PROJECT_ROLL_OFF", created_by_user_id=ceo.UserID, tenant_id=1,
                                    values={"employee_name": "S", "project": "P", "roll_off_date": "2026-12-15",
                                            "reason": "Bored", "next_step": "Bench"})
    ticket = create_ticket_from_template(
        db, template_code="PROJECT_ROLL_OFF", created_by_user_id=ceo.UserID, tenant_id=1,
        values={"employee_name": "Saravanan Plani", "project": "Acme PolicyCenter", "roll_off_date": "2026-12-15",
                "reason": "Project end", "next_step": "Bench", "replacement_needed": "No"})
    assert ticket.title == "Roll-off: Saravanan Plani from Acme PolicyCenter on 2026-12-15"
    assert ticket.category == "Projects & Allocation" and ticket.subcategory == "Roll off a project"
    assert "Reason: Project end" in ticket.description and "[ ] Client access removed" in ticket.description
    assert ticket.task_type == "TICKET" and ticket.assigned_to_user_id  # never nobody's
    with pytest.raises(LookupError):
        create_ticket_from_template(db, template_code="NOPE", values={}, created_by_user_id=ceo.UserID, tenant_id=1)


def test_a_retired_template_stays_retired(db, ceo):
    from app.models.ticket import TicketTemplate
    from app.services.ticket_service import list_templates

    _seed_templates(db)
    gone = db.query(TicketTemplate).filter_by(tenant_id=1, code="GENERAL").one()
    gone.is_active = False
    db.commit()
    _seed_templates(db)
    assert "GENERAL" not in [t.code for t in list_templates(db, 1)]
    assert db.query(TicketTemplate).filter_by(tenant_id=1, code="GENERAL").count() == 1


def test_the_function_picked_on_the_form_wins_over_the_category_route(db, ceo):
    from app.services.ticket_service import create_ticket

    category, hr_person = function_with_member(db, "HR")
    _, it_person = function_with_member(db, "IT")
    ticket = create_ticket(db, title="Badge", description=None, impact="INDIVIDUAL", urgency="LOW", category=category,
                           created_by_user_id=ceo.UserID, tenant_id=1, department_id=it_person.department_id)
    assert ticket.assigned_to_user_id == it_person.UserID


def test_task_options_list_the_organisations_active_functions(db, ceo):
    from app.api.v1.endpoints.tasks import function_or_422, task_options

    live = Department(id=str(uuid.uuid4()), tenant_id=1, name=f"Ops {uid()}", active=True)
    retired = Department(id=str(uuid.uuid4()), tenant_id=1, name=f"Old {uid()}", active=False)
    db.add_all([live, retired])
    db.commit()
    values = [f["value"] for f in task_options(current_user=ceo, db=db)["functions"]]
    assert live.id in values and retired.id not in values
    with pytest.raises(HTTPException):
        function_or_422(db, ceo, retired.id)


def test_an_accepted_offer_raises_onboarding_with_one_task_per_owner(db, ceo):
    from app.models.candidate import Candidate
    from app.services import ticket_automation

    _seed_templates(db)
    job = Jobs(jobID=str(uuid.uuid4()), jobTitle="Guidewire Lead", jobDescription="d", jobSkills="Guidewire",
               jobExperience="8", jobLocation="Remote", tenant_id=1, hiringManagerID=ceo.UserID)
    prospect = Candidate(tenant_id=1, candidateID=f"CAN-{uid()}", candidateEmail=f"p{uid()}@example.com",
                         candidatePassword="h", candidateFirstName="Priya", candidateLastName="Raman")
    db.add_all([job, prospect])
    db.commit()
    raised = ticket_automation.on_event(db, "OFFER_ACCEPTED", tenant_id=1, raised_by_user_id=ceo.UserID, job=job,
                                        candidate_id=prospect.candidateID, candidate_name="Priya Raman",
                                        values={"start_date": "2027-01-04"})
    onboarding = [t for t in raised if t.title.startswith("Onboarding")]
    assert len(onboarding) == 1
    parent = onboarding[0]
    assert parent.task_type == "TICKET" and parent.candidate_id == prospect.candidateID
    from app.core.ticket_template_catalog import TEMPLATES

    steps = next(t for t in TEMPLATES if t["code"] == "ONBOARDING")["steps"]
    children = db.query(Task).filter(Task.parent_task_id == parent.id).all()
    # one task per step, each with its own due date, all under the ticket
    assert len(children) == len(steps)
    assert len({c.due_date for c in children}) == len(children)
    assert all(c.parent_task_id == parent.id and c.candidate_id == prospect.candidateID for c in children)
    manager_steps = [c for c in children if any(k in c.title for k in ("Day-1 plan", "Buddy assigned", "Introduced"))]
    assert len(manager_steps) == 3
    assert all(c.assigned_to_user_id == ceo.UserID for c in manager_steps)  # the job's hiring manager


def test_a_missing_owner_hands_their_steps_to_whoever_raised_the_ticket(db, ceo):
    from app.services import ticket_automation

    _seed_templates(db)
    employee = Employee(tenant_id=1, first_name="Ravi", last_name="Kumar", email=f"ravi{uid()}@blitzenx.com",
                        joining_date=date(2025, 1, 6))
    db.add(employee)
    db.commit()
    raised = ticket_automation.on_event(db, "BENCHED", tenant_id=1, raised_by_user_id=ceo.UserID, employee=employee)
    parent = next(t for t in raised if t.title.startswith("Bench: Ravi"))
    children = db.query(Task).filter(Task.parent_task_id == parent.id).all()
    assert children and all(c.assigned_to_user_id is not None for c in children)  # never nobody's


def test_withdrawing_a_ticket_withdraws_its_steps_and_finishing_them_closes_it(db, ceo):
    from app.models.task_comment import TaskComment
    from app.services.task_service import complete_task, withdraw_task

    _seed_templates(db)
    from app.models.ticket import TicketTemplate
    template = db.query(TicketTemplate).filter_by(tenant_id=1, code="PROJECT_ASSIGNMENT").one()
    parent = ticket_automation_raise(db, template, ceo)
    children = db.query(Task).filter(Task.parent_task_id == parent.id).all()
    assert children and all(c.status != "CANCELLED" for c in children)
    withdraw_task(db, parent, actor_user_id=ceo.UserID, reason="Client cancelled the project")
    db.refresh(parent)
    assert parent.status == "CANCELLED"
    assert all(db.query(Task).filter_by(id=c.id).one().status == "CANCELLED" for c in children)
    note = db.query(TaskComment).filter_by(task_id=parent.id).one()
    assert "Client cancelled the project" in note.body

    second = ticket_automation_raise(db, template, ceo)
    steps = db.query(Task).filter(Task.parent_task_id == second.id).all()
    for step in steps[:-1]:
        complete_task(db, step)
    assert db.query(Task).filter_by(id=second.id).one().status != "COMPLETED"
    complete_task(db, steps[-1])
    assert db.query(Task).filter_by(id=second.id).one().status == "COMPLETED"


def ticket_automation_raise(db, template, ceo):
    from app.services import ticket_automation

    employee = Employee(tenant_id=1, first_name="Asha", last_name="Menon", email=f"asha{uid()}@blitzenx.com",
                        joining_date=date(2025, 1, 6))
    db.add(employee)
    db.commit()
    return ticket_automation.raise_ticket(db, template, raised_by_user_id=ceo.UserID, tenant_id=1,
                                          values={"employee_name": "Asha Menon", "project": "P", "start_date": "2027-01-04"},
                                          employee=employee)


def test_a_task_reassigned_to_a_function_goes_round_robin_and_not_back_to_its_holder(db, ceo):
    from app.api.v1.endpoints.tasks import TaskAssignRequest, assign_task

    category, first = function_with_member(db, "Recruitment")
    route = db.query(TicketCategoryRoute).filter_by(category=category).one()
    second = staff(db, name="Recruitment second")
    second.department_id = route.department_id
    task = Task(title="Chase references", priority="MEDIUM", tenant_id=1, assigned_to_user_id=first.UserID,
                created_by_user_id=ceo.UserID)
    db.add(task)
    db.commit()
    with patch("app.services.task_notification_service.notify_task_assigned"):
        moved = assign_task(task.id, TaskAssignRequest(department_id=route.department_id, reason="On leave"),
                            current_user=ceo, db=db)
    assert moved.assigned_to_user_id == second.UserID and moved.department_id == route.department_id
    db.refresh(task)
    assert "round-robin" in db.query(TaskComment).filter_by(task_id=task.id).one().body
    with pytest.raises(HTTPException) as both:
        assign_task(task.id, TaskAssignRequest(assigned_to_user_id=first.UserID, department_id=route.department_id),
                    current_user=ceo, db=db)
    assert both.value.status_code == 422


def test_reassigning_to_a_function_with_nobody_in_it_is_refused(db, ceo):
    from app.api.v1.endpoints.tasks import TaskAssignRequest, assign_task

    empty = Department(id=str(uuid.uuid4()), tenant_id=1, name=f"Empty {uid()}", active=True)
    task = Task(title="Orphan", priority="LOW", tenant_id=1, assigned_to_user_id=ceo.UserID, created_by_user_id=ceo.UserID)
    db.add_all([empty, task])
    db.commit()
    with pytest.raises(HTTPException) as refused:
        assign_task(task.id, TaskAssignRequest(department_id=empty.id), current_user=ceo, db=db)
    assert refused.value.status_code == 422



def test_a_sow_with_little_hours_left_alerts_the_account_owner_and_partner_once(db, ceo):
    from datetime import date as _date

    from app.models.business_unit import BusinessUnit
    from app.models.client import Client
    from app.models.work_order import WorkOrder
    from app.services.work_order_service import run_sow_alerts

    _seed_templates(db)
    account_owner = staff(db, name="Account Owner")
    partner = staff(db, name="Partner Person")
    unit = db.query(BusinessUnit).filter(BusinessUnit.tenant_id == 1).first()
    if unit is None:
        unit = BusinessUnit(tenant_id=1, name=f"BU {uid()}", display_name=f"BU {uid()}", partner_user_id=partner.UserID)
        db.add(unit)
        db.commit()
    unit.partner_user_id = partner.UserID
    client = Client(tenant_id=1, company_name=f"Acme {uid()}", client_owner_user_id=account_owner.UserID)
    job = Jobs(jobID=str(uuid.uuid4()), jobTitle="SOW Lead", jobDescription="d", jobSkills="x", jobExperience="5",
               jobLocation="Remote", tenant_id=1, business_unit_id=unit.id)
    db.add_all([client, job])
    db.commit()
    po = f"PO-{uid()}"
    wo = WorkOrder(tenant_id=1, po_number=po, demand_id=job.jobID, client_id=client.id, billing_rate_usd_cents=10000,
                   start_date=_date(2026, 11, 1), status="ACTIVE", sow_hours_total=100, sow_hours_used=85,
                   sow_end_date=_date(2027, 6, 30))
    db.add(wo)
    db.commit()
    result = run_sow_alerts(db, today=_date(2026, 12, 1))
    assert result["raised"] >= 1
    parent = db.query(Task).filter(Task.title.like(f"SOW alert: %PO {po}%"), Task.task_type == "TICKET").one()
    steps = db.query(Task).filter(Task.parent_task_id == parent.id).all()
    owners = {c.assigned_to_user_id for c in steps}
    assert account_owner.UserID in owners and partner.UserID in owners
    assert len(steps) == 4
    again = run_sow_alerts(db, today=_date(2026, 12, 1))
    assert db.query(Task).filter(Task.title.like(f"SOW alert: %PO {po}%"), Task.task_type == "TICKET").count() == 1


def test_an_equipment_request_makes_one_task_per_item_line_with_the_full_details(db, ceo):
    from app.models.ticket import TicketTemplate
    from app.services import ticket_automation

    _seed_templates(db)
    template = db.query(TicketTemplate).filter_by(tenant_id=1, code="HARDWARE_REQUEST").one()
    employee = Employee(tenant_id=1, first_name="Avinash", last_name="Mukundan", email=f"avi{uid()}@blitzenx.com",
                        joining_date=date(2025, 1, 6))
    db.add(employee)
    db.commit()
    parent = ticket_automation.raise_ticket(
        db, template, raised_by_user_id=ceo.UserID, tenant_id=1, employee=employee,
        values={"employee_name": "Avinash Mukundan", "delivery_address": "8267 Glenwood Ave, Youngstown OH",
                "needed_by": "2026-12-10",
                "items": [{"item": "Docking station", "qty": 1, "spec": "HP USB-C dock", "price": "150"},
                          {"item": "Monitor", "qty": 2, "spec": '27 inch widescreen', "price": "260"}]})
    lines = db.query(Task).filter(Task.parent_task_id == parent.id).all()
    assert len(lines) == 2
    dock = next(t for t in lines if "Docking station" in t.title)
    assert dock.title == "Avinash Mukundan: 1 x Docking station"
    for detail in ("Requested for: Avinash Mukundan", "8267 Glenwood Ave", "HP USB-C dock", "Price: 150 USD"):
        assert detail in dock.description
    assert dock.employee_id == employee.id
    assert "2 x Monitor" in parent.description


def test_the_task_keeps_every_communication_sent_received_and_logged(db, ceo):
    from datetime import datetime as _dt

    from app.api.v1.endpoints.tasks import CommunicationRequest, log_communication, task_communications
    from app.services import task_communication_service as comms
    from app.services.task_notification_service import notify_task_assigned

    colleague = staff(db, name="Colleague Comms")
    task = Task(title="Chase references", priority="MEDIUM", tenant_id=1, assigned_to_user_id=colleague.UserID,
                created_by_user_id=ceo.UserID)
    db.add(task)
    db.commit()
    with patch("app.services.staff_mail_service.queue_staff_email", return_value=True):
        assert notify_task_assigned(db, task, kind="assigned") is True
    log_communication(task.id, CommunicationRequest(direction="OUT", channel="CALL", counterpart="Referee",
                                                    summary="Left a voicemail asking for the reference letter",
                                                    occurred_at=_dt(2026, 12, 2, 10, 0)),
                      current_user=ceo, db=db)
    db.commit()
    items = task_communications(task.id, current_user=ceo, db=db)["items"]
    channels = [(i["channel"], i["direction"], i["status"]) for i in items]
    assert ("EMAIL", "OUT", "QUEUED") in channels  # the assignment email, sent to the assignee
    assert ("CALL", "OUT", "DONE") in channels  # the call that was logged by hand
    assert [i["at"] for i in items] == sorted(i["at"] for i in items)  # oldest first
    assert comms.timeline(db, task)[0]["kind"] in ("communication", "note", "update", "email")
