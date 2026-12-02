"""Fixed-bid budget (CEO 2026-12-02): cost is approved labour plus approved expenses, alerts at 80% and 100%,
a decision needs the BU Head and the partner, and only a fixed-bid project has a budget."""
from datetime import date, timedelta

import pytest

from app.models.client import Client
from app.models.employee_allocation import EmployeeAllocation
from app.models.expense import ExpenseRecord
from app.models.project import Project, ProjectBudgetAlert
from app.models.timesheet import Timesheet, TimesheetEntry
from app.services import project_budget_service as budget
from app.services.cost_rate_service import set_cost_rate_config
from app.services.project_service import ProjectValidationError, update_project
from tests import factories


def _world(db, *, bid=10_000_000, billing="FIXED_BID", role_id=None):
    tenant = factories.tenant(db)
    if role_id is None:
        from tests.hiring_fixtures import full_access_role
        role_id = full_access_role(db).id
    bu_head = factories.user(db, role_template_id=role_id)
    partner = factories.user(db, role_template_id=role_id)
    unit = factories.business_unit(db, manager_id=bu_head.UserID, partner_user_id=partner.UserID)
    client = Client(tenant_id=1, company_name=f"Client {factories.uid()}", business_unit_id=unit.id,
                    payment_terms_days=30)
    db.add(client)
    db.flush()
    project = Project(tenant_id=1, client_id=client.id, name=f"Project {factories.uid()}", delivery_engine="CORE",
                      currency="USD", billing_type=billing, fixed_bid_amount_usd_cents=bid)
    db.add(project)
    db.flush()
    # $5,000/hour loaded: monthly $86,665 (salary, no statutory or overhead) over 173.33 standard hours
    set_cost_rate_config(db, statutory_pct=0, overhead_pct=0, created_by=bu_head.UserID, tenant_id=1)
    worker = factories.employee(db)
    worker.base_salary_usd_cents = 86_665_000
    db.flush()
    allocation = EmployeeAllocation(tenant_id=1, employee_id=worker.id, client_id=client.id, project_id=project.id,
                                    start_date=date(2026, 8, 1))
    db.add(allocation)
    db.flush()
    return SimpleNamespace(project=project, allocation=allocation, worker=worker, bu_head=bu_head, partner=partner,
                           client=client)


from types import SimpleNamespace  # noqa: E402  (used by _world)


def _timesheet(db, w, hours, status="APPROVED", monday=date(2026, 8, 3), allocation=None):
    ts = Timesheet(tenant_id=1, employee_id=w.worker.id, allocation_id=(allocation or w.allocation).id,
                   week_starting_date=monday, total_hours=hours, billable_hours=hours, non_billable_hours=0,
                   status=status)
    db.add(ts)
    db.flush()
    # the daily limit is 9 hours: spread the hours over the days of the week
    remaining, day = hours, 0
    while remaining > 0:
        chunk = min(remaining, 9)
        db.add(TimesheetEntry(timesheet_id=ts.id, entry_date=monday + timedelta(days=day), hours=chunk,
                              entry_type="BILLABLE"))
        remaining -= chunk
        day += 1
    db.flush()
    return ts


def _expense(db, w, amount, approval="APPROVED"):
    db.add(ExpenseRecord(tenant_id=1, project_id=w.project.id, amount_usd_cents=amount,
                         logged_by_user_id=w.bu_head.UserID, purpose="OTHER", expense_category="OTHER", receipt_ref="test-receipt", expense_date=date(2026, 8, 3), manager_approval_status=approval,
                         description="travel"))
    db.flush()


def test_cost_is_approved_hours_at_the_loaded_rate_plus_approved_expenses(db):
    w = _world(db)
    _timesheet(db, w, 10)  # 10 h x $5,000 = $50,000
    _timesheet(db, w, 8, status="DRAFT", monday=date(2026, 8, 10))  # not approved: not cost
    _expense(db, w, 200_000)  # $2,000
    _expense(db, w, 99_999, approval="PENDING")  # not approved yet: not cost
    s = budget.budget_summary(db, w.project)
    assert s["labour_usd_cents"] == 5_000_000
    assert s["expenses_usd_cents"] == 200_000
    assert s["total_usd_cents"] == 5_200_000
    assert s["percent_used"] == 52.0 and s["level"] == "OK"


def test_hours_with_no_salary_on_file_are_reported_not_counted_as_free(db):
    w = _world(db)
    w.worker.base_salary_usd_cents = None
    db.flush()
    _timesheet(db, w, 4)
    s = budget.budget_summary(db, w.project)
    assert s["labour_usd_cents"] == 0 and s["unpriced_hours"] == 4.0


def test_80_percent_warns_once_and_100_percent_escalates_to_the_ceo(db):
    w = _world(db)
    _timesheet(db, w, 16)  # 16 h x $5,000 = $80,000 = 80% of the $100,000 bid
    created = budget.raise_budget_alerts(db, w.project)
    assert [a.level for a in created] == [80] and created[0].escalated_to_ceo is False
    assert budget.raise_budget_alerts(db, w.project) == []  # no second 80% alert
    _timesheet(db, w, 4, monday=date(2026, 8, 10))  # +$20,000 = 100%
    created = budget.raise_budget_alerts(db, w.project)
    assert [a.level for a in created] == [100] and created[0].escalated_to_ceo is True
    assert db.query(ProjectBudgetAlert).filter_by(project_id=w.project.id).count() == 2
    assert created[0].bu_head_user_id == w.bu_head.UserID and created[0].partner_user_id == w.partner.UserID


