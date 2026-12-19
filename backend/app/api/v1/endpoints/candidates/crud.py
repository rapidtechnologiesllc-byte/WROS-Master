from datetime import datetime
import uuid
from typing import Optional
import re

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.logging import logger
from app.services.message_queue_service import MessageQueueService
from app.services.guidewire_candidate_service import is_guidewire_candidate
from app.core.bu_scope import (
    apply_bu_scope_to_candidate_query,
    ensure_candidate_visible,
    get_candidate_by_id_with_bu_scope,
)

# ============================================
# Constants for candidate pipeline
# ============================================
CANDIDATE_STATUS_APPLIED = "Applied"
CANDIDATE_STATUS_ACTIVE = "Active"
CANDIDATE_STATUS_EMPLOYEE = "EMPLOYEE"
CANDIDATE_STATUS_OFFER = "OFFER"
CANDIDATE_PIPELINE_STATUS_EMPLOYEE = "EMPLOYEE"
CANDIDATE_PIPELINE_STATUS_OFFER = "OFFER"
from app.models.candidate import (
    Candidate,
    CandidateInfoForm,
    CandidateEducationForm,
    CandidateExperienceForm,
    CandidateAadharForm,
    CandidatePanForm,
    CandidateStatus,
)
from app.models.user import Users, Jobs, Interview, CandidateAssignment, InterviewPanel, PanelMember, InterviewFeedback
from app.models.document import CandidateDocument
from app.models.checklist import CandidateChecklist, CandidateChecklistItem
from app.models.candidate_history import CandidateHistory
from app.models.candidate_profile_extras import CandidateCertification, CandidateLicense, CandidateProfileSkill
from app.models.candidate_ai import CandidateConversation, CandidateAIAssignment, ConversationEvent
from app.models.offer_letter import OfferLetter
from app.models.internal_note import InternalNote
from app.models.ats import ATSScore
from app.models.hr_assignment import HRAssignment
from app.models.candidate_ownership import CandidateOwnership

from app.core.dependencies import get_current_user, require_role_template_permission

from app.schemas.candidate import ( CandidateMergeRequest, HrEducationItem, HrExperienceItem, HrSkillItem, HrCertificationItem, HrLicenseItem, CandidateCompleteResponse,
CandidateEducationResponse, CandidateExperienceResponse,
CandidateInfoResponse, CandidatePanResponse,
CandidateAadharResponse, DeleteResponse,
CandidateUpdateRequest)


from app.services.candidate_service import experience_years

router = APIRouter(prefix="/candidates", tags=["candidates"])

# ============================================
# Validation Helpers
# ============================================

def _is_valid_email(email: str) -> bool:
    """Validate email format."""
    if not email or not isinstance(email, str):
        return False
    pattern = r'^[^\s@]+@[^\s@]+\.[^\s@]+$'
    return bool(re.match(pattern, email.strip()))

def _is_valid_phone(phone: str) -> bool:
    """Validate phone format (basic: digits, spaces, dashes, +, parentheses)."""
    if not phone or not isinstance(phone, str):
        return False
    pattern = r'^[\d\s\-\+\(\)]{7,}$'  # At least 7 characters of phone number format
    return bool(re.match(pattern, phone.strip()))

def _serialize_skills(skills) -> Optional[str]:
    """Convert skills list to comma-separated string with error handling."""
    if not skills:
        return None
    try:
        if isinstance(skills, list):
            return ", ".join(filter(None, [str(s).strip() for s in skills])) or None
        if isinstance(skills, str):
            return skills.strip() or None
        return None
    except Exception as e:
        logger.warning(f"Failed to serialize skills: {e}")
        return None

def _employment_type_label(candidate) -> Optional[str]:
    from app.services.employment_type_policy import label

    employment_type = getattr(candidate, 'employment_type', None)
    return label(employment_type, getattr(candidate, 'country', None)) if employment_type else None


