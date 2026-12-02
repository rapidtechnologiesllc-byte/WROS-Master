"""Recruitment vs Workforce, delivery PR 3: the one-time split migration (design 4-5). A client role with hiring on it
gets a linked requisition and its hiring rows move there; delivery rows stay; a dry run changes nothing; the
ledger reverses a real run exactly."""
import pytest
from sqlalchemy import text

from app.models.job_kind import REQUISITION, JobKind
from app.models.requisition_links import RequisitionDemand
from app.models.user import InterviewPanel
from app.services import requisition_migration as migration
from tests import factories as f
from tests.scope_fixtures import two_bu_world


@pytest.fixture()
def world(db):
    w = two_bu_world(db)
    w.candidate = f.candidate(db, job_id=w.job_a.jobID)
    w.panel = InterviewPanel(candidate_id=w.candidate.candidateID, job_id=w.job_a.jobID, round_name="L1 Interview")
    db.add(w.panel)
    db.commit()
    return w


def test_refused_while_flash_and_thunder_run(db, world):
    with pytest.raises(migration.MigrationRefused):
        migration.run(db, dry_run=True, flash_thunder_paused=False)


def test_a_dry_run_reports_and_changes_nothing(db, world):
    report = migration.run(db, dry_run=True, flash_thunder_paused=True)
    assert [s["demand_id"] for s in report["split"]] == [world.job_a.jobID]
    assert report["moved"].get("interview_panels") == 1 and report["moved"].get("candidates") == 1
    db.expire_all()
    assert db.get(InterviewPanel, world.panel.id).job_id == world.job_a.jobID
    assert not db.query(RequisitionDemand).filter(RequisitionDemand.demand_job_id == world.job_a.jobID).count()


def test_a_real_run_moves_hiring_and_reverses_exactly(db, world):
    report = migration.run(db, dry_run=False, flash_thunder_paused=True)
    requisition_id = report["split"][0]["requisition_id"]
    db.expire_all()
    assert db.get(JobKind, requisition_id).kind == REQUISITION
    assert db.get(InterviewPanel, world.panel.id).job_id == requisition_id
    link = db.query(RequisitionDemand).filter(RequisitionDemand.demand_job_id == world.job_a.jobID).one()
    assert link.requisition_job_id == requisition_id
    assert world.job_b.jobID not in [s["demand_id"] for s in report["split"]]  # no hiring on it: untouched

    undone = migration.reverse(db, report["run_id"])
    db.expire_all()
    assert undone == report["moves"]
    assert db.get(InterviewPanel, world.panel.id).job_id == world.job_a.jobID
    assert db.execute(text('SELECT count(*) FROM app_schema.jobs WHERE "jobID" = :j'), {"j": requisition_id}).scalar() == 0
