"""Hiring requisitions (Recruitment), delivery PR 2 of docs/RECRUITMENT_VS_WORKFORCE_DESIGN.md (CEO approved 2026-11-27).

- Status path (2.2): DRAFT -> APPROVED -> OPEN -> FILLED | CANCELLED. A requisition needs no client to open.
- Approval (D1): the BU head of its business unit; the BU's Partner (or the CEO) too when its headcount is above
  REQUISITION_PARTNER_HEADCOUNT or no client demand backs it (anticipated scope). Authority comes from the role
  template and the BU records (bu_leadership, authority), never a role name.
- Links (2.4): a requisition gives heads to client demands; the heads it gives add up to at most its own.
- Sourcing gate (2.2): Thunder outreach, sub-vendor broadcasts and Flash sourcing run only on an OPEN requisition
  that is linked to a demand whose bench-first check is done, or approved as anticipated scope.
- Earmark (2.4, D3): a hire from a demand-backed requisition who reaches the bench is proposed first for that
  demand (a suggestion).
Every write goes through here, so the rules hold at every entry point.
"""
import json
import logging
from datetime import datetime
from typing import List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.demand import DemandHistory
from app.models.job_kind import CLIENT_DEMAND, REQUISITION
from app.models.requisition_links import EmployeeEarmark, RequisitionDemand
from app.models.user import Jobs, Users

logger = logging.getLogger(__name__)

ALLOWED_REQUISITION_TRANSITIONS = {
    "DRAFT": {"APPROVED", "CANCELLED"},
    "APPROVED": {"OPEN", "CANCELLED"},
    "OPEN": {"FILLED", "CANCELLED"},
    "FILLED": set(),
    "CANCELLED": set(),
}


class RequisitionError(ValueError):
    """A requisition rule refused the action (the message says which)."""


class RequisitionNotPermitted(PermissionError):
    """The person may not approve this requisition."""


def _kind(db: Session, job) -> str:
    from app.services.job_kind_service import job_kind

    return job_kind(db, job)


def require_requisition(db: Session, job) -> None:
    if _kind(db, job) != REQUISITION:
        raise RequisitionError("This is a client role, not a hiring requisition: hire for it through a requisition "
                               "linked to it")


def require_client_demand(db: Session, job) -> None:
    if _kind(db, job) != CLIENT_DEMAND:
        raise RequisitionError("This is a hiring requisition: bench employees are submitted to client roles only")


def linked_demands(db: Session, requisition_id: str) -> List[RequisitionDemand]:
    return db.query(RequisitionDemand).filter(RequisitionDemand.requisition_job_id == requisition_id).all()


def needs_partner(db: Session, requisition) -> bool:
    """D1: above the headcount threshold, or no client demand behind it (anticipated scope)."""
    return (requisition.headcount or 1) > settings.REQUISITION_PARTNER_HEADCOUNT or not linked_demands(
        db, requisition.jobID)


def may_approve(db: Session, user: Users, requisition) -> bool:
    from app.core import authority
    from app.services.bu_leadership import led_business_units, partnered_business_units

    if authority.is_ceo(db, user):
        return True
    bu = requisition.business_unit_id
    if bu is None:
        return False
    if needs_partner(db, requisition):
        return authority.is_partner(db, user) and bu in {b.id for b in partnered_business_units(db, user.UserID)}
    return bu in led_business_units(db, user)


def transition(db: Session, requisition, new_status: str, *, user: Optional[Users] = None,
               reason: Optional[str] = None) -> Jobs:
    """Move a requisition along its path (the caller commits)."""
    from app.services.job_kind_service import assert_writable

    require_requisition(db, requisition)
    assert_writable(db, requisition)
    current = requisition.demand_status or "DRAFT"
    allowed = ALLOWED_REQUISITION_TRANSITIONS.get(current, set())
    if new_status not in allowed:
        raise RequisitionError(f"A requisition cannot go from {current} to {new_status} "
                               f"(allowed: {', '.join(sorted(allowed)) or 'none, it is closed'})")
    if new_status == "APPROVED":
        if requisition.business_unit_id is None:
            raise RequisitionError("A requisition needs its business unit before it can be approved")
        if user is None or not may_approve(db, user, requisition):
            who = "the business unit's Partner" if needs_partner(db, requisition) else "the business unit's head"
            raise RequisitionNotPermitted(f"Only {who} (or the CEO) can approve this requisition")
    if new_status == "CANCELLED" and (not reason or len(reason.strip()) < 10):
        raise RequisitionError("Say why the requisition is cancelled (at least 10 characters)")
    db.add(DemandHistory(tenant_id=requisition.tenant_id, demand_id=requisition.jobID, change_type="STATUS",
                         old_value=json.dumps({"status": current}), new_value=json.dumps({"status": new_status}),
                         reason=reason, changed_by=user.UserID if user is not None else "system"))
    requisition.demand_status = new_status
    if new_status == "APPROVED":
        requisition.approved_as_anticipated_scope = not linked_demands(db, requisition.jobID)
    return requisition


