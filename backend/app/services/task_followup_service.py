"""Follow-ups on open tasks until they are done (#741, CEO 2026-12-11).

"are they not getting emails and followups till it is completed?" -- they were not: one email at the due time at most,
none after, and no one above them told. "also we have to start at due date - 2".

The rule, once per working day (Monday to Friday), from 8 am in each person's own time zone:
- each person gets one email listing their open tasks due within 2 days or overdue, the most overdue first;
- a task 3 or more working days overdue goes on a daily email to the person's reporting manager;
- 7 or more working days overdue, also to the BU head (else the next person up the chain).
It stops for a task the moment it is done or cancelled. One email per recipient per day (a deterministic key), so
the hourly run never sends twice, and nobody gets one email per task.
"""
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from app.models.task import Task
from app.models.user import Users

logger = logging.getLogger(__name__)

OPEN_STATUSES = ("NEW", "IN_PROGRESS", "ON_HOLD")
DAYS_BEFORE_DUE = 2
MANAGER_AFTER_DAYS = 3
BU_HEAD_AFTER_DAYS = 7
SEND_FROM_HOUR = 8
MAX_LINES = 25


def working_days_overdue(due: date, today: date) -> int:
    """Working days (Mon-Fri) after the due day up to and including today; 0 when not yet overdue."""
    days, day = 0, due + timedelta(days=1)
    while day <= today:
        days += day.weekday() < 5
        day += timedelta(days=1)
    return days


def _local(user: Users, now: datetime) -> datetime:
    try:
        zone = ZoneInfo(user.timezone or "UTC")
    except ZoneInfoNotFoundError:
        zone = ZoneInfo("UTC")
    return now.replace(tzinfo=ZoneInfo("UTC")).astimezone(zone)


def _ready(user: Users, now: datetime) -> Optional[date]:
    """The person's working day when it is time to email them (a weekday from 8 am their time), else None."""
    local = _local(user, now)
    return local.date() if local.weekday() < 5 and local.hour >= SEND_FROM_HOUR else None


def _line(task: Task, today: date) -> str:
    due = task.due_date.date()
    late = working_days_overdue(due, today)
    when = (f"{late} working day{'s' if late != 1 else ''} overdue (due {due:%d %b})" if late
            else "due today" if due == today else "due tomorrow" if due == today + timedelta(days=1)
            else f"due {due:%a %d %b}")
    return f"#{task.id} {task.title} -- {when}"


def _bosses(db: Session, user: Users) -> Dict[str, Users]:
    """The person's reporting manager and BU head (else the next person up), by role."""
    from app.models.employee import Employee
    from app.services import bu_leadership
    from app.services.performance_service import management_chain

    employee = db.query(Employee).filter(Employee.wros_user_id == user.UserID).first()
    chain = management_chain(db, employee) if employee is not None else []
    found: Dict[str, Users] = {}
    if chain:
        found["manager"] = chain[0]
    head_id = bu_leadership.head_user_id(db, user.business_unit_id, employee.company_id if employee else None)
    head = db.query(Users).filter(Users.UserID == head_id).first() if head_id else None
    if head is None and len(chain) > 1:
        head = chain[1]
    if head is not None and head.UserID != user.UserID and head.UserID != (chain[0].UserID if chain else None):
        found["bu_head"] = head
    return found


def _send(db: Session, recipient: Users, key: str, subject: str, opening: str, lines: List[str],
          tasks: List[Task]) -> bool:
    from app.services.staff_mail_service import queue_staff_email
    from app.services.task_communication_service import record

    shown = lines[:MAX_LINES] + ([f"... and {len(lines) - MAX_LINES} more on My Tasks."] if len(lines) > MAX_LINES
                                 else [])
    if not queue_staff_email(recipient, key=key, subject=subject[:250], paragraphs=[opening] + shown,
                             link_path="/my-tasks", link_label="Open My Tasks"):
        return False
    for task in tasks:  # the task's trail shows every follow-up and who it went to
        record(db, task, direction="OUT", channel="EMAIL", counterpart=recipient.UserEmail, subject=subject[:250],
               summary=opening, status="QUEUED", actor_user_id=None)
    return True


