"""System > Background Jobs (CEO 2026-12-10, #672): every background job, what it does, its last run, and a switch to
pause and resume it -- e.g. timesheet reminders while employee records are being cleaned up. Thunder's own switch
(the global pause) is listed with them, so everything that can be stopped is in one place."""
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_internal_user, require_role_template_permission

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/system/background-jobs", tags=["system-diagnostics"])

THUNDER = "thunder"


class PauseRequest(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500)


def _schedule(job) -> str:
    if job.daily_after_utc:
        return f"daily after {job.daily_after_utc} UTC"
    minutes = int(job.interval.total_seconds() // 60)
    if minutes % 1440 == 0:
        return f"every {minutes // 1440} day{'s' if minutes // 1440 > 1 else ''}"
    if minutes % 60 == 0:
        return f"every {minutes // 60} hour{'s' if minutes // 60 > 1 else ''}"
    return f"every {minutes} minutes"


def _who(user) -> str:
    return getattr(user, "UserName", None) or getattr(user, "UserEmail", None) or str(getattr(user, "UserID", "?"))


@router.get("", dependencies=[Depends(require_role_template_permission("system-health", "view"))])
def list_background_jobs(db: Session = Depends(get_db), user=Depends(get_current_internal_user)) -> dict:
    from app.core.config import settings
    from app.core.scheduled_jobs import ABOUT, JOBS
    from app.models.scheduled_job_run import ScheduledJobRun
    from app.services.thunder_pause_service import is_thunder_paused

    enabled = {n.strip() for n in (settings.SCHEDULED_JOBS_ENABLED or "").split(",") if n.strip()}
    rows = {r.name: r for r in db.query(ScheduledJobRun).all()}
    jobs = [{
        "name": THUNDER, "about": "Thunder: all automated candidate outreach (emails, follow-ups, replies)",
        "schedule": "continuous", "emails_people": True, "set_up_here": True,
        "paused": is_thunder_paused(db, getattr(user, "tenant_id", None)), "paused_at": None, "paused_by": None,
        "paused_reason": None, "last_started_at": None, "last_status": None, "last_error": None,
    }]
    for name, job in sorted(JOBS.items(), key=lambda kv: kv[0]):
        row = rows.get(name)
        jobs.append({
            "name": name, "about": ABOUT.get(name, name.replace("_", " ").capitalize()),
            "schedule": _schedule(job), "emails_people": bool(job.sends_external) or "email" in ABOUT.get(name, "").lower(),
            "set_up_here": name in enabled,
            "paused": bool(row and row.paused_at), "paused_at": row.paused_at if row else None,
            "paused_by": row.paused_by if row else None, "paused_reason": row.paused_reason if row else None,
            "last_started_at": row.last_started_at if row else None, "last_status": row.last_status if row else None,
            "last_error": (row.last_error or "")[:300] or None if row else None,
        })
    return {"jobs": jobs}


def _job_or_404(name: str):
    from app.core.scheduled_jobs import JOBS

    if name != THUNDER and name not in JOBS:
        raise HTTPException(status_code=404, detail=f"No background job named {name!r}")


@router.post("/{name}/pause", dependencies=[Depends(require_role_template_permission("system-health", "edit"))])
def pause_background_job(name: str, request: PauseRequest, db: Session = Depends(get_db),
                         user=Depends(get_current_internal_user)) -> dict:
    _job_or_404(name)
    if name == THUNDER:
        from app.services.thunder_pause_service import set_thunder_paused

        set_thunder_paused(db, True, changed_by=_who(user), tenant_id=getattr(user, "tenant_id", None))
        return {"name": name, "paused": True}
    from app.models.scheduled_job_run import ScheduledJobRun

    db.execute(insert(ScheduledJobRun).values(name=name, run_count=0, consecutive_failures=0)
               .on_conflict_do_nothing(index_elements=["name"]))
    row = db.query(ScheduledJobRun).filter_by(name=name).with_for_update().one()
    row.paused_at, row.paused_by, row.paused_reason = datetime.utcnow(), _who(user), request.reason.strip()
    db.commit()
    logger.warning(f"[BackgroundJobs] {name} PAUSED by {row.paused_by}: {row.paused_reason}")
    return {"name": name, "paused": True, "paused_by": row.paused_by, "paused_at": row.paused_at}


@router.post("/{name}/resume", dependencies=[Depends(require_role_template_permission("system-health", "edit"))])
def resume_background_job(name: str, db: Session = Depends(get_db), user=Depends(get_current_internal_user)) -> dict:
    _job_or_404(name)
    if name == THUNDER:
        from app.services.thunder_pause_service import set_thunder_paused

        set_thunder_paused(db, False, changed_by=_who(user), tenant_id=getattr(user, "tenant_id", None))
        return {"name": name, "paused": False}
    from app.models.scheduled_job_run import ScheduledJobRun

    row = db.query(ScheduledJobRun).filter_by(name=name).with_for_update().first()
    if row is not None and row.paused_at is not None:
        logger.warning(f"[BackgroundJobs] {name} RESUMED by {_who(user)} (paused by {row.paused_by}: {row.paused_reason})")
        row.paused_at = row.paused_by = row.paused_reason = None
        db.commit()
    return {"name": name, "paused": False}