def _build_candidate_response(
    candidate,
    candidate_status=None,
    personal_info=None,
    education_records=None,
    experience_records=None,
    aadhar_form=None,
    pan_form=None,
    is_guidewire=False,
    serialize_skills=True
):
    """Helper function to build CandidateCompleteResponse (DRY pattern)."""
    name_parts = [
        candidate.candidateFirstName or "",
        candidate.candidateMiddleName or "",
        candidate.candidateLastName or ""
    ]
    candidate_name = " ".join(filter(None, name_parts)).strip() or "N/A"

    # Safely serialize skills
    skills_str = _serialize_skills(candidate.candidateSkills) if serialize_skills else candidate.candidateSkills

    # #813: the owner is the effective owner now (uploader, recruiter, or the organization); the recruiter is
    # who submitted the candidate to a job
    from sqlalchemy.orm import object_session
    from app.models.user import Users
    from app.services.candidate_ownership_rules import effective_owner_id, latest_submission, recruiter_id

    _db = object_session(candidate)
    _latest = latest_submission(_db, candidate.candidateID) if _db is not None else None
    _owner_id = effective_owner_id(candidate, _latest)
    _recruiter = recruiter_id(_latest)
    _owner = _db.query(Users).filter(Users.UserID == _owner_id).first() if (_db is not None and _owner_id) else None
    _rec = _db.query(Users).filter(Users.UserID == _recruiter).first() if (_db is not None and _recruiter) else None

    return CandidateCompleteResponse(
        candidate_id=candidate.candidateID,
        merged_into_id=candidate.merged_into_id,
        candidate_name=candidate_name,
        candidate_first_name=candidate.candidateFirstName,
        candidate_middle_name=candidate.candidateMiddleName,
        candidate_last_name=candidate.candidateLastName,
        candidate_email=candidate.candidateEmail,
        candidate_secondary_email=candidate.candidateSecondaryEmail,
        candidate_secondary_mobile=candidate.candidateSecondaryMobile,
        linkedin_url=candidate.linkedin_url,
        candidate_mobile=candidate.candidateMobile,
        candidate_role=getattr(candidate, 'candidateRole', None),
        candidate_job_title=candidate.candidateJobTitle,
        candidate_is_verified=getattr(candidate, 'candidateIsVerified', False),
        candidate_created_at=getattr(candidate, 'candidateCreatedAt', None),
        candidate_gender=getattr(candidate, 'candidateGender', None),
        candidate_date_of_birth=getattr(candidate, 'candidateDateOfBirth', None),
        candidate_source=getattr(candidate, 'candidateSource', None),
        candidate_experience=candidate.candidateExperience,
        candidate_skills=skills_str,
        candidate_joining_date=getattr(candidate, 'candidateJoiningDate', None),
        candidate_notice_period=getattr(candidate, 'candidate_notice_period', None),
        candidate_current_location=candidate.candidateCurrentLocation,
        candidate_country=getattr(candidate, 'country', None),
        employment_type=getattr(candidate, 'employment_type', None),
        employment_type_label=_employment_type_label(candidate),
        candidate_current_salary=getattr(candidate, 'candidateCurrentSalary', None),
        candidate_current_salary_type=getattr(candidate, 'candidateCurrentSalaryType', None),
        candidate_expected_salary=getattr(candidate, 'candidateExpectedSalary', None),
        candidate_expected_salary_type=getattr(candidate, 'candidateExpectedSalaryType', None),
        candidate_employee_type=getattr(candidate, 'candidateEmployeeType', None),
        is_guidewire_candidate=is_guidewire,
        job_id=getattr(candidate, 'job_id', None),
        # Recruiter & Business Unit Assignment
        assigned_recruiter_id=getattr(candidate, 'assigned_recruiter_id', None),
        assigned_recruiter_name=(
            (candidate.assigned_recruiter.UserName or candidate.assigned_recruiter.UserEmail)
            if getattr(candidate, 'assigned_recruiter', None) else None
        ),
        candidate_owner_id=_owner_id,
        candidate_owner_name=((_owner.UserName or _owner.UserEmail) if _owner else None),
        candidate_owner_is_org=_owner_id is None,
        candidate_recruiter_id=_recruiter,
        candidate_recruiter_name=((_rec.UserName or _rec.UserEmail) if _rec else None),
        submission_bu_id=getattr(candidate, 'submission_bu_id', None),
        submission_bu_name=(
            candidate.submission_bu.name if getattr(candidate, 'submission_bu', None) else None
        ),
        associated_bu_id=getattr(candidate, 'associated_bu_id', None),
        associated_bu_name=(
            candidate.associated_bu.name if getattr(candidate, 'associated_bu', None) else None
        ),
        personal_info=CandidateInfoResponse(
            position=personal_info.position if personal_info else None,
            department=personal_info.department if personal_info else None,
            dob=personal_info.dob if personal_info else None,
            gender=personal_info.gender if personal_info else None,
            marital_status=getattr(personal_info, 'marital_status', None) if personal_info else None,
            nationality=getattr(personal_info, 'nationality', None) if personal_info else None,
            current_address=getattr(personal_info, 'current_address', None) if personal_info else None,
            permanent_address=getattr(personal_info, 'permanent_address', None) if personal_info else None,
            submitted_at=personal_info.submittedAt if personal_info else None,
        ) if personal_info else None,
        education=[
            CandidateEducationResponse(
                formID=edu.formID,
                education_institute=edu.education_institute,
                degree=edu.degree,
                field_of_study=edu.field_of_study,
                starting_year=edu.starting_year,
                year_of_passing=edu.year_of_passing,
                percentage=edu.percentage,
                education_level=edu.education_level,
                document_is_submitted=edu.document_is_submitted,
                document_id=edu.document_id
            ) for edu in (education_records or [])
        ],
        experience=[
            CandidateExperienceResponse(
                formID=exp.formID,
                company_name=exp.company_name,
                job_title=exp.job_title,
                start_date=exp.start_date,
                end_date=exp.end_date,
                year_of_experience=exp.year_of_experience,
                responsibilities=exp.responsibilities,
                document_is_submitted=exp.document_is_submitted,
                document_id=exp.document_id
            ) for exp in (experience_records or [])
        ],
        aadhar=CandidateAadharResponse(
            formID=aadhar_form.formID if aadhar_form else None,
            aadhar=aadhar_form.aadhar if aadhar_form else None,
            name_in_aadhar=aadhar_form.name_in_aadhar if aadhar_form else None,
            enrollment_number=getattr(aadhar_form, 'enrollment_number', None) if aadhar_form else None,
            aadhar_is_submitted=aadhar_form.aadhar_is_submitted if aadhar_form else None,
            is_verified=aadhar_form.is_verified if aadhar_form else None,
            document_id=aadhar_form.document_id if aadhar_form else None
        ) if aadhar_form else None,
        pan=CandidatePanResponse(
            formID=pan_form.formID if pan_form else None,
            pan=pan_form.pan if pan_form else None,
            name_in_pan=pan_form.name_in_pan if pan_form else None,
            father_name_in_pan=getattr(pan_form, 'father_name_in_pan', None) if pan_form else None,
            pan_is_submitted=pan_form.pan_is_submitted if pan_form else None,
            is_verified=pan_form.is_verified if pan_form else None,
            document_id=pan_form.document_id if pan_form else None
        ) if pan_form else None,
        status=candidate_status.status if candidate_status else None,
        pipline_status=candidate_status.piplineStatus if candidate_status else None
    )

