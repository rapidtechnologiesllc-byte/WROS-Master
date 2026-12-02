"""The recruiter agent's search for each job: write the search criteria when the job goes live, capture the
candidates who match, and write to each of them personally.

ensure_criteria(job)       the job's boolean search, written once from its skills (every known name of each
                           skill, mandatory skills joined by the job's AND / OR rule). A recruiter's edit wins.
capture_for_job(job)       candidates in the job's pool (job_candidate_ranking_service.candidate_pool: tenant,
                           not rejected or hired, location) who pass the hiring rules every job applies (the
                           5-year floor, the job's own minimum, employment type by country) and match the
                           criteria on skills, title or resume. Each is recorded once (JobSearchMatch).
reach_out(job)             the best captured matches not yet written to get one personal email each
                           (role_outreach_service: consent, contactability, Thunder's stop, send window and caps
                           all apply; the client is never named). At most JOB_OUTREACH_PER_RUN per job per run.
run_capture_job            the scheduled job: every open job, capture then reach out. Replies are read by
                           Thunder, which books the call itself; Flash missions take the interviews from there.

Rules only. A job with no skills and no title words cannot have criteria; that is logged, never guessed.
"""
import logging
import re
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.constants.skill_synonyms import PRODUCT_FAMILIES, SKILL_SYNONYMS
from app.core.config import settings
from app.models.candidate import Candidate
from app.models.client_update import RoleOutreach
from app.models.job_search import JobSearchCriteria, JobSearchMatch
from app.models.user import Jobs, Users
from app.services.boolean_search_service import BooleanQueryError, CompiledQuery, documents_for, synonyms_for

logger = logging.getLogger(__name__)

OPEN_JOB_STATUSES = ("active", "public")
TITLE_NOISE = {"senior", "junior", "lead", "sr", "jr", "the", "and", "for", "with", "of", "a", "an", "ii", "iii"}


class JobSearchError(ValueError):
    pass


# ---- criteria -------------------------------------------------------------------------------------

def _quoted(name: str) -> str:
    return '"' + " ".join(name.replace('"', " ").split()) + '"'


def _or_group(names: List[str]) -> str:
    return names[0] if len(names) == 1 else "(" + " OR ".join(names) + ")"


def _names_of(name: str, synonyms: Optional[Dict[str, List[str]]] = None) -> List[str]:
    """Every name a skill goes by, quoted, each once. With the tenant's synonyms (synonyms_for) the names the team
    added are in it too."""
    if synonyms is not None:
        others = synonyms.get(name.lower(), [])
    else:
        others = next((names for known, names in SKILL_SYNONYMS.items() if known.lower() == name.lower()), [])
    return list(dict.fromkeys(_quoted(n) for n in [name, *others] if n.strip()))


def _skill_group(name: str, synonyms: Optional[Dict[str, List[str]]] = None, family_required: bool = False) -> str:
    """One required skill. A plain skill is its names: ("Guidewire" OR "GW" OR ...). A product skill is its family's
    names AND the product's names: (("Guidewire" OR "GW" ...) AND ("GW BillingCenter" OR "Billing Center" ...)).
    family_required: the job already requires the family on its own, so the product only adds its own names."""
    product = _or_group(_names_of(name, synonyms))
    family = next((f for known, f in PRODUCT_FAMILIES.items() if known.lower() == name.lower()), None)
    if family is None or family_required:
        return product
    return f"({_or_group(_names_of(family, synonyms))} AND {product})"


# Who a role is NOT for: a developer role never surfaces QA, BA, PM or recruiting people (CEO 2026-12-02)
ROLE_EXCLUSIONS = {
    "developer": ["QA", "tester", "testing", "business analyst", "project manager", "recruiter", "scrum master"],
    "engineer": ["QA", "tester", "testing", "business analyst", "project manager", "recruiter", "scrum master"],
}


def role_exclusions(job: Jobs) -> str:
    """The NOT clause for the job's role family, from its title; empty when the title names no family."""
    title = (job.jobTitle or "").lower()
    excluded: list = []
    for family, words in ROLE_EXCLUSIONS.items():
        if family in title:
            excluded += [w for w in words if w not in excluded]
    if not excluded:
        return ""
    return " NOT (" + " OR ".join(_quoted(w) for w in excluded) + ")"


