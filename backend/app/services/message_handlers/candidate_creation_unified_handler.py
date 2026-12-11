"""Message Handler: Unified Candidate Creation

Process queued candidate creation requests.
This is the ONLY place where create_candidate() actually runs.
"""

from app.core.tenant_context import sole_tenant_id
import logging
from typing import Dict, Any, Optional
from datetime import date, datetime
from sqlalchemy.orm import Session
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError

from app.models.channel_queue import ChannelQueueItem

logger = logging.getLogger(__name__)


def _parse_iso_date(value: Any) -> Optional[date]:
    """Optional fields must never fail a creation - an unparseable date becomes None."""
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        logger.warning(f"[CandidateCreationUnified] Ignoring unparseable date: {value!r}")
        return None


def _optional_candidate_fields(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Map optional payload keys to Candidate columns.

    A fixed whitelist on purpose: other producers (progressive upload, bulk
    import) put keys like upload_status in the payload that must never reach
    the Candidate constructor. Salary rate types and assigned managers have
    no column yet and are intentionally not persisted.
    """
    skills = payload.get("candidate_skills")
    if isinstance(skills, list):
        skills = ", ".join(str(s).strip() for s in skills if str(s).strip())

    fields = {
        "candidateMiddleName": payload.get("candidate_middle_name"),
        "candidateJobTitle": payload.get("candidate_job_title"),
        "candidateGender": payload.get("candidate_gender"),
        "candidateCurrentLocation": payload.get("candidate_current_location"),
        "candidateDateOfBirth": _parse_iso_date(payload.get("candidate_date_of_birth")),
        "candidateJoiningDate": _parse_iso_date(payload.get("candidate_joining_date")),
        "candidateExperience": payload.get("candidate_experience"),
        "candidateSkills": skills,
        "candidateExpectedSalary": payload.get("candidate_expected_salary"),
        "candidateExpectedSalaryType": payload.get("candidate_expected_salary_type"),
        "candidateCurrentSalary": payload.get("candidate_current_salary"),
        "candidateCurrentSalaryType": payload.get("candidate_current_salary_type"),
        "candidate_notice_period": payload.get("candidate_notice_period"),
        "created_by_user_id": payload.get("created_by_user_id"),
        "created_by_name": payload.get("created_by_name"),
        "assigned_recruiter_id": payload.get("assigned_recruiter_id"),  # LinkedIn pipeline should pass assigned_recruiter_id, not assigned_hr_manager_id
    }
    return {k: v for k, v in fields.items() if v not in (None, "")}


from app.services.candidate_service import experience_years


def _add_education_and_experience(db: Session, candidate_id: str, payload: Dict[str, Any]) -> None:
    from app.models.candidate import CandidateEducationForm, CandidateExperienceForm

    education = payload.get("education_records")
    for edu in education if isinstance(education, list) else []:
        if not isinstance(edu, dict):
            continue
        db.add(CandidateEducationForm(
            candidateID=candidate_id,
            education_level=edu.get("education_level"),
            education_institute=edu.get("education_institute"),
            degree=edu.get("degree"),
            field_of_study=edu.get("field_of_study"),
            starting_year=edu.get("starting_year"),
            year_of_passing=edu.get("year_of_passing"),
            percentage=edu.get("percentage"),
            submittedAt=_parse_iso_date(edu.get("submitted_at")),
            document_is_submitted=edu.get("document_is_submitted"),
            document_id=edu.get("document_id"),
        ))

    experience = payload.get("experience_records")
    for exp in experience if isinstance(experience, list) else []:
        if not isinstance(exp, dict):
            continue
        db.add(CandidateExperienceForm(
            candidateID=candidate_id,
            company_name=exp.get("company_name"),
            job_title=exp.get("job_title"),
            start_date=_parse_iso_date(exp.get("start_date")),
            end_date=_parse_iso_date(exp.get("end_date")),
            year_of_experience=experience_years(_parse_iso_date(exp.get("start_date")),
                                                _parse_iso_date(exp.get("end_date"))) or exp.get("year_of_experience"),
            responsibilities=exp.get("responsibilities"),
            submittedAt=_parse_iso_date(exp.get("submitted_at")),
            document_is_submitted=exp.get("document_is_submitted"),
            document_id=exp.get("document_id"),
        ))

    # Structured skills / certifications (same records the profile edits)
    from app.models.candidate_profile_extras import CandidateCertification, CandidateLicense, CandidateProfileSkill
    skills = [s for s in (payload.get("skill_records") or []) if isinstance(s, dict) and s.get("name")]
    if skills and not any(s.get("is_primary") for s in skills):
        skills[0]["is_primary"] = True
    for skill in skills:
        db.add(CandidateProfileSkill(
            candidate_id=candidate_id, name=str(skill["name"]).strip(),
            years_of_experience=skill.get("years_of_experience"),
            last_used_date=_parse_iso_date(skill.get("last_used_date")),
            is_primary=bool(skill.get("is_primary")),
        ))
    for cert in payload.get("certification_records") or []:
        if not isinstance(cert, dict) or not cert.get("name"):
            continue
        db.add(CandidateCertification(
            candidate_id=candidate_id, name=cert["name"], organization=cert.get("organization"),
            issue_date=_parse_iso_date(cert.get("issue_date")),
            expiry_date=_parse_iso_date(cert.get("expiry_date")),
            credential_id=cert.get("credential_id"), certification_id=cert.get("certification_id"),
        ))
    for item in payload.get("license_records") or []:
        if not isinstance(item, dict) or not (item.get("name") or "").strip():
            continue
        db.add(CandidateLicense(
            candidate_id=candidate_id, kind=item.get("kind") or "LICENSE", name=item["name"].strip()[:255],
            issuer=item.get("issuer"), regions=item.get("regions"), status=item.get("status") or "ACTIVE",
            license_number=item.get("license_number"), issue_date=_parse_iso_date(item.get("issue_date")),
            expiry_date=_parse_iso_date(item.get("expiry_date")),
        ))


class CandidateCreationUnifiedHandler:
    """Process candidate creation from queue - UNIFIED HANDLER for all sources."""

    HANDLER_NAME = "candidate_creation_unified"
    MAX_RETRIES = 3
    TIMEOUT_SECONDS = 30

    @staticmethod
    def _do_process(message: ChannelQueueItem, db: Session) -> Dict[str, Any]:
        """Internal: actual candidate creation logic (wrapped with timeout)."""
        if not message.payload:
            raise ValueError(f"Message {message.id} has no payload")

        payload = message.payload

        email = payload.get('candidate_email')
        first_name = payload.get('candidate_first_name')
        last_name = payload.get('candidate_last_name')
        mobile = payload.get('candidate_mobile')
        source = payload.get('candidate_source', 'unknown')
        tenant_id = payload.get('tenant_id') or getattr(message, 'tenant_id', None) or sole_tenant_id(db)

        if not all([email, first_name, last_name]):
            raise ValueError("Missing required fields: email, first_name, last_name")

        logger.info(
            f"[CandidateCreationUnified] Processing: {email} ({first_name} {last_name}), "
            f"source={source}"
        )

        # THE ONLY place create_candidate() is called
        from app.services.candidate_service import create_candidate

        candidate, is_new = create_candidate(
            db=db,
            email=email,
            mobile=mobile,
            linkedin_url=payload.get('linkedin_url'),
            candidate_id=None,
            tenant_id=tenant_id,
            candidateFirstName=first_name,
            candidateLastName=last_name,
            candidateSource=source,
            candidateRole="Candidate",
            **_optional_candidate_fields(payload),
        )

        db.flush()
        candidate_id = candidate.candidateID

        # CRITICAL FIX: Update recruiter assignment metadata if set
        if payload.get('assigned_recruiter_id'):
            candidate.assigned_recruiter_changed_at = datetime.utcnow()
            candidate.assigned_recruiter_changed_by = f"import_from_{source}"
            db.add(candidate)

        # A duplicate can match on phone alone (possibly a different person),
        # so records are only attached to a candidate created by this message.
        # No commit here: queue_processor_service commits candidate + records together.
        if is_new:
            # CRITICAL FIX: Create CandidateStatus record (was missing, causing all status bugs)
            from app.models.candidate import CandidateStatus
            candidate_status = CandidateStatus(
                candidateID=candidate_id,
                piplineStatus="Applied",  # Initial status from application
                status="Active",  # Initial internal status
                thunder_assigned_at=None,  # Will be set when Thunder engages
            )
            db.add(candidate_status)
            db.flush()

            _add_education_and_experience(db, candidate_id, payload)
            # Employee referral (Add Candidate): saved and linked in this same transaction.
            # (An existing candidate is handled below: credited only when dormant.)
            if payload.get('referring_employee_id'):
                from app.services.employee_referral_service import EmployeeReferralService
                EmployeeReferralService.record_candidate_referral(
                    db, candidate, payload['referring_employee_id'], payload.get('referral_job_id'),
                    recorded_by_user_id=payload.get('created_by_user_id'))
            # First entry on the candidate's History tab (the replaced
            # per-source handlers logged this; the unified one did not)
            from app.services.candidate_activity_service import log_candidate_created
            log_candidate_created(
                db,
                candidate_id,
                created_by_user_id=payload.get('created_by_user_id'),
                created_by_name=payload.get('created_by_name'),
                recruitment_source=source,
            )
            # LinkedIn pipeline: recruiter is still doing manual outreach, so
            # Thunder stays off until the pipeline Import step
            if payload.get('thunder_enabled') is False:
                candidate.thunder_enabled = False
                db.add(candidate)
            # else: Thunder's first email is queued by handle() after this candidate is committed. Queued here
            # (before 2026-12-09) the engagement could run before the commit, find no candidate and fail for good,
            # so a new candidate waited for the hourly sweep or was never contacted.

        # Employee referral of someone already in the system: credited only when they are
        # dormant (re-checked here; the endpoint already refused an active one with a warning)
        if not is_new and payload.get('referring_employee_id'):
            from app.services.employee_referral_service import EmployeeReferralService
            block = EmployeeReferralService.existing_candidate_referral_block(db, candidate)
            if block:
                raise ValueError(block)
            EmployeeReferralService.record_candidate_referral(
                db, candidate, payload['referring_employee_id'], payload.get('referral_job_id'),
                recorded_by_user_id=payload.get('created_by_user_id'))

        # Queued from an email forwarded to the HRMS mailbox: its resume and note attach next
        if payload.get('mailbox_intake_id'):
            from app.services.thunder_mail.forward_intake_service import link_created_candidate
            link_created_candidate(db, payload['mailbox_intake_id'], candidate_id)

        # Queued from the LinkedIn pipeline: link the item and its open task
        if payload.get('linkedin_pipeline_id'):
            from app.services.linkedin_pipeline_task_service import link_candidate_to_pipeline
            link_candidate_to_pipeline(db, payload['linkedin_pipeline_id'], candidate_id)

        logger.info(
            f"[CandidateCreationUnified] ✅ Created: {candidate_id} "
            f"(new={is_new}, source={source})"
        )

        return {
            'status': 'success',
            'candidate_id': candidate_id,
            'email': candidate.candidateEmail,
            'is_new': is_new,
            'source': source,
        }

    @staticmethod
    def process(message: ChannelQueueItem, db: Session) -> Dict[str, Any]:
        """
        Process candidate creation message from queue with timeout protection.

        This is the ONLY place where candidates are actually created
        (all queue wrappers defer to here).

        Supports all creation sources:
        - bulk_csv_import, linkedin_fast, linkedin_slow, web_chat,
          thunder_test_demo, employee_referral, progressive_upload
        """
        try:
            # Enforce timeout to prevent stuck messages
            executor = ThreadPoolExecutor(max_workers=1)
            future = executor.submit(
                CandidateCreationUnifiedHandler._do_process,
                message,
                db
            )
            try:
                return future.result(timeout=CandidateCreationUnifiedHandler.TIMEOUT_SECONDS)
            except FuturesTimeoutError:
                raise RuntimeError(
                    f"Candidate creation exceeded {CandidateCreationUnifiedHandler.TIMEOUT_SECONDS}s timeout"
                )
            finally:
                executor.shutdown(wait=False)

        except ValueError as e:
            logger.error(f"[CandidateCreationUnified] Validation error: {e}")
            raise
        except RuntimeError as e:
            logger.error(f"[CandidateCreationUnified] Runtime error: {e}")
            raise
        except Exception as e:
            logger.error(f"[CandidateCreationUnified] Processing error: {e}", exc_info=True)
            raise RuntimeError(f"Failed to create candidate: {str(e)}")

    @staticmethod
    def on_success(message: ChannelQueueItem, result: Dict[str, Any], db: Session) -> None:
        """Mark message as completed after successful handler execution."""
        try:
            # Verify candidate exists
            from app.models.candidate import Candidate
            candidate_id = result.get('candidate_id')

            if not candidate_id:
                raise ValueError("Result missing candidate_id")

            candidate = db.query(Candidate).filter(
                Candidate.candidateID == candidate_id
            ).first()

            if not candidate:
                raise ValueError(f"Candidate {candidate_id} not found in database")

            # Mark queue item as completed
            message.status = "COMPLETED"
            message.completed_at = datetime.utcnow()
            message.result = result
            db.commit()

            # A candidate added now is emailed now (CEO 2026-12-09: "when we add someone new, bang bang"); the
            # hourly sweep is for candidates already in the database. engage_now applies the sweep's rules
            # (Thunder on, contactable, not already in a cadence, none in flight) and says why when it holds back.
            if result.get('is_new') and candidate.thunder_enabled is not False:
                from app.services.thunder_engagement_sweep import engage_now
                if not engage_now(db, candidate):
                    logger.info(f"[CandidateCreationUnified] {candidate_id}: Thunder engagement not queued (see History)")

            logger.info(
                f"[CandidateCreationUnified] ✅ Message marked COMPLETED: "
                f"{message.message_id} → candidate {candidate_id}"
            )

        except Exception as e:
            db.rollback()
            logger.error(f"[CandidateCreationUnified] on_success error: {e}", exc_info=True)
            raise

    @staticmethod
    def on_retry(message: ChannelQueueItem, error: str, db: Session) -> None:
        """Schedule message for retry."""
        try:
            db.rollback()
            message.retry_count += 1
            message.error = error[:1000]

            if message.retry_count < CandidateCreationUnifiedHandler.MAX_RETRIES:
                from datetime import timedelta
                message.next_retry_at = datetime.utcnow() + timedelta(minutes=5)
                message.status = "PENDING"  # Retry
            else:
                message.status = "FAILED"  # Max retries exhausted
                message.completed_at = datetime.utcnow()

            db.commit()
            logger.info(
                f"[CandidateCreationUnified] Message retry scheduled: "
                f"{message.message_id} (attempt {message.retry_count})"
            )

        except Exception as e:
            db.rollback()
            logger.error(f"[CandidateCreationUnified] on_retry error: {e}", exc_info=True)

    @staticmethod
    def on_failed(message: ChannelQueueItem, final_error: str, db: Session) -> None:
        """Mark message as permanently failed."""
        try:
            db.rollback()
            message.status = "FAILED"
            message.error = final_error[:1000]
            message.completed_at = datetime.utcnow()
            db.commit()

            logger.error(
                f"[CandidateCreationUnified] ❌ Message marked FAILED: "
                f"{message.message_id} - {final_error[:200]}"
            )

        except Exception as e:
            logger.error(f"[CandidateCreationUnified] on_failed error: {e}", exc_info=True)
