"""Fixed-bid budget for a project (CEO 2026-12-02).

A fixed-bid project has one agreed total. Its cost is the labour of approved timesheets (approved hours times each
allocation's loaded hourly cost) plus the expenses charged to the project that the manager approved. At 80% of the
total the BU Head and the partner are told; at 100% the alert is escalated to the CEO as well. A decision on an alert
needs both the BU Head and the partner. T&M projects have no budget and are never alerted.

Hours with no loaded cost on their allocation are reported as unpriced rather than counted as zero.
"""
import logging
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.business_unit import BusinessUnit
from app.models.client import Client
from app.core.config import settings
from app.models.employee import Employee
from app.models.employee_allocation import EmployeeAllocation
from app.models.expense import ExpenseRecord
from app.models.project import BUDGET_ALERT_LEVELS, Project, ProjectBudgetAlert
from app.models.timesheet import Timesheet, TimesheetEntry
from app.models.user import Users
from app.services.cost_rate_service import calculate_fully_loaded_cost_usd_cents, get_active_cost_rate_config

logger = logging.getLogger(__name__)

WARNING_PCT = 80
OVER_PCT = 100


class ProjectBudgetError(ValueError):
    pass


def _round_cents(value) -> int:
    return int(Decimal(value).quantize(Decimal("1")))


def _hourly_cost_cents(db: Session, employee: Employee, cache: dict) -> Optional[float]:
    """An employee's fully loaded cost per hour in USD cents: the monthly fully loaded cost (salary + statutory +
    overhead, cost_rate_service) over the standard monthly hours. None when there is no salary or no rate."""
    if employee.id not in cache:
        config = get_active_cost_rate_config(db, business_unit_id=employee.bu_id)
        monthly = calculate_fully_loaded_cost_usd_cents(employee, config) if config else None
        cache[employee.id] = None if monthly is None else monthly / settings.STANDARD_MONTHLY_HOURS
    return cache[employee.id]


def project_cost(db: Session, project: Project) -> dict:
    """The project's cost so far: labour from approved timesheets plus manager-approved expenses, in USD cents."""
    hours_by_employee = (
        db.query(Timesheet.employee_id, func.sum(TimesheetEntry.hours))
        .join(TimesheetEntry, TimesheetEntry.timesheet_id == Timesheet.id)
        .join(EmployeeAllocation, EmployeeAllocation.id == Timesheet.allocation_id)
        .filter(EmployeeAllocation.project_id == project.id, Timesheet.status == "APPROVED")
        .group_by(Timesheet.employee_id)
        .all()
    )
    cache: dict = {}
    labour = 0
    unpriced_hours = Decimal("0")
    for employee_id, hours in hours_by_employee:
        hours = Decimal(hours or 0)
        employee = db.get(Employee, employee_id)
        rate = _hourly_cost_cents(db, employee, cache) if employee is not None else None
        if rate is None:
            unpriced_hours += hours
        else:
            labour += _round_cents(hours * Decimal(rate))
    expenses = (
        db.query(func.coalesce(func.sum(ExpenseRecord.amount_usd_cents), 0))
        .filter(ExpenseRecord.project_id == project.id, ExpenseRecord.manager_approval_status == "APPROVED")
        .scalar()
    ) or 0
    return {"labour_usd_cents": labour, "expenses_usd_cents": int(expenses),
            "total_usd_cents": labour + int(expenses), "unpriced_hours": float(unpriced_hours)}


def budget_summary(db: Session, project: Project) -> dict:
    """The fixed bid, what it has cost, and where that stands. Level is NO_BUDGET for T&M or an unset bid."""
    cost = project_cost(db, project)
    bid = project.fixed_bid_amount_usd_cents
    if project.billing_type != "FIXED_BID" or not bid:
        level, percent = "NO_BUDGET", None
    else:
        percent = round(cost["total_usd_cents"] * 100 / bid, 1)
        level = "OVER" if percent >= OVER_PCT else "WARNING" if percent >= WARNING_PCT else "OK"
    return {"project_id": project.id, "billing_type": project.billing_type, "currency": project.currency,
            "fixed_bid_usd_cents": bid, "percent_used": percent, "level": level, **cost}


def _approvers(db: Session, project: Project) -> tuple[Optional[str], Optional[str]]:
    client = db.get(Client, project.client_id)
    unit = db.get(BusinessUnit, client.business_unit_id) if client and client.business_unit_id else None
    return (unit.manager_id if unit else None, unit.partner_user_id if unit else None)


def raise_budget_alerts(db: Session, project: Project) -> list:
    """Create the alert for each threshold the project has reached and not yet been alerted at. Flushes; the caller
    commits. Returns the alerts created now (never a duplicate for a level already raised)."""
    summary = budget_summary(db, project)
    if summary["level"] not in ("WARNING", "OVER"):
        return []
    reached = [level for level in BUDGET_ALERT_LEVELS if summary["percent_used"] >= level]
    created = []
    bu_head, partner = _approvers(db, project)
    for level in reached:
        exists = db.query(ProjectBudgetAlert.id).filter(
            ProjectBudgetAlert.project_id == project.id, ProjectBudgetAlert.level == level).first()
        if exists:
            continue
        alert = ProjectBudgetAlert(
            tenant_id=project.tenant_id, project_id=project.id, level=level,
            cost_usd_cents=summary["total_usd_cents"], bid_usd_cents=project.fixed_bid_amount_usd_cents,
            escalated_to_ceo=level >= OVER_PCT, bu_head_user_id=bu_head, partner_user_id=partner,
        )
        db.add(alert)
        created.append(alert)
        logger.warning(f"[ProjectBudget] {project.id} reached {level}% of its fixed bid")
    db.flush()
    return created


def decide_alert(db: Session, alert: ProjectBudgetAlert, *, user: Users, decision: str) -> ProjectBudgetAlert:
    """The BU Head or the partner decides an alert. The alert is APPROVED when both have approved and REJECTED as
    soon as either rejects. Only the named BU Head or partner may decide, and only once each."""
    if decision not in ("APPROVED", "REJECTED"):
        raise ProjectBudgetError("decision must be APPROVED or REJECTED")
    if alert.status != "OPEN":
        raise ProjectBudgetError(f"This alert is already {alert.status.lower()}.")
    now = datetime.utcnow()
    if user.UserID == alert.bu_head_user_id and alert.bu_head_decision is None:
        alert.bu_head_decision, alert.bu_head_decided_at = decision, now
    elif user.UserID == alert.partner_user_id and alert.partner_decision is None:
        alert.partner_decision, alert.partner_decided_at = decision, now
    else:
        raise ProjectBudgetError("Only the BU Head or the partner of this project can decide it, once each.")
    if decision == "REJECTED":
        alert.status = "REJECTED"
    elif alert.bu_head_decision == "APPROVED" and alert.partner_decision == "APPROVED":
        alert.status = "APPROVED"
    db.add(alert)
    db.flush()
    return alert