def role_exclusion_names(job: Jobs) -> List[str]:
    """The names the job's role family leaves out, from its title (empty when the title names no family)."""
    title = (job.jobTitle or "").lower()
    excluded: list = []
    for family, words in ROLE_EXCLUSIONS.items():
        if family in title:
            excluded += [w for w in words if w not in excluded]
    return excluded


def _raw_names(name: str, synonyms: Optional[Dict[str, List[str]]] = None) -> List[str]:
    """Every name a skill goes by, unquoted, each once (the skill's own name first)."""
    if synonyms is not None:
        others = synonyms.get(name.lower(), [])
    else:
        others = next((names for known, names in SKILL_SYNONYMS.items() if known.lower() == name.lower()), [])
    return list(dict.fromkeys(" ".join(n.replace('"', " ").split()) for n in [name, *others] if n and n.strip()))


def structure_from_job(job: Jobs, synonyms: Optional[Dict[str, List[str]]] = None) -> Dict:
    """The job's search as rows: each required skill is a requirement with its parts (a product skill is its family
    AND its product, the family left out when the job already requires it), each part its names (any one matches),
    the joiner between requirements, and the names the role family leaves out."""
    from app.services.skill_matching_service import SkillMatchingService

    skills = SkillMatchingService.job_skills(job)
    mandatory = [s["name"] for s in skills if s.get("mandatory", True)] or [s["name"] for s in skills]
    joiner = "OR" if (job.job_skills_boolean_mode or "AND").upper() == "OR" else "AND"
    if mandatory:
        required = {name.lower() for name in mandatory}
        requirements = []
        for name in mandatory:
            family = next((f for known, f in PRODUCT_FAMILIES.items() if known.lower() == name.lower()), None)
            parts = []
            if family and family.lower() not in required:
                parts.append(_raw_names(family, synonyms))
            parts.append(_raw_names(name, synonyms))
            requirements.append({"parts": parts})
    else:
        words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9+#.]*", job.jobTitle or "") if w.lower() not in TITLE_NOISE]
        if not words:
            raise JobSearchError(f"Job {job.jobID} lists no skills and its title has no searchable words.")
        requirements = [{"parts": [[" ".join(words)]]}]
    return {"joiner": joiner, "requirements": requirements, "excluded": role_exclusion_names(job)}


def _group(names: List[str]) -> str:
    quoted = [_quoted(n) for n in names]
    return quoted[0] if len(quoted) == 1 else "(" + " OR ".join(quoted) + ")"


def render_query(structure: Dict) -> str:
    """The boolean text for a structure: requirements joined by its joiner, a requirement's parts joined by AND, each
    part's names by OR, and the excluded names as NOT (...)."""
    requirements = []
    for requirement in structure.get("requirements", []):
        parts = [_group(names) for names in requirement["parts"]]
        requirements.append(parts[0] if len(parts) == 1 else "(" + " AND ".join(parts) + ")")
    text = f" {structure.get('joiner', 'AND')} ".join(requirements)
    excluded = structure.get("excluded") or []
    if excluded:
        text += " NOT (" + " OR ".join(_quoted(n) for n in excluded) + ")"
    return text


def normalize_structure(structure: Dict) -> Dict:
    """A recruiter's structure, cleaned: names trimmed and de-duplicated, empty rows dropped. Raises BooleanQueryError
    when a requirement or a part has no names, or the joiner is unknown."""
    def clean(names):
        out = []
        for n in names or []:
            n = " ".join(str(n).replace('"', " ").split())[:120]
            if n and n.lower() not in {o.lower() for o in out}:
                out.append(n)
        return out

    joiner = str(structure.get("joiner") or "AND").upper()
    if joiner not in ("AND", "OR"):
        raise BooleanQueryError("The requirements must be joined by AND or OR.")
    requirements = []
    for requirement in structure.get("requirements") or []:
        parts = [clean(p) for p in (requirement.get("parts") or [])]
        parts = [p for p in parts if p]
        if not parts:
            raise BooleanQueryError("Every requirement needs at least one name.")
        requirements.append({"parts": parts})
    if not requirements:
        raise BooleanQueryError("The search needs at least one requirement.")
    return {"joiner": joiner, "requirements": requirements, "excluded": clean(structure.get("excluded"))}


