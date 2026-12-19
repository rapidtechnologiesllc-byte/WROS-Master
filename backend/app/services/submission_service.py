"""
HRMS-0711 -- Client Submission Pipeline, Phase 2 Domain 2.

Compliance gates (checkExperienceEligibility / checkMarketProfileRule /
checkEmploymentTypeRule) are HRMS-P601 / HRMS-P605 / HRMS-P606's *hard
block* only. Per this session's confirmed direction:

  - checkExperienceEligibility(): real 60-month gate against
    candidates.total_experience_months. HRMS-P601's Director+BU Head
    sequential override workflow is NOT built -- there is currently no
    way to submit an ineligible candidate, full stop. Flagged as
    follow-up work once EPIC-P6 lands and Director/BU Head roles exist
    in this codebase's RBAC.
  - checkMarketProfileRule(): real gate against the linked Employee's
    status (BENCH/ACTIVE/ALLOCATED), not a `candidates.status` field --
    this codebase doesn't have one, and the actual BENCH/ACTIVE/
    ALLOCATED states already live on Employee (HRMS-0101). A candidate
    with no linked Employee row at all (never converted, HRMS-0708) is
    blocked the same as one with a disallowed status.
  - checkEmploymentTypeRule(): real gate against candidates.employment_type and the
    candidate's country (app.services.employment_type_policy.submission_check): fails closed
    on UNKNOWN, on C2C/1099 and on an unknown country, per HRMS-P606 and CEO 2026-10-15.

All three gates run and their results are collected before raising, so a
recruiter sees every blocker at once, per HRMS-0711 BR-01. Every failed
gate is logged to SubmissionViolation. What's explicitly NOT built:
the 3-strike/5-strike compliance-review + account-suspension escalation
that's supposed to read that log (HRMS-P605/P606) and HRMS-0440's full
AI ranking (submission_rank here is caller-supplied, e.g. from the
existing ATSScore.overall_score -- not recomputed by this module).
"""
import logging
from datetime import datetime
from decimal import Decimal
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.user import Jobs
from app.models.employee import Employee
from app.models.submission import (
    ALLOWED_SUBMISSION_TRANSITIONS,
    Submission,
    SubmissionViolation,
)
from app.services.demand_service import record_placement, transition_demand_status

MIN_EXPERIENCE_MONTHS = 60  # HRMS-P601 -- 5 years, R-01

# HRMS-P605 -- only these Employee statuses may be submitted to a client. ACTIVE here is this
# codebase's equivalent of the doc's ACTIVE_EMPLOYEE; SPECIALITY_READY is the bench after Buddy
# graduation. ALLOCATED stays allowed: whether an allocation holds the employee is decided from
# their ACTIVE allocations (deployment_readiness_service.allocation_blockers: a Staff Aug
# allocation does not hold them from a Core job, CEO 2026-10-14), never from the status field.
MARKET_PROFILE_ALLOWED_EMPLOYEE_STATUSES = {"BENCH", "ACTIVE", "SPECIALITY_READY", "ALLOCATED"}

logger = logging.getLogger(__name__)

class SubmissionComplianceError(Exception):
    """Raised with every failed gate's blocker, not just the first."""

    def __init__(self, blockers: List[dict]):
        self.blockers = blockers
        super().__init__(f"Submission blocked: {[b['error'] for b in blockers]}")

class DemandNotOpenForSubmission(Exception):
    pass

class DuplicateSubmission(Exception):
    pass

class InvalidSubmissionTransition(Exception):
    pass

def check_experience_eligibility(candidate: Candidate) -> dict:
    months = candidate.total_experience_months
    if months is None:
        return {
            "is_eligible": False, "status": "INELIGIBLE",
            "error": "EXPERIENCE_INELIGIBLE",
            "message": ("The candidate's profile has no total experience yet: enter it in the profile's Experience "
                        "field so the 5-year rule can be checked."),
        }
    if months >= MIN_EXPERIENCE_MONTHS:
        return {"is_eligible": True, "status": "ELIGIBLE", "experience_months": months}
    deficit = MIN_EXPERIENCE_MONTHS - months
    return {
        "is_eligible": False, "status": "INELIGIBLE",
        "error": "EXPERIENCE_INELIGIBLE",
        "message": (
            f"Candidate has {months} months of experience. Minimum required is "
            f"{MIN_EXPERIENCE_MONTHS} months (5 years). Deficit: {deficit} months."
        ),
        "experience_months": months, "deficit_months": deficit,
    }

