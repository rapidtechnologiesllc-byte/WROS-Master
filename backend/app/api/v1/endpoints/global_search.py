"""Global search for the top bar: candidates, jobs and employees in one call.

Each kind is returned only if the caller holds its view permission, and only inside the caller's
own tenant and business-unit scope (the same scope the Candidates, Jobs and Employees screens use).
Financial data is never searched or returned: no salary, compensation, billing rate, invoice or
margin field appears in these results.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.api.v1.endpoints.create_job import _jobs_in_scope
from app.api.v1.endpoints.employees import _visible_employees
from app.core import authority
from app.core.bu_scope import apply_bu_scope_to_candidate_query
from app.core.database import get_db
from app.core.dependencies import get_current_internal_user
from app.models.candidate import Candidate
from app.models.employee import Employee
from app.models.user import Jobs
from app.models.user import Users

router = APIRouter(prefix="/search", tags=["search"])

MIN_QUERY_LENGTH = 2
MAX_PER_KIND = 8


def _like(term: str) -> str:
    """A contains-match pattern with the LIKE wildcards in the user's text escaped."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _candidates(db: Session, user: Users, term: str) -> list[dict]:
    pattern = _like(term)
    full_name = func.concat(func.coalesce(Candidate.candidateFirstName, ""), " ",
                            func.coalesce(Candidate.candidateLastName, ""))
    rows = apply_bu_scope_to_candidate_query(
        db, db.query(Candidate).filter(Candidate.tenant_id == user.tenant_id), user,
    ).filter(or_(
        Candidate.candidateID.ilike(pattern),
        Candidate.candidateFirstName.ilike(pattern),
        Candidate.candidateLastName.ilike(pattern),
        full_name.ilike(pattern),
        Candidate.candidateEmail.ilike(pattern),
        Candidate.candidateMobile.ilike(pattern),
        Candidate.candidateJobTitle.ilike(pattern),
    )).order_by(Candidate.candidateFirstName, Candidate.candidateLastName).limit(MAX_PER_KIND).all()
    return [{
        "id": c.candidateID,
        "title": " ".join(p for p in [c.candidateFirstName, c.candidateLastName] if p) or c.candidateEmail,
        "subtitle": c.candidateJobTitle or c.candidateEmail or "",
        "url": f"/candidates/{c.candidateID}",
    } for c in rows]


def _jobs(db: Session, user: Users, term: str) -> list[dict]:
    pattern = _like(term)
    rows = _jobs_in_scope(db, user).filter(
        (Jobs.is_deleted == False) | (Jobs.is_deleted.is_(None)),  # noqa: E712
        Jobs.deleted_at.is_(None),
        or_(Jobs.jobTitle.ilike(pattern), Jobs.jobLocation.ilike(pattern), Jobs.companyName.ilike(pattern)),
    ).order_by(Jobs.jobTitle).limit(MAX_PER_KIND).all()
    return [{
        "id": j.jobID,
        "title": j.jobTitle,
        "subtitle": " · ".join(p for p in [j.jobLocation, j.companyName] if p),
        "url": f"/jobs/{j.jobID}/workspace",
    } for j in rows]


def _employees(db: Session, user: Users, term: str) -> list[dict]:
    pattern = _like(term)
    full_name = func.concat(Employee.first_name, " ", Employee.last_name)
    rows = _visible_employees(db, user).filter(or_(
        Employee.first_name.ilike(pattern),
        Employee.last_name.ilike(pattern),
        full_name.ilike(pattern),
        Employee.email.ilike(pattern),
        Employee.employee_number.ilike(pattern),
    )).order_by(Employee.first_name, Employee.last_name).limit(MAX_PER_KIND).all()
    return [{
        "id": e.id,
        "title": f"{e.first_name} {e.last_name}".strip(),
        "subtitle": e.email or "",
        "url": f"/employees/{e.id}",
    } for e in rows]


@router.get("", summary="Search candidates, jobs and employees")
def global_search(
    q: str = Query("", max_length=200),
    db: Session = Depends(get_db),
    current_user: Users = Depends(get_current_internal_user),
):
    term: Optional[str] = (q or "").strip()
    empty = {"query": term, "candidates": [], "jobs": [], "employees": []}
    if len(term) < MIN_QUERY_LENGTH:
        return empty
    result = dict(empty)
    if authority.has_permission(db, current_user, "candidates.view"):
        result["candidates"] = _candidates(db, current_user, term)
    if authority.has_permission(db, current_user, "jobs.view"):
        result["jobs"] = _jobs(db, current_user, term)
    if authority.has_permission(db, current_user, "employees.view"):
        result["employees"] = _employees(db, current_user, term)
    return result