def generate_query(job: Jobs, synonyms: Optional[Dict[str, List[str]]] = None) -> str:
    """The boolean search for a job, from its skills (with none, from the words of its title), minus the people
    its role family excludes."""
    return render_query(structure_from_job(job, synonyms))


def ensure_criteria(db: Session, job: Jobs) -> JobSearchCriteria:
    """The job's criteria, written from the job the first time. While a recruiter has not edited them, the system's
    version follows the job: rewritten when the job's skills or the search rules change. Flushes; the caller commits."""
    criteria = db.get(JobSearchCriteria, job.jobID)
    if criteria is None:
        structure = structure_from_job(job, synonyms_for(db, job.tenant_id))
        query = CompiledQuery(render_query(structure)).text
        criteria = JobSearchCriteria(job_id=job.jobID, tenant_id=job.tenant_id, boolean_query=query,
                                     generated_query=query, structure=structure)
        db.add(criteria)
        db.flush()
        logger.info(f"[JobSearch] {job.jobID}: criteria written: {query}")
    elif criteria.edited_by is None:
        try:
            structure = structure_from_job(job, synonyms_for(db, job.tenant_id))
        except JobSearchError:
            return criteria  # nothing searchable on the job now: keep the version already written
        query = CompiledQuery(render_query(structure)).text
        if query != criteria.generated_query or criteria.structure is None:
            criteria.boolean_query = criteria.generated_query = query
            criteria.structure = structure
            db.flush()
            logger.info(f"[JobSearch] {job.jobID}: system search rewritten: {query}")
    return criteria


def save_criteria(db: Session, job: Jobs, user: Users, query: str) -> JobSearchCriteria:
    """A recruiter's own search for the job, as text. Raises BooleanQueryError when it cannot be read."""
    criteria = ensure_criteria(db, job)
    criteria.boolean_query = CompiledQuery(query).text
    criteria.structure = None  # the text is the search now
    criteria.edited_by, criteria.edited_at = user.UserID, datetime.utcnow()
    db.flush()
    logger.info(f"[JobSearch] {job.jobID}: criteria edited by {user.UserID}: {criteria.boolean_query}")
    return criteria


def save_structure(db: Session, job: Jobs, user: Users, structure: Dict) -> JobSearchCriteria:
    """A recruiter's search as rows. The boolean text is rendered from the rows and must read as a search."""
    criteria = ensure_criteria(db, job)
    clean = normalize_structure(structure)
    criteria.boolean_query = CompiledQuery(render_query(clean)).text
    criteria.structure = clean
    criteria.edited_by, criteria.edited_at = user.UserID, datetime.utcnow()
    db.flush()
    logger.info(f"[JobSearch] {job.jobID}: criteria edited as rows by {user.UserID}: {criteria.boolean_query}")
    return criteria


def reset_criteria(db: Session, job: Jobs) -> JobSearchCriteria:
    """Back to the system's version, rewritten from the job as it is now."""
    criteria = ensure_criteria(db, job)
    structure = structure_from_job(job, synonyms_for(db, job.tenant_id))
    query = CompiledQuery(render_query(structure)).text
    criteria.boolean_query = criteria.generated_query = query
    criteria.structure = structure
    criteria.edited_by = criteria.edited_at = None
    db.flush()
    return criteria


def rewrite_system_criteria(db: Session, tenant_id) -> int:
    """After the team changes a skill's other names: every job's system version is written again with them, and
    jobs still on the system's version search with it. A recruiter's own search is left as they wrote it.
    Flushes; returns how many jobs now search differently."""
    if tenant_id is None:
        return 0
    synonyms = synonyms_for(db, tenant_id)
    changed = 0
    rows = (db.query(JobSearchCriteria, Jobs).join(Jobs, Jobs.jobID == JobSearchCriteria.job_id)
            .filter(JobSearchCriteria.tenant_id == tenant_id).all())
    for criteria, job in rows:
        try:
            query = CompiledQuery(generate_query(job, synonyms)).text
        except (JobSearchError, BooleanQueryError) as exc:
            logger.error(f"[JobSearch] {job.jobID}: system search not rewritten: {exc}")
            continue
        criteria.generated_query = query
        if criteria.edited_by is None and criteria.boolean_query != query:
            criteria.boolean_query = query
            changed += 1
    db.flush()
    logger.info(f"[JobSearch] tenant {tenant_id}: synonyms changed, {changed} job search(es) rewritten")
    return changed


