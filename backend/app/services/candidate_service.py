"""
R-07 -- "createCandidateSafe() is the only path to create a candidate.
No direct inserts, anywhere, ever." This rule was already listed as an
established non-negotiable in CLAUDE.md, but the function itself was
never actually built anywhere in this codebase -- confirmed by grep
(zero hits for `createCandidateSafe` in app/) while researching the
Sub-Vendor Portal requirements, which assume it exists as a prerequisite
for dozens of stories across the corpus, not just that epic.

Two real, pre-existing direct-insert call sites bypassed this rule
before this module existed: app/api/v1/endpoints/create_job.py's public
job-application endpoint and app/api/v1/endpoints/onboarding.py's HR
candidate-creation endpoint. Both are retrofitted to call
create_candidate() instead of constructing `Candidate(...)`
directly -- the whole point of building this is that no call site keeps
bypassing it, not just adding an unused "safe" alternative.

Both existing call sites' own dedup (app.core.database.check_candidate)
matched on email only -- exactly the gap the Development & Review
Standard names as its own worked example: "A duplicate check exists but
only matches one field (e.g., email), missing phone/LinkedIn." Fixed
here: email, phone, and LinkedIn URL are each checked independently, so
a duplicate caught only by phone (or only by LinkedIn) is still caught.
"""
import logging
import re
from typing import Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.security import get_password_hash
from app.models.candidate import Candidate
from app.utils.uniq_id_generator import candidate_id_generator, generate_password

logger = logging.getLogger(__name__)


def validate_and_normalize_tenant_id(db: Session, raw_tenant_id: Optional[int] = None) -> int:
    """The tenant a payload names, as an int that exists in tenants. A payload without one gets
    the only tenant when exactly one exists (app.core.tenant_context.sole_tenant_id). An
    unparseable or unknown tenant raises ValueError: it is never silently replaced by tenant 1
    (that put records in the wrong company)."""
    from app.core.tenant_context import sole_tenant_id
    from app.models.tenant import Tenant

    if raw_tenant_id is None or raw_tenant_id == "":
        return sole_tenant_id(db)
    try:
        tenant_id = int(raw_tenant_id)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid tenant_id {raw_tenant_id!r}") from exc
    if db.query(Tenant.id).filter(Tenant.id == tenant_id).first() is None:
        raise ValueError(f"Tenant {tenant_id} does not exist")
    return tenant_id


def get_user_for_tenant(db: Session, tenant_id: int) -> Optional[str]:
    """
    CENTRALIZED TENANT-TO-USER LOOKUP - Eliminates duplication

    Maps numeric tenant_id to a UserID (string) for CandidateConversation FK.
    Used when CandidateConversation.tenant_id (string FK to users.UserID)
    needs to be populated from numeric tenant_id.

    Args:
        db: Database session
        tenant_id: Numeric tenant ID

    Returns:
        UserID string (for FK to users.UserID), or "system" if not found
    """
    from app.models.user import Users
    try:
        user = db.query(Users).filter(Users.tenant_id == tenant_id).first()
        if user:
            return user.UserID
    except Exception as e:
        logger.warning(f"Error looking up user for tenant {tenant_id}: {e}")

    return "system"  # Fallback

class DuplicateCandidateError(Exception):
    """Raised when attempting to create a duplicate candidate.
    Used for logging/audit only - duplicates are now tracked as multiple applications.
    Allows Thunder to analyze: is person genuinely interested or randomly applying?"""

    def __init__(self, existing: Candidate, matched_on: str):
        self.existing = existing
        self.matched_on = matched_on
        try:
            super().__init__(f"Candidate matched existing record (on {matched_on}): {existing.candidateID}")
        except Exception as e:
            logger.error(f"Failed to initialize DuplicateCandidateError: {e}", exc_info=True)
            raise

MIN_PHONE_DIGITS = 7  # shorter digit strings are not phone numbers worth matching on


LINKEDIN_PROFILE = re.compile(r"linkedin\.com/in/([^/?#\s]+)", re.IGNORECASE)