class ExperienceIneligible(ValueError):
    """The 5-year rule (CEO): checked before every interview, at the pipeline, at offer and at submission."""


def assert_experience_eligible(candidate: Candidate, step: str) -> None:
    result = check_experience_eligibility(candidate)
    if not result["is_eligible"]:
        raise ExperienceIneligible(f"Cannot {step}: {result['message']}")

def check_market_profile_rule(db: Session, candidate_id: str) -> dict:
    employee = db.query(Employee).filter(Employee.candidate_id == candidate_id).first()
    if employee is None:
        return {
            "allowed": False, "candidate_status": "NO_EMPLOYEE_RECORD",
            "error": "MARKET_PROFILE_SUBMISSION_BLOCKED",
            "message": "Candidate has not been converted to a BlitzenX employee yet.",
        }
    if employee.status not in MARKET_PROFILE_ALLOWED_EMPLOYEE_STATUSES:
        return {
            "allowed": False, "candidate_status": employee.status,
            "error": "MARKET_PROFILE_SUBMISSION_BLOCKED",
            "message": (
                f"Employee status is {employee.status}. Only BENCH, ACTIVE, SPECIALITY_READY or "
                f"ALLOCATED employees may be submitted to clients."
            ),
        }
    return {"allowed": True, "candidate_status": employee.status}

def check_employment_type_rule(candidate: Candidate) -> dict:
    """HRMS-P606 + CEO 2026-10-15: the candidate's country must accept their employment type
    (US: W2 full-time or W2 contract; India: full-time or contract; never C2C/1099; UNKNOWN or
    an unknown country fails closed). The mapping is configuration (employment_type_policy)."""
    from app.services.employment_type_policy import submission_check

    return submission_check(candidate)

def check_hiring_pipeline_rule(db: Session, candidate_id: str) -> dict:
    """CEO hiring order: a candidate reaches a client only from the bench -- interviews
    passed, offer accepted, onboarding complete, BGV cleared, employee created."""
    from app.services.hiring_pipeline_service import PipelineGateBlocked, assert_gate

    try:
        assert_gate(db, candidate_id, "BENCH")
    except PipelineGateBlocked as blocked:
        reasons = "; ".join(blocked.blockers) or f"at {blocked.stage}"
        return {"allowed": False, "error": "PIPELINE_INCOMPLETE", "stage": blocked.stage,
                "message": f"Candidate has not cleared hiring yet ({blocked.stage}): {reasons}."}
    from app.services.hiring_pipeline_service import bgv_status, get_or_create_pipeline

    pipeline = get_or_create_pipeline(db, candidate_id)
    if pipeline.grandfathered and bgv_status(db, candidate_id) not in ("PASSED", "WAIVED"):
        # CEO decision 2026-10-10: employees from before the pipeline need a BGV too
        return {"allowed": False, "error": "PIPELINE_INCOMPLETE", "stage": pipeline.stage,
                "message": "Background verification must pass (or be waived) before a client submission."}
    return {"allowed": True}

def _log_violation(
    db: Session, *, tenant_id: Optional[int], recruiter_user_id: Optional[str],
    candidate_id: str, violation_type: str, candidate_status_at_time: Optional[str],
    blocked_message: str,
) -> None:
    db.add(SubmissionViolation(
        tenant_id=tenant_id, recruiter_user_id=recruiter_user_id, candidate_id=candidate_id,
        violation_type=violation_type, candidate_status_at_time=candidate_status_at_time,
        blocked_message=blocked_message,
    ))