def test_time_and_materials_has_no_budget_and_raises_no_alert(db):
    w = _world(db, billing="TIME_AND_MATERIALS", bid=None)
    _timesheet(db, w, 16)
    assert budget.budget_summary(db, w.project)["level"] == "NO_BUDGET"
    assert budget.raise_budget_alerts(db, w.project) == []


def test_the_fixed_bid_is_only_for_fixed_bid_projects_and_clears_when_switched_to_time_and_materials(db):
    w = _world(db, billing="TIME_AND_MATERIALS", bid=None)
    with pytest.raises(ProjectValidationError, match="applies only to a FIXED_BID"):
        update_project(db, w.project, {"fixed_bid_amount_usd_cents": 50_000})
    update_project(db, w.project, {"billing_type": "FIXED_BID", "fixed_bid_amount_usd_cents": 50_000})
    assert w.project.fixed_bid_amount_usd_cents == 50_000
    with pytest.raises(ProjectValidationError, match="more than zero"):
        update_project(db, w.project, {"fixed_bid_amount_usd_cents": 0})
    update_project(db, w.project, {"billing_type": "TIME_AND_MATERIALS"})
    assert w.project.fixed_bid_amount_usd_cents is None


def test_an_alert_needs_both_the_bu_head_and_the_partner_and_either_can_reject(db):
    w = _world(db)
    _timesheet(db, w, 16)
    (alert,) = budget.raise_budget_alerts(db, w.project)
    stranger = factories.user(db)
    with pytest.raises(budget.ProjectBudgetError, match="Only the BU Head or the partner"):
        budget.decide_alert(db, alert, user=stranger, decision="APPROVED")
    budget.decide_alert(db, alert, user=w.bu_head, decision="APPROVED")
    assert alert.status == "OPEN"
    with pytest.raises(budget.ProjectBudgetError, match="once each"):
        budget.decide_alert(db, alert, user=w.bu_head, decision="APPROVED")
    budget.decide_alert(db, alert, user=w.partner, decision="APPROVED")
    assert alert.status == "APPROVED"
    with pytest.raises(budget.ProjectBudgetError, match="already approved"):
        budget.decide_alert(db, alert, user=w.partner, decision="REJECTED")


# ---- the API ------------------------------------------------------------------------------

@pytest.fixture
def api(db):
    from fastapi.testclient import TestClient

    from app.core.database import get_db
    from app.main import app

    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.clear()


def _headers(user):
    from tests.test_core_certification import _h
    return _h(user)


def test_the_budget_endpoint_raises_the_80_percent_alert_and_lists_it(db, api):
    from tests.hiring_fixtures import full_access_role
    role = full_access_role(db)
    w = _world(db, role_id=role.id)
    _timesheet(db, w, 16)
    response = api.get(f"/api/v1/projects/{w.project.id}/budget", headers=_headers(w.bu_head))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["level"] == "WARNING" and body["percent_used"] == 80.0
    assert [a["level"] for a in body["alerts"]] == [80] and body["alerts"][0]["status"] == "OPEN"
    again = api.get(f"/api/v1/projects/{w.project.id}/budget", headers=_headers(w.bu_head)).json()
    assert [a["level"] for a in again["alerts"]] == [80]  # not raised twice


def test_the_decision_endpoint_needs_both_approvers(db, api):
    from tests.hiring_fixtures import full_access_role
    role = full_access_role(db)
    w = _world(db, role_id=role.id)
    _timesheet(db, w, 16)
    alert_id = api.get(f"/api/v1/projects/{w.project.id}/budget", headers=_headers(w.bu_head)).json()["alerts"][0]["id"]
    path = f"/api/v1/projects/{w.project.id}/budget-alerts/{alert_id}/decide"
    first = api.post(path, json={"decision": "APPROVED"}, headers=_headers(w.bu_head))
    assert first.status_code == 200 and first.json()["status"] == "OPEN"
    second = api.post(path, json={"decision": "APPROVED"}, headers=_headers(w.partner))
    assert second.status_code == 200 and second.json()["status"] == "APPROVED"


def test_the_fixed_bid_can_only_be_set_on_a_fixed_bid_project(db, api):
    from tests.hiring_fixtures import full_access_role
    role = full_access_role(db)
    w = _world(db, billing="TIME_AND_MATERIALS", bid=None, role_id=role.id)
    accepted = api.patch(f"/api/v1/projects/{w.project.id}",
                         json={"billing_type": "FIXED_BID", "fixed_bid_amount_usd_cents": 5000},
                         headers=_headers(w.bu_head))
    assert accepted.status_code == 200 and accepted.json()["fixed_bid_amount_usd_cents"] == 5000
    # a refused change rolls the session back, so it is checked on its own project, last
    other = _world(db, billing="TIME_AND_MATERIALS", bid=None, role_id=role.id)
    refused = api.patch(f"/api/v1/projects/{other.project.id}", json={"fixed_bid_amount_usd_cents": 5000},
                        headers=_headers(other.bu_head))
    assert refused.status_code == 400 and "FIXED_BID" in refused.text