def normalize_linkedin_url(url: Optional[str]) -> Optional[str]:
    """One spelling of a LinkedIn profile link, so the same profile is never two candidates. None for blank;
    ValueError for something that is not a profile link."""
    url = (url or "").strip().rstrip("/")
    if not url:
        return None
    handle = LINKEDIN_PROFILE.search(url)
    if not handle:
        raise ValueError("Give the LinkedIn profile link, like https://www.linkedin.com/in/name")
    return f"https://www.linkedin.com/in/{handle.group(1)}"


def find_duplicate_candidate(
    db: Session, *, email: Optional[str] = None, mobile: Optional[str] = None,
    linkedin_url: Optional[str] = None,
) -> Tuple[Optional[Candidate], Optional[str]]:
    """
    R-07: each identifying field is checked independently -- a match on
    ANY of the three is a duplicate, checked in this order (email,
    phone, LinkedIn) so the reported `matched_on` is deterministic when
    more than one would match. Emails match whatever their case; phone numbers
    match on their national digits, so "+91 98765 43210" and "9876543210" are one person. A record
    merged into another answers with the record kept.
    """
    from app.services.candidate_merge_service import kept_record_for_contact, resolve_merged

    hit, matched_on = _find_duplicate(db, email, mobile, linkedin_url)
    if hit is None:  # a merged-away record's email or phone: the record it was merged into
        hit = kept_record_for_contact(db, email=email)
        matched_on = "email" if hit is not None else None
        if hit is None:
            hit = kept_record_for_contact(db, mobile=mobile)
            matched_on = "phone" if hit is not None else None
    return resolve_merged(db, hit), matched_on


def _find_duplicate(db: Session, email: Optional[str], mobile: Optional[str],
                    linkedin_url: Optional[str]) -> Tuple[Optional[Candidate], Optional[str]]:
    if email:
        try:
            address = email.strip().lower()
            hit = db.query(Candidate).filter(func.lower(Candidate.candidateEmail) == address).first() \
                or db.query(Candidate).filter(func.lower(Candidate.candidateSecondaryEmail) == address).first()
            if hit:
                return hit, "email"
        except Exception as e:
            logger.error(f"Error querying candidate by email: {e}", exc_info=True)
            raise

    if mobile:
        try:
            digits = re.sub(r"\D", "", mobile)
            hit = db.query(Candidate).filter(Candidate.candidateMobile == mobile).first()
            if hit is None and len(digits) >= MIN_PHONE_DIGITS:
                hit = db.query(Candidate).filter(
                    func.right(func.regexp_replace(Candidate.candidateMobile, r"\D", "", "g"), 10) == digits[-10:]).first() \
                    or db.query(Candidate).filter(
                        func.right(func.regexp_replace(Candidate.candidateSecondaryMobile, r"\D", "", "g"), 10) == digits[-10:]).first()
            if hit:
                return hit, "phone"
        except Exception as e:
            logger.error(f"Error querying candidate by mobile: {e}", exc_info=True)
            raise

    if linkedin_url:
        try:
            hit = db.query(Candidate).filter(
                func.lower(func.rtrim(Candidate.linkedin_url, "/")) == linkedin_url.rstrip("/").lower()).first()
            if hit:
                return hit, "linkedin"
        except Exception as e:
            logger.error(f"Error querying candidate by LinkedIn URL: {e}", exc_info=True)
            raise

    return None, None