def check_job_experience(candidate: Candidate, demand: Jobs) -> dict:
    """The job's own minimum experience, on top of the company-wide 5-year floor."""
    required_years = demand.min_experience_years
    months = candidate.total_experience_months
    if required_years is None or months is None:  # no job minimum / the floor already fails closed
        return {"allowed": True}
    required_months = Decimal(required_years) * 12
    if months >= required_months:
        return {"allowed": True}
    return {
        "allowed": False, "error": "JOB_EXPERIENCE_SHORT", "violation_type": "JOB_EXPERIENCE_SHORT",
        "message": (f"The job needs {required_years} years of experience; the candidate has "
                    f"{months // 12} years {months % 12} months."),
    }


def client_submission_blockers(db: Session, candidate: Candidate, demand: Optional[Jobs] = None) -> List[dict]:
    """Every reason the candidate cannot be submitted to a client right now (HRMS-0711 BR-01: all
    of them, not the first). With a demand, the job's own gates too (its minimum experience, the
    job's Direct line, and which allocations hold the employee). The one rule set behind POST /submissions, readiness and the pickers.
    Blockers carrying violation_type are logged to SubmissionViolation on a blocked attempt."""
    blockers: List[dict] = []

    experience = check_experience_eligibility(candidate)
    if not experience["is_eligible"]:
        blockers.append({**experience, "violation_type": "EXPERIENCE_INELIGIBLE",
                         "candidate_status_at_time": str(candidate.total_experience_months)})

    market_profile = check_market_profile_rule(db, candidate.candidateID)
    if not market_profile["allowed"]:
        blockers.append({**market_profile, "violation_type": "NO_MARKET_PROFILE"})

    employment_type = check_employment_type_rule(candidate)
    if not employment_type["allowed"]:
        blockers.append({**employment_type, "violation_type": "C2C_NOT_ACCEPTED",
                         "candidate_status_at_time": employment_type["employment_type"]})

    employee = db.query(Employee).filter(Employee.candidate_id == candidate.candidateID).first()
    if employee is not None:
        from app.services.deployment_readiness_service import submission_blockers

        blockers.extend(submission_blockers(db, employee, demand))

    if demand is not None:
        job_experience = check_job_experience(candidate, demand)
        if not job_experience["allowed"]:
            blockers.append(job_experience)

    pipeline = check_hiring_pipeline_rule(db, candidate.candidateID)
    if not pipeline["allowed"]:
        blockers.append(pipeline)  # recorded in hiring_pipeline_events, not submission_violations
    return blockers


