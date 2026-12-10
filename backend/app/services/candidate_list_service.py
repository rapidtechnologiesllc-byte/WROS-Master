"""The candidate list, one page at a time (#650).

At 38K candidates the app could no longer load every candidate into the browser: the list is now paged, searched
and counted here, over the same scope as before (the caller's tenant; business-unit scoping by role template).
A candidate's status is their first candidate_status row, as the full list always read it.
"""
from typing import Dict, List, Optional

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Query, Session, aliased

from app.core.bu_scope import apply_bu_scope_to_candidate_query
from app.models.candidate import Candidate, CandidateStatus
from app.models.hiring_pipeline import STAGES, HiringPipeline
from app.models.user import Users
from app.services.guidewire_candidate_service import is_guidewire_candidate

ARCHIVED = "Inactive"     # the account status the list shows as archived
REJECTED = "Rejected"     # out of the pipeline
MAX_PAGE_SIZE = 200


def _serialize_skills(raw) -> Optional[str]:
    """A list of skills as one comma-separated string; None when there are none."""
    if not raw:
        return None
    if isinstance(raw, (list, tuple)):
        return ", ".join(s for s in (str(x).strip() for x in raw) if s) or None
    return str(raw).strip() or None


def list_row(c: Candidate, status: Optional[str], pipeline: Optional[str]) -> Dict:
    """One candidate as the list shows it (the keys the screens read, camelCase and snake_case)."""
    name = " ".join(filter(None, [c.candidateFirstName or "", c.candidateLastName or ""])).strip() or "N/A"
    return {
        "candidateID": c.candidateID,
        "candidate_name": name,
        "candidate_email": c.candidateEmail or "",
        "candidateEmail": c.candidateEmail or "",
        "candidateFirstName": c.candidateFirstName or "",
        "candidateLastName": c.candidateLastName or "",
        "candidateRole": c.candidateRole or "",
        "candidateSource": c.candidateSource or "",
        "candidateJobTitle": c.candidateJobTitle or "",
        "candidate_current_location": c.candidateCurrentLocation or "",
        "candidateCurrentLocation": c.candidateCurrentLocation or "",
        "status": status or "Active",
        "pipline_status": pipeline or "Applied",
        "candidateCreatedAt": c.candidateCreatedAt.isoformat() if c.candidateCreatedAt else None,
        "candidate_id": c.candidateID,
        "candidate_first_name": c.candidateFirstName or "",
        "candidate_last_name": c.candidateLastName or "",
        "candidate_mobile": c.candidateMobile or "",
        "candidate_job_title": c.candidateJobTitle or "",
        "candidate_gender": c.candidateGender or "",
        "candidate_date_of_birth": c.candidateDateOfBirth.isoformat() if c.candidateDateOfBirth else None,
        "candidate_joining_date": c.candidateJoiningDate.isoformat() if c.candidateJoiningDate else None,
        "candidate_source": c.candidateSource or "",
        "candidate_experience": c.candidateExperience or "",
        "candidate_skills": _serialize_skills(c.candidateSkills),
        "candidate_expected_salary": c.candidateExpectedSalary or "",
        "candidate_current_salary": c.candidateCurrentSalary or "",
        "thunder_enabled": bool(c.thunder_enabled),
    }


def scoped_with_first_status(db: Session, user: Users, columns) -> tuple:
    """The caller's candidates joined to their first status row, scoped; returns (query, status alias)."""
    first = (db.query(CandidateStatus.candidateID.label("cid"), func.min(CandidateStatus.id).label("sid"))
             .group_by(CandidateStatus.candidateID).subquery())
    status = aliased(CandidateStatus)
    query = (db.query(*columns(status))
             .outerjoin(first, first.c.cid == Candidate.candidateID)
             .outerjoin(status, status.id == first.c.sid)
             .filter(Candidate.tenant_id == user.tenant_id))
    return apply_bu_scope_to_candidate_query(db, query, user), status


def _archived(status):
    return status.status == ARCHIVED