@router.get(
    "/certification-options",
    dependencies=[Depends(require_role_template_permission("candidates", "can_view"))],
)
def certification_options(q: str = "", db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Type-ahead for a candidate's certification name: catalogue entries whose words start with what was typed,
    with how many candidates and employees hold each (#667)."""
    from app.services.certification_catalog import search

    return {"options": search(db, user.tenant_id, q)}


@router.get(
    "/license-options",
    dependencies=[Depends(require_role_template_permission("candidates", "can_view"))],
)
def license_options():
    """The Licenses & designations form's choices, from the backend's own lists (#668)."""
    from app.models.candidate_profile_extras import LICENSE_KINDS, LICENSE_STATUSES

    label = lambda value: value.replace("_", " ").capitalize()  # noqa: E731
    return {"kinds": [{"value": k, "label": label(k)} for k in LICENSE_KINDS],
            "statuses": [{"value": v, "label": label(v)} for v in LICENSE_STATUSES]}


@router.get(
    "/employment-types",
    dependencies=[Depends(require_role_template_permission("candidates", "can_view"))],
)
def get_employment_types():
    """The employment-type picker: every type, labelled per country, accepted ones first
    (app.services.employment_type_policy; configuration, CEO 2026-10-15)."""
    from app.services.employment_type_policy import describe

    return describe()


@router.get(
    "/all",
    response_model=dict,
    dependencies=[Depends(require_role_template_permission("candidates", "can_view"))]
)
def get_all_candidates(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """The caller's tenant's candidates with dashboard-ready fields, narrowed by business unit:
    org-level role templates see all; everyone else the Org Pool plus their own BUs'
    candidates (CEO 2026-10-12, app.core.bu_scope)."""
    from app.services.candidate_list_service import list_row

    try:
        candidates = apply_bu_scope_to_candidate_query(
            db, db.query(Candidate).filter(Candidate.tenant_id == user.tenant_id), user,
        ).all()
        # Every candidate's status in one query (was one query per candidate); the first row
        # per candidate, as .first() returned
        statuses = {}
        ids = [c.candidateID for c in candidates]
        for start in range(0, len(ids), 1000):
            for row in db.query(CandidateStatus).filter(CandidateStatus.candidateID.in_(ids[start:start + 1000])) \
                    .order_by(CandidateStatus.id):
                statuses.setdefault(row.candidateID, row)
        candidates_data = [list_row(c, getattr(statuses.get(c.candidateID), "status", None),
                                    getattr(statuses.get(c.candidateID), "piplineStatus", None)) for c in candidates]
        return {
            'total_candidates': len(candidates_data),
            'candidates': candidates_data
        }
    except Exception as e:
        logger.error(f"Error in get_all_candidates: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")


@router.get(
    "/page",
    response_model=dict,
    dependencies=[Depends(require_role_template_permission("candidates", "can_view"))],
    summary="One page of the candidate list, newest first, searched on the server (#650)",
)
def get_candidate_page(page: int = 1, page_size: int = 50, q: str = "", archived: bool = False, stage: str = "",
                       db: Session = Depends(get_db), user=Depends(get_current_user)):
    from app.services.candidate_list_service import candidate_page

    try:
        stages = [s.strip().upper() for s in stage.split(",") if s.strip()]
        return candidate_page(db, user, page=page, page_size=page_size, q=q, archived=archived, stages=stages or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get(
    "/summary",
    response_model=dict,
    dependencies=[Depends(require_role_template_permission("candidates", "can_view"))],
    summary="Candidate counts for the dashboards: total, archived, in the pipeline (#650)",
)
def get_candidate_summary(db: Session = Depends(get_db), user=Depends(get_current_user)):
    from app.services.candidate_list_service import candidate_summary

    return candidate_summary(db, user)


@router.get(
    "/{candidate_id}/possible-duplicates",
    dependencies=[Depends(require_role_template_permission("candidates", "can_edit"))],
)
def possible_duplicates(candidate_id: str, q: Optional[str] = None, db: Session = Depends(get_db),
                        user = Depends(get_current_user)):
    """Likely the same person: same phone, LinkedIn or email name, or the name or email searched for."""
    from app.services.candidate_merge_service import possible_duplicates as find

    candidate = get_candidate_by_id_with_bu_scope(db, candidate_id, user)
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found.")
    return find(db, candidate, q)


@router.post(
    "/{candidate_id}/merge",
    dependencies=[Depends(require_role_template_permission("candidates", "can_edit"))],
)
def merge_candidate(candidate_id: str, body: CandidateMergeRequest, db: Session = Depends(get_db),
                    user = Depends(get_current_user)):
    """Merge this record into another: everything moves there and this one is removed; its link leads there."""
    from app.services.candidate_merge_service import CandidateMergeError, kept_record_for_id, merge_candidates

    source = get_candidate_by_id_with_bu_scope(db, candidate_id, user)
    target = get_candidate_by_id_with_bu_scope(db, body.into_candidate_id, user)
    for missing in ([] if source else [candidate_id]) + ([] if target else [body.into_candidate_id]):
        kept = kept_record_for_id(db, missing)
        if kept is not None:
            raise HTTPException(status_code=400, detail=f"{missing} was already merged into {kept}: open that record.")
    if not source or not target:
        raise HTTPException(status_code=404, detail="Candidate not found.")
    try:
        return merge_candidates(db, source, target, merged_by=user.UserID, merged_by_name=user.UserName or user.UserEmail)
    except CandidateMergeError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))


@router.get(
    "/{candidate_id}",
    response_model=CandidateCompleteResponse,
    dependencies=[Depends(require_role_template_permission("candidates", "can_view"))],
)
def get_candidate_by_id(
    candidate_id: str,
    db: Session = Depends(get_db),
    user = Depends(get_current_user)
):
    """
    Get full details of a single candidate by candidate ID.

    Returns all profile data including personal info form, education,
    experience, Aadhar, and PAN records.

    BU scoping only applies AFTER a candidate is submitted to a job
    (gains a CandidateOwnership record). Newly created candidates are
    in the Org Pool by default and visible to all HR users. A
    bu_restricted role (HR Manager) can only reach BU-owned candidates
    AFTER they've been submitted to a job in that BU.

    Raises:
        HTTPException 404: If no candidate with the given ID exists, or
        the candidate has been submitted to a job outside the caller's
        Business Unit and the caller is bu_restricted.
    """
    # Safely fetch candidate with proper BU scoping logic:
    # - Org Pool (no job submission yet): visible to all HR users
    # - Job-submitted: respect BU ownership if user is bu_restricted
    candidate = get_candidate_by_id_with_bu_scope(db, candidate_id, user)
    if not candidate:
        from app.services.candidate_merge_service import kept_record_for_id

        kept_id = kept_record_for_id(db, candidate_id)
        if kept_id is not None:  # a merged-away record's old link opens the record it was merged into
            kept = get_candidate_by_id(kept_id, db, user)
            return kept.model_copy(update={"merged_into_id": kept_id})
        raise HTTPException(
            status_code=404,
            detail=f"Candidate with ID '{candidate_id}' not found"
        )

    # Construct display name
    personal_info = db.query(CandidateInfoForm).filter(
        CandidateInfoForm.candidateID == candidate_id
    ).first()

    education_records = db.query(CandidateEducationForm).filter(
        CandidateEducationForm.candidateID == candidate_id
    ).all()

    experience_records = db.query(CandidateExperienceForm).filter(
        CandidateExperienceForm.candidateID == candidate_id
    ).all()

    aadhar_form = db.query(CandidateAadharForm).filter(
        CandidateAadharForm.candidateID == candidate_id
    ).first()

    pan_form = db.query(CandidatePanForm).filter(
        CandidatePanForm.candidateID == candidate_id
    ).first()

    # Get candidate status
    candidate_status = db.query(CandidateStatus).filter(
        CandidateStatus.candidateID == candidate_id
    ).first()

    # TIER 2 FIX: Use helper function to eliminate code duplication
    is_guidewire = is_guidewire_candidate(db, candidate)

    response = _build_candidate_response(
        candidate,
        candidate_status=candidate_status,
        personal_info=personal_info,
        education_records=education_records,
        experience_records=experience_records,
        aadhar_form=aadhar_form,
        pan_form=pan_form,
        is_guidewire=is_guidewire,
        serialize_skills=True
    )
    response.profile_skills = [
        {"name": s.name, "years_of_experience": s.years_of_experience,
         "last_used_date": s.last_used_date.isoformat() if s.last_used_date else None, "is_primary": s.is_primary}
        for s in db.query(CandidateProfileSkill).filter(CandidateProfileSkill.candidate_id == candidate_id)
        .order_by(CandidateProfileSkill.id).all()
    ] or [
        # Skills saved only as the comma list (imports, forwarded resumes): shown until a recruiter
        # saves the Skills section, which then marks the primary skill
        {"name": name, "years_of_experience": None, "last_used_date": None, "is_primary": False}
        for name in dict.fromkeys(s.strip() for s in (candidate.candidateSkills or "").split(",") if s.strip())
    ]
    response.certifications = [
        {"name": c.name, "organization": c.organization,
         "issue_date": c.issue_date.isoformat() if c.issue_date else None,
         "expiry_date": c.expiry_date.isoformat() if c.expiry_date else None, "credential_id": c.credential_id,
         "certification_id": c.certification_id}
        for c in db.query(CandidateCertification).filter(CandidateCertification.candidate_id == candidate_id)
        .order_by(CandidateCertification.id).all()
    ]
    response.licenses = [
        {"kind": x.kind, "name": x.name, "issuer": x.issuer, "regions": x.regions, "status": x.status,
         "license_number": x.license_number, "issue_date": x.issue_date.isoformat() if x.issue_date else None,
         "expiry_date": x.expiry_date.isoformat() if x.expiry_date else None}
        for x in db.query(CandidateLicense).filter(CandidateLicense.candidate_id == candidate_id)
        .order_by(CandidateLicense.id).all()
    ]
    return response


def _record_profile_edit(db: Session, candidate_id: str, user, note: str):
    db.add(CandidateHistory(
        candidateID=candidate_id,
        event_type="Candidate Edited",
        note=note,
        performed_by_id=getattr(user, "UserID", None),
        performed_by_name=getattr(user, "UserName", None) or getattr(user, "UserEmail", None),
        event_at=datetime.utcnow(),
    ))


@router.put(
    "/{candidate_id}/education",
    dependencies=[Depends(require_role_template_permission("candidates", "can_edit"))],
)
def replace_candidate_education(
    candidate_id: str, items: list[HrEducationItem], db: Session = Depends(get_db), user = Depends(get_current_user)
):
    """Replace the candidate's education list (HR profile Save & Close)."""
    candidate = get_candidate_by_id_with_bu_scope(db, candidate_id, user)
    if not candidate:
        raise HTTPException(status_code=404, detail=f"Candidate with ID {candidate_id} not found")
    db.query(CandidateEducationForm).filter(CandidateEducationForm.candidateID == candidate_id).delete()
    for item in items:
        db.add(CandidateEducationForm(
            candidateID=candidate_id,
            education_level=item.level,
            education_institute=item.institute,
            degree=item.degree,
            field_of_study=item.field_of_study,
            starting_year=item.start,
            year_of_passing=item.end,
            percentage=item.percentage,
        ))
    _record_profile_edit(db, candidate_id, user, f"Education updated ({len(items)} entries)")
    db.commit()
    return {"status": "success", "count": len(items)}


@router.put(
    "/{candidate_id}/experience",
    dependencies=[Depends(require_role_template_permission("candidates", "can_edit"))],
)
def replace_candidate_experience(
    candidate_id: str, items: list[HrExperienceItem], db: Session = Depends(get_db), user = Depends(get_current_user)
):
    """Replace the candidate's experience list (HR profile Save & Close)."""
    candidate = get_candidate_by_id_with_bu_scope(db, candidate_id, user)
    if not candidate:
        raise HTTPException(status_code=404, detail=f"Candidate with ID {candidate_id} not found")
    db.query(CandidateExperienceForm).filter(CandidateExperienceForm.candidateID == candidate_id).delete()
    for item in items:
        db.add(CandidateExperienceForm(
            candidateID=candidate_id,
            company_name=item.company,
            job_title=item.job_title,
            start_date=item.start_date,
            end_date=item.end_date,
            year_of_experience=experience_years(item.start_date, item.end_date),
            responsibilities=item.responsibilities,
        ))
    _record_profile_edit(db, candidate_id, user, f"Experience updated ({len(items)} entries)")
    db.commit()
    return {"status": "success", "count": len(items)}


@router.put(
    "/{candidate_id}/skills",
    dependencies=[Depends(require_role_template_permission("candidates", "can_edit"))],
)
def replace_candidate_skills(
    candidate_id: str, items: list[HrSkillItem], db: Session = Depends(get_db), user = Depends(get_current_user)
):
    """Replace the candidate's skills (profile Skills modal). Also keeps the
    comma-separated candidateSkills in sync for matching and list views."""
    candidate = get_candidate_by_id_with_bu_scope(db, candidate_id, user)
    if not candidate:
        raise HTTPException(status_code=404, detail=f"Candidate with ID {candidate_id} not found")
    if items and sum(1 for i in items if i.is_primary) != 1:
        raise HTTPException(status_code=400, detail="Mark exactly one primary skill")
    db.query(CandidateProfileSkill).filter(CandidateProfileSkill.candidate_id == candidate_id).delete()
    for item in items:
        db.add(CandidateProfileSkill(candidate_id=candidate_id, name=item.name.strip(),
                                     years_of_experience=item.years_of_experience,
                                     last_used_date=item.last_used_date, is_primary=item.is_primary))
    candidate.candidateSkills = ", ".join(i.name.strip() for i in items) or None
    _record_profile_edit(db, candidate_id, user, f"Skills updated ({len(items)} skills)")
    db.commit()
    return {"status": "success", "count": len(items)}


@router.put(
    "/{candidate_id}/certifications",
    dependencies=[Depends(require_role_template_permission("candidates", "can_edit"))],
)
def replace_candidate_certifications(
    candidate_id: str, items: list[HrCertificationItem], db: Session = Depends(get_db), user = Depends(get_current_user)
):
    """Replace the candidate's certifications (profile Certifications modal)."""
    candidate = get_candidate_by_id_with_bu_scope(db, candidate_id, user)
    if not candidate:
        raise HTTPException(status_code=404, detail=f"Candidate with ID {candidate_id} not found")
    from app.services.certification_catalog import CertificationRefused, resolve

    # every certification is the catalogue's entry (#667): resolved before anything is removed
    try:
        with db.begin_nested():  # a refusal undoes any entry this save added to the catalogue, nothing else
            entries = [resolve(db, candidate.tenant_id, item.name, item.certification_id,
                               added_by=user.UserName or user.UserEmail) for item in items]
    except CertificationRefused as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    db.query(CandidateCertification).filter(CandidateCertification.candidate_id == candidate_id).delete()
    for item, cert in zip(items, entries):
        db.add(CandidateCertification(candidate_id=candidate_id, name=cert.cert_name[:255], certification_id=cert.id,
                                      organization=item.organization or cert.issuer, issue_date=item.issue_date,
                                      expiry_date=item.expiry_date, credential_id=item.credential_id))
    _record_profile_edit(db, candidate_id, user, f"Certifications updated ({len(items)} entries)")
    db.commit()
    return {"status": "success", "count": len(items)}


@router.put(
    "/{candidate_id}/licenses",
    dependencies=[Depends(require_role_template_permission("candidates", "can_edit"))],
)
def replace_candidate_licenses(
    candidate_id: str, items: list[HrLicenseItem], db: Session = Depends(get_db), user = Depends(get_current_user)
):
    """Replace the candidate's licenses and professional designations (#668)."""
    candidate = get_candidate_by_id_with_bu_scope(db, candidate_id, user)
    if not candidate:
        raise HTTPException(status_code=404, detail=f"Candidate with ID {candidate_id} not found")
    if any(not item.name.strip() for item in items):
        raise HTTPException(status_code=400, detail="Each license or designation needs a name.")
    db.query(CandidateLicense).filter(CandidateLicense.candidate_id == candidate_id).delete()
    for item in items:
        db.add(CandidateLicense(candidate_id=candidate_id, kind=item.kind, name=item.name.strip()[:255],
                                issuer=item.issuer, regions=item.regions, status=item.status,
                                license_number=item.license_number, issue_date=item.issue_date,
                                expiry_date=item.expiry_date))
    _record_profile_edit(db, candidate_id, user, f"Licenses & designations updated ({len(items)} entries)")
    db.commit()
    return {"status": "success", "count": len(items)}


# request field -> Candidate column, for the edit-conflict check
_EDIT_COLUMNS = {
    "candidate_first_name": "candidateFirstName", "candidate_middle_name": "candidateMiddleName",
    "candidate_last_name": "candidateLastName", "candidate_email": "candidateEmail",
    "candidate_secondary_email": "candidateSecondaryEmail", "candidate_mobile": "candidateMobile",
    "candidate_secondary_mobile": "candidateSecondaryMobile", "linkedin_url": "linkedin_url",
    "candidate_gender": "candidateGender", "candidate_date_of_birth": "candidateDateOfBirth",
    "candidate_source": "candidateSource", "candidate_experience": "candidateExperience",
    "candidate_skills": "candidateSkills", "candidate_joining_date": "candidateJoiningDate",
    "candidate_notice_period": "candidate_notice_period", "candidate_expected_salary": "candidateExpectedSalary",
    "candidate_current_salary": "candidateCurrentSalary", "candidate_current_location": "candidateCurrentLocation",
    "candidate_job_title": "candidateJobTitle", "candidate_employee_type": "candidateEmployeeType",
    "employment_type": "employment_type", "assigned_recruiter_id": "assigned_recruiter_id",
}


def _same(a, b) -> bool:
    norm = lambda v: "" if v is None else str(v).strip().lower()  # noqa: E731
    return norm(a) == norm(b)


def _edit_conflicts(candidate, request) -> list:
    """Fields the editor is changing that someone else changed after the editor opened them (their value is neither
    what the editor saw nor what the editor is saving)."""
    expected = request.expected or {}
    conflicts = []
    for field, seen in expected.items():
        column = _EDIT_COLUMNS.get(field)
        if column is None or field not in request.model_fields_set:
            continue
        current = getattr(candidate, column, None)
        if not _same(current, seen) and not _same(current, getattr(request, field)):
            conflicts.append(field.replace("candidate_", "").replace("_", " "))
    return conflicts


@router.put(
    "/hr/update_candidate/{candidate_id}",
    response_model=CandidateCompleteResponse,
    dependencies=[Depends(require_role_template_permission("candidates", "can_edit"))],
)
def update_candidate(candidate_id: str, request: CandidateUpdateRequest, db: Session = Depends(get_db), user = Depends(get_current_user)):
    """
    Update an existing candidate.

    Args:
        candidate_id: ID of the candidate to update
        request: CandidateUpdateRequest containing fields to update
        db: Database session
        user: Authenticated HR/Admin user

    Returns:
        CandidateCreateResponse with updated candidate details

    Raises:
        HTTPException: If candidate not found or user lacks permission to update
    """
    # Use safe candidate fetch with proper BU scoping
    candidate = get_candidate_by_id_with_bu_scope(db, candidate_id, user)
    if not candidate:
        raise HTTPException(
            status_code=404,
            detail=f"Candidate with ID {candidate_id} not found"
        )
    
    # one save at a time per candidate, and none over a change made since the editor opened the section
    db.refresh(candidate, with_for_update=True)
    conflicts = _edit_conflicts(candidate, request)
    if conflicts:
        raise HTTPException(status_code=409, detail=(
            f"Someone else changed {', '.join(conflicts)} on this candidate after you opened it. Reload the "
            "candidate to see their change, then make yours."))

    # Store original values for SLM correction tracking
    from app.services.candidate_service import find_duplicate_candidate

    corrections = {}

    # Update only provided fields and track corrections
    if request.candidate_first_name is not None:
        old_val = candidate.candidateFirstName
        candidate.candidateFirstName = request.candidate_first_name
        if old_val != request.candidate_first_name:
            corrections['candidate_first_name'] = (old_val, request.candidate_first_name)

    if request.candidate_middle_name is not None:
        old_val = candidate.candidateMiddleName
        candidate.candidateMiddleName = request.candidate_middle_name
        if old_val != request.candidate_middle_name:
            corrections['candidate_middle_name'] = (old_val, request.candidate_middle_name)

    if request.candidate_last_name is not None:
        old_val = candidate.candidateLastName
        candidate.candidateLastName = request.candidate_last_name
        if old_val != request.candidate_last_name:
            corrections['candidate_last_name'] = (old_val, request.candidate_last_name)

    if request.candidate_mobile is not None:
        old_val = candidate.candidateMobile
        candidate.candidateMobile = request.candidate_mobile
        if old_val != request.candidate_mobile:
            corrections['candidate_mobile'] = (old_val, request.candidate_mobile)

    if request.candidate_gender is not None:
        old_val = candidate.candidateGender
        candidate.candidateGender = request.candidate_gender
        if old_val != request.candidate_gender:
            corrections['candidate_gender'] = (old_val, request.candidate_gender)

    if request.candidate_date_of_birth is not None:
        old_val = candidate.candidateDateOfBirth
        candidate.candidateDateOfBirth = request.candidate_date_of_birth
        if old_val != request.candidate_date_of_birth:
            corrections['candidate_date_of_birth'] = (old_val, request.candidate_date_of_birth)

    if request.candidate_source is not None:
        old_val = candidate.candidateSource
        candidate.candidateSource = request.candidate_source
        if old_val != request.candidate_source:
            corrections['candidate_source'] = (old_val, request.candidate_source)

    if request.candidate_experience is not None:
        old_val = candidate.candidateExperience
        candidate.candidateExperience = request.candidate_experience
        if old_val != request.candidate_experience:
            corrections['candidate_experience'] = (old_val, request.candidate_experience)

    if request.candidate_skills is not None:
        old_val = candidate.candidateSkills
        candidate.candidateSkills = request.candidate_skills
        if old_val != request.candidate_skills:
            corrections['candidate_skills'] = (old_val, request.candidate_skills)

    if request.candidate_joining_date is not None:
        old_val = candidate.candidateJoiningDate
        candidate.candidateJoiningDate = request.candidate_joining_date
        if old_val != request.candidate_joining_date:
            corrections['candidate_joining_date'] = (old_val, request.candidate_joining_date)

    if request.candidate_notice_period is not None:
        old_val = candidate.candidate_notice_period
        candidate.candidate_notice_period = request.candidate_notice_period
        if old_val != request.candidate_notice_period:
            corrections['candidate_notice_period'] = (old_val, request.candidate_notice_period)

    if request.candidate_expected_salary is not None:
        old_val = candidate.candidateExpectedSalary
        candidate.candidateExpectedSalary = request.candidate_expected_salary
        if old_val != request.candidate_expected_salary:
            corrections['candidate_expected_salary'] = (old_val, request.candidate_expected_salary)

    if request.candidate_current_salary is not None:
        old_val = candidate.candidateCurrentSalary
        candidate.candidateCurrentSalary = request.candidate_current_salary
        if old_val != request.candidate_current_salary:
            corrections['candidate_current_salary'] = (old_val, request.candidate_current_salary)

    for field, column in (("candidate_expected_salary_type", "candidateExpectedSalaryType"),
                          ("candidate_current_salary_type", "candidateCurrentSalaryType")):
        new_val = getattr(request, field)
        if new_val is not None:
            old_val = getattr(candidate, column)
            setattr(candidate, column, new_val or None)
            if old_val != (new_val or None):
                corrections[field] = (old_val, new_val)

    if request.candidate_current_location is not None:
        old_val = candidate.candidateCurrentLocation
        candidate.candidateCurrentLocation = request.candidate_current_location
        if old_val != request.candidate_current_location:
            corrections['candidate_current_location'] = (old_val, request.candidate_current_location)

    if request.candidate_job_title is not None:
        old_val = candidate.candidateJobTitle
        candidate.candidateJobTitle = request.candidate_job_title
        if old_val != request.candidate_job_title:
            corrections['candidate_job_title'] = (old_val, request.candidate_job_title)

    if "linkedin_url" in request.model_fields_set:
        from app.services.candidate_service import normalize_linkedin_url

        try:
            url = normalize_linkedin_url(request.linkedin_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if url:
            holder = find_duplicate_candidate(db, linkedin_url=url)[0]
            if holder is not None and holder.candidateID != candidate_id:
                raise HTTPException(status_code=409, detail=f"This LinkedIn profile already belongs to candidate {holder.candidateID}")
        candidate.linkedin_url = url
    if "candidate_secondary_mobile" in request.model_fields_set:
        candidate.candidateSecondaryMobile = (request.candidate_secondary_mobile or "").strip() or None
    if "candidate_secondary_email" in request.model_fields_set:
        secondary = str(request.candidate_secondary_email or "").strip().lower() or None
        from app.core.email_policy import is_non_person_email
        if is_non_person_email(secondary):
            raise HTTPException(status_code=400, detail=f"{secondary} is a distribution list, not a person")
        if secondary and secondary != (candidate.candidateSecondaryEmail or "").lower():
            holder = find_duplicate_candidate(db, email=secondary)[0]
            if holder is not None and holder.candidateID != candidate_id:
                raise HTTPException(status_code=409, detail=f"{secondary} already belongs to candidate {holder.candidateID}")
        candidate.candidateSecondaryEmail = secondary
    # Email can be corrected (e.g. a LinkedIn lead's placeholder address once
    # the real one is known); it is the dedup key, so it must stay unique
    if request.candidate_email is not None:
        new_email = str(request.candidate_email).strip().lower()
        from app.core.email_policy import is_non_person_email
        if is_non_person_email(new_email):
            raise HTTPException(status_code=400, detail=f"{new_email} is a distribution list, not a person")
        old_val = candidate.candidateEmail
        if new_email != (old_val or "").lower():
            taken = db.query(Candidate).filter(
                func.lower(Candidate.candidateEmail) == new_email,
                Candidate.candidateID != candidate_id,
            ).first()
            if taken:
                raise HTTPException(
                    status_code=409,
                    detail=f"{new_email} already belongs to candidate {taken.candidateID}",
                )
            candidate.candidateEmail = new_email
            corrections['candidate_email'] = (old_val, new_email)
            db.add(CandidateHistory(
                candidateID=candidate_id,
                event_type="Candidate Edited",
                note=f"Email changed from {old_val} to {new_email}",
                performed_by_id=getattr(user, "UserID", None),
                performed_by_name=getattr(user, "UserName", None) or getattr(user, "UserEmail", None),
                event_at=datetime.utcnow(),
            ))

    recruiter_changed = False
    if request.assigned_recruiter_id is not None and request.assigned_recruiter_id != candidate.assigned_recruiter_id:
        recruiter_changed = True
        recruiter = db.query(Users).filter(Users.UserID == request.assigned_recruiter_id).first()
        if not recruiter:
            raise HTTPException(status_code=404, detail=f"User {request.assigned_recruiter_id} not found")
        candidate.assigned_recruiter_id = recruiter.UserID
        candidate.assigned_recruiter_changed_at = datetime.utcnow()
        candidate.assigned_recruiter_changed_by = getattr(user, "UserID", None)
        _record_profile_edit(db, candidate_id, user, f"Recruiter set to {recruiter.UserName or recruiter.UserEmail}")

    if request.candidate_current_location is not None and request.candidate_country is None:
        # a free-text location that names a configured country sets it (never clears it)
        from app.services.employment_type_policy import country_code

        derived = country_code(request.candidate_current_location)
        if derived and derived != candidate.country:
            corrections['candidate_country'] = (candidate.country, derived)
            candidate.country = derived

    if request.candidate_country is not None:
        country = request.candidate_country.strip().upper() or None
        if country is not None and not re.fullmatch(r"[A-Z]{2}", country):
            raise HTTPException(status_code=400, detail="candidate_country must be a two-letter ISO country code")
        if country != candidate.country:
            corrections['candidate_country'] = (candidate.country, country)
            candidate.country = country

    if request.employment_type is not None:
        from app.models.candidate import CANDIDATE_EMPLOYMENT_TYPES

        if request.employment_type not in CANDIDATE_EMPLOYMENT_TYPES:
            raise HTTPException(status_code=400, detail=(
                f"employment_type must be one of {', '.join(CANDIDATE_EMPLOYMENT_TYPES)}"))
        if request.employment_type != candidate.employment_type:
            corrections['employment_type'] = (candidate.employment_type, request.employment_type)
            candidate.employment_type = request.employment_type

    if request.candidate_employee_type is not None:
        old_val = candidate.candidateEmployeeType
        candidate.candidateEmployeeType = request.candidate_employee_type
        if old_val != request.candidate_employee_type:
            corrections['candidate_employee_type'] = (old_val, request.candidate_employee_type)

    # Update CandidateInfoForm when personal info fields are updated
    personal_info = db.query(CandidateInfoForm).filter(CandidateInfoForm.candidateID == candidate_id).first()
    if personal_info:
        if request.candidate_gender is not None:
            personal_info.gender = request.candidate_gender
        if request.candidate_date_of_birth is not None:
            dob_value = request.candidate_date_of_birth
            if hasattr(dob_value, 'date'):
                dob_value = dob_value.date()
            personal_info.dob = dob_value
        if request.candidate_current_location is not None:
            personal_info.current_address = request.candidate_current_location

    # CRITICAL: Must commit changes immediately
    try:
        db.commit()
        db.refresh(candidate)
    except Exception as e:
        logger.error(f"Error: {str(e)}", exc_info=True)
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update candidate: {str(e)}"
        )
    if recruiter_changed:
        from app.services.action_emails.candidates import notify_recruiter_assigned

        notify_recruiter_assigned(db, candidate, actor_id=getattr(user, "UserID", None))

    # ENQUEUE UPDATE FOR ASYNC PROCESSING (history, events, SLM, etc.)
    # This gives us full audit trail visibility in the message queue
    try:
        performer_id = getattr(user, "userID", None) or getattr(user, "UserID", None)
        performer_name = (
            f"{getattr(user, 'userFirstName', '') or getattr(user, 'UserFirstName', '')or ''} "
            f"{getattr(user, 'userLastName', '') or getattr(user, 'UserLastName', '') or ''}".strip()
            or getattr(user, "userEmail", None) or getattr(user, "UserEmail", None)
            or "Unknown User"
        )

        # Build updates dict from corrections
        updates = {}
        for field_name, (old_val, new_val) in corrections.items():
            updates[field_name] = new_val

        MessageQueueService.enqueue(
            task_name='candidate_update',
            tenant_id=candidate.tenant_id,
            task_id=f"candidate_update:{candidate_id}:{uuid.uuid4().hex[:12]}",  # one per update
            data={
                'candidate_id': candidate_id,
                'updates': updates,
                'performer_id': performer_id,
                'performer_name': performer_name,
            }
        )
        logger.info(f"[CRUD] Enqueued candidate_update for {candidate_id} ({len(corrections)} fields)")
    except Exception as e:
        logger.error(f"[CRUD] Failed to enqueue update: {e}", exc_info=True)
        # Don't fail the response if queue enqueue fails - at least the sync update succeeded

    # NOTE: History creation, event publishing, and SLM feedback now handled by CandidateUpdateHandler
    # in the async queue - this removes duplication and provides audit trail visibility

    # candidate_data_changed is published by CandidateUpdateHandler once the queued update applies

    # Wire SLM: Record corrections for learning
    if corrections:
        try:
            from app.services.slm_feedback_engine import SLMFeedbackEngine, feedback_session_for
            for field_name, (parsed_value, corrected_value) in corrections.items():
                SLMFeedbackEngine.record_correction(
                    db=db,
                    feedback_session_id=feedback_session_for(candidate_id),  # anonymised, unique per row
                    field_name=field_name,
                    parsed_value=str(parsed_value) if parsed_value is not None else "",
                    corrected_value=str(corrected_value) if corrected_value is not None else "",
                    confidence_score=0.5  # Recruiter correction
                )
            db.commit()
            logger.info(f"[SLM] Recorded {len(corrections)} corrections for candidate: {candidate_id}")
        except Exception as e:
            db.rollback()
            logger.error(f"[SLM] Failed to record candidate corrections: {e}", exc_info=True)
            # Continue - SLM failure shouldn't block updates

    # Return full candidate object so frontend doesn't need separate refresh GET
    # Convert skills list to comma-separated string if it's a list
    skills_str = candidate.candidateSkills
    if isinstance(skills_str, list):
        skills_str = ", ".join(filter(None, skills_str)) if skills_str else None

    return CandidateCompleteResponse(
        candidate_id=candidate.candidateID,
        candidate_name=f"{candidate.candidateFirstName or ''} {candidate.candidateLastName or ''}".strip(),
        candidate_first_name=candidate.candidateFirstName,
        candidate_middle_name=candidate.candidateMiddleName,
        candidate_last_name=candidate.candidateLastName,
        candidate_email=candidate.candidateEmail,
        candidate_mobile=candidate.candidateMobile,
        candidate_gender=candidate.candidateGender,
        candidate_date_of_birth=candidate.candidateDateOfBirth,
        candidate_job_title=candidate.candidateJobTitle,
        candidate_experience=candidate.candidateExperience,
        candidate_skills=skills_str,
        candidate_current_location=candidate.candidateCurrentLocation,
        candidate_joining_date=candidate.candidateJoiningDate,
        candidate_notice_period=getattr(candidate, 'candidate_notice_period', None),
        candidate_expected_salary=candidate.candidateExpectedSalary,
        candidate_expected_salary_type=getattr(candidate, 'candidateExpectedSalaryType', None),
        candidate_current_salary=candidate.candidateCurrentSalary,
        candidate_current_salary_type=getattr(candidate, 'candidateCurrentSalaryType', None),
        candidate_source=candidate.candidateSource,
        candidate_country=candidate.country,
        employment_type=candidate.employment_type,
        employment_type_label=_employment_type_label(candidate),
    )

@router.get(
    "/{candidate_id}/thunder-status",
    dependencies=[Depends(require_role_template_permission("candidates", "can_view"))],
)
def get_thunder_status(candidate_id: str, db: Session = Depends(get_db), user = Depends(get_current_user)):
    """Thunder's last email, the candidate's last reply, the next planned email and the
    profile details still being asked for (candidate profile)."""
    from app.services.thunder_mail.status_service import thunder_status

    candidate = get_candidate_by_id_with_bu_scope(db, candidate_id, user)
    if not candidate:
        raise HTTPException(status_code=404, detail=f"Candidate with ID {candidate_id} not found")
    return thunder_status(db, candidate)


@router.patch(
    "/{candidate_id}/thunder-config",
    response_model=CandidateCompleteResponse,
    dependencies=[Depends(require_role_template_permission("candidates", "can_edit"))],
)
def update_thunder_config(
    candidate_id: str,
    body: dict,
    db: Session = Depends(get_db),
    user = Depends(get_current_user)
):
    """
    Update Thunder autonomous processing flag for a candidate.

    Args:
        candidate_id: ID of candidate to update
        body: {"thunder_enabled": true/false}
        db: Database session
        user: Authenticated HR/Admin user

    Returns:
        Updated CandidateCompleteResponse

    Raises:
        HTTPException: If candidate not found or user lacks permission
    """
    if "thunder_enabled" not in body:
        raise HTTPException(status_code=400, detail="Missing 'thunder_enabled' field in request body")

    candidate = get_candidate_by_id_with_bu_scope(db, candidate_id, user)
    if not candidate:
        raise HTTPException(
            status_code=404,
            detail=f"Candidate with ID {candidate_id} not found"
        )

    old_value = candidate.thunder_enabled
    from app.services.candidate_contact_policy import set_thunder

    set_thunder(db, candidate, bool(body["thunder_enabled"]), "switched by hand on the candidate screen",
                by_id=user.UserID, by_name=user.UserName or user.UserEmail)

    try:
        db.commit()
        db.refresh(candidate)
        logger.info(f"Thunder config updated for {candidate_id}: {old_value} → {candidate.thunder_enabled}")
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to update thunder config: {str(e)}")

    return _build_candidate_response(candidate)

@router.delete(
    "/{candidate_id}",
    response_model=DeleteResponse,
    summary="Permanently delete a candidate and everything attached (CEO and super users)",
)
def delete_candidate_restful(candidate_id: str, db: Session = Depends(get_db), user = Depends(get_current_user)):
    """Permanent. Out-of-scope ids are 404 for everyone, the same answer as an id that does not exist."""
    from app.core import authority
    from app.services.candidate_delete_service import CandidateDeleteError, delete_candidate

    candidate = get_candidate_by_id_with_bu_scope(db, candidate_id, user)
    if not candidate:
        raise HTTPException(status_code=404, detail=f"Candidate with ID {candidate_id} not found or not accessible")
    if not authority.can_delete_records(db, user):
        raise HTTPException(status_code=403, detail="Only the CEO or a super user can delete a candidate record.")
    try:
        result = delete_candidate(db, candidate, deleted_by=user.UserID)
    except CandidateDeleteError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc))
    return DeleteResponse(status="Success", message=f"Candidate deleted with {result['records_removed']} attached record(s).")


