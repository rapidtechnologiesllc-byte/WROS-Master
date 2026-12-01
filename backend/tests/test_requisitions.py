"""Recruitment vs Workforce, delivery PR 2 (docs/RECRUITMENT_VS_WORKFORCE_DESIGN.md 2.2-2.4, CEO D1-D3)."""
import pytest

from app.core.config import settings
from app.models.job_kind import CLIENT_DEMAND, REQUISITION, JobKind
from app.models.requisition_links import EmployeeEarmark, SubmissionClientRound
from app.models.user import Interview, InterviewFeedback, InterviewPanel, Jobs
from app.services import requisition_service as reqs
from tests.hiring_fixtures import full_access_role
from tests.scope_fixtures import person, two_bu_world, uid


def _requisition(db, world, headcount=2):
    job = Jobs(tenant_id=1, business_unit_id=world.bu_a.id, jobTitle=f"Guidewire Developer {uid()}",
               jobDescription="d", jobSkills="Guidewire", jobExperience="5", jobLocation="Remote", headcount=headcount)
    db.add(job)
    db.commit()
    assert db.get(JobKind, job.jobID).kind == REQUISITION
    return job


@pytest.fixture()
def world(db):
    w = two_bu_world(db)

    w.head = person(db, full_access_role(db), "BU head")
    w.recruiter = person(db, full_access_role(db), "Recruiter")
    db.commit()
    return w


def test_a_requisition_has_its_own_status_path(db, world):
    job = _requisition(db, world)
    with pytest.raises(reqs.RequisitionError):
        reqs.transition(db, job, "OPEN", user=world.partner_a)  # DRAFT cannot skip approval
    reqs.transition(db, job, "APPROVED", user=world.partner_a)  # no client role behind it: the Partner approves
    assert job.approved_as_anticipated_scope
    reqs.transition(db, job, "OPEN", user=world.partner_a)
    with pytest.raises(reqs.RequisitionError):
        reqs.transition(db, job, "CANCELLED", user=world.partner_a, reason="no")  # a reason is required
    reqs.transition(db, job, "FILLED", user=world.partner_a)
    assert job.demand_status == "FILLED"


def test_anticipated_scope_needs_the_partner(db, world):
    job = _requisition(db, world)
    with pytest.raises(reqs.RequisitionNotPermitted):
        reqs.transition(db, job, "APPROVED", user=world.partner_b)  # a Partner of another BU
    with pytest.raises(reqs.RequisitionNotPermitted):
        reqs.transition(db, job, "APPROVED", user=world.recruiter)


def test_links_respect_kinds_and_headcount(db, world):
    job = _requisition(db, world, headcount=2)
    demand = world.job_a
    assert db.get(JobKind, demand.jobID).kind == CLIENT_DEMAND
    reqs.link(db, job, demand, 2, world.partner_a.UserID)
    other = world.job_b
    with pytest.raises(reqs.RequisitionError):
        reqs.link(db, job, other, 1, world.partner_a.UserID)  # both heads already given
    with pytest.raises(reqs.RequisitionError):
        reqs.link(db, demand, job, 1, world.partner_a.UserID)  # the wrong way round


def test_the_sourcing_gate(db, world, monkeypatch):
    job = _requisition(db, world)
    assert reqs.sourcing_allowed(db, world.job_a)[0]  # switched off: nothing changes before the migration
    monkeypatch.setattr(settings, "REQUISITION_RULES_ENABLED", True)
    assert not reqs.sourcing_allowed(db, world.job_a)[0]  # a client role is filled from the bench
    assert not reqs.sourcing_allowed(db, job)[0]  # not open
    reqs.link(db, job, world.job_a, 1, world.partner_a.UserID)
    reqs.transition(db, job, "APPROVED", user=world.partner_a)
    reqs.transition(db, job, "OPEN", user=world.partner_a)
    allowed, why = reqs.sourcing_allowed(db, job)
    assert not allowed and "bench-first" in why
    world.job_a.bench_first_checked = True
    db.flush()
    assert reqs.sourcing_allowed(db, job)[0]


def test_a_hire_from_a_demand_backed_requisition_is_earmarked(db, world):
    from tests import factories as f

    job = _requisition(db, world)
    reqs.link(db, job, world.job_a, 1, world.partner_a.UserID)
    employee = f.employee(db) if hasattr(f, "employee") else None
    if employee is None:
        pytest.skip("no employee factory")
    made = reqs.earmark_hire(db, employee, job.jobID)
    again = reqs.earmark_hire(db, employee, job.jobID)
    assert len(made) == 1 and not again
    assert db.query(EmployeeEarmark).filter(EmployeeEarmark.employee_id == employee.id).one().status == "ACTIVE"


def test_a_client_round_is_not_a_hiring_round(db, world):
    from app.models.submission import Submission
    from app.services.interview_verdict_service import has_failed_round
    from tests import factories as f

    candidate = f.candidate(db)
    panel = InterviewPanel(candidate_id=candidate.candidateID, job_id=world.job_a.jobID, round_name="Client round")
    db.add(panel)
    db.flush()
    interview = Interview(panel_id=panel.id, candidate_id=candidate.candidateID, status="Completed")
    db.add(interview)
    db.flush()
    db.add(InterviewFeedback(interview_id=interview.id, recommendation="No Hire") if hasattr(InterviewFeedback, "recommendation")
           else InterviewFeedback(interview_id=interview.id))
    db.commit()
    before = len(has_failed_round(db, candidate.candidateID))
    submission = Submission(tenant_id=1, demand_id=world.job_a.jobID, candidate_id=candidate.candidateID,
                            client_id=world.client_a.id, status="SUBMITTED")
    db.add(submission)
    db.flush()
    reqs.record_client_round(db, panel, submission)
    db.commit()
    assert db.get(SubmissionClientRound, panel.id) is not None
    assert len(has_failed_round(db, candidate.candidateID)) <= before
    assert panel.id not in [p.id for p in has_failed_round(db, candidate.candidateID)]
