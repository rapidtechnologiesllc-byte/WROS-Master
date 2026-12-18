"""Daily dashboard (#728): stuck-candidate, HR-pending and effort queries against the test database."""
from datetime import datetime, timedelta

from app.models.audit_log import AuditLog
from app.models.hiring_pipeline import HiringPipeline
from app.services import recruiter_dashboard_service as dash
from tests import factories


def test_candidates_past_their_stage_sla_are_listed_with_their_owner(db):
    now = datetime(2026, 12, 17, 9, 0)
    owner = factories.user(db)
    job = factories.job(db, jobStatus="active", recuriterID=owner.UserID)
    late = factories.candidate(db, assigned_recruiter_id=owner.UserID)
    on_time = factories.candidate(db, assigned_recruiter_id=owner.UserID)
    db.add_all([
        HiringPipeline(tenant_id=1, candidate_id=late.candidateID, job_id=job.jobID, stage="SCREEN",
                       stage_entered_at=now - timedelta(days=5)),
        HiringPipeline(tenant_id=1, candidate_id=on_time.candidateID, job_id=job.jobID, stage="SCREEN",
                       stage_entered_at=now - timedelta(days=1)),
    ])
    db.commit()

    rows = dash.stuck_candidates(db, 1, now)

    ids = [r["candidate_id"] for r in rows]
    assert late.candidateID in ids and on_time.candidateID not in ids
    assert rows[0]["owner_user_id"] == owner.UserID and rows[0]["sla_days"] == dash.STAGE_SLA_DAYS["SCREEN"]


def test_candidates_waiting_on_hr_are_listed_with_their_age(db):
    now = datetime(2026, 12, 17, 9, 0)
    job = factories.job(db, jobStatus="active")
    person = factories.candidate(db)
    db.add(HiringPipeline(tenant_id=1, candidate_id=person.candidateID, job_id=job.jobID, stage="ONBOARDING",
                          stage_entered_at=now - timedelta(days=3)))
    db.commit()

    rows = [r for r in dash.hr_pending(db, 1, now) if r["candidate_id"] == person.candidateID]

    assert len(rows) == 1 and rows[0]["stage"] == "ONBOARDING" and rows[0]["days_in_stage"] == 3.0


def test_effort_counts_active_minutes_from_the_audit_log_per_user(db):
    owner = factories.user(db)
    start = datetime(2026, 12, 17, 0, 0)
    base = datetime(2026, 12, 17, 9, 0)
    for minutes in (0, 10, 20):  # one session of 20 minutes
        db.add(AuditLog(tenant_id=1, entity_type="candidate", entity_id="x", action="update", user_id=owner.UserID,
                        timestamp=base + timedelta(minutes=minutes)))
    db.commit()

    effort = dash.effort_by_user(db, 1, start, start + timedelta(days=1))

    assert effort[owner.UserID]["actions"] == 3
    assert effort[owner.UserID]["active_minutes"] == 20.0
    assert effort[owner.UserID]["low_effort"] is True
