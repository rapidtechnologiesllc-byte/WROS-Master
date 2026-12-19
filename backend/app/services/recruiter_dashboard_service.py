"""Daily management dashboard (#728): recruiter effort and results, pure rules.

No database here: the callers pass in timestamps and stage names, so the rules are testable on their own.
"""
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional

# Points per result (issue #728, CEO defaults; the CEO may change them)
RESULT_POINTS: Dict[str, int] = {"added": 1, "screened": 2, "submitted": 3, "interview": 5, "offer": 8, "joined": 13}

# Work sessions: actions closer than this belong to one session
SESSION_GAP = timedelta(minutes=30)
# Below this many active hours on a working day, the day is flagged
MIN_ACTIVE_HOURS = 4.0


def active_minutes(action_times: Iterable[datetime]) -> float:
    """Active time from recorded actions, as sessions: each action counts from the start of its session to the
    last action in it. A session of one action counts as one minute so a single action is not zero."""
    times = sorted(action_times)
    if not times:
        return 0.0
    total = 0.0
    session_start = prev = times[0]
    for current in times[1:]:
        if current - prev > SESSION_GAP:
            total += max((prev - session_start).total_seconds() / 60, 1.0)
            session_start = current
        prev = current
    total += max((prev - session_start).total_seconds() / 60, 1.0)
    return total


def is_low_effort(action_times: Iterable[datetime]) -> bool:
    """True when a working day has less than MIN_ACTIVE_HOURS of active time."""
    return active_minutes(action_times) / 60.0 < MIN_ACTIVE_HOURS


def result_score(results: Iterable[str]) -> int:
    """Points for a list of result stages reached (one entry per candidate per stage)."""
    return sum(RESULT_POINTS.get(stage, 0) for stage in results)


def leaders(scores: Dict[str, int]) -> List[str]:
    """The recruiter ids with the highest score (ties all listed). Empty when nobody scored."""
    best = max(scores.values(), default=0)
    if best <= 0:
        return []
    return sorted(rid for rid, value in scores.items() if value == best)


# Pipeline stage -> result the recruiter gets points for. A candidate scores on the furthest stage they reached.
PIPELINE_RESULT = {"SCREEN": "screened", "SUBMITTED": "submitted", "L1": "interview", "L2": "interview",
                   "OFFER": "offer", "ACCEPTED": "offer", "ONBOARDING": "joined", "BGV": "joined", "BENCH": "joined",
                   "CLIENT_SELECTED": "joined", "CLIENT_ONBOARDING": "joined", "ALLOCATED": "joined"}
# Stage order, low to high, used to pick the furthest stage
PIPELINE_ORDER = ("SCREEN", "SUBMITTED", "L1", "L2", "OFFER", "ACCEPTED", "ONBOARDING", "BGV", "BENCH",
                  "CLIENT_SELECTED", "CLIENT_ONBOARDING", "ALLOCATED")


def candidate_points(furthest_stage: Optional[str], *, added: bool) -> int:
    """Points for one candidate: 1 for being added, plus the points for the furthest pipeline stage reached."""
    points = RESULT_POINTS["added"] if added else 0
    if furthest_stage:
        points += RESULT_POINTS.get(PIPELINE_RESULT.get(furthest_stage, ""), 0)
    return points


def furthest(stages: Iterable[str]) -> Optional[str]:
    """The furthest stage in PIPELINE_ORDER among these, or None."""
    indexes = [PIPELINE_ORDER.index(s) for s in stages if s in PIPELINE_ORDER]
    return PIPELINE_ORDER[max(indexes)] if indexes else None


def recruiter_scores(db, tenant_id: int, start: datetime, end: datetime) -> Dict[str, int]:
    """Points per recruiter for candidates added in [start, end). Read-only; tenant-scoped."""
    from app.models.candidate import Candidate
    from app.models.hiring_pipeline import HiringPipeline

    candidates = (db.query(Candidate.candidateID, Candidate.assigned_recruiter_id)
                  .filter(Candidate.tenant_id == tenant_id, Candidate.assigned_recruiter_id.isnot(None),
                          Candidate.candidateCreatedAt >= start, Candidate.candidateCreatedAt < end).all())
    ids = [c for c, _ in candidates]
    stages: Dict[str, List[str]] = {}
    if ids:
        for candidate_id, stage in db.query(HiringPipeline.candidate_id, HiringPipeline.stage).filter(
                HiringPipeline.candidate_id.in_(ids)).all():
            stages.setdefault(candidate_id, []).append(stage)
    scores: Dict[str, int] = {}
    for candidate_id, recruiter_id in candidates:
        scores[recruiter_id] = scores.get(recruiter_id, 0) + candidate_points(furthest(stages.get(candidate_id, [])),
                                                                              added=True)
    return scores


OPEN_JOB_STATUSES = ("active", "public")  # the statuses that mean a role is open (hiring_analytics_service)
IDLE_ROLE_DAYS = 7


def idle_roles(db, tenant_id: int, now: datetime) -> List[Dict]:
    """Open roles with no pipeline movement in IDLE_ROLE_DAYS (or none at all). Read-only, tenant-scoped.
    Each entry names the role and its owner so the help list says who to talk to."""
    from sqlalchemy import func

    from app.models.hiring_pipeline import HiringPipeline
    from app.models.user import Jobs

    cutoff = now - timedelta(days=IDLE_ROLE_DAYS)
    last_move = dict(
        db.query(HiringPipeline.job_id, func.max(HiringPipeline.stage_entered_at))
        .filter(HiringPipeline.tenant_id == tenant_id).group_by(HiringPipeline.job_id).all())
    roles = (db.query(Jobs.jobID, Jobs.jobTitle, Jobs.recuriterID)
             .filter(Jobs.tenant_id == tenant_id, Jobs.jobStatus.in_(OPEN_JOB_STATUSES),
                     Jobs.is_deleted.is_(False)).all())
    out = []
    for job_id, title, owner in roles:
        moved = last_move.get(job_id)
        if moved is None or moved < cutoff:
            out.append({"job_id": job_id, "title": title, "owner_user_id": owner,
                        "last_movement": moved.isoformat() if moved else None})
    return out