# ============================================
# Candidate-to-Employee Conversion
# ============================================


# ============================================
# Candidate Contacts Endpoint
# ============================================

def _user_info(user: Users | None) -> dict | None:
    """Return a compact user info dict, or None if user not found."""
    if not user:
        return None
    return {
        "user_id":    user.UserID,
        "name":       user.UserName,
        "email":      user.UserEmail,
        "role":       user.UserRole,
    }

@router.get(
    "/hr/candidate/{candidate_id}/contacts",
    dependencies=[Depends(require_role_template_permission("candidates", "can_view"))],
    summary="Get assigned managers and job contact person for a candidate",
)
def get_candidate_contacts(
    candidate_id: str,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """
    Returns the full contact details for everyone connected to a candidate:

    **From CandidateAssignment (direct assignment):**
    - `assigned_hiring_manager` --" the HR user directly assigned to manage this candidate
    - `assigned_reporting_manager` --" the reporting manager directly assigned to the candidate

    **From the candidate's linked Job (via `candidate.job_id`):**
    - `job_contact_person` --" the contact person recorded on the job posting
    - `job_hiring_manager` --" the hiring manager recorded on the job posting
    - `job_recruiter` --" the recruiter recorded on the job posting

    All fields are `null` when the corresponding record does not exist.
    """
    # 1. Verify candidate exists and is in the caller's business-unit scope (404 otherwise)
    candidate = ensure_candidate_visible(db, candidate_id, user)

    # 2. Direct assignment (CandidateAssignment table)
    assignment = (
        db.query(CandidateAssignment)
        .filter(CandidateAssignment.candidate_id == candidate_id)
        .first()
    )

    assigned_hiring_manager   = None
    assigned_reporting_manager = None

    if assignment:
        if assignment.hiring_manager_id:
            hm = db.query(Users).filter(Users.UserID == assignment.hiring_manager_id).first()
            assigned_hiring_manager = _user_info(hm)
        if assignment.reporting_manager_id:
            rm = db.query(Users).filter(Users.UserID == assignment.reporting_manager_id).first()
            assigned_reporting_manager = _user_info(rm)

    # 3. Job-based contacts (Jobs table)
    job_info           = None
    job_contact_person = None
    job_hiring_manager = None
    job_recruiter      = None

    if candidate.job_id:
        job = db.query(Jobs).filter(Jobs.jobID == candidate.job_id).first()
        if job:
            job_info = {
                "job_id":    job.jobID,
                "job_title": job.jobTitle,
                "job_status": job.jobStatus,
            }
            if job.contactPerson:
                cp = db.query(Users).filter(Users.UserID == job.contactPerson).first()
                job_contact_person = _user_info(cp)
            if job.hiringManagerID:
                hm = db.query(Users).filter(Users.UserID == job.hiringManagerID).first()
                job_hiring_manager = _user_info(hm)
            if job.recuriterID:
                rec = db.query(Users).filter(Users.UserID == job.recuriterID).first()
                job_recruiter = _user_info(rec)

    return {
        "candidate_id":   candidate_id,
        "candidate_name": " ".join(
            p for p in [
                candidate.candidateFirstName,
                candidate.candidateMiddleName,
                candidate.candidateLastName,
            ] if p
        ).strip() or None,
        "candidate_email": candidate.candidateEmail,
        "job": job_info,
        # Directly assigned managers
        "assigned_hiring_manager":    assigned_hiring_manager,
        "assigned_reporting_manager": assigned_reporting_manager,
        # Job-level contacts
        "job_contact_person": job_contact_person,
        "job_hiring_manager": job_hiring_manager,
        "job_recruiter":      job_recruiter,
    }


# ============================================================
# Include legacy candidate routes (self-service + creation)
# ============================================================
# Load and include the legacy candidates.py module which contains
# self-service routes (/candidate/create, etc.)
# This consolidates both HR admin routes (/candidates/*) and candidate
# self-service routes (/candidate/*) into a single integrated router
try:
    import importlib.util
    from pathlib import Path
    _legacy_path = Path(__file__).parent.parent / "candidates.py"
    _spec = importlib.util.spec_from_file_location("candidates_legacy", str(_legacy_path))
    _legacy_module = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_legacy_module)

    # Re-register each route through proper FastAPI mechanism (add_api_route)
    # This ensures Starlette rebuilds its routing tree correctly
    # The legacy router uses prefix="/candidate", we convert to use crud's "/candidates" prefix
    _legacy_routes_count = 0
    for _route in _legacy_module.router.routes:
        if hasattr(_route, 'endpoint') and hasattr(_route, 'methods'):
            # Extract the path and remove the legacy "/candidate" prefix
            path = _route.path
            if path.startswith("/candidates"):
                # Remove "/candidates" from "/candidates/create" -> "/create"
                path = path[len("/candidates"):]
                if not path:
                    path = "/"
            elif path.startswith("/candidate"):
                # Also handle old "/candidate" prefix (without 's')
                path = path[len("/candidate"):]
                if not path:
                    path = "/"

            # Re-register each HTTP method separately through proper FastAPI mechanism
            for method in (_route.methods or ["GET"]):
                router.add_api_route(
                    path,
                    _route.endpoint,
                    methods=[method],
                    response_model=getattr(_route, 'response_model', None),
                    dependencies=getattr(_route, 'dependencies', None),
                    status_code=getattr(_route, 'status_code', None),
                    tags=getattr(_route, 'tags', ['legacy-candidates']),
                    summary=getattr(_route, 'summary', None),
                    description=getattr(_route, 'description', None),
                    name=getattr(_route, 'name', None),
                    include_in_schema=getattr(_route, 'include_in_schema', True),
                )
                _legacy_routes_count += 1

    logger.info(f"[CANDIDATES] Legacy routes re-registered: {_legacy_routes_count} route handlers")
except Exception as e:
    logger.error(f"[CANDIDATES] Failed to load legacy routes: {e}", exc_info=True)