# ---- recency --------------------------------------------------------------------------------------

RECENT_YEARS = 3  # the candidate's latest role must have ended within this many years, or still be running


def recent_enough(db: Session, candidate, today: Optional[date] = None) -> bool:
    """Recency for a search: the latest role on file ended within RECENT_YEARS, or is still running. A candidate
    with no role history on file is not excluded (nothing shows they are stale); the recruiter sees that it is
    unverified. Years of experience are checked separately (check_job_experience)."""
    from app.models.candidate import CandidateExperienceForm

    today = today or date.today()
    forms = db.query(CandidateExperienceForm).filter(
        CandidateExperienceForm.candidateID == candidate.candidateID).all()
    if not forms:
        return True
    ends = [f.end_date for f in forms]
    if any(end is None for end in ends):
        return True  # a current role
    cutoff = date(today.year - RECENT_YEARS, today.month, min(today.day, 28))
    return max(ends) >= cutoff


# ---- credibility ----------------------------------------------------------------------------------

# How far the profile can be trusted, out of 100. Starts at 100 and takes points off for what doesn't hold up:
#   the same phone or email on another candidate's profile   -40 each (a shared contact is the common fake)
#   no work email or phone on the profile                    -20 (we can't reach or verify them)
#   two roles that overlap in time                           -15 (a role history that can't all be true)
#   no role history on file                                  -10 (nothing to check the stated years against)
def credibility_score(db: Session, candidate) -> int:
    from app.models.candidate import CandidateExperienceForm

    score = 100
    phone = (candidate.candidateMobile or "").strip()
    if phone:
        shared_phone = db.query(Candidate).filter(Candidate.candidateMobile == phone,
                                                  Candidate.candidateID != candidate.candidateID).count()
        score -= 40 * min(shared_phone, 2)
    else:
        score -= 20
    email = (candidate.candidateEmail or "").strip().lower()
    if email:
        shared_email = db.query(Candidate).filter(func.lower(Candidate.candidateEmail) == email,
                                                  Candidate.candidateID != candidate.candidateID).count()
        score -= 40 * min(shared_email, 2)
    forms = db.query(CandidateExperienceForm).filter(
        CandidateExperienceForm.candidateID == candidate.candidateID).all()
    if not forms:
        score -= 10
    else:
        spans = sorted(((f.start_date, f.end_date or date.today()) for f in forms if f.start_date),
                       key=lambda span: span[0])
        if any(later[0] < earlier[1] for earlier, later in zip(spans, spans[1:])):
            score -= 15
    return max(0, min(100, score))


# ---- score ----------------------------------------------------------------------------------------

# A match score out of 100, weighted so each part can be read on its own:
#   skills 60   every skill the search asked for is on the candidate (the search only captures those who have them)
#   experience 25   the candidate's years against the job's minimum, full points at or above it
#   recency 15   the latest role ended within a year, or is still running (8 when no role history is on file)
WEIGHT_SKILLS, WEIGHT_EXPERIENCE, WEIGHT_RECENCY = 60, 25, 15


def skills_points(db: Session, job, found: Dict) -> int:
    """Skills out of WEIGHT_SKILLS: the share of the job's required skills the candidate matched (a required skill
    counts when one of its names was found on the profile, in skills, title or resume). Without the matches, or
    without a structure to count against, the full weight stands."""
    try:
        requirements = structure_from_job(job, synonyms_for(db, job.tenant_id))["requirements"]
    except JobSearchError:
        return WEIGHT_SKILLS
    if not requirements or found is None:
        return WEIGHT_SKILLS
    hit = {str(term).lower() for term in found}
    matched = sum(1 for req in requirements
                  if any(name.lower() in hit for part in req["parts"] for name in part))
    return round(WEIGHT_SKILLS * matched / len(requirements))


