"""Before Thunder's first email: know who we are writing to (CEO 2026-12-09).

No resume and thin details (no title or no skills) -> look the person up on LinkedIn through public search
results (talent_intelligence: search-engine snippets, linkedin.com itself is never fetched or logged into, which
LinkedIn's terms forbid and which gets the account banned) and fill the empty fields, so the AI writes from real
facts. Nothing found -> a HIGH task to the candidate's recruiter to get the LinkedIn PDF or the resume; a candidate
with no recruiter gets one first, in rotation. The email still goes: it asks for the resume itself.
"""
import re
import time
from typing import Optional

from sqlalchemy.orm import Session

from app.core.logging import logger

SEARCH_SECONDS = 12  # the send handler has 55s; the AI writer needs its share
TASK_CATEGORY = "PROFILE_SOURCE"
SLUG = re.compile(r"linkedin\.com/in/([A-Za-z0-9\-_%]+)", re.IGNORECASE)


def thin(db: Session, candidate) -> bool:
    from app.services.candidate_resume_intake import has_resume

    if has_resume(db, candidate.candidateID):
        return False
    return not ((candidate.candidateJobTitle or "").strip() and (candidate.candidateSkills or "").strip())


def _open_task(db: Session, candidate_id: str):
    from app.models.task import Task

    return (db.query(Task).filter(Task.candidate_id == candidate_id, Task.category == TASK_CATEGORY,
                                  Task.status.notin_(("COMPLETED", "CANCELLED"))).first())


def _from_linkedin(db: Session, candidate, sources=None, allow=None) -> bool:
    """True when public LinkedIn results were found and applied."""
    from app.services.message_handlers.enrich_linkedin_candidate_handler import _apply_profile_fields
    from app.services.talent_intelligence import budget
    from app.services.talent_intelligence.service import enrich

    match = SLUG.search(candidate.linkedin_url or "")
    if not match:
        return False
    sources = sources if sources is not None else budget.build_sources()
    if not sources.search:
        logger.warning(f"[ThunderResearch] {candidate.candidateID}: no web search source configured")
        return False
    try:
        result = enrich(match.group(1), sources, allow=allow or budget.allow_for(db),
                        deadline=time.monotonic() + SEARCH_SECONDS)
    except Exception as exc:  # budget spent, rate limited, source down: the recruiter task covers it
        logger.warning(f"[ThunderResearch] {candidate.candidateID}: LinkedIn lookup failed ({exc})")
        return False
    if not result.found_linkedin_snippet:
        return False
    _apply_profile_fields(db, candidate, match.group(1), result)
    db.commit()
    return True


def find_linkedin(db: Session, candidate, sources=None, allow=None) -> bool:
    """No LinkedIn link on file: a public search for their profile by name (#734). Taken only when exactly one profile
    comes back whose title carries both their first and last name; it is saved as their LinkedIn link."""
    from app.services.talent_intelligence import budget
    from app.services.talent_intelligence.service import _search

    first, last = (candidate.candidateFirstName or "").strip(), (candidate.candidateLastName or "").strip()
    if candidate.linkedin_url or not first or not last:
        return False
    sources = sources if sources is not None else budget.build_sources()
    if not sources.search:
        logger.warning(f"[ThunderResearch] {candidate.candidateID}: no web search source configured")
        return False
    hint = (candidate.candidateJobTitle or "").strip()
    try:
        results = _search(sources, f'site:linkedin.com/in "{first} {last}" {hint}'.strip(),
                          allow or budget.allow_for(db))
    except Exception as exc:
        logger.warning(f"[ThunderResearch] {candidate.candidateID}: LinkedIn name search failed ({exc})")
        return False
    slugs = {}
    for item in results or []:
        match = SLUG.search(item.get("link") or "")
        title = (item.get("title") or "").lower()
        if match and first.lower() in title and last.lower() in title:
            slugs[match.group(1).lower()] = match.group(1)
    if len(slugs) != 1:
        logger.info(f"[ThunderResearch] {candidate.candidateID}: LinkedIn name search gave {len(slugs)} profiles")
        return False
    candidate.linkedin_url = f"https://www.linkedin.com/in/{next(iter(slugs.values()))}"
    db.commit()
    return True


def _ask_recruiter(db: Session, candidate) -> Optional[str]:
    from app.services.recruiter_assignment_service import RecruiterAssignmentServiceForCandidates as Assign
    from app.services.task_service import create_task

    if _open_task(db, candidate.candidateID):
        return None
    owner = candidate.assigned_recruiter_id
    if not owner and candidate.tenant_id is not None:
        try:
            owner = Assign.assign_recruiter_to_candidate(candidate.candidateID, candidate.tenant_id, db)["recruiter_id"]
        except RuntimeError as exc:
            logger.error(f"[ThunderResearch] {candidate.candidateID}: no recruiter to ask ({exc})")
    name = " ".join(filter(None, [candidate.candidateFirstName, candidate.candidateLastName])) or candidate.candidateID
    where = candidate.linkedin_url or "no LinkedIn link on file"
    task = create_task(
        db, title=f"Get {name}'s LinkedIn PDF or resume", priority="HIGH", category=TASK_CATEGORY,
        description=(f"Thunder is writing to {name} with too little to go on: no resume, no title or skills, and "
                     f"LinkedIn gave nothing ({where}). Upload their LinkedIn profile PDF (More > Save to PDF) or "
                     "resume on the profile; Thunder's next emails use it."),
        tenant_id=candidate.tenant_id, assigned_to_user_id=owner, candidate_id=candidate.candidateID,
        link=f"/candidates/{candidate.candidateID}",
    )
    return task.assigned_to_user_id or "unassigned"


def prepare(db: Session, candidate, *, sources=None, allow=None) -> str:
    """'known' | 'linkedin' (filled from LinkedIn) | 'asked' (recruiter task) | 'waiting' (a task is open)."""
    if not thin(db, candidate):
        return "known"
    if _open_task(db, candidate.candidateID):
        return "waiting"
    if _from_linkedin(db, candidate, sources, allow):
        logger.info(f"[ThunderResearch] {candidate.candidateID}: details filled from LinkedIn")
        return "linkedin"
    who = _ask_recruiter(db, candidate)
    logger.info(f"[ThunderResearch] {candidate.candidateID}: recruiter asked for the LinkedIn PDF/resume ({who})")
    return "asked"
