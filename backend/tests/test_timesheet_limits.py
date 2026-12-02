"""Timesheet hour limits (CEO 2026-12-02): regular time is at most 9 hours a day and 45 a week; anything more is
entered as overtime, which is capped at 24 hours a day and by the 60-hour weekly total."""
from datetime import date

import pytest

from app.models.timesheet import Timesheet
from app.services import timesheet_service
from tests import factories

MONDAY = date(2026, 8, 3)


def _timesheet(db):
    from app.models.client import Client
    from app.models.employee_allocation import EmployeeAllocation
    from app.models.project import Project
    employee = factories.employee(db)
    client = Client(tenant_id=1, company_name=f"Client {factories.uid()}", payment_terms_days=30)
    db.add(client)
    db.flush()
    project = Project(tenant_id=1, client_id=client.id, name=f"Project {factories.uid()}", delivery_engine="CORE",
                      currency="USD")
    db.add(project)
    db.flush()
    allocation = EmployeeAllocation(tenant_id=1, employee_id=employee.id, client_id=client.id, project_id=project.id,
                                    start_date=date(2026, 7, 1))
    db.add(allocation)
    db.flush()
    ts = Timesheet(tenant_id=1, employee_id=employee.id, allocation_id=allocation.id, week_starting_date=MONDAY,
                   status="DRAFT")
    db.add(ts)
    db.flush()
    return ts


def _day(offset, hours, overtime=0):
    from datetime import timedelta
    return {"entry_date": MONDAY + timedelta(days=offset), "hours": hours, "overtime_hours": overtime}


def test_regular_hours_are_capped_at_nine_a_day(db):
    ts = _timesheet(db)
    with pytest.raises(timesheet_service.InvalidTimesheetEntry, match="capped at 9 a day"):
        timesheet_service.upsert_entries(db, ts, [_day(0, 10)])


def test_overtime_goes_on_top_of_the_day_and_counts_in_the_totals(db):
    ts = _timesheet(db)
    timesheet_service.upsert_entries(db, ts, [_day(0, 9, overtime=3)])
    assert float(ts.total_hours) == 12.0
    assert float(ts.billable_hours) == 12.0  # a BILLABLE day's overtime is billable


def test_a_day_cannot_exceed_24_hours_even_with_overtime(db):
    ts = _timesheet(db)
    with pytest.raises(timesheet_service.InvalidTimesheetEntry, match="cannot exceed 24"):
        timesheet_service.upsert_entries(db, ts, [_day(0, 9, overtime=16)])


def test_regular_hours_are_capped_at_forty_five_a_week(db):
    ts = _timesheet(db)
    week = [_day(i, 9) for i in range(5)]  # 45 regular hours: allowed
    timesheet_service.upsert_entries(db, ts, week)
    with pytest.raises(timesheet_service.InvalidTimesheetEntry, match="exceed the 45-hour weekly limit"):
        timesheet_service.upsert_entries(db, ts, [_day(5, 1)])


def test_overtime_takes_the_week_past_forty_five_up_to_sixty(db):
    ts = _timesheet(db)
    timesheet_service.upsert_entries(db, ts, [_day(i, 9) for i in range(5)])  # 45 regular
    timesheet_service.upsert_entries(db, ts, [_day(5, 0, overtime=10)])  # +10 overtime = 55 total: allowed
    assert float(ts.total_hours) == 55.0
    with pytest.raises(timesheet_service.InvalidTimesheetEntry, match="weekly maximum"):
        timesheet_service.upsert_entries(db, ts, [_day(6, 0, overtime=10)])  # 65 total: refused