def link(db: Session, requisition, demand, headcount: int, user_id: Optional[str]) -> RequisitionDemand:
    """The requisition hires `headcount` of its people for this client demand (the caller commits)."""
    require_requisition(db, requisition)
    require_client_demand(db, demand)
    if requisition.tenant_id != demand.tenant_id:
        raise RequisitionError("The requisition and the client role belong to different tenants")
    if headcount < 1:
        raise RequisitionError("A link gives at least one head")
    if requisition.demand_status in ("FILLED", "CANCELLED"):
        raise RequisitionError(f"The requisition is {requisition.demand_status.lower()}")
    existing = (db.query(RequisitionDemand).filter(RequisitionDemand.requisition_job_id == requisition.jobID,
                                                   RequisitionDemand.demand_job_id == demand.jobID).first())
    given = (db.query(func.coalesce(func.sum(RequisitionDemand.headcount), 0))
             .filter(RequisitionDemand.requisition_job_id == requisition.jobID).scalar())
    given -= existing.headcount if existing is not None else 0
    if given + headcount > (requisition.headcount or 1):
        raise RequisitionError(f"The requisition hires {requisition.headcount or 1}; {given} already go to other "
                               f"client roles, so at most {(requisition.headcount or 1) - given} can go to this one")
    if existing is None:
        existing = RequisitionDemand(tenant_id=requisition.tenant_id, requisition_job_id=requisition.jobID,
                                     demand_job_id=demand.jobID, headcount=headcount, linked_by=user_id)
        db.add(existing)
    else:
        existing.headcount = headcount
    db.flush()
    return existing


def sourcing_allowed(db: Session, job) -> (bool, str):
    """May Thunder, sub-vendors or Flash source candidates for this job? (Always yes until REQUISITION_RULES_ENABLED.)"""
    from app.services.job_kind_service import job_kind

    if not settings.REQUISITION_RULES_ENABLED:
        return True, "requisition rules not switched on yet"
    kind = job_kind(db, job)
    if kind != REQUISITION:
        return False, "sourcing runs on hiring requisitions only (a client role is filled from the bench)"
    if job.demand_status != "OPEN":
        return False, f"the requisition is {(job.demand_status or 'DRAFT').lower()}, not open"
    links = linked_demands(db, job.jobID)
    if links:
        demands = db.query(Jobs).filter(Jobs.jobID.in_([l.demand_job_id for l in links])).all()
        if any(d.bench_first_checked for d in demands):
            return True, "a linked client role found no fit on the bench"
        return False, "no linked client role has had its bench-first check yet"
    if getattr(job, "approved_as_anticipated_scope", False):
        return True, "approved as anticipated scope"
    return False, "not linked to a client role and not approved as anticipated scope"


def earmark_hire(db: Session, employee, requisition_id: Optional[str]) -> List[EmployeeEarmark]:
    """A hire from a demand-backed requisition reached the bench: propose them first for each of its client roles
    that still has open heads (the caller commits). Idempotent."""
    if not requisition_id:
        return []
    made = []
    for row in linked_demands(db, requisition_id):
        demand = db.get(Jobs, row.demand_job_id)
        if demand is None or demand.demand_status in ("FILLED", "CANCELLED"):
            continue
        exists = db.query(EmployeeEarmark).filter(EmployeeEarmark.employee_id == employee.id,
                                                  EmployeeEarmark.demand_job_id == demand.jobID).first()
        if exists is None:
            exists = EmployeeEarmark(tenant_id=demand.tenant_id, employee_id=employee.id,
                                     demand_job_id=demand.jobID, requisition_job_id=requisition_id)
            db.add(exists)
            made.append(exists)
    db.flush()
    return made


def close_earmarks(db: Session, employee_id: str, demand_job_id: str, status: str = "USED") -> None:
    """The earmarked employee was placed on that role (USED), or another took the role (RELEASED)."""
    for row in db.query(EmployeeEarmark).filter(EmployeeEarmark.employee_id == employee_id,
                                                EmployeeEarmark.demand_job_id == demand_job_id,
                                                EmployeeEarmark.status == "ACTIVE"):
        row.status, row.closed_at = status, datetime.utcnow()


def record_client_round(db: Session, panel, submission) -> None:
    """A panel that is a client's interview of this submitted employee (kept out of hiring). The caller commits."""
    from app.models.requisition_links import SubmissionClientRound

    if db.get(SubmissionClientRound, panel.id) is None:
        db.add(SubmissionClientRound(panel_id=panel.id, tenant_id=submission.tenant_id, submission_id=submission.id))
        db.flush()
