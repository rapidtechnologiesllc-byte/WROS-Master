"""A candidate's resume that arrived by email: stored like an HR upload, parsed, and used to fill the
profile sections that are still empty (Skills, Education, Experience, Certifications).

Used by the HRMS mailbox (a resume forwarded by staff) and by Thunder (a resume the candidate
attached to a reply). A section a recruiter or an earlier resume already filled is never touched:
only an empty section is filled, so nothing anyone entered is overwritten.
"""
import logging
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.models.candidate import Candidate, CandidateEducationForm, CandidateExperienceForm
from app.models.candidate_profile_extras import CandidateCertification, CandidateLicense, CandidateProfileSkill
from app.models.document import CandidateDocument

logger = logging.getLogger(__name__)

RESUME_DOCUMENT_TYPE = "resume"
FIRST_READS_PER_RUN = 50  # resumes fetched from SharePoint per hourly run (the job has 300 s)


def has_resume(db: Session, candidate_id: str) -> bool:
    """A resume document is on file (what the profile's Resume section shows)."""
    return db.query(CandidateDocument.id).filter(
        CandidateDocument.candidate_id == candidate_id,
        CandidateDocument.document_type == RESUME_DOCUMENT_TYPE,
        CandidateDocument.is_deleted.isnot(True),
    ).first() is not None


def save_parsed_resume(db: Session, candidate: Candidate, text: str,
                       total_experience_years: Any = None) -> Dict[str, Any]:
    """Parse the resume text into candidate_resume_parsed (one row per candidate, replaced) and
    return the parsed fields. Flushes; the caller commits."""
    from app.models.candidate_resume_parsed import PARSER_VERSION, CandidateResumeParsed
    from app.services.resume_completeness_service import calculate_resume_completeness
    from app.services.resume_parser_slm import ResumeSLM

    parsed = ResumeSLM.parse_resume(text)
    row = db.query(CandidateResumeParsed).filter_by(candidate_id=candidate.candidateID).first()
    if row is None:
        row = CandidateResumeParsed(candidate_id=candidate.candidateID, tenant_id=str(candidate.tenant_id))
        db.add(row)
    years = total_experience_years if isinstance(total_experience_years, (int, float)) else None
    if years is None and isinstance(parsed.get("total_experience_years"), (int, float)):
        years = parsed["total_experience_years"]  # "12+ years of experience" in the resume
    row.raw_text, row.full_name, row.email, row.phone = text, parsed["full_name"], parsed["email"], parsed["phone"]
    row.current_title, row.current_employer = parsed["current_title"], parsed["current_employer"]
    row.work_history, row.education, row.skills = parsed["work_history"], parsed["education"], parsed["skills"]
    row.certifications, row.languages = parsed["certifications"], parsed["languages"]
    row.total_experience_years = years
    row.total_experience_months = round(years * 12) if years is not None else None
    row.parsed_at = datetime.utcnow()
    row.parser_version = PARSER_VERSION
    db.flush()
    score = calculate_resume_completeness(row)
    row.resume_completeness_score, row.score_calculated_at = score, datetime.utcnow()
    candidate.resume_completeness_score = score
    return parsed


def _month(value: Optional[str]) -> Optional[date]:
    """'YYYY-MM' (the parser's format) as the first of that month."""
    if not value:
        return None
    try:
        year, month = str(value)[:7].split("-")
        return date(int(year), int(month), 1)
    except ValueError:
        logger.warning(f"[ResumeIntake] ignoring unreadable resume date {value!r}")
        return None