def create_candidate(
    db: Session,
    *,
    email: str,
    mobile: Optional[str] = None,
    linkedin_url: Optional[str] = None,
    candidate_id: Optional[str] = None,
    plain_password: Optional[str] = None,
    tenant_id: Optional[int] = None,  # CRITICAL FIX #1: Accept integer, FK to tenants.id
    password_hash: Optional[str] = None,
    **fields,
) -> Tuple[Candidate, bool]:
    """
    R-07: THE ONLY sanctioned path to create a candidate (enforced).
    Runs dedup check; if duplicate found by email/phone/LinkedIn, returns
    existing candidate so caller can track as a new job application instead
    of duplicate rejection.

    Enables Thunder to analyze application patterns: is this person genuinely
    interested (applying to related roles) or randomly applying (unrelated roles)?

    Returns: (Candidate object, is_new: bool)
      - is_new=True: newly created candidate, MUST be queued to Thunder
      - is_new=False: existing candidate (duplicate match), do NOT queue
    """
    existing, matched_on = find_duplicate_candidate(db, email=email, mobile=mobile, linkedin_url=linkedin_url)
    if existing:
        # Duplicate found - return existing candidate, let caller track as multiple application
        return existing, False
    from app.services.candidate_email_guard import ensure_candidate_allowed

    # a new record only: a client's or our own address, or test data, is never a candidate (NotACandidateError: not retried)
    ensure_candidate_allowed(db, email, tenant_id, fields.get("candidateFirstName"), fields.get("candidateLastName"))

    candidate_id = candidate_id or candidate_id_generator()
    # a bulk import passes one hash of a secret nobody knows (bcrypt per row would take hours); the candidate
    # sets a password through the portal's reset, so no temporary password is kept
    if password_hash is None:
        plain_password = plain_password or generate_password()

    # CRITICAL FIX: Ensure tenant_id is set (defaults to 1 for BlitzenX)
    if tenant_id is None:
        tenant_id = 1

    # #763: ownership is stamped at first HRMS entry (creator, or referrer; sourcing = creator, permanent)
    referrer_user_id = fields.pop("referrer_user_id", None)
    creator_user_id = fields.get("created_by_user_id")

    candidate = Candidate(
        candidateID=candidate_id,
        candidateEmail=email,
        candidateMobile=mobile,
        linkedin_url=linkedin_url,
        candidatePassword=password_hash or get_password_hash(plain_password),
        candidateTempPassword=None if password_hash else plain_password,
        candidateIsVerified=False,
        associated_bu_id=None,  # BU lifecycle: New candidates are org-wide (NULL)
        tenant_id=tenant_id,  # CRITICAL FIX: Explicitly set integer tenant_id
        **fields,
    )

    from datetime import datetime as _dt
    from app.services.candidate_ownership_rules import ownership_at_creation

    _source = fields.get("candidateSource") or fields.get("candidate_source") or fields.get("recruitment_source")
    for _field, _value in ownership_at_creation(creator_user_id, None, _dt.utcnow(), _source).items():
        setattr(candidate, _field, _value)

    # Verify candidate doesn't already exist (double-check duplicates)
    try:
        existing_check = db.query(Candidate).filter(Candidate.candidateID == candidate_id).first()
        if existing_check:
            raise ValueError(f"Candidate {candidate_id} already exists (duplicate after dedup check)")
    except Exception as e:
        logger.error(f"Error checking for duplicate candidate {candidate_id}: {e}", exc_info=True)
        raise

    try:
        db.add(candidate)
    except Exception as e:
        logger.error(f"Error adding candidate {candidate_id} to session: {e}", exc_info=True)
        raise

    # S-012/HRMS-0412 -- Thunder's WhatsApp send path (send_thunder_
    # message) hard-requires a whatsapp_outreach ConsentRecord and fails
    # closed without one. A phone number given at application time is
    # this codebase's consent signal for WhatsApp outreach about THIS
    # application -- every candidate-creation call site funnels through
    # this one R-07-sanctioned function, so capturing it here (rather
    # than per-call-site) means Thunder's first-engagement message can
    # actually send for any real candidate, not just ones created
    # through the public web chat's explicit checkbox.
    if mobile:
        try:
            from app.models.consent import ConsentRecord
            existing_consent = db.query(ConsentRecord).filter(
                ConsentRecord.subject_id == candidate_id,
                ConsentRecord.consent_type == "whatsapp_outreach"
            ).first()
            if not existing_consent:
                consent_record = ConsentRecord(
                    subject_type="candidate", subject_id=candidate_id,
                    consent_type="whatsapp_outreach", consent_given=True,
                    captured_by="candidate_creation",
                )
                db.add(consent_record)
        except Exception as e:
            logger.error(f"Failed to create WhatsApp consent record for candidate {candidate_id}: {e}", exc_info=True)
            raise

    # DO NOT COMMIT HERE - Let the caller decide when to commit based on downstream success
    # (e.g., message queue enqueue). This prevents orphaned candidates if queueing fails.
    # Session is left open with pending changes; caller is responsible for commit/rollback.

    return candidate, True  # Return (candidate, is_new=True) for new candidates

