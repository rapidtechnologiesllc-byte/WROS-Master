"""What the person does with a forwarded email the system could not file on its own (CEO 2026-12-01:
"if it doesn't know what to do it must ask back with options to select from").

A forwarded email that ends up as a "Forwarded email needs you" task (forward_intake_service.
_needs_review) offers the choices that fit it, the best guess first, and does the work on a click:
- CREATE_CANDIDATE: creates the candidate from the details read (the person may correct them), through
  the same create_candidate queue as any forward, then attaches the resume and the email as a note;
- ADD_TO_CANDIDATE / ADD_TO_JOB / ADD_TO_EMPLOYEE: files the email on the record the person picks;
- CREATE_JOB: the job form opens prefilled from the email; saving the job files the email on it;
- OPEN_TICKET: turns the email into a help desk ticket (category routes it, an assignee is optional);
- SET_ASIDE: nothing to do, recorded with who decided.
Each choice is checked against the person's own permissions and business-unit scope, and closes the
task. Upstream: the intake row (mailbox_intake_messages) behind the task. Downstream: the same writers
the automatic path uses (create_candidate queue, timeline notes, tickets), so nothing is duplicated.
"""
import logging
from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.mailbox_intake import MailboxIntakeMessage
from app.models.task import Task
from app.models.user import Users
from app.services.thunder_mail import forward_intake_service as intake

logger = logging.getLogger(__name__)

ACTIONS = ("CREATE_CANDIDATE", "ADD_TO_CANDIDATE", "CREATE_JOB", "ADD_TO_JOB", "ADD_TO_EMPLOYEE", "OPEN_TICKET",
           "SET_ASIDE")
TARGET_KINDS = {"ADD_TO_CANDIDATE": "candidate", "ADD_TO_JOB": "job", "ADD_TO_EMPLOYEE": "employee"}
LABELS = {
    "CREATE_CANDIDATE": "Create the candidate", "ADD_TO_CANDIDATE": "Add to an existing candidate",
    "CREATE_JOB": "Create a new job from it", "ADD_TO_JOB": "Add to an existing job",
    "ADD_TO_EMPLOYEE": "Add to an employee", "OPEN_TICKET": "Open a help desk ticket",
    "SET_ASIDE": "Nothing to do: set it aside",
}
PERMISSIONS = {"CREATE_CANDIDATE": "candidates.create", "ADD_TO_CANDIDATE": "candidates.edit",
               "CREATE_JOB": "jobs.create", "ADD_TO_JOB": "activity-feed.create",
               "ADD_TO_EMPLOYEE": "activity-feed.create", "OPEN_TICKET": "ticket-routing.create"}
# The reading's guess comes first: what the email most likely is
FIRST_BY_KIND = {"NEW_CANDIDATE": "CREATE_CANDIDATE", "CANDIDATE_UPDATE": "ADD_TO_CANDIDATE",
                 "JOB_REQUIREMENT": "CREATE_JOB", "EMPLOYEE_NOTE": "ADD_TO_EMPLOYEE"}
SEARCH_LIMIT = 20


def intake_for_task(db: Session, task: Task) -> Optional[MailboxIntakeMessage]:
    return db.query(MailboxIntakeMessage).filter(MailboxIntakeMessage.task_id == task.id).first()


def email_choices(db: Session, task: Task, user: Users) -> Optional[Dict]:
    """The email behind the task and the choices for it, best guess first; None when the task is not
    about a forwarded email."""
    row = intake_for_task(db, task)
    if row is None:
        return None
    extracted = row.extracted or {}
    first = FIRST_BY_KIND.get(row.kind or "")
    ordered = ([first] if first else []) + [a for a in ACTIONS if a != first]
    actions = [{"action": a, "label": LABELS[a], "target": TARGET_KINDS.get(a), "recommended": a == first,
                "allowed": a == "SET_ASIDE" or intake._allowed(db, user, PERMISSIONS[a])} for a in ordered]
    return {
        "task_id": task.id, "intake_id": row.id, "status": row.status, "read_as": row.kind,
        "subject": row.subject, "summary": extracted.get("summary"), "reason": row.review_reason,
        "received_at": row.received_at.isoformat() if row.received_at else None, "mailbox": row.mailbox,
        "original_sender": extracted.get("original_sender_email"),
        "candidate": {k: v for k, v in (extracted.get("candidate") or {}).items()
                      if k in ("first_name", "last_name", "email", "phone", "current_title", "current_location")},
        "job_reference": extracted.get("job_reference"),
        "resume": (extracted.get("resume") or {}).get("name"),
        "open": row.status == "NEEDS_REVIEW",
        "actions": actions,
    }