def percent_score(db: Session, candidate, job, today: Optional[date] = None, found: Optional[Dict] = None) -> int:
    today = today or date.today()
    years_needed = job.min_experience_years or 0
    months = candidate.total_experience_months
    if not years_needed or years_needed <= 0:
        experience = WEIGHT_EXPERIENCE
    elif months is None:
        experience = 0
    else:
        experience = round(WEIGHT_EXPERIENCE * min(1.0, months / (float(years_needed) * 12)))

    from app.models.candidate import CandidateExperienceForm
    forms = db.query(CandidateExperienceForm).filter(CandidateExperienceForm.candidateID == candidate.candidateID).all()
    if not forms:
        recency = WEIGHT_RECENCY // 2
    else:
        ends = [f.end_date for f in forms]
        if any(end is None for end in ends) or max(ends) >= date(today.year - 1, today.month, min(today.day, 28)):
            recency = WEIGHT_RECENCY
        else:
            recency = WEIGHT_RECENCY // 2
    return min(100, skills_points(db, job, found) + experience + recency)


# ---- capture --------------------------------------------------------------------------------------

def capture_for_job(db: Session, job: Jobs, now: Optional[datetime] = None) -> List[JobSearchMatch]:
    """Record every candidate who newly matches the job's criteria. Flushes; returns the new matches."""
    from app.services.employment_type_policy import interview_check
    from app.services.job_candidate_ranking_service import candidate_pool
    from app.services.submission_service import check_experience_eligibility, check_job_experience

    now = now or datetime.utcnow()
    criteria = ensure_criteria(db, job)
    compiled = CompiledQuery(criteria.boolean_query, synonyms_for(db, job.tenant_id))
    known = [row[0] for row in db.query(JobSearchMatch.candidate_id).filter(JobSearchMatch.job_id == job.jobID).all()]
    pool = [c for c in candidate_pool(db, job, exclude_ids=known).filter(Candidate.merged_into_id.is_(None)).all()
            if check_experience_eligibility(c)["is_eligible"] and check_job_experience(c, job)["allowed"]
            and recent_enough(db, c)
            and interview_check(c)["allowed"]]
    documents = documents_for(db, pool)
    captured = []
    for candidate in pool:
        match = compiled.match(documents[candidate.candidateID])
        if match is None:
            continue
        row = JobSearchMatch(tenant_id=job.tenant_id, job_id=job.jobID, candidate_id=candidate.candidateID,
                             score=percent_score(db, candidate, job, found=match.found), credibility=credibility_score(db, candidate),
                             found=match.found,
                             snippet=match.snippet or None, status="CAPTURED")
        db.add(row)
        captured.append(row)
    criteria.last_run_at = now
    db.flush()
    logger.info(f"[JobSearch] {job.jobID}: {len(captured)} new match(es) of {len(pool)} eligible candidate(s)")
    return captured


# ---- outreach -------------------------------------------------------------------------------------

def reach_out(db: Session, job: Jobs, now: Optional[datetime] = None, *, brain=None) -> int:
    """Write to the best captured matches not yet written to; returns how many emails were queued. Commits."""
    from app.services.role_outreach_service import queue_role_outreach
    from app.services.thunder_pause_service import is_thunder_paused

    now = now or datetime.utcnow()
    if not settings.JOB_AUTO_OUTREACH:
        return 0
    if is_thunder_paused(db, job.tenant_id):
        logger.info(f"[JobSearch] {job.jobID}: Thunder is paused; captured matches wait")
        return 0
    waiting = (db.query(JobSearchMatch).filter(JobSearchMatch.job_id == job.jobID, JobSearchMatch.status == "CAPTURED")
               .order_by(JobSearchMatch.score.desc(), JobSearchMatch.id).limit(settings.JOB_OUTREACH_PER_RUN).all())
    if not waiting:
        return 0
    by_candidate = {m.candidate_id: m for m in waiting}
    queued = queue_role_outreach(db, job, [{"candidate_id": m.candidate_id, "recency_score": m.score} for m in waiting],
                                 brain=brain)
    for outreach in db.query(RoleOutreach).filter(RoleOutreach.job_id == job.jobID,
                                                  RoleOutreach.candidate_id.in_(list(by_candidate))).all():
        match = by_candidate[outreach.candidate_id]
        if outreach.status == "SKIPPED":
            match.status, match.note = "SKIPPED", outreach.note
        else:
            match.status, match.contacted_at = "CONTACTED", now
    db.commit()
    return queued


# ---- the scheduled job ----------------------------------------------------------------------------

def _open_jobs(db: Session, since: datetime) -> List[Jobs]:
    return (db.query(Jobs).filter(Jobs.jobStatus.in_(OPEN_JOB_STATUSES), Jobs.is_deleted.isnot(True),
                                  Jobs.tenant_id.isnot(None), Jobs.jobCreatedAt >= since)
            .order_by(Jobs.jobCreatedAt).all())