def _not_archived(status):
    return or_(status.status.is_(None), status.status != ARCHIVED)


def _search(query: Query, q: str) -> Query:
    for word in q.split():
        like = f"%{word}%"
        query = query.filter(or_(
            Candidate.candidateFirstName.ilike(like), Candidate.candidateLastName.ilike(like),
            Candidate.candidateEmail.ilike(like), Candidate.candidateMobile.ilike(like),
            Candidate.candidateJobTitle.ilike(like), Candidate.candidateID.ilike(like),
        ))
    return query


def candidate_page(db: Session, user: Users, *, page: int = 1, page_size: int = 50, q: str = "",
                   archived: bool = False, stages: Optional[List[str]] = None) -> Dict:
    """A page of the list, newest first. `q`: every word must match name, email, phone, job title or ID.
    `archived`: the archived candidates instead of the active ones. `stages`: only candidates with an open hiring
    pipeline at one of these stages (e.g. OFFER, ACCEPTED for employee conversion)."""
    if page < 1:
        raise ValueError("page starts at 1")
    if not 1 <= page_size <= MAX_PAGE_SIZE:
        raise ValueError(f"page_size is 1 to {MAX_PAGE_SIZE}")
    query, status = scoped_with_first_status(db, user, lambda s: (Candidate, s.status, s.piplineStatus))
    query = _search(query, (q or "").strip())
    if stages:
        unknown = sorted(set(stages) - set(STAGES))
        if unknown:
            raise ValueError(f"Unknown stage(s): {', '.join(unknown)}")
        query = query.filter(Candidate.candidateID.in_(
            db.query(HiringPipeline.candidate_id).filter(HiringPipeline.closed_at.is_(None),
                                                         HiringPipeline.stage.in_(stages))))
    counts = query.with_entities(func.count(Candidate.candidateID).filter(_not_archived(status)),
                                 func.count(Candidate.candidateID).filter(_archived(status))).one()
    rows = (query.filter(_archived(status) if archived else _not_archived(status))
            .order_by(Candidate.candidateCreatedAt.desc().nullslast(), Candidate.candidateID)
            .offset((page - 1) * page_size).limit(page_size).all())
    active_total, archived_total = int(counts[0] or 0), int(counts[1] or 0)
    return {
        "page": page, "page_size": page_size, "q": q or "", "archived": archived,
        "total": archived_total if archived else active_total,
        "active_total": active_total, "archived_total": archived_total,
        # a page is small enough to mark Guidewire candidates (the list's badge; the full list never could)
        "candidates": [{**list_row(c, s, p), "is_guidewire_candidate": is_guidewire_candidate(db, c)} for c, s, p in rows],
    }


def candidate_summary(db: Session, user: Users) -> Dict:
    """Counts for the dashboards: everyone in scope, archived, and in the pipeline (not archived, not rejected)."""
    query, status = scoped_with_first_status(db, user, lambda s: (Candidate.candidateID,))
    total, archived, in_pipeline = query.with_entities(
        func.count(Candidate.candidateID),
        func.count(Candidate.candidateID).filter(_archived(status)),
        func.count(Candidate.candidateID).filter(and_(
            _not_archived(status), func.coalesce(status.piplineStatus, "Applied") != REJECTED)),
    ).one()
    # the funnel: candidates on an open hiring pipeline, by its stage (derived from facts), in pipeline order
    scoped = query.with_entities(Candidate.candidateID).subquery()
    by_stage = dict(db.query(HiringPipeline.stage, func.count(func.distinct(HiringPipeline.candidate_id)))
                    .filter(HiringPipeline.closed_at.is_(None),
                            HiringPipeline.candidate_id.in_(db.query(scoped.c.candidateID)))
                    .group_by(HiringPipeline.stage).all())
    return {"total": int(total or 0), "archived": int(archived or 0), "in_pipeline": int(in_pipeline or 0),
            "stages": [{"stage": stage, "label": stage.replace("_", " ").capitalize(), "count": int(by_stage.get(stage, 0))}
                       for stage in STAGES]}
