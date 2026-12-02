"""An allocation that is placed, or whose bill rate or terms change, emails the people it concerns (the employee
and the approver chain). Browser test 2026-12-02: a bill-rate change was silent."""
from datetime import date
from unittest.mock import patch

from app.models.project import Project
from app.services.employee_allocation_service import allocate_employee_to_project, edit_allocation
from tests.test_billable import _person
from tests.test_core_certification import _uid, db  # noqa: F401 -- fixtures
from tests.test_employee_import import mail, world  # noqa: F401 -- fixtures


def _queued_for(calls, fragment):
    return [c for c in calls if fragment in c.args[1]]


def test_a_placement_and_a_rate_change_email_the_people_it_concerns(db, world, mail):  # noqa: F811
    project = Project(tenant_id=1, client_id=world.client.id, name=f"Notify {_uid()}",
                      delivery_engine="SPECIALITY", is_billable=True)
    db.add(project)
    worker = _person(db, world)
    db.flush()
    with patch("app.services.thunder_mail.cadence_service.enqueue_once", return_value=True) as once:
        allocation = allocate_employee_to_project(db, tenant_id=1, employee=worker, demand=None, project=project,
                                                  role="Analyst", billing_rate_usd_cents=10000,
                                                  start_date=date(2026, 9, 1))
        created = _queued_for(once.call_args_list, f"alloc-{allocation.id}-created")
        assert created, "a new placement must send email"
        # the employee has no login in this fixture, so the approver chain (here the BU head) is who hears of it
        assert any(c.args[2]["user_id"] == world.head.UserID for c in created)

        change = edit_allocation(db, allocation, changes={"billing_rate_usd_cents": 12500},
                                 reason="Client agreed a rate increase", changed_by=None)
        assert change.status == "APPLIED"
        changed = [c for c in once.call_args_list if f"alloc-{allocation.id}-change-{change.id}" in c.args[1]]
        assert changed, "a bill-rate change must send email"
        assert any(c.args[2]["user_id"] == world.head.UserID for c in changed)
        assert "USD 125.00/h" in changed[0].args[2]["html"]
        assert "Client agreed a rate increase" in changed[0].args[2]["html"]


def test_an_employee_without_a_login_is_logged_not_skipped_silently(db, world, mail, caplog):  # noqa: F811
    import logging

    project = Project(tenant_id=1, client_id=world.client.id, name=f"NoLogin {_uid()}",
                      delivery_engine="SPECIALITY", is_billable=True)
    db.add(project)
    worker = _person(db, world)  # no wros_user_id: no login
    db.flush()
    with caplog.at_level(logging.WARNING), patch("app.services.thunder_mail.cadence_service.enqueue_once", return_value=True):
        allocate_employee_to_project(db, tenant_id=1, employee=worker, demand=None, project=project,
                                     role="Analyst", billing_rate_usd_cents=10000, start_date=date(2026, 9, 1))
    assert any("has no login with an email address" in r.getMessage() for r in caplog.records)
