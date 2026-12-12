"""HubSpot pipeline sync: trigger a run and read the run history with its unresolved issues."""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_role_template_permission
from app.core.permission_registry import Permissions
from app.models.hubspot_link import HubSpotSyncRun
from app.services.hubspot_client import HubSpotError, client_from_env
from app.services.hubspot_sync_service import run_pipeline_sync, run_summary

router = APIRouter(prefix="/integrations/hubspot", tags=["integrations"])


@router.post("/sync", dependencies=[Depends(require_role_template_permission(*Permissions.OPPORTUNITIES_EDIT))])
def sync_pipeline(db: Session = Depends(get_db)):
    try:
        client = client_from_env()
    except HubSpotError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return run_summary(run_pipeline_sync(db, client))


@router.get("/runs", dependencies=[Depends(require_role_template_permission(*Permissions.OPPORTUNITIES_VIEW))])
def list_sync_runs(limit: int = Query(10, ge=1, le=100), db: Session = Depends(get_db)):
    runs = db.query(HubSpotSyncRun).order_by(HubSpotSyncRun.id.desc()).limit(limit).all()
    return {"runs": [run_summary(r) for r in runs]}