def create_submission(
    db: Session,
    *,
    tenant_id: Optional[int],
    demand: Jobs,
    candidate: Candidate,
    submitted_by_user_id: Optional[str] = None,
    submission_rank: Optional[int] = None,
    submitted_as_resume_url: Optional[str] = None,
    source: str = "INTERNAL",
    subvendor_id: Optional[str] = None,
) -> Submission:
    """
    Runs every client-submission gate (client_submission_blockers; BR-01 of HRMS-0711: all
    violations returned, not just the first), then the demand-status and duplicate checks.
    Raises SubmissionComplianceError / DemandNotOpenForSubmission / DuplicateSubmission on
    failure -- never partially inserts.
    """
    blockers = client_submission_blockers(db, candidate, demand)
    for blocker in blockers:
        if blocker.get("violation_type"):
            _log_violation(
                db, tenant_id=tenant_id, recruiter_user_id=submitted_by_user_id,
                candidate_id=candidate.candidateID, violation_type=blocker["violation_type"],
                candidate_status_at_time=blocker.get("candidate_status_at_time") or blocker.get("candidate_status"),
                blocked_message=blocker["message"],
            )
    if blockers:
        db.flush()
        raise SubmissionComplianceError(blockers)

    if demand.status not in ("OPEN", "IN_PROGRESS"):
        raise DemandNotOpenForSubmission(
            f"Cannot submit to demand in status '{demand.status}' -- must be OPEN or IN_PROGRESS."
        )
    if not demand.client_id:  # submissions.client_id is NOT NULL: a client submission needs a client
        raise DemandNotOpenForSubmission(
            f"Job {demand.id} has no client. Set the client on the job before submitting a candidate."
        )

    # BU Scoping: Check if candidate is already locked to a different BU
    if hasattr(candidate, 'submission_bu_id') and candidate.submission_bu_id:
        demand_bu = demand.business_unit_id if hasattr(demand, 'business_unit_id') else None
        if demand_bu and candidate.submission_bu_id != demand_bu:
            raise SubmissionComplianceError([{
                "error": "BU_LOCKED",
                "message": f"Candidate is already locked to Business Unit {candidate.submission_bu_id}. Cannot submit to different BU."
            }])

    existing = db.query(Submission).filter(
        Submission.tenant_id == tenant_id,
        Submission.demand_id == demand.id,
        Submission.candidate_id == candidate.candidateID,
    ).first()
    if existing:
        raise DuplicateSubmission(
            f"Candidate {candidate.candidateID} is already submitted to demand {demand.id}."
        )

    submission = Submission(
        tenant_id=tenant_id, demand_id=demand.id, client_id=demand.client_id,
        candidate_id=candidate.candidateID, submitted_by_user_id=submitted_by_user_id,
        submission_rank=submission_rank, submitted_as_resume_url=submitted_as_resume_url,
        source=source, subvendor_id=subvendor_id,
    )
    db.add(submission)
    db.flush()
    tag_interview_rounds(db, submission)

    # #813: a candidate submitted more than 90 days after upload is owned by the recruiter who submitted them
    from datetime import datetime as _dt
    from app.services.candidate_ownership_rules import is_submitted_late

    if is_submitted_late(candidate.first_hrms_entry_at, submission.submitted_at or _dt.utcnow()):
        candidate.candidate_owner_id = submitted_by_user_id
        candidate.owner_since = _dt.utcnow()

    # BU Scoping: Lock candidate to the job's business unit when submitted
    # Once submitted, no other BU can pursue this candidate
    if hasattr(demand, 'business_unit_id') and demand.business_unit_id:
        candidate.submission_bu_id = demand.business_unit_id
        db.merge(candidate)

    if demand.status == "OPEN":
        transition_demand_status(db, demand, "IN_PROGRESS", changed_by=submitted_by_user_id)

    return submission

def tag_interview_rounds(db: Session, submission: Submission) -> int:
    """Attach the candidate's rounds to the submission (CEO 2026-11-27): every round held without a job (the
    screening call and the hiring L1/L2 of a market candidate) and every round held for this job. Snapshots the
    round, its level and verdict and when it was held. Idempotent; returns how many rounds were attached."""
    from sqlalchemy import or_

    from app.models.submission import SubmissionInterviewRound
    from app.models.user import Interview, InterviewPanel
    from app.services.interview_verdict_service import verdict_for_panel

    already = {row[0] for row in db.query(SubmissionInterviewRound.panel_id).filter(
        SubmissionInterviewRound.submission_id == submission.id)}
    panels = db.query(InterviewPanel).filter(
        InterviewPanel.candidate_id == submission.candidate_id,
        or_(InterviewPanel.job_id.is_(None), InterviewPanel.job_id == submission.demand_id),
    ).order_by(InterviewPanel.created_at, InterviewPanel.id).all()
    added = 0
    for panel in panels:
        if panel.id in already:
            continue
        verdict = verdict_for_panel(db, panel)
        held = db.query(Interview.start_time).filter(Interview.panel_id == panel.id)             .order_by(Interview.start_time.desc().nullslast()).first()
        db.add(SubmissionInterviewRound(
            tenant_id=submission.tenant_id, submission_id=submission.id, panel_id=panel.id,
            round_name=panel.round_name, level=verdict.level if verdict else None,
            verdict=verdict.verdict if verdict else None, interviewed_at=held[0] if held else None,
            round_job_id=panel.job_id))
        added += 1
    if added:
        db.flush()
    return added