def search_targets(db: Session, user: Users, kind: str, q: str) -> List[Dict]:
    """Records of one kind the person can see, matching q (name, email or id)."""
    from app.core import data_scope

    text = f"%{(q or '').strip().lower()}%"
    if kind == "candidate":
        from app.core.bu_scope import apply_bu_scope_to_candidate_query
        from app.models.candidate import Candidate

        query = apply_bu_scope_to_candidate_query(db, db.query(Candidate).filter(
            Candidate.tenant_id == user.tenant_id, or_(
                func.lower(func.concat(Candidate.candidateFirstName, " ", Candidate.candidateLastName)).like(text),
                func.lower(Candidate.candidateEmail).like(text), func.lower(Candidate.candidateID).like(text))), user)
        return [{"id": c.candidateID, "label": intake._name(c), "detail": c.candidateEmail}
                for c in query.limit(SEARCH_LIMIT).all()]
    if kind == "job":
        from app.models.user import Jobs

        jobs = db.query(Jobs).filter(Jobs.tenant_id == user.tenant_id, Jobs.is_deleted.is_(False), or_(
            func.lower(Jobs.jobTitle).like(text), func.lower(Jobs.jobID).like(text))).limit(SEARCH_LIMIT * 3).all()
        return [{"id": j.jobID, "label": j.jobTitle, "detail": j.jobID} for j in jobs
                if data_scope.can_see_bu(db, user, j.business_unit_id)][:SEARCH_LIMIT]
    if kind == "employee":
        from app.models.employee import Employee

        people = db.query(Employee).filter(Employee.tenant_id == user.tenant_id, or_(
            func.lower(func.concat(Employee.first_name, " ", Employee.last_name)).like(text),
            func.lower(Employee.email).like(text))).limit(SEARCH_LIMIT * 3).all()
        return [{"id": e.id, "label": f"{e.first_name} {e.last_name}", "detail": e.email} for e in people
                if data_scope.can_see_bu(db, user, e.bu_id)][:SEARCH_LIMIT]
    raise ValueError(f"Unknown record kind {kind!r}: one of candidate, job, employee")


def resolve(db: Session, task: Task, user: Users, action: str, *, target_id: Optional[str] = None,
            candidate: Optional[Dict] = None, ticket: Optional[Dict] = None, mailbox=None) -> Dict:
    """Do what the person chose. Raises PermissionError (403), LookupError (404) or ValueError (422)."""
    from app.services.task_service import complete_task

    row = intake_for_task(db, task)
    if row is None:
        raise LookupError(f"Task #{task.id} is not about a forwarded email")
    if row.status != "NEEDS_REVIEW":
        raise ValueError(f"This email was already handled ({row.status.lower().replace('_', ' ')})")
    if action not in ACTIONS:
        raise ValueError(f"Unknown choice {action!r}")
    if action != "SET_ASIDE" and not intake._allowed(db, user, PERMISSIONS[action]):
        raise PermissionError(f"Your role cannot {LABELS[action].lower()}")
    if action in TARGET_KINDS and not target_id:
        raise ValueError(f"Pick the {TARGET_KINDS[action]} to add this email to")

    if action == "SET_ASIDE":
        row.status, row.processed_at = "IGNORED", datetime.utcnow()
        row.review_reason = f"Set aside by {user.UserName or user.UserEmail}"
        db.commit()
        result = {"status": "set_aside"}
    elif action == "OPEN_TICKET":
        result = _open_ticket(db, row, user, ticket or {})
    elif action == "CREATE_JOB":
        # The job form does the creating; saving it comes back here as ADD_TO_JOB
        return {"status": "open_job_form", "link": f"/jobs/create?from_task={task.id}"}
    else:
        result = _file(db, row, user, action, target_id, candidate or {}, mailbox)
    if task.status != "COMPLETED":
        complete_task(db, task)
    logger.info(f"[ForwardIntake] intake={row.id} task={task.id} resolved by {user.UserID}: {action} -> {result}")
    return {**result, "action": action}


