"""Daily dashboard (#728): idle-role help list against the test database."""
from datetime import datetime, timedelta

from app.models.hiring_pipeline import HiringPipeline
from app.services import recruiter_dashboard_service as dash
from tests import factories


def test_open_roles_with_no_movement_in_seven_days_are_listed(db):
    now = datetime(2026, 12, 17, 9, 0)
    owner = factories.user(db)
    idle = factories.job(db, jobTitle="Idle Role", jobStatus="active", recuriterID=owner.UserID)
    moving = factories.job(db, jobTitle="Moving Role", jobStatus="active", recuriterID=owner.UserID)
    closed = factories.job(db, jobTitle="Closed Role", jobStatus="Closed", recuriterID=owner.UserID)
    candidate = factories.candidate(db)
    db.add(HiringPipeline(tenant_id=1, candidate_id=candidate.candidateID, job_id=moving.jobID,
                          stage="SCREEN", stage_entered_at=now - timedelta(days=2)))
    db.commit()

    result = {r["job_id"]: r for r in dash.idle_roles(db, 1, now)}

    assert idle.jobID in result and result[idle.jobID]["last_movement"] is None
    assert result[idle.jobID]["owner_user_id"] == owner.UserID
    assert moving.jobID not in result  # moved two days ago
    assert closed.jobID not in result  # not open
