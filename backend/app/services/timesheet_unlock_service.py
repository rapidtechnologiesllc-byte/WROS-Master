"""Timesheet approver chain, unlock requests and month-end escalation (CEO 2026-12-02).

Approver chain: the employee's manager in the org chart, then that manager's manager, and so on up the chain, then the
BU head of their business unit, then the BU partner. A login that is deactivated or terminated is absent and is
skipped: nothing else records leave, so absence is read from the login only.

Escalation: a timesheet still waiting for its approver is moved one step up the chain, but only on the last working
day of the month (Monday to Friday; public holidays are not in the calendar), so the month's invoice is not held up
earlier. A step past the BU partner has no account to go to unless the CEO is set, so it is logged and left.

Unlock: an approved timesheet is locked. Its employee may request an unlock; the approver gets a task for it. The
approver unlocks it, and the timesheet goes back to DRAFT for the employee to correct and resubmit. It is refused
once the time is on an invoice that Finance has moved past draft.
"""
import logging
from datetime import date, datetime, timedelta
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.business_unit import BusinessUnit
from app.models.employee import Employee
from app.models.invoice import Invoice, InvoiceLineItem
from app.models.task import Task
from app.models.task_comment import TaskComment
from app.models.timesheet import Timesheet
from app.models.timesheet_review import TimesheetReview
from app.models.user import Users
from app.services.absence_service import is_absent

logger = logging.getLogger(__name__)

UNLOCK_CATEGORY = "TIMESHEET_UNLOCK"
APPROVAL_CATEGORY = "TIMESHEET_APPROVAL"
APPROVAL_PATH = "/timesheet-approvals/{timesheet_id}"
MAX_CHAIN = 12  # a guard against a cycle in the org chart


class UnlockError(ValueError):
    pass


def last_working_day(day: date) -> bool:
    """True when `day` is the last Monday-to-Friday day of its month."""
    if day.weekday() >= 5:
        return False
    nxt = day + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt.month != day.month


def _active_login(db: Session, user_id: Optional[str]) -> Optional[Users]:
    if not user_id:
        return None
    return db.query(Users).filter(Users.UserID == user_id, Users.terminated_at.is_(None)).first()


def approver_chain(db: Session, employee: Employee) -> List[Users]:
    """Who may approve this employee's timesheet, in order: their manager, the manager's manager, and so on; then the
    BU head and the BU partner. Absent (deactivated or terminated) logins are skipped, and each login appears once."""
    from app.services.org_structure_service import manager_user_for

    chain: List[Users] = []
    seen = {employee.wros_user_id} - {None}
    current = employee
    for _ in range(MAX_CHAIN):
        manager = manager_user_for(db, current)
        if manager is None:
            break
        if manager.UserID not in seen:
            seen.add(manager.UserID)
            if manager.terminated_at is None and not is_absent(db, manager.UserID, date.today()):
                chain.append(manager)
        next_employee = db.query(Employee).filter(Employee.wros_user_id == manager.UserID).first()
        if next_employee is None or next_employee.id == current.id:
            break
        current = next_employee
    from app.services.bu_leadership import head_user_id

    unit = db.get(BusinessUnit, employee.bu_id) if employee.bu_id else None
    head = head_user_id(db, employee.bu_id, employee.company_id)
    for user_id in [head, unit.partner_user_id if unit else None]:
        user = _active_login(db, user_id)
        if user is not None and user.UserID not in seen and not is_absent(db, user.UserID, date.today()):
            seen.add(user.UserID)
            chain.append(user)
    return chain


def _task_for(db: Session, timesheet: Timesheet) -> Optional[Task]:
    link = APPROVAL_PATH.format(timesheet_id=timesheet.id)  # built before the query: the link is a bound value
    return db.query(Task).filter(Task.category == UNLOCK_CATEGORY, Task.link == link,
                                 Task.status.notin_(("COMPLETED", "CANCELLED"))).first()


def request_unlock(db: Session, timesheet: Timesheet, requester: Users, reason: str) -> Task:
    """The employee asks for an approved timesheet to be unlocked. The approver gets a task for it. The caller commits."""
    from app.services.task_service import create_task

    if timesheet.status != "APPROVED":
        raise UnlockError("Only an approved timesheet is locked; a timesheet that is not approved can be edited.")
    if len((reason or "").strip()) < 10:
        raise UnlockError("Say why it needs to change (at least 10 characters).")
    if _task_for(db, timesheet) is not None:
        raise UnlockError("An unlock request for this timesheet is already waiting for its approver.")
    employee = db.get(Employee, timesheet.employee_id)
    review = db.query(TimesheetReview).filter(TimesheetReview.timesheet_id == timesheet.id) \
        .order_by(TimesheetReview.revision.desc()).first()
    approver_id = review.approver_user_id if review is not None else None
    if approver_id is None and employee is not None:
        chain = approver_chain(db, employee)
        approver_id = chain[0].UserID if chain else None
    if approver_id is None:
        raise UnlockError("Nobody is set to approve this timesheet, so the unlock request has no one to go to.")
    name = f"{employee.first_name} {employee.last_name}".strip() if employee else "An employee"
    task = create_task(
        db, title=f"Unlock timesheet: {name} week of {timesheet.week_starting_date}",
        description=f"{name} asks to change the approved timesheet for the week of {timesheet.week_starting_date}. "
                    f"Reason: {reason.strip()}",
        priority="HIGH", tenant_id=timesheet.tenant_id, assigned_to_user_id=approver_id,
        created_by_user_id=requester.UserID, category=UNLOCK_CATEGORY,
        due_date=datetime.utcnow(), link=APPROVAL_PATH.format(timesheet_id=timesheet.id))  # due now: it is on My Day
    db.add(task)
    db.flush()
    logger.info(f"[Timesheet] unlock requested for {timesheet.id} by {requester.UserID}")
    return task