def _open_ticket(db: Session, row: MailboxIntakeMessage, user: Users, ticket: Dict) -> Dict:
    from app.services.ticket_service import create_ticket

    if not ticket.get("category"):
        raise ValueError("Pick the ticket's category")
    assignee = ticket.get("assigned_to_user_id") or None
    if assignee and db.query(Users.UserID).filter(Users.UserID == assignee, Users.tenant_id == user.tenant_id,
                                                  Users.terminated_at.is_(None)).first() is None:
        raise ValueError("Assign the ticket to an active user of your organization")
    department_id = ticket.get("department_id") or None
    if department_id:
        from app.models.org_structure import Department

        if db.query(Department.id).filter(Department.id == department_id, Department.tenant_id == user.tenant_id,
                                          Department.active.is_(True)).first() is None:
            raise ValueError("Pick an active function of your organization")
    extracted = row.extracted or {}
    description = "\n".join(filter(None, [
        ticket.get("description"),
        f"From the email \"{row.subject or '(no subject)'}\" forwarded to {row.mailbox}"
        f"{' on ' + row.received_at.strftime('%Y-%m-%d %H:%M UTC') if row.received_at else ''}.",
        f"Original sender: {extracted['original_sender_email']}" if extracted.get("original_sender_email") else None,
        f"Summary: {extracted['summary']}" if extracted.get("summary") else None,
    ]))
    created = create_ticket(
        db, title=(ticket.get("title") or row.subject or "Forwarded email")[:300], description=description,
        impact=ticket.get("impact") or "INDIVIDUAL", urgency=ticket.get("urgency") or "MODERATE",
        category=ticket["category"], subcategory=ticket.get("subcategory"), created_by_user_id=user.UserID,
        assigned_to_user_id=assignee, tenant_id=user.tenant_id,
        department_id=department_id,
    )
    row.status, row.processed_at = "PROCESSED", datetime.utcnow()
    row.review_reason = f"Opened as ticket #{created.id}"
    db.commit()
    return {"status": "ticket_opened", "ticket_id": created.id}


def _file(db: Session, row: MailboxIntakeMessage, user: Users, action: str, target_id: Optional[str],
          candidate: Dict, mailbox) -> Dict:
    from app.core import data_scope

    if action == "CREATE_CANDIDATE":
        details = {**((row.extracted or {}).get("candidate") or {}),
                   **{k: v.strip() for k, v in candidate.items() if isinstance(v, str) and v.strip()}}
        missing = [label for key, label in (("email", "email address"), ("first_name", "first name"),
                                            ("last_name", "last name")) if not details.get(key)]
        if missing:
            raise ValueError(f"Enter the candidate's {', '.join(missing)}")
        row.extracted = {**(row.extracted or {}), "candidate": details}
        row.kind, row.status = "NEW_CANDIDATE", "RECEIVED"
        extracted = row.extracted
        reading = intake.ForwardReading(
            kind="NEW_CANDIDATE", confidence=1.0, source="person", summary=extracted.get("summary") or "",
            forwarder_note=extracted.get("forwarder_note") or "",
            original_sender_name=extracted.get("original_sender_name"),
            original_sender_email=extracted.get("original_sender_email"), candidate=details)
        return intake._candidate_email(db, row, user, reading, mailbox)
    if action == "ADD_TO_CANDIDATE":
        from app.core.bu_scope import get_candidate_by_id_with_bu_scope

        found = get_candidate_by_id_with_bu_scope(db, target_id, user)
        if found is None:
            raise LookupError("Candidate not found")
        row.kind, row.candidate_id, row.status = "CANDIDATE_UPDATE", found.candidateID, "CANDIDATE_QUEUED"
        db.commit()
        return intake._attach_to_candidate(db, row, user, mailbox)  # None: the email's own mailbox
    if action == "ADD_TO_JOB":
        from app.models.user import Jobs

        job = db.query(Jobs).filter(Jobs.jobID == target_id, Jobs.tenant_id == user.tenant_id,
                                    Jobs.is_deleted.is_(False)).first()
        if job is None or not data_scope.can_see_bu(db, user, job.business_unit_id):
            raise LookupError("Job not found")
        row.job_id = job.jobID
        return intake._timeline_note(db, row, user, "job", job.jobID)
    from app.models.employee import Employee

    employee = db.query(Employee).filter(Employee.id == target_id, Employee.tenant_id == user.tenant_id).first()
    if employee is None or not data_scope.can_see_bu(db, user, employee.bu_id):
        raise LookupError("Employee not found")
    row.employee_id = employee.id
    return intake._timeline_note(db, row, user, "employee", employee.id)

