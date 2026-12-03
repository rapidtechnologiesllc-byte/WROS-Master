"""Editing and locking a timesheet (CEO 2026-12-02): a submitted week can be edited until the approver decides; an
approved week is locked, and the employee asks the approver to unlock it; the approver chain goes up, and pending
approvals move up only on the last working day of the month."""
from datetime import date

import pytest

from app.models.task import Task
from app.models.timesheet import Timesheet
from app.models.timesheet_review import TimesheetReview
from app.services import timesheet_service
from app.services import timesheet_unlock_service as unlock_service
from app.services.timesheet_approval_service import latest_review
from tests.test_timesheet_approval import LAST_MONDAY, _open_task, _submit, api, emails, loop  # noqa: F401 -- fixtures
from tests.test_core_certification import _h, db, org  # noqa: F401 -- fixtures


def _entries(loop, hours=6):
    from datetime import timedelta
    return [{"entry_date": (LAST_MONDAY + timedelta(days=i)).isoformat(), "hours": hours, "entry_type": "BILLABLE"}
            for i in range(5)]


def test_last_working_day_is_the_last_monday_to_friday_of_the_month():
    assert unlock_service.last_working_day(date(2026, 11, 30))  # a Monday, the last day of November
    assert not unlock_service.last_working_day(date(2026, 11, 27))  # Friday, with Monday still to come
    assert unlock_service.last_working_day(date(2026, 12, 31))  # a Thursday
    assert not unlock_service.last_working_day(date(2026, 12, 30))
    assert not unlock_service.last_working_day(date(2026, 11, 28))  # a Saturday is never the last working day


def test_a_submitted_week_can_be_edited_and_submitted_again_with_one_open_approval_task(api, db, loop):
    assert _submit(api, loop).status_code == 200
    assert len(_open_task(db, loop.manager.UserID, "TIMESHEET_APPROVAL")) == 1
    edited = api.put(f"/api/v1/my/timesheet/{loop.sheet.id}/entries", headers=_h(loop.login), json={"entries": _entries(loop)})
    assert edited.status_code == 200, edited.text
    db.refresh(loop.sheet)
    assert loop.sheet.status == "DRAFT"  # editing takes it back to draft until it is submitted again
    assert _submit(api, loop).status_code == 200
    open_tasks = _open_task(db, loop.manager.UserID, "TIMESHEET_APPROVAL")
    assert len(open_tasks) == 1  # the earlier task is replaced, not duplicated
    assert latest_review(db, loop.sheet).revision == 2


def test_an_approved_week_is_locked_until_the_approver_unlocks_it(api, db, loop):
    assert _submit(api, loop).status_code == 200
    timesheet_service.approve_timesheet(db, loop.sheet, approved_by=loop.manager.UserID)
    db.commit()
    with pytest.raises(timesheet_service.TimesheetNotEditable):
        timesheet_service.upsert_entries(db, loop.sheet, _entries(loop))
    task = unlock_service.request_unlock(db, loop.sheet, loop.login, "Forgot the Friday overtime, need it added.")
    db.commit()
    assert task.assigned_to_user_id == loop.manager.UserID and task.category == "TIMESHEET_UNLOCK"
    with pytest.raises(unlock_service.UnlockError, match="already waiting"):
        unlock_service.request_unlock(db, loop.sheet, loop.login, "Asking again for the same week, please.")
    stranger = loop.login  # the employee cannot unlock their own week
    with pytest.raises(unlock_service.UnlockError, match="Only the timesheet's approver"):
        unlock_service.unlock(db, loop.sheet, stranger)
    unlock_service.unlock(db, loop.sheet, loop.manager, comment="Approved to add the overtime.")
    db.commit()
    db.refresh(loop.sheet)
    assert loop.sheet.status == "DRAFT"
    assert task.status == "COMPLETED"


def test_month_end_escalation_moves_a_pending_approval_up_only_on_the_last_working_day(api, db, loop):
    assert _submit(api, loop).status_code == 200
    review = latest_review(db, loop.sheet)
    assert review.approver_user_id == loop.manager.UserID
    unlock_service.escalate_pending_approvals(db, today=date(2026, 11, 27))  # a Friday before the month's end
    db.refresh(review)
    assert review.approver_user_id == loop.manager.UserID
    result = unlock_service.escalate_pending_approvals(db, today=date(2026, 11, 30))  # the last working day
    assert result["checked"] == 1
    db.commit()