def backlog_guard(db: Session, now: datetime) -> None:
    """Before the first run: on jobs opened before the recent window, candidates who already match are recorded
    as found earlier and never written to, so switching this on cannot email a backlog about an old job."""
    recent = now - timedelta(days=settings.FLASH_AUTO_MISSION_DAYS)
    held = 0
    for job in _open_jobs(db, now - timedelta(days=settings.JOB_SEARCH_ACTIVE_DAYS)):
        if job.jobCreatedAt >= recent:
            continue
        try:
            with db.begin_nested():
                for match in capture_for_job(db, job, now):
                    match.status, match.note = "SKIPPED", "matched before automatic outreach was switched on"
                    held += 1
        except (JobSearchError, BooleanQueryError, ValueError) as exc:
            logger.error(f"[JobSearch] backlog guard: job {job.jobID} skipped: {exc}", exc_info=True)
    db.commit()
    logger.info(f"[JobSearch] first run at {now:%Y-%m-%d %H:%M} UTC: {held} earlier match(es) recorded, not written to")


def run_capture_job(db: Session, now: Optional[datetime] = None, *, brain=None) -> Dict:
    """Every open job: capture who matches, then write to the best of them. One job failing never stops the rest."""
    now = now or datetime.utcnow()
    result = {"jobs": 0, "captured": 0, "emails_queued": 0, "failed": 0}
    for job in _open_jobs(db, now - timedelta(days=settings.JOB_SEARCH_ACTIVE_DAYS)):
        job_id = job.jobID
        try:
            captured = capture_for_job(db, job, now)
            db.commit()
            result["jobs"] += 1
            result["captured"] += len(captured)
            result["emails_queued"] += reach_out(db, job, now, brain=brain)
        except Exception as exc:
            db.rollback()
            result["failed"] += 1
            logger.error(f"[JobSearch] job {job_id} failed: {exc}", exc_info=True)
    logger.info(f"[JobSearch] {result}")
    return result


# ---- reading --------------------------------------------------------------------------------------

def criteria_view(db: Session, job: Jobs) -> Dict:
    criteria = ensure_criteria(db, job)
    counts = {status: 0 for status in ("CAPTURED", "CONTACTED", "SKIPPED")}
    for status, in db.query(JobSearchMatch.status).filter(JobSearchMatch.job_id == job.jobID).all():
        counts[status] = counts.get(status, 0) + 1
    editor = db.get(Users, criteria.edited_by) if criteria.edited_by else None
    return {"job_id": job.jobID, "query": criteria.boolean_query, "generated_query": criteria.generated_query,
            "structure": criteria.structure,
            "edited": criteria.edited_by is not None, "edited_by_name": editor.UserName if editor else None,
            "edited_at": criteria.edited_at, "last_run_at": criteria.last_run_at,
            "matches": {"captured": counts["CAPTURED"], "contacted": counts["CONTACTED"], "skipped": counts["SKIPPED"],
                        "total": sum(counts.values())}}


def matches_view(db: Session, job: Jobs, limit: int = 200) -> List[Dict]:
    rows = (db.query(JobSearchMatch, Candidate).join(Candidate, Candidate.candidateID == JobSearchMatch.candidate_id)
            .filter(JobSearchMatch.job_id == job.jobID)
            .order_by(JobSearchMatch.score.desc(), JobSearchMatch.id).limit(min(max(limit, 1), 500)).all())
    # matches captured before credibility was scored get it now, once, from the profile as it stands
    for m, c in rows:
        if m.credibility is None:
            m.credibility = credibility_score(db, c)
    if any(m.credibility is not None for m, _ in rows):
        db.flush()
    return [{"candidate_id": c.candidateID,
             "name": " ".join(p for p in (c.candidateFirstName, c.candidateLastName) if p) or c.candidateID,
             "title": c.candidateJobTitle, "location": c.candidateCurrentLocation,
             "experience_years": round(c.total_experience_months / 12, 1) if c.total_experience_months else None,
             "score": m.score, "credibility": m.credibility, "found": m.found or {}, "snippet": m.snippet,
             "status": m.status, "note": m.note,
             "captured_at": m.created_at, "contacted_at": m.contacted_at} for m, c in rows]
