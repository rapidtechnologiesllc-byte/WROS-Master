"""POST /candidates/resume/parse: read a resume for the Create Candidate and Edit Candidate screens.

The screens used to read resumes in the browser with their own heuristics, which flattened every PDF page into one
line: name, email and phone came through, Education, Experience and Certifications never did (CEO 2026-12-09). The
backend reads every resume now, with the same reader and parser the mailbox and Thunder use, so a resume reads the same
whichever way it arrives. Nothing is saved: the screen fills its form, and the person reviews it before saving.
"""
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_resource_permission, require_role_template_permission
from app.core.logging import logger
from app.core.tenant_context import tenant_id_of
from app.services.document_service import DOCUMENT_TYPES

router = APIRouter(prefix="/candidates", tags=["candidates"])

MAX_BYTES = DOCUMENT_TYPES["resume"]["max_size"]
READABLE = (".pdf", ".docx")


def _name_parts(full_name: Optional[str]):
    parts = (full_name or "").split()
    if not parts:
        return None, None, None
    if len(parts) == 1:
        return parts[0], None, None
    return parts[0], " ".join(parts[1:-1]) or None, parts[-1]


@router.post(
    "/resume/parse",
    summary="Read a resume (PDF or Word) into candidate fields; nothing is saved",
    dependencies=[Depends(require_role_template_permission("candidates", "can_create"))],
)
async def parse_resume_file(file: UploadFile = File(...), db: Session = Depends(get_db),
                            current_user=Depends(get_current_user)):
    from app.services.candidate_email_guard import not_a_candidate_reason
    from app.services.resume_parser_slm import ResumeSLM
    from app.services.resume_text import extract_text

    name = file.filename or "resume"
    if not name.lower().endswith(READABLE):
        raise HTTPException(status_code=400, detail="Auto-fill reads PDF and Word (.docx) resumes. "
                                                    "Save a .doc as .docx or PDF, or fill the form by hand.")
    content = await file.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise HTTPException(status_code=400, detail=f"The resume is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    try:
        text = extract_text(name, content)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    parsed = ResumeSLM.parse_resume(text)
    first, middle, last = _name_parts(parsed.get("full_name"))
    warning = not_a_candidate_reason(db, parsed.get("email"), tenant_id_of(current_user), first, last) \
        if parsed.get("email") else None
    logger.info(f"[ResumeParse] {name}: jobs={len(parsed['work_history'])} education={len(parsed['education'])} "
                f"certifications={len(parsed['certifications'])} skills={len(parsed['skills'])}")
    return {**parsed, "first_name": first, "middle_name": middle, "last_name": last, "warning": warning}


@router.get(
    "/{candidate_id}/resume-versions",
    dependencies=[Depends(require_resource_permission("candidates", "view"))],
)
def candidate_resume_versions(candidate_id: str, db: Session = Depends(get_db),
                              current_user=Depends(get_current_user)):
    """Every resume the candidate has, newest first, dated, each compared with the one before (same resume, or what
    changed in the jobs, title, skills, education and certifications)."""
    from app.models.candidate import Candidate
    from app.services.resume_versions import list_versions

    candidate = db.query(Candidate).filter(Candidate.candidateID == candidate_id,
                                           Candidate.tenant_id == current_user.tenant_id).first()
    if candidate is None:
        raise HTTPException(status_code=404, detail="Candidate not found")
    return list_versions(db, candidate_id)