def fill_empty_sections(db: Session, candidate: Candidate, parsed: Dict[str, Any]) -> List[str]:
    """Fill each empty profile section from the parsed resume. Returns the sections filled.
    Flushes; the caller commits."""
    from app.services.candidate_service import experience_years

    candidate_id = candidate.candidateID
    filled: List[str] = []

    # The profile's total experience is what the 5-year rule reads (total_experience_months follows
    # candidateExperience): a resume that states it fills an empty profile, so a known candidate is never blocked
    # as "experience unknown" (#678, CEO 2026-12-10: "Experience info should come from profile")
    if not (candidate.candidateExperience or "").strip():
        from app.models.candidate_resume_parsed import CandidateResumeParsed

        stored = db.query(CandidateResumeParsed.total_experience_years).filter_by(candidate_id=candidate_id).scalar()
        years = stored if isinstance(stored, (int, float)) else parsed.get("total_experience_years")
        if isinstance(years, (int, float)) and years > 0:
            candidate.candidateExperience = f"{years:g} years"
            candidate.total_experience_months = round(years * 12)
            filled.append("Experience (years)")

    education = [e for e in parsed.get("education") or [] if isinstance(e, dict) and (e.get("institution") or e.get("degree"))]
    if education and not db.query(CandidateEducationForm.formID).filter(
            CandidateEducationForm.candidateID == candidate_id).first():
        for entry in education:
            db.add(CandidateEducationForm(
                candidateID=candidate_id, education_institute=entry.get("institution"), degree=entry.get("degree"),
                field_of_study=entry.get("field"),
                year_of_passing=str(entry["graduation_year"]) if entry.get("graduation_year") else None,
            ))
        filled.append("Education")

    jobs = [j for j in parsed.get("work_history") or [] if isinstance(j, dict) and (j.get("employer") or j.get("title"))]
    if jobs and not db.query(CandidateExperienceForm.formID).filter(
            CandidateExperienceForm.candidateID == candidate_id).first():
        for job in jobs:
            start, end = _month(job.get("start_date")), _month(job.get("end_date"))
            db.add(CandidateExperienceForm(
                candidateID=candidate_id, company_name=job.get("employer"), job_title=job.get("title"),
                start_date=start, end_date=end, year_of_experience=experience_years(start, end),
                responsibilities=job.get("description"),
            ))
        filled.append("Experience")

    skills = [str(s).strip() for s in parsed.get("skills") or [] if str(s).strip()]
    if skills and not db.query(CandidateProfileSkill.id).filter(
            CandidateProfileSkill.candidate_id == candidate_id).first():
        for index, name in enumerate(skills):
            db.add(CandidateProfileSkill(candidate_id=candidate_id, name=name[:255], is_primary=index == 0))
        if not candidate.candidateSkills:
            candidate.candidateSkills = ", ".join(skills)
        filled.append("Skills")

    certifications = [c for c in parsed.get("certifications") or [] if isinstance(c, dict) and c.get("name")]
    if certifications and not db.query(CandidateCertification.id).filter(
            CandidateCertification.candidate_id == candidate_id).first():
        for cert in certifications:
            db.add(_certification(db, candidate, cert))
        filled.append("Certifications")

    licenses = [x for x in parsed.get("licenses") or [] if isinstance(x, dict) and x.get("name")]
    if licenses and not db.query(CandidateLicense.id).filter(CandidateLicense.candidate_id == candidate_id).first():
        for item in licenses:
            db.add(_license(candidate_id, item))
        filled.append("Licenses & designations")

    db.flush()
    if filled:
        logger.info(f"[ResumeIntake] {candidate_id}: filled {filled} from the resume")
    return filled



def _certification(db: Session, candidate: Candidate, cert: Dict[str, Any]) -> CandidateCertification:
    """A certification read from a resume, under the catalogue's name when it is the same certificate (#667);
    otherwise kept as written and unlinked, for review (a resume never adds to the catalogue)."""
    from app.services.certification_catalog import match

    entry = match(db, candidate.tenant_id, cert["name"])
    return CandidateCertification(candidate_id=candidate.candidateID,
                                  name=(entry.cert_name if entry else str(cert["name"]))[:255],
                                  certification_id=entry.id if entry else None,
                                  organization=cert.get("issuer") or (entry.issuer if entry else None))


def _held(db: Session, candidate: Candidate, present, name: str) -> bool:
    """Already on the profile: the same text, or the same catalogue entry under its catalogue name."""
    from app.services.certification_catalog import match

    if any(_same(p.name, name) for p in present):
        return True
    entry = match(db, candidate.tenant_id, name)
    return entry is not None and any(p.certification_id == entry.id for p in present)


def _license(candidate_id: str, item: Dict[str, Any]) -> CandidateLicense:
    from app.models.candidate_profile_extras import LICENSE_KINDS, LICENSE_STATUSES

    return CandidateLicense(candidate_id=candidate_id, name=str(item["name"])[:255],
                            kind=item.get("kind") if item.get("kind") in LICENSE_KINDS else "LICENSE",
                            status=item.get("status") if item.get("status") in LICENSE_STATUSES else "ACTIVE",
                            issuer=item.get("issuer"), regions=item.get("regions"))

