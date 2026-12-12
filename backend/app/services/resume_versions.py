"""Dated resume versions for a candidate, and what changed between them.

Each resume file a candidate has is one version: its file name, the date it reached us, and the career details read from
it. Two versions with the same normalised text are the same resume; otherwise the comparison lists what changed in the
jobs, title, experience, skills, education and certifications. Nothing here changes the candidate's profile: the profile
still follows the latest read (candidate_resume_intake). Versions are recorded at each read, and older files are read
once by backfill_versions.
"""
import hashlib
import json
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.candidate_resume_version import CandidateResumeVersion
from app.models.document import CandidateDocument

logger = logging.getLogger(__name__)

SNAPSHOT_FIELDS = ("full_name", "email", "phone", "current_title", "current_employer", "work_history", "education",
                   "skills", "certifications", "languages", "total_experience_years")


def normalised_text(text: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip().lower()


def text_hash(text: Optional[str]) -> str:
    return hashlib.sha256(normalised_text(text).encode("utf-8")).hexdigest()


def snapshot_of(parsed: Dict[str, Any]) -> Dict[str, Any]:
    """The career details of one read, as plain JSON (dates become text)."""
    return json.loads(json.dumps({field: parsed.get(field) for field in SNAPSHOT_FIELDS}, default=str))


def record_version(db: Session, candidate: Candidate, document_id: Optional[int], text: Optional[str],
                   parsed: Dict[str, Any]) -> Optional[CandidateResumeVersion]:
    """Keep this file's read as its version (one per file: a read again replaces its own version). Flushes; the
    caller commits. None when the file is not known as a document (nothing to date it by)."""
    if document_id is None:
        return None
    document = db.get(CandidateDocument, document_id)
    if document is None:
        return None
    row = db.query(CandidateResumeVersion).filter_by(document_id=document_id).first()
    if row is None:
        row = CandidateResumeVersion(document_id=document_id, candidate_id=candidate.candidateID,
                                     tenant_id=str(candidate.tenant_id))
        db.add(row)
    row.file_name = document.original_filename
    row.uploaded_at = document.uploaded_at or datetime.utcnow()
    row.text_hash = text_hash(text)
    row.raw_text = text
    row.snapshot = snapshot_of(parsed)
    db.flush()
    return row


def backfill_versions(db: Session, limit: int = 50) -> Dict[str, int]:
    """Read the resume files a candidate has that no version exists for yet, from SharePoint. Commits per file; a file
    that fails is logged and tried on the next run."""
    from app.services.candidate_resume_intake import RESUME_DOCUMENT_TYPE, _stored_resume_bytes
    from app.services.resume_parser_slm import ResumeSLM
    from app.services.resume_text import extract_text

    have = [d for (d,) in db.query(CandidateResumeVersion.document_id).filter(
        CandidateResumeVersion.document_id.isnot(None)).all()]
    query = db.query(CandidateDocument).filter(CandidateDocument.document_type == RESUME_DOCUMENT_TYPE,
                                               CandidateDocument.is_deleted.isnot(True))
    if have:
        query = query.filter(~CandidateDocument.id.in_(have))
    read = skipped = failed = 0
    for document in query.order_by(CandidateDocument.id).limit(limit).all():
        candidate = db.get(Candidate, document.candidate_id)
        if candidate is None:
            skipped += 1
            continue
        try:
            text = extract_text(document.original_filename or document.stored_filename, _stored_resume_bytes(document))
            record_version(db, candidate, document.id, text, ResumeSLM.parse_resume(text))
            db.commit()
            read += 1
        except ValueError as exc:  # no text layer (a scan) or no file id: recorded as nothing, never fetched forever
            db.rollback()
            skipped += 1
            logger.warning(f"[ResumeVersions] document {document.id} has no readable text: {exc}")
        except Exception as exc:
            db.rollback()
            failed += 1
            logger.error(f"[ResumeVersions] document {document.id} could not be read: {exc}", exc_info=True)
    return {"read": read, "skipped": skipped, "failed": failed}


def _job_key(job: Any) -> str:
    if not isinstance(job, dict):
        return str(job).strip().lower()
    return f"{(job.get('title') or '').strip().lower()} at {(job.get('employer') or '').strip().lower()}".strip()


def _item_key(item: Any) -> str:
    if isinstance(item, dict):
        return " | ".join(str(v).strip().lower() for v in item.values() if v not in (None, ""))
    return str(item).strip().lower()


def _skill_key(skill: Any) -> str:
    return str(skill.get("name") if isinstance(skill, dict) else skill).strip().lower()


def _added_removed(old: List[Any], new: List[Any], key) -> tuple:
    old_map = {key(x): x for x in old or [] if key(x)}
    new_map = {key(x): x for x in new or [] if key(x)}
    added = [_display(new_map[k]) for k in new_map if k not in old_map]
    removed = [_display(old_map[k]) for k in old_map if k not in new_map]
    return added, removed


def _display(item: Any) -> str:
    if isinstance(item, dict):
        title, employer = item.get("title") or "", item.get("employer") or ""
        if title and employer:
            return f"{title} at {employer}"
        if title or employer:
            return title or employer
        if item.get("name"):
            return str(item["name"])
        return ", ".join(str(v) for v in item.values() if v not in (None, ""))
    return str(item)


def compare(old: Optional[Dict[str, Any]], new: Optional[Dict[str, Any]], same_text: bool) -> Dict[str, Any]:
    """What changed from the older version to the newer one."""
    if same_text:
        return {"same_resume": True, "changes": []}
    old, new = old or {}, new or {}
    jobs_added, jobs_removed = _added_removed(old.get("work_history"), new.get("work_history"), _job_key)
    skills_added, skills_removed = _added_removed(old.get("skills"), new.get("skills"), _skill_key)
    edu_added, edu_removed = _added_removed(old.get("education"), new.get("education"), _item_key)
    cert_added, cert_removed = _added_removed(old.get("certifications"), new.get("certifications"), _item_key)
    title_from, title_to = old.get("current_title"), new.get("current_title")
    years_from, years_to = old.get("total_experience_years"), new.get("total_experience_years")
    changes: List[str] = []
    if (title_from or "") != (title_to or "") and title_to:
        changes.append(f"Title: {title_from or 'none'} → {title_to}")
    if years_from != years_to and years_to is not None:
        changes.append(f"Experience: {years_from if years_from is not None else 'none'} → {years_to} years")
    changes += [f"New job: {j}" for j in jobs_added] + [f"Job no longer listed: {j}" for j in jobs_removed]
    changes += [f"Skill added: {s}" for s in skills_added] + [f"Skill no longer listed: {s}" for s in skills_removed]
    changes += [f"Education added: {e}" for e in edu_added] + [f"Education no longer listed: {e}" for e in edu_removed]
    changes += [f"Certification added: {c}" for c in cert_added] + \
               [f"Certification no longer listed: {c}" for c in cert_removed]
    if not changes:
        changes.append("The wording changed; the jobs, title, skills, education and certifications are the same")
    return {"same_resume": False, "changes": changes, "jobs_added": jobs_added, "jobs_removed": jobs_removed,
            "skills_added": skills_added, "skills_removed": skills_removed,
            "education_added": edu_added, "education_removed": edu_removed,
            "certifications_added": cert_added, "certifications_removed": cert_removed}


def list_versions(db: Session, candidate_id: str) -> Dict[str, Any]:
    """The candidate's resume files, newest first, each compared with the one before it."""
    rows = db.query(CandidateResumeVersion).filter_by(candidate_id=candidate_id).all()
    rows.sort(key=lambda r: (r.uploaded_at or datetime.min, r.id))  # oldest first, to compare in order
    out: List[Dict[str, Any]] = []
    for index, row in enumerate(rows):
        previous = rows[index - 1] if index else None
        same = previous is not None and previous.text_hash == row.text_hash
        out.append({
            "version_id": row.id, "document_id": row.document_id, "file_name": row.file_name,
            "uploaded_at": row.uploaded_at.isoformat() if row.uploaded_at else None,
            "summary": {k: (row.snapshot or {}).get(k) for k in ("current_title", "current_employer",
                                                                    "total_experience_years")},
            "compared_with_previous": (compare((previous.snapshot if previous else None), row.snapshot, same)
                                       if previous is not None else None),
            "first": previous is None,
        })
    out.reverse()  # newest first for the screen
    if out:
        out[0]["latest"] = True
    return {"versions": out, "count": len(out)}