def unlock(db: Session, timesheet: Timesheet, approver: Users, comment: str = "") -> Timesheet:
    """The approver unlocks an approved timesheet: it goes back to DRAFT for the employee to correct and resubmit.
    Refused when the time is on an invoice Finance has moved past draft. The caller commits."""
    if timesheet.status != "APPROVED":
        raise UnlockError("Only an approved timesheet can be unlocked.")
    task = _task_for(db, timesheet)
    if task is None:
        raise UnlockError("Nobody has asked to unlock this timesheet.")
    review = db.query(TimesheetReview).filter(TimesheetReview.timesheet_id == timesheet.id) \
        .order_by(TimesheetReview.revision.desc()).first()
    allowed = {task.assigned_to_user_id, review.approver_user_id if review is not None else None}
    if approver.UserID not in allowed:
        raise UnlockError("Only the timesheet's approver can unlock it.")
    invoiced = (db.query(Invoice.status).join(InvoiceLineItem, InvoiceLineItem.invoice_id == Invoice.id)
                .filter(InvoiceLineItem.timesheet_id == timesheet.id).all())
    if any(status != "DRAFT" for (status,) in invoiced):
        raise UnlockError("This time is already on an invoice Finance has approved or sent; it cannot be unlocked.")
    timesheet.status = "DRAFT"
    timesheet.approved_by = None
    timesheet.approved_at = None
    db.add(timesheet)
    task.status, task.completed_at = "COMPLETED", datetime.utcnow()
    if comment.strip():
        db.add(TaskComment(tenant_id=task.tenant_id, task_id=task.id, author_user_id=approver.UserID, body=comment.strip()))
    logger.info(f"[Timesheet] {timesheet.id} unlocked by {approver.UserID}")
    return timesheet


def escalate_pending_approvals(db: Session, today: Optional[date] = None) -> dict:
    """Daily (scheduled job timesheet_escalation): on the last working day of the month, every timesheet still waiting
    for its approver moves to the next person in the chain. Other days do nothing."""
    today = today or date.today()
    result = {"checked": 0, "escalated": 0, "no_next_approver": 0}
    if not last_working_day(today):
        return result
    open_reviews = (db.query(TimesheetReview, Timesheet)
                    .join(Timesheet, Timesheet.id == TimesheetReview.timesheet_id)
                    .filter(TimesheetReview.decision == "PENDING", Timesheet.status == "SUBMITTED").all())
    for review, timesheet in open_reviews:
        result["checked"] += 1
        employee = db.get(Employee, timesheet.employee_id)
        if employee is None:
            continue
        chain = approver_chain(db, employee)
        ids = [u.UserID for u in chain]
        if not ids:
            result["no_next_approver"] += 1
            continue
        if review.approver_user_id not in ids:
            # the approver is absent or gone: the first available person in the chain takes it
            nxt = ids[0]
            review.approver_user_id = nxt
            task = db.get(Task, review.approval_task_id) if review.approval_task_id else None
            if task is not None and task.status not in ("COMPLETED", "CANCELLED"):
                task.assigned_to_user_id = nxt
                db.add(TaskComment(tenant_id=task.tenant_id, task_id=task.id, author_user_id=nxt,
                                   body="The approver is absent: passed to the next available approver."))
            db.add(review)
            result["escalated"] += 1
            continue
        index = ids.index(review.approver_user_id)
        if index + 1 >= len(ids):
            result["no_next_approver"] += 1
            logger.warning(f"[Timesheet] {timesheet.id} has no approver above {review.approver_user_id}; "
                           "set the CEO account to escalate further")
            continue
        nxt = ids[index + 1]
        review.approver_user_id = nxt
        task = db.get(Task, review.approval_task_id) if review.approval_task_id else None
        if task is not None and task.status not in ("COMPLETED", "CANCELLED"):
            task.assigned_to_user_id = nxt
            db.add(TaskComment(tenant_id=task.tenant_id, task_id=task.id, author_user_id=nxt,
                               body=f"Escalated on the last working day of the month to the next approver."))
        db.add(review)
        result["escalated"] += 1
    db.flush()
    return result