def fix_profile(db: Session, candidate: Candidate, parsed: Dict[str, Any]) -> List[str]:
    """What the resume settles on the profile itself (CEO 2026-12-09: "fix all the candidates"): a name that is a resume
    heading ("Professional Summary") or empty becomes the resume's name; an empty location, title or experience is
    filled. Never overwrites what a person typed. Flushes; returns what changed."""
    from app.services.resume_parser_slm import ResumeSLM

    changed: List[str] = []
    current = f"{candidate.candidateFirstName or ''} {candidate.candidateLastName or ''}".strip()
    name = (parsed.get("full_name") or "").strip()
    if name and not ResumeSLM.NOT_A_NAME.search(name) and (not current or ResumeSLM.NOT_A_NAME.search(current)):
        parts = name.split()
        candidate.candidateFirstName, candidate.candidateLastName = parts[0], " ".join(parts[1:]) or None
        changed.append("Name")
    if not (candidate.candidateCurrentLocation or "").strip() and parsed.get("location"):
        candidate.candidateCurrentLocation = str(parsed["location"])[:512]
        changed.append("Location")
    if not (candidate.candidateJobTitle or "").strip() and parsed.get("current_title"):
        candidate.candidateJobTitle = str(parsed["current_title"])[:512]
        changed.append("Title")
    years = parsed.get("total_experience_years")
    if not (candidate.candidateExperience or "").strip() and isinstance(years, (int, float)) and years > 0:
        candidate.candidateExperience = f"{years:g} years"
        changed.append("Experience years")
    db.flush()
    return changed


def read_resume_file(db: Session, candidate: Candidate, name: str, content: bytes) -> List[str]:
    """A resume file just stored for the candidate (a screen upload): kept as text, parsed, and used to fill what is
    still empty, as for a resume that arrives by email. Raises ValueError for a file with no readable text. Flushes."""
    from app.services.resume_text import extract_text

    parsed = save_parsed_resume(db, candidate, extract_text(name, content))
    return fill_empty_sections(db, candidate, parsed) + fix_profile(db, candidate, parsed)


def _stored_resume_bytes(document: CandidateDocument) -> bytes:
    import requests

    from app.core.graph_auth import get_graph_token
    from app.services import document_service

    if not document.sharepoint_file_id:
        raise ValueError(f"document {document.id} has no SharePoint file id")
    response = requests.get(
        f"https://graph.microsoft.com/v1.0/drives/{document_service.SHAREPOINT_DRIVE_ID}/items/"
        f"{document.sharepoint_file_id}/content",
        headers={"Authorization": f"Bearer {get_graph_token()}"}, timeout=60, allow_redirects=True)
    if not response.ok:
        raise RuntimeError(f"SharePoint answered HTTP {response.status_code} for document {document.id}")
    return response.content


def unread_resumes(db: Session):
    """The newest resume of each candidate whose resume was never read (uploaded on a screen before 2026-12-09)."""
    from app.models.candidate_resume_parsed import CandidateResumeParsed

    read = db.query(CandidateResumeParsed.candidate_id)
    rows = (db.query(CandidateDocument).filter(CandidateDocument.document_type == RESUME_DOCUMENT_TYPE,
                                               CandidateDocument.is_deleted.isnot(True),
                                               CandidateDocument.candidate_id.notin_(read))
            .order_by(CandidateDocument.candidate_id, CandidateDocument.id.desc()).all())
    newest = {}
    for row in rows:
        newest.setdefault(row.candidate_id, row)
    return list(newest.values())


def _same(a: Any, b: Any) -> bool:
    return str(a or "").strip().lower() == str(b or "").strip().lower()


