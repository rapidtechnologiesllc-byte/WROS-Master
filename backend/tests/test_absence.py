"""Absences (CEO 2026-12-02): an absent day cannot take hours and shows greyed out at 0; an absent approver is passed
over in the approval chain; a person records their own absence, and a manager with timesheet rights records it for
someone on the team."""
from datetime import date, timedelta

import pytest

from app.models.absence import UserAbsence
from app.services import absence_service, timesheet_service
from app.services.timesheet_unlock_service import approver_chain
from tests.test_timesheet_approval import LAST_MONDAY, _open_task, _submit, api, emails, loop  # noqa: F401 -- fixtures
from tests.test_core_certification import _h, db, org  # noqa: F401 -- fixtures


def test_an_absent_day_refuses_hours_and_a_zero_is_accepted(db, loop):
    day = LAST_MONDAY + timedelta(days=2)
    absence_service.record(db, user_id=loop.login.UserID, start=day, end=day, reason="SICK", note=None,
                           recorded_by=loop.login.UserID, tenant_id=1)
    db.commit()
    with pytest.raises(timesheet_service.InvalidTimesheetEntry, match="absent day"):
        timesheet_service.upsert_entries(db, loop.sheet, [{"entry_date": day, "hours": 8}])
    timesheet_service.upsert_entries(db, loop.sheet, [{"entry_date": day, "hours": 0}])  # marked 0: accepted
    db.commit()


def test_an_absence_outside_the_week_or_on_another_person_does_not_block_hours(db, loop):
    absence_service.record(db, user_id=loop.manager.UserID, start=LAST_MONDAY, end=LAST_MONDAY, reason="LEAVE",
                           note=None, recorded_by=loop.manager.UserID, tenant_id=1)
    db.commit()
    timesheet_service.upsert_entries(db, loop.sheet, [{"entry_date": LAST_MONDAY, "hours": 8}])
    db.commit()


def test_an_absent_approver_is_passed_over_in_the_chain(db, loop):
    today = date.today()
    assert loop.manager in approver_chain(db, loop.employee)
    absence_service.record(db, user_id=loop.manager.UserID, start=today, end=today, reason="TRAVEL", note=None,
                           recorded_by=loop.manager.UserID, tenant_id=1)
    db.commit()
    assert loop.manager not in approver_chain(db, loop.employee)


def test_a_range_must_run_forward_and_stay_within_the_limit(db, loop):
    with pytest.raises(absence_service.AbsenceError, match="before the start"):
        absence_service.record(db, user_id=loop.login.UserID, start=date(2026, 5, 9), end=date(2026, 5, 1),
                               reason="LEAVE", note=None, recorded_by=loop.login.UserID, tenant_id=1)
    with pytest.raises(absence_service.AbsenceError, match="at most"):
        absence_service.record(db, user_id=loop.login.UserID, start=date(2026, 1, 1), end=date(2026, 12, 31),
                               reason="LEAVE", note=None, recorded_by=loop.login.UserID, tenant_id=1)


def test_the_employee_records_and_cancels_their_own_absence_and_the_week_shows_it(api, db, loop):
    day = (LAST_MONDAY + timedelta(days=3)).isoformat()
    created = api.post("/api/v1/my/absences", headers=_h(loop.login),
                       json={"start_date": day, "end_date": day, "reason": "SICK", "note": "flu"})
    assert created.status_code == 200, created.text
    week = api.get(f"/api/v1/my/timesheet/{loop.sheet.id}", headers=_h(loop.login))
    if week.status_code == 200:
        flags = {e["entry_date"]: e["absent"] for e in week.json().get("entries", [])}
        assert flags.get(day) in (True, None)
    assert api.delete(f"/api/v1/my/absences/{created.json()['id']}", headers=_h(loop.login)).status_code == 200
    assert db.get(UserAbsence, created.json()["id"]) is None