# Days a candidate may sit in a stage before it counts as stuck (CEO-changeable defaults, #728)
STAGE_SLA_DAYS: Dict[str, int] = {"SCREEN": 3, "SUBMITTED": 5, "L1": 7, "L2": 7, "OFFER": 5, "ACCEPTED": 5,
                                  "ONBOARDING": 10, "BGV": 10}
# Stages where HR owns the next step (pre-onboarding and onboarding), listed for HR with the person's age
HR_PENDING_STAGES = ("ONBOARDING", "BGV")


def _open_pipelines(db, tenant_id: int, stages) -> List[Dict]:
    """Open pipeline rows in these stages, with the candidate's recruiter. Read-only, tenant-scoped."""
    from app.models.candidate import Candidate
    from app.models.hiring_pipeline import HiringPipeline

    rows = (db.query(HiringPipeline.candidate_id, HiringPipeline.job_id, HiringPipeline.stage,
                     HiringPipeline.stage_entered_at, Candidate.assigned_recruiter_id)
            .join(Candidate, Candidate.candidateID == HiringPipeline.candidate_id)
            .filter(HiringPipeline.tenant_id == tenant_id, HiringPipeline.closed_at.is_(None),
                    HiringPipeline.stage.in_(stages)).all())
    return [{"candidate_id": c, "job_id": j, "stage": s, "entered_at": e, "owner_user_id": o}
            for c, j, s, e, o in rows]


def stuck_candidates(db, tenant_id: int, now: datetime) -> List[Dict]:
    """Open candidates past the SLA for their stage, oldest first, each with the recruiter who owns them."""
    out = []
    for row in _open_pipelines(db, tenant_id, tuple(STAGE_SLA_DAYS)):
        if row["entered_at"] is None:
            continue
        days = (now - row["entered_at"]).total_seconds() / 86400
        if days > STAGE_SLA_DAYS[row["stage"]]:
            out.append({**row, "entered_at": row["entered_at"].isoformat(), "days_in_stage": round(days, 1),
                        "sla_days": STAGE_SLA_DAYS[row["stage"]]})
    return sorted(out, key=lambda r: r["days_in_stage"], reverse=True)


def hr_pending(db, tenant_id: int, now: datetime) -> List[Dict]:
    """Candidates waiting on HR (pre-onboarding and onboarding), oldest first, with their age in the stage."""
    out = []
    for row in _open_pipelines(db, tenant_id, HR_PENDING_STAGES):
        if row["entered_at"] is None:
            continue
        out.append({**row, "entered_at": row["entered_at"].isoformat(),
                    "days_in_stage": round((now - row["entered_at"]).total_seconds() / 86400, 1)})
    return sorted(out, key=lambda r: r["days_in_stage"], reverse=True)


def effort_by_user(db, tenant_id: int, start: datetime, end: datetime) -> Dict[str, Dict]:
    """Active minutes and action count per user from the audit log in [start, end). Read-only, tenant-scoped.
    The audit log records each create, update and delete a person makes in HRMS, so it is the activity source."""
    from app.models.audit_log import AuditLog

    times: Dict[str, List[datetime]] = {}
    for user_id, ts in (db.query(AuditLog.user_id, AuditLog.timestamp)
                        .filter(AuditLog.tenant_id == tenant_id, AuditLog.user_id.isnot(None),
                                AuditLog.timestamp >= start, AuditLog.timestamp < end).all()):
        times.setdefault(user_id, []).append(ts)
    return {uid: {"active_minutes": round(active_minutes(ts), 1), "actions": len(ts),
                  "low_effort": is_low_effort(ts)} for uid, ts in times.items()}


def record_day(db, tenant_id: int, day) -> int:
    """Save one day's points and effort per recruiter (the learning loop's record). Re-running the same day updates
    its rows, so a day is never counted twice. Returns the number of recruiter rows written."""
    from datetime import date as _date, time as _time

    from app.models.daily_dashboard_snapshot import DailyDashboardSnapshot

    end = datetime.combine(day + timedelta(days=1), _time.min)
    windows = {
        "day": (datetime.combine(day, _time.min), end),
        "week": (datetime.combine(day - timedelta(days=6), _time.min), end),
        "month": (datetime.combine(day - timedelta(days=29), _time.min), end),
    }
    points = {label: recruiter_scores(db, tenant_id, start, stop) for label, (start, stop) in windows.items()}
    effort = effort_by_user(db, tenant_id, windows["day"][0], end)
    recruiters = set(effort) | {r for scores in points.values() for r in scores}
    for recruiter_id in recruiters:
        row = (db.query(DailyDashboardSnapshot)
               .filter_by(tenant_id=tenant_id, day=day, recruiter_id=recruiter_id).first())
        if row is None:
            row = DailyDashboardSnapshot(tenant_id=tenant_id, day=day, recruiter_id=recruiter_id)
            db.add(row)
        row.day_points = points["day"].get(recruiter_id, 0)
        row.week_points = points["week"].get(recruiter_id, 0)
        row.month_points = points["month"].get(recruiter_id, 0)
        row.active_minutes = effort.get(recruiter_id, {}).get("active_minutes", 0.0)
        row.actions = effort.get(recruiter_id, {}).get("actions", 0)
    db.commit()
    return len(recruiters)