def refresh_from_resume(db: Session, row) -> List[str]:
    """Read a resume on file again with the current parser. What the older parser wrote goes (a row is the parser's only
    if it still reads exactly as parsed); what a person typed stays; what was missed is added. Flushes."""
    from app.services.candidate_service import experience_years

    candidate = db.get(Candidate, row.candidate_id)
    old = {"jobs": [j for j in row.work_history or [] if isinstance(j, dict)],
           "education": [e for e in row.education or [] if isinstance(e, dict)],
           "skills": [str(s) for s in row.skills or []], "certifications": [c for c in row.certifications or [] if isinstance(c, dict)]}
    cid = row.candidate_id
    if candidate is None:
        return []
    parsed = save_parsed_resume(db, candidate, row.raw_text, row.total_experience_years)

    forms = db.query(CandidateExperienceForm).filter(CandidateExperienceForm.candidateID == cid).all()
    for form in forms:
        if any(_same(form.company_name, j.get("employer")) and _same(form.job_title, j.get("title")) for j in old["jobs"]):
            db.delete(form)
    schools = db.query(CandidateEducationForm).filter(CandidateEducationForm.candidateID == cid).all()
    for form in schools:
        if any(_same(form.education_institute, e.get("institution")) and _same(form.degree, e.get("degree")) for e in old["education"]):
            db.delete(form)
    skills = db.query(CandidateProfileSkill).filter(CandidateProfileSkill.candidate_id == cid).all()
    for skill in skills:
        if any(_same(skill.name, s) for s in old["skills"]):
            db.delete(skill)
    certifications = db.query(CandidateCertification).filter(CandidateCertification.candidate_id == cid).all()
    for certificate in certifications:
        if any(_same(certificate.name, c.get("name")) for c in old["certifications"]):
            db.delete(certificate)
    db.flush()

    added: List[str] = []
    present = db.query(CandidateExperienceForm).filter(CandidateExperienceForm.candidateID == cid).all()
    for job in parsed.get("work_history") or []:
        if isinstance(job, dict) and (job.get("employer") or job.get("title")) and not any(
                _same(p.company_name, job.get("employer")) and _same(p.job_title, job.get("title")) for p in present):
            start, end = _month(job.get("start_date")), _month(job.get("end_date"))
            db.add(CandidateExperienceForm(candidateID=cid, company_name=job.get("employer"), job_title=job.get("title"), start_date=start,
                                           end_date=end, year_of_experience=experience_years(start, end), responsibilities=job.get("description")))
            added.append("Experience")
    present = db.query(CandidateEducationForm).filter(CandidateEducationForm.candidateID == cid).all()
    for entry in parsed.get("education") or []:
        if isinstance(entry, dict) and (entry.get("institution") or entry.get("degree")) and not any(
                _same(p.education_institute, entry.get("institution")) and _same(p.degree, entry.get("degree")) for p in present):
            db.add(CandidateEducationForm(candidateID=cid, education_institute=entry.get("institution"), degree=entry.get("degree"),
                                          field_of_study=entry.get("field"),
                                          year_of_passing=str(entry["graduation_year"]) if entry.get("graduation_year") else None))
            added.append("Education")
    present = db.query(CandidateProfileSkill).filter(CandidateProfileSkill.candidate_id == cid).all()
    has_primary = any(p.is_primary for p in present)
    for name in parsed.get("skills") or []:
        name = str(name).strip()
        if name and not any(_same(p.name, name) for p in present):
            db.add(CandidateProfileSkill(candidate_id=cid, name=name[:255], is_primary=not has_primary))
            has_primary = True
            added.append("Skills")
    if ", ".join(old["skills"]) == (candidate.candidateSkills or "") and parsed.get("skills"):
        candidate.candidateSkills = ", ".join(str(s) for s in parsed["skills"])
    present = db.query(CandidateCertification).filter(CandidateCertification.candidate_id == cid).all()
    for certificate in parsed.get("certifications") or []:
        if isinstance(certificate, dict) and certificate.get("name") and not _held(db, candidate, present, certificate["name"]):
            db.add(_certification(db, candidate, certificate))
            added.append("Certifications")
    present_licenses = db.query(CandidateLicense).filter(CandidateLicense.candidate_id == cid).all()
    for item in parsed.get("licenses") or []:
        if isinstance(item, dict) and item.get("name") and not any(_same(p.name, item["name"]) for p in present_licenses):
            db.add(_license(cid, item))
            added.append("Licenses & designations")
    added += fix_profile(db, candidate, parsed)
    db.flush()
    return sorted(set(added))


