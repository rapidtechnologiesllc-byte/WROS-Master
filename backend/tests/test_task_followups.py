"""#741 (CEO 2026-12-11): "are they not getting emails and followups till it is completed?" and "start at due date - 2".
One email a working day per person listing their tasks due within 2 days or overdue; 3 working days overdue goes to
the reporting manager, 7 to the BU head; a task drops off once done."""
from datetime import datetime, timedelta
from unittest.mock import patch

from app.models.task import Task
from app.services import task_followup_service as followups
from tests.test_performance import world  # noqa: F401 -- manager, BU head, employee "me"

QUEUE = "app.services.staff_mail_service.queue_staff_email"
NOW = datetime(2026, 12, 14, 12, 0)  # a Monday, noon UTC


def _task(db, who, title, due):
    task = Task(title=title, tenant_id=1, assigned_to_user_id=who.UserID, status="NEW", priority="MEDIUM",
                category="PERFORMANCE", due_date=due)
    db.add(task)
    db.commit()
    return task


def _sent(queue):
    return {call.args[0].UserID: call.kwargs for call in queue.call_args_list}


def test_working_days_overdue():
    monday = NOW.date()
    assert followups.working_days_overdue(monday, monday) == 0
    assert followups.working_days_overdue(monday - timedelta(days=3), monday) == 1  # Friday due: only Monday counts
    assert followups.working_days_overdue(monday - timedelta(days=10), monday) == 6


def test_one_email_a_day_lists_due_soon_and_overdue_and_escalates_up_the_chain(db, world):
    for user in (world.me, world.manager, world.bu_head):
        user.timezone = "UTC"
    world.me.business_unit_id = world.unit.id
    db.commit()
    soon = _task(db, world.me, "Review due Wednesday", NOW + timedelta(days=2))
    later = _task(db, world.me, "Review due next week", NOW + timedelta(days=7))
    four = _task(db, world.me, "Review four days late", NOW - timedelta(days=6))  # Tue -> 4 working days
    eight = _task(db, world.me, "Review eight days late", NOW - timedelta(days=12))
    with patch(QUEUE, return_value=True) as queue:
        result = followups.run_task_followups(db, now=NOW)
    sent = _sent(queue)
    mine = "\n".join(p for p in sent[world.me.UserID]["paragraphs"] if p)
    assert f"#{soon.id}" in mine and f"#{four.id}" in mine and f"#{eight.id}" in mine and f"#{later.id}" not in mine
    assert mine.index(f"#{eight.id}") < mine.index(f"#{four.id}")  # most overdue first
    manager = "\n".join(sent[world.manager.UserID]["paragraphs"])
    assert f"#{four.id}" in manager and f"#{eight.id}" in manager and f"#{soon.id}" not in manager
    head = "\n".join(sent[world.bu_head.UserID]["paragraphs"])
    assert f"#{eight.id}" in head and f"#{four.id}" not in head
    assert result == {"people": 1, "managers": 1, "bu_heads": 1, "failed": 0}
    assert sent[world.me.UserID]["key"] == f"task-followup-{world.me.UserID}-20261214"  # once a day


def test_done_tasks_stop_and_weekends_send_nothing(db, world):
    world.me.timezone = "UTC"
    db.commit()
    task = _task(db, world.me, "Review late", NOW - timedelta(days=3))
    with patch(QUEUE, return_value=True) as queue:
        followups.run_task_followups(db, now=NOW - timedelta(days=2))  # Saturday
    assert queue.call_count == 0
    task.status = "COMPLETED"
    db.commit()
    with patch(QUEUE, return_value=True) as queue:
        followups.run_task_followups(db, now=NOW)
    assert world.me.UserID not in _sent(queue)
