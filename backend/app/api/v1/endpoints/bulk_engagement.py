"""
S-074/HRMS-0474 -- Bulk Candidate Engagement Launch
==================================================================
Prefix: /candidates
Tag:    bulk-engagement

POST /candidates/bulk-import       -- .xlsx/.csv upload, starts a background import (Step 1, #632)
GET  /candidates/bulk-import/{id}  -- that import's progress
POST /candidates/bulk-engage       -- queues + launches engagement (Step 2/3)
GET  /candidates/bulk-jobs/{id}/status -- progress polling (Step 4)

Auth: candidate.create for import (creates real candidate rows,
matches the existing single-candidate creation gate), candidate.edit
for launching engagement (matches S-062's mutating-action convention).
"""
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.core.database import SessionLocal, get_db
from app.core.dependencies import get_current_internal_user, require_resource_permission
from app.models.user import Users
from app.models.candidate_import import CandidateImportJob
from app.schemas.bulk_engagement import BulkEngageRequest, BulkEngageResponse, BulkJobStatusResponse
from app.services import candidate_import_service as imports
from app.core.tenant_context import conversation_tenant_key
from app.services.bulk_engagement_service import (
    BulkTooLarge, get_bulk_job_status, launch_bulk_engagement, run_bulk_engagement_worker,
)

MAX_UPLOAD_BYTES = 90 * 1024 * 1024  # nginx takes 100M

router = APIRouter(tags=["bulk-engagement"])

def _run_worker_in_background(job_id: str) -> None:
    """The background-task body opens its own session -- the request's
    `db` (from Depends(get_db)) is torn down once the HTTP response is
    sent, before a BackgroundTask necessarily gets its turn, same real
    `SessionLocal()` convention every scheduled job in this codebase
    already uses (see app/core/scheduler.py)."""
    db = SessionLocal()
    try:
        run_bulk_engagement_worker(db, job_id)
    finally:
        db.close()

@router.post("/candidates/bulk-import", dependencies=[Depends(require_resource_permission("bulk-launch", "create"))])
def bulk_import(file: UploadFile, db: Session = Depends(get_db), current_user: Users = Depends(get_current_internal_user)):
    """Store the file and import it in the background: a 38k-row export never runs inside one request."""
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="The file is over 90 MB; split it into smaller files.")
    try:
        job = imports.start(db, file.filename or "upload", data, current_user, _tenant(current_user))
    except imports.ImportRefused as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return imports.view(job)


@router.post("/candidates/bulk-engage", response_model=BulkEngageResponse, dependencies=[Depends(require_resource_permission("bulk-launch", "edit"))])
def bulk_engage(payload: BulkEngageRequest, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_user: Users = Depends(get_current_internal_user)):
    # the user's own tenant, not "the only tenant" (which fails once there are two)
    tenant_id = conversation_tenant_key(_tenant(current_user))
    try:
        result = launch_bulk_engagement(db, payload.candidate_ids, current_user.UserID, tenant_id)
    except BulkTooLarge as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    background_tasks.add_task(_run_worker_in_background, result["bulk_job_id"])
    return result

@router.get("/candidates/bulk-jobs/{job_id}/status", response_model=BulkJobStatusResponse, dependencies=[Depends(require_resource_permission("bulk-launch", "view"))])
def bulk_job_status(job_id: str, db: Session = Depends(get_db)):
    status = get_bulk_job_status(db, job_id)
    if status is None:
        raise HTTPException(status_code=404, detail=f"Bulk job {job_id!r} not found.")
    return status


# Bulk Launch screen: the imports, one import's progress, cancel
def _tenant(user: Users) -> int:
    if user.tenant_id is None:
        raise HTTPException(status_code=400, detail="Your account has no company (tenant); ask an admin to set it.")
    return int(user.tenant_id)


def _import(db: Session, job_id: str, user: Users) -> CandidateImportJob:
    job = db.query(CandidateImportJob).filter_by(id=job_id, tenant_id=_tenant(user)).first()
    if job is None:
        raise HTTPException(status_code=404, detail=f"Import {job_id} not found")
    return job


@router.get("/candidates/bulk-import/list", dependencies=[Depends(require_resource_permission("bulk-launch", "view"))])
def bulk_import_history(db: Session = Depends(get_db), current_user: Users = Depends(get_current_internal_user)):
    tenant_id = _tenant(current_user)
    imports.resume_stalled(db, tenant_id)
    jobs = (db.query(CandidateImportJob).filter_by(tenant_id=tenant_id)
            .order_by(CandidateImportJob.created_at.desc()).limit(20).all())
    return [imports.view(job) for job in jobs]


@router.get("/candidates/bulk-import/{job_id}", dependencies=[Depends(require_resource_permission("bulk-launch", "view"))])
def bulk_import_status(job_id: str, db: Session = Depends(get_db), current_user: Users = Depends(get_current_internal_user)):
    imports.resume_stalled(db, _tenant(current_user))
    return imports.view(_import(db, job_id, current_user))


@router.delete("/candidates/bulk-import/{job_id}/cancel", dependencies=[Depends(require_resource_permission("bulk-launch", "edit"))])
def cancel_bulk_import(job_id: str, db: Session = Depends(get_db), current_user: Users = Depends(get_current_internal_user)):
    return imports.view(imports.cancel(db, _import(db, job_id, current_user)))