def run_resume_refresh_job(db: Session, limit: int = 200) -> Dict[str, int]:
    """Every resume read by an older parser is read again (existing candidates get what new ones get). Commits per
    candidate; a resume that fails stays on the older version and is retried, and the others carry on."""
    from app.models.candidate_resume_parsed import PARSER_VERSION, CandidateResumeParsed

    ids = [r[0] for r in db.query(CandidateResumeParsed.id).filter(CandidateResumeParsed.parser_version != PARSER_VERSION,
                                                                   CandidateResumeParsed.raw_text.isnot(None)).limit(limit).all()]
    refreshed = failed = 0
    for row_id in ids:
        try:
            refresh_from_resume(db, db.get(CandidateResumeParsed, row_id))
            db.commit()
            refreshed += 1
        except Exception as exc:
            db.rollback()
            failed += 1
            logger.error(f"[ResumeIntake] resume row {row_id} could not be read again: {exc}", exc_info=True)
    # resumes on file that were never read (screen uploads before 2026-12-09): read once, from SharePoint
    first_read = unreadable = 0
    for document in unread_resumes(db)[:max(min(limit - refreshed - failed, FIRST_READS_PER_RUN), 0)]:
        candidate = None
        try:
            candidate = db.get(Candidate, document.candidate_id)
            if candidate is None:
                continue
            read_resume_file(db, candidate, document.original_filename or document.stored_filename,
                             _stored_resume_bytes(document))
            db.commit()
            first_read += 1
        except ValueError as exc:  # no text layer (a scan) or an unsupported file: recorded as read, never fetched again
            db.rollback()
            from app.models.candidate_resume_parsed import CandidateResumeParsed

            if candidate is not None:
                db.add(CandidateResumeParsed(candidate_id=candidate.candidateID, tenant_id=str(candidate.tenant_id),
                                             raw_text=None, parsed_at=datetime.utcnow()))
                db.commit()
            unreadable += 1
            logger.warning(f"[ResumeIntake] resume document {document.id} has no readable text: {exc}")
        except Exception as exc:
            db.rollback()
            failed += 1
            logger.error(f"[ResumeIntake] resume document {document.id} could not be read: {exc}", exc_info=True)
    if refreshed or failed or first_read or unreadable:
        logger.info(f"[ResumeIntake] resumes read again: {refreshed} refreshed, {first_read} read for the first time, "
                    f"{unreadable} without text, {failed} failed")
    return {"refreshed": refreshed, "first_read": first_read, "unreadable": unreadable, "failed": failed}


def store_resume_document(db: Session, candidate: Candidate, name: str, content: bytes, uploaded_by: str,
                          uploaded_by_user_id: Optional[str], uploaded_by_name: str) -> Optional[CandidateDocument]:
    """Upload the resume like the HR resume upload does (SharePoint + candidate_documents) and
    commit. uploaded_by is the document's uploader (a user or candidate id); uploaded_by_user_id
    the staff user for the candidate's history (None when the candidate sent it). Returns None when document storage is not configured (the caller says so to a human);
    raises RuntimeError when Graph or SharePoint fails."""
    from fastapi import HTTPException

    from app.core.graph_auth import GraphServiceAuth, get_graph_token
    from app.services import document_service
    from app.services.candidate_activity_service import log_resume_uploaded
    from app.services.virus_scan_service import scan_document_content

    if not (GraphServiceAuth.is_configured() and document_service.SHAREPOINT_SITE_ID
            and document_service.SHAREPOINT_DRIVE_ID):
        return None
    service = document_service.DocumentService(db)
    filename = service.generate_unique_filename(name, candidate.candidateID, RESUME_DOCUMENT_TYPE)
    try:
        stored = service.upload_to_sharepoint(get_graph_token(), candidate.candidateID, RESUME_DOCUMENT_TYPE,
                                              content, filename)
    except HTTPException as exc:
        raise RuntimeError(f"Resume upload for {candidate.candidateID} failed: {exc.detail}") from exc
    extension = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    document = service.save_document_metadata(
        candidate_id=candidate.candidateID, document_type=RESUME_DOCUMENT_TYPE, original_filename=name,
        unique_filename=filename, file_size=len(content), file_extension=extension, sharepoint_data=stored,
        uploaded_by=uploaded_by)
    scan_document_content(document, content)
    log_resume_uploaded(db, candidate.candidateID, name, len(content) / (1024 * 1024),
                        uploaded_by_user_id=uploaded_by_user_id, uploaded_by_name=uploaded_by_name)
    db.commit()
    return document