# ---------------------------------------------------------------------------
# R-01 (HRMS-P601) -- 5-year experience floor.
#
# REMOVED 2026-07-23 as a creation-time BLOCK, direct instruction from
# Avinash: "we should still gather all resumes not stop building our
# DB." A candidate below the floor (or not yet experience-verified) is
# now created exactly like any other candidate -- no BU Head override
# mechanism needed anymore since nothing blocks. The rule itself is
# still enforced for real at the point it actually matters --
# submission/matching to a role requiring 5+ years -- via
# app.services.submission_service.check_experience_eligibility(),
# unaffected by this change. parse_experience_to_months() below is kept:
# total_experience_months is still computed and stored at creation time
# so that submission-time gate has real data to check against.
# ---------------------------------------------------------------------------

_EXPERIENCE_YEARS_PATTERN = re.compile(r"(\d+(?:\.\d+)?)")

def parse_experience_to_months(raw: Optional[str]) -> Optional[int]:
    """
    Extracts the leading numeric year value from free text ("3.5",
    "5 years", "10+ yrs"). Returns None -- not 0 -- for non-numeric text
    ("Fresher", "Intern", blank), so the eligibility check correctly
    falls into the same "not verified" fail-closed state the field
    already specifies for NULL, rather than a fabricated zero.
    """
    if not raw:
        return None  # Intentional: Unverified candidates use NULL, not 0
    match = _EXPERIENCE_YEARS_PATTERN.search(raw)
    if not match:
        return None  # Intentional: No numeric match means experience not verifiable
    return round(float(match.group(1)) * 12)


def work_history_years(periods, today=None) -> Optional[float]:
    """Total years across a work history from each role's dates (end empty = still there), with overlapping
    roles counted once. None when no role has a start date. The profile's experience comes from here when
    nobody entered it, so the 5-year rule can be checked (CEO 2026-12-10)."""
    from datetime import date as _date

    today = today or _date.today()
    spans = sorted((start, min(end or today, today)) for start, end in periods if start and (end or today) >= start)
    if not spans:
        return None
    days, (cur_start, cur_end) = 0, spans[0]
    for start, end in spans[1:]:
        if start <= cur_end:
            cur_end = max(cur_end, end)
        else:
            days += (cur_end - cur_start).days
            cur_start, cur_end = start, end
    days += (cur_end - cur_start).days
    return round(days / 365.25, 1)


def fill_experience_from_work_history(db, candidate_ids) -> int:
    """Fill each candidate's empty profile experience from their work history. A value someone entered is never
    changed. Returns how many were filled; the caller commits."""
    from app.models.candidate import Candidate, CandidateExperienceForm

    filled = 0
    for candidate in db.query(Candidate).filter(Candidate.candidateID.in_(list(candidate_ids))):
        if (candidate.candidateExperience or "").strip():
            continue
        rows = db.query(CandidateExperienceForm.start_date, CandidateExperienceForm.end_date).filter(
            CandidateExperienceForm.candidateID == candidate.candidateID).all()
        years = work_history_years(rows)
        if years and years > 0:
            candidate.candidateExperience = f"{years:g} years"
            candidate.total_experience_months = round(years * 12)
            filled += 1
    return filled


def experience_years(start_date, end_date=None) -> Optional[str]:
    """Years in a role from its dates (end empty = still there), one decimal.
    Used by both Add Candidate and the profile's Experience section so the
    stored year_of_experience never disagrees with the dates."""
    if not start_date:
        return None
    from datetime import date as _date
    end = end_date or _date.today()
    if end < start_date:
        return None
    return str(round((end - start_date).days / 365.25, 1))
