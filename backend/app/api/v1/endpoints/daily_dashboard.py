"""Daily management dashboard API (#728): the Daily tab of the Recruitment Dashboard.

Rules and queries live in recruiter_dashboard_service; this module only parses the day and shapes the response.
"""
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_resource_permission
from app.core.tenant_context import sole_tenant_id
from app.models.user import Users
from app.services import recruiter_dashboard_service as dash

router = APIRouter(prefix="/recruitment/daily-dashboard", tags=["daily-dashboard"])

# The three windows shown side by side in one table: the day, the last 7 days, the last 30 days
WINDOWS = (("day", 1), ("week", 7), ("month", 30))


def _parse_day(raw: Optional[str]) -> date:
    if not raw:
        return datetime.utcnow().date()
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="day must be YYYY-MM-DD") from exc


def _daily_names(db: Session, user_ids) -> dict:
    ids = [u for u in user_ids if u]
    if not ids:
        return {}
    return {uid: name for uid, name in db.query(Users.UserID, Users.UserName).filter(Users.UserID.in_(ids)).all()}


@router.get("", dependencies=[Depends(require_resource_permission("daily-dashboard", "view"))])
def daily_dashboard(day: Optional[str] = None, db: Session = Depends(get_db)):
    tenant_id = sole_tenant_id(db)
    end_day = _parse_day(day)
    now = datetime.combine(end_day + timedelta(days=1), datetime.min.time())

    windows = {}
    for label, length in WINDOWS:
        start = datetime.combine(end_day - timedelta(days=length - 1), datetime.min.time())
        scores = dash.recruiter_scores(db, tenant_id, start, now)
        windows[label] = {"leaders": dash.leaders(scores), "scores": scores}

    day_start = datetime.combine(end_day, datetime.min.time())
    effort = dash.effort_by_user(db, tenant_id, day_start, now)
    idle = dash.idle_roles(db, tenant_id, now)
    stuck = dash.stuck_candidates(db, tenant_id, now)
    hr = dash.hr_pending(db, tenant_id, now)

    recruiter_ids = set(effort) | {r for w in windows.values() for r in w["scores"]}
    names = _daily_names(db, recruiter_ids | {r["owner_user_id"] for r in stuck + hr + idle})
    table = [{
        "recruiter_id": rid, "name": names.get(rid, rid),
        "day_points": windows["day"]["scores"].get(rid, 0), "week_points": windows["week"]["scores"].get(rid, 0),
        "month_points": windows["month"]["scores"].get(rid, 0),
        **({"active_minutes": effort[rid]["active_minutes"], "actions": effort[rid]["actions"],
            "low_effort": effort[rid]["low_effort"]} if rid in effort else
           {"active_minutes": 0.0, "actions": 0, "low_effort": True}),
    } for rid in sorted(recruiter_ids)]

    return {
        "day": end_day.isoformat(),
        "table": table,
        "leaders": {label: {"ids": w["leaders"], "names": [names.get(i, i) for i in w["leaders"]]}
                    for label, w in windows.items()},
        "help": {
            "idle_roles": [{**r, "owner_name": names.get(r["owner_user_id"], r["owner_user_id"])} for r in idle],
            "stuck_candidates": [{**r, "owner_name": names.get(r["owner_user_id"], r["owner_user_id"])} for r in stuck],
        },
        "hr_pending": [{**r, "owner_name": names.get(r["owner_user_id"], r["owner_user_id"])} for r in hr],
    }


@router.post("/record", dependencies=[Depends(require_resource_permission("daily-dashboard", "edit"))])
def record_daily_dashboard(day: Optional[str] = None, db: Session = Depends(get_db)):
    """Save the chosen day's points and effort (the learning loop's record). Writes snapshot rows only."""
    written = dash.record_day(db, sole_tenant_id(db), _parse_day(day))
    return {"day": _parse_day(day).isoformat(), "recruiters_recorded": written}