def submission_rounds(db: Session, submission_id: str) -> list:
    """The rounds sent with a submission, oldest first."""
    from app.models.submission import SubmissionInterviewRound

    return db.query(SubmissionInterviewRound).filter(SubmissionInterviewRound.submission_id == submission_id)         .order_by(SubmissionInterviewRound.interviewed_at.asc().nullslast(), SubmissionInterviewRound.id).all()


def update_client_response(
    db: Session,
    submission: Submission,
    new_status: str,
    *,
    client_feedback: Optional[str] = None,
) -> Submission:
    """
    HRMS-0711 step 3 -- PATCH /submissions/{id}/client-response. On
    PLACED, calls demand_service.record_placement() -- the one
    sanctioned increment path, never a bare positions_filled += 1 here.
    """
    from app.services import client_onboarding_service

    current = submission.status
    allowed = ALLOWED_SUBMISSION_TRANSITIONS.get(current, set())
    if new_status not in allowed:
        raise InvalidSubmissionTransition(
            f"Cannot transition submission from '{current}' to '{new_status}'. "
            f"Allowed from '{current}': {sorted(allowed) or 'none (terminal state)'}"
        )
    start_date = None
    if new_status == "PLACED":  # only once the client confirmed a start date
        try:
            start_date = client_onboarding_service.placement_start_date(db, submission)
        except client_onboarding_service.ClientOnboardingError as exc:
            raise InvalidSubmissionTransition(str(exc))

    submission.status = new_status
    submission.client_feedback = client_feedback
    submission.client_response_at = datetime.utcnow()
    db.add(submission)

    if new_status == "PLACED":
        demand = db.query(Jobs).filter(Jobs.id == submission.demand_id).first()
        # already allocated to this job: the placement was counted then
        if demand is not None and not _already_allocated(db, submission, demand):
            record_placement(db, demand)
            _allocate_placed_employee(db, submission, demand, start_date)
        db.flush()
        client_onboarding_service.mark_started(db, submission)
    elif new_status == "OFFER_EXTENDED":  # the client selected the candidate
        client_onboarding_service.start(db, submission)

    return submission


def _already_allocated(db: Session, submission: Submission, demand) -> bool:
    from app.models.employee_allocation import HOLDING_STATUSES, EmployeeAllocation

    employee = db.query(Employee).filter(Employee.candidate_id == submission.candidate_id).first()
    # an allocation awaiting margin approval is the placement too (it is not created twice)
    return employee is not None and db.query(EmployeeAllocation).filter(
        EmployeeAllocation.employee_id == employee.id, EmployeeAllocation.demand_id == demand.id,
        EmployeeAllocation.status.in_(HOLDING_STATUSES),
    ).first() is not None


def _allocate_placed_employee(db: Session, submission: Submission, demand, start_date=None) -> None:
    """A placement puts the employee on the job's client (and project): the
    ACTIVE allocation timesheets and invoices hang off. Idempotent per
    employee+job; a conflicting active allocation elsewhere is raised, not
    silently skipped, so the placement can't be recorded half-done."""
    from app.models.employee_allocation import HOLDING_STATUSES, EmployeeAllocation
    from app.models.project import Project
    from app.services.employee_allocation_service import allocate_employee_to_project

    from app.services.employee_allocation_service import AllocationNeedsClient

    employee = db.query(Employee).filter(Employee.candidate_id == submission.candidate_id).first()
    if employee is None:
        raise AllocationNeedsClient(f"Candidate {submission.candidate_id} has no employee record; "
                                    "only a bench employee can be placed.")
    if not demand.client_id:
        raise AllocationNeedsClient(f"Job {demand.id} has no client. Set the client on the job before placing.")
    already = db.query(EmployeeAllocation).filter(
        EmployeeAllocation.employee_id == employee.id, EmployeeAllocation.demand_id == demand.id,
        EmployeeAllocation.status.in_(HOLDING_STATUSES),
    ).first()
    if already:
        return
    project = db.query(Project).filter(Project.id == demand.project_id).first() if demand.project_id else None
    allocate_employee_to_project(
        db, tenant_id=submission.tenant_id, employee=employee, demand=demand,
        start_date=start_date or demand.required_start_date, project=project, role=demand.job_title,
    )
