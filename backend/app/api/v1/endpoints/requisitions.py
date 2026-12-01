"""Hiring requisitions (Recruitment vs Workforce, delivery PR 2; docs/RECRUITMENT_VS_WORKFORCE_DESIGN.md 2.2, 2.4).

  POST /requisitions/{job_id}/status    {status, reason}   DRAFT -> APPROVED -> OPEN -> FILLED | CANCELLED
                                                           (approval: the BU head; the Partner too above the
                                                           headcount threshold or with no client role behind it)
  GET  /requisitions/{job_id}/links                        the client roles it hires for
  POST /requisitions/{job_id}/links     {demand_job_id, headcount}
  GET  /requisitions/{job_id}/sourcing                     may Thunder / sub-vendors / Flash source for it, and why
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.data_scope import ensure_visible
from app.core.database import get_db
from app.core.dependencies import get_current_internal_user, require_resource_permission
from app.models.user import Jobs
from app.services import requisition_service as reqs

router = APIRouter(prefix="/requisitions", tags=["requisitions"])


class StatusRequest(BaseModel):
    status: str = Field(..., min_length=4, max_length=20)
    reason: Optional[str] = Field(None, max_length=2000)


class LinkRequest(BaseModel):
    demand_job_id: str = Field(..., min_length=1, max_length=512)
    headcount: int = Field(1, ge=1, le=500)


def _job(db: Session, job_id: str, user) -> Jobs:
    job = db.get(Jobs, job_id)
    if job is None or (user.tenant_id is not None and job.tenant_id != user.tenant_id):
        raise HTTPException(status_code=404, detail="Job not found")
    ensure_visible(db, user, job.business_unit_id, "Job")
    return job


def _refused(exc: Exception) -> HTTPException:
    return HTTPException(status_code=403 if isinstance(exc, reqs.RequisitionNotPermitted) else 400, detail=str(exc))


@router.post("/{job_id}/status", dependencies=[Depends(require_resource_permission("jobs", "edit"))])
def change_status(job_id: str, body: StatusRequest, db: Session = Depends(get_db),
                  current_user=Depends(get_current_internal_user)):
    from app.services.job_kind_service import JobKindRefused

    job = _job(db, job_id, current_user)
    try:
        reqs.transition(db, job, body.status.upper(), user=current_user, reason=body.reason)
    except (reqs.RequisitionError, reqs.RequisitionNotPermitted, JobKindRefused) as exc:
        db.rollback()
        raise _refused(exc) from exc
    db.commit()
    return {"job_id": job.jobID, "status": job.demand_status,
            "approved_as_anticipated_scope": bool(job.approved_as_anticipated_scope)}


@router.get("/{job_id}/links", dependencies=[Depends(require_resource_permission("jobs", "view"))])
def links(job_id: str, db: Session = Depends(get_db), current_user=Depends(get_current_internal_user)):
    job = _job(db, job_id, current_user)
    rows = reqs.linked_demands(db, job.jobID)
    titles = {j.jobID: j.jobTitle for j in db.query(Jobs).filter(Jobs.jobID.in_([r.demand_job_id for r in rows]))}
    return {"links": [{"demand_job_id": r.demand_job_id, "title": titles.get(r.demand_job_id), "headcount": r.headcount,
                       "linked_at": r.linked_at} for r in rows]}


@router.post("/{job_id}/links", dependencies=[Depends(require_resource_permission("jobs", "edit"))])
def add_link(job_id: str, body: LinkRequest, db: Session = Depends(get_db),
             current_user=Depends(get_current_internal_user)):
    job = _job(db, job_id, current_user)
    demand = _job(db, body.demand_job_id, current_user)
    try:
        row = reqs.link(db, job, demand, body.headcount, current_user.UserID)
    except reqs.RequisitionError as exc:
        db.rollback()
        raise _refused(exc) from exc
    db.commit()
    return {"requisition_job_id": row.requisition_job_id, "demand_job_id": row.demand_job_id,
            "headcount": row.headcount}


@router.get("/{job_id}/sourcing", dependencies=[Depends(require_resource_permission("jobs", "view"))])
def sourcing(job_id: str, db: Session = Depends(get_db), current_user=Depends(get_current_internal_user)):
    job = _job(db, job_id, current_user)
    allowed, why = reqs.sourcing_allowed(db, job)
    return {"job_id": job.jobID, "sourcing_allowed": allowed, "reason": why}