def run_task_followups(db: Session, now: Optional[datetime] = None) -> Dict:
    """Scheduled job task_followups (hourly; each email once a day)."""
    now = now or datetime.utcnow()
    horizon = now + timedelta(days=DAYS_BEFORE_DUE + 1)
    tasks = (db.query(Task).filter(Task.status.in_(OPEN_STATUSES), Task.assigned_to_user_id.isnot(None),
                                   Task.due_date.isnot(None), Task.due_date <= horizon)
             .order_by(Task.due_date).all())
    by_person: Dict[str, List[Task]] = defaultdict(list)
    for task in tasks:
        by_person[task.assigned_to_user_id].append(task)
    users = {u.UserID: u for u in db.query(Users).filter(Users.UserID.in_(list(by_person))).all()} if by_person else {}

    result = {"people": 0, "managers": 0, "bu_heads": 0, "failed": 0}
    escalations: Dict[tuple, Dict] = {}
    for user_id, own in by_person.items():
        user = users.get(user_id)
        if user is None or not user.UserEmail:
            continue
        today = _ready(user, now)
        if today is None:
            continue
        own = [t for t in own if t.due_date.date() <= today + timedelta(days=DAYS_BEFORE_DUE)]
        if not own:
            continue
        own.sort(key=lambda t: t.due_date)
        late = [t for t in own if working_days_overdue(t.due_date.date(), today)]
        try:
            subject = (f"{len(late)} overdue task{'s' if len(late) != 1 else ''} need you" if late
                       else f"{len(own)} task{'s' if len(own) != 1 else ''} due soon")
            if _send(db, user, f"task-followup-{user_id}-{today:%Y%m%d}", subject,
                     "These tasks are waiting on you. Each one stops appearing here once it is done:",
                     [_line(t, today) for t in own], own):
                result["people"] += 1
            for role, threshold in (("manager", MANAGER_AFTER_DAYS), ("bu_head", BU_HEAD_AFTER_DAYS)):
                stuck = [t for t in late if working_days_overdue(t.due_date.date(), today) >= threshold]
                boss = _bosses(db, user).get(role) if stuck else None
                if boss is not None and boss.UserEmail:
                    entry = escalations.setdefault((role, boss.UserID), {"boss": boss, "lines": [], "tasks": []})
                    name = user.UserName or user.UserEmail
                    entry["lines"] += [f"{name}: {_line(t, today)}" for t in stuck]
                    entry["tasks"] += stuck
            db.commit()
        except Exception as exc:  # one person's email must not stop the others; counted and raised at the end
            db.rollback()
            result["failed"] += 1
            logger.error(f"[TaskFollowup] {user_id}: {exc}", exc_info=True)

    for (role, boss_id), entry in escalations.items():
        boss = entry["boss"]
        today = _ready(boss, now)
        if today is None:  # their weekend or before 8 am: a later run sends it
            continue
        days = MANAGER_AFTER_DAYS if role == "manager" else BU_HEAD_AFTER_DAYS
        try:
            if _send(db, boss, f"task-escalation-{role}-{boss_id}-{today:%Y%m%d}",
                     f"Your team: {len(entry['tasks'])} task{'s' if len(entry['tasks']) != 1 else ''} overdue "
                     f"{days}+ working days",
                     f"These tasks of people {'reporting to you' if role == 'manager' else 'in your business unit'} "
                     f"are {days} or more working days overdue. Please help them close or hand them over:",
                     entry["lines"], entry["tasks"]):
                result["managers" if role == "manager" else "bu_heads"] += 1
            db.commit()
        except Exception as exc:
            db.rollback()
            result["failed"] += 1
            logger.error(f"[TaskFollowup] {role} {boss_id}: {exc}", exc_info=True)
    logger.info(f"[TaskFollowup] {result}")
    if result["failed"]:
        raise RuntimeError(f"{result['failed']} follow-up email(s) not queued (see log); {result}")
    return result
