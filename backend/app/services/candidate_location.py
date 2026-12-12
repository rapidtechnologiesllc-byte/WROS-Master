"""Where a candidate is, before any time is quoted to them (#734, CEO 2026-12-11).

"this candidate is based out of canada but the system sent him email in IST"; "If you dont know thunder should ask
then take the next step"; "when you dont have it then we told to do the linkedin search approach"; "even if i manually
schedule the screening call it has to go through this first ... it can create a to-do task for itself and when the
location is confirmed then it can send the invite".

locate() works it out in this order, the source recorded on candidates.timezone_source:
1. the location on the profile (or a one-zone country's phone, e.g. +91) -- candidate_timezone.apply; for our own
   employee, the city and country of their company;
2. their resume: the location in its header, and the LinkedIn link in it (CEO: "if you have the linkedin url on the
   profile or resume you can use that directly");
   then LinkedIn public search: the LinkedIn link on file, or one found by their name; it fills the location;
3. still unknown: Thunder opens a to-do for itself (THUNDER_LOCATION, owned by Thunder, no person) and asks the
   candidate which city and country they are in. Their reply is read (inbound handler -> from_reply).
Every email that quotes a time waits (send_pipeline_email) until the location is known. When it becomes known the
to-do closes and an invite already sent in a guessed zone is sent again in theirs.
"""
import logging
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.models.candidate import Candidate

logger = logging.getLogger(__name__)

TASK_CATEGORY = "THUNDER_LOCATION"
THUNDER = "Thunder"
TIME_KINDS = ("INTERVIEW_INVITE", "INTERVIEW_REMINDER")  # emails that quote a time to the candidate


def _open_task(db: Session, candidate_id: str):
    from app.models.task import Task

    return (db.query(Task).filter(Task.candidate_id == candidate_id, Task.category == TASK_CATEGORY,
                                  Task.status.notin_(("COMPLETED", "CANCELLED"))).first())


def locate(db: Session, candidate: Candidate, *, sources=None, allow=None) -> str:
    """'known' | 'asked' (Thunder's to-do is open and the candidate has been asked). Commits."""
    from app.services import candidate_timezone as zones

    if zones.apply(candidate):
        db.commit()
        located(db, candidate)
        return "known"
    if _open_task(db, candidate.candidateID) is not None:
        return "asked"  # LinkedIn was searched when the to-do opened; Thunder is waiting for their answer
    if _from_employer(db, candidate) or _from_resume(db, candidate):
        return "known"
    from app.services.thunder_mail import profile_research

    try:
        if profile_research.find_linkedin(db, candidate, sources, allow) or candidate.linkedin_url:
            had = candidate.candidateCurrentLocation
            profile_research._from_linkedin(db, candidate, sources, allow)
            if candidate.candidateCurrentLocation and candidate.candidateCurrentLocation != had and \
                    zones.apply(candidate, source_hint=zones.LINKEDIN):
                db.commit()
                located(db, candidate)
                logger.info(f"[CandidateLocation] {candidate.candidateID}: location from LinkedIn")
                return "known"
    except Exception as exc:  # the search is one way to find it; asking the candidate is the next
        db.rollback()
        logger.error(f"[CandidateLocation] {candidate.candidateID}: LinkedIn search failed: {exc}", exc_info=True)
    _ask(db, candidate)
    return "asked"


def _from_employer(db: Session, candidate: Candidate) -> bool:
    """Our own employee: the city and country of the company they work for (employees are booked straight away, #659)."""
    from app.models.employee import Employee
    from app.models.location import Location
    from app.services import candidate_timezone as zones

    company = (db.query(Location).join(Employee, Employee.company_id == Location.id)
               .filter(Employee.candidate_id == candidate.candidateID, Employee.status != "EXITED").first())
    place = ", ".join(filter(None, [company.city, company.state, company.country])) if company is not None else ""
    zone = zones.timezone_for_location(place) if place else None
    if not zone:
        return False
    candidate.timezone, candidate.timezone_source = zone, zones.LOCATION
    db.commit()
    located(db, candidate)
    logger.info(f"[CandidateLocation] {candidate.candidateID}: our employee, at {place}")
    return True


RESUME_HEADER_LINES = 8  # where a resume puts the name, contact details and city; later lines name employers' cities


def _from_resume(db: Session, candidate: Candidate) -> bool:
    """Their resume: its LinkedIn link is saved to the profile, and the city in its header settles the zone."""
    import re

    from app.models.candidate_resume_parsed import CandidateResumeParsed
    from app.services import candidate_timezone as zones
    from app.services.thunder_mail.profile_research import SLUG

    resume = db.query(CandidateResumeParsed).filter(CandidateResumeParsed.candidate_id == candidate.candidateID).first()
    text = (resume.raw_text or "") if resume is not None else ""
    if not text:
        return False
    link = SLUG.search(text)
    if link and not candidate.linkedin_url:
        candidate.linkedin_url = f"https://www.linkedin.com/in/{link.group(1)}"
    from app.services.resume_parser_slm import ResumeSLM

    place = ResumeSLM._extract_location(text)  # a labelled location, else the city in the contact lines at the top
    zone = zones.timezone_for_location(place) if place else None
    if not zone:  # only the lines before the first section heading: later lines name employers' cities
        header = []
        for line in [line.strip() for line in text.splitlines() if line.strip()][:RESUME_HEADER_LINES]:
            if re.fullmatch(r"[A-Z][A-Z &/]{3,}|(?i:summary|experience|profile|education|skills|objective).{0,20}",
                            line):
                break
            header.append(re.sub(r"\S+@\S+|https?://\S+|linkedin\.com/\S+", " ", line))
        zone, place = zones.zone_from_text("\n".join(header))
    if not zone:
        db.commit()
        return False
    candidate.timezone, candidate.timezone_source = zone, zones.RESUME
    if not candidate.candidateCurrentLocation and place:
        candidate.candidateCurrentLocation = place.title()[:512]
    db.commit()
    located(db, candidate)
    logger.info(f"[CandidateLocation] {candidate.candidateID}: location from the resume ({place})")
    return True


def _ask(db: Session, candidate: Candidate) -> None:
    from app.models.candidate_history import CandidateHistory
    from app.models.task import Task
    from app.services.thunder_mail import candidate_notices

    name = " ".join(filter(None, [candidate.candidateFirstName, candidate.candidateLastName])) or candidate.candidateID
    db.add(Task(title=f"Thunder: find where {name} is based"[:300], tenant_id=candidate.tenant_id,
                candidate_id=candidate.candidateID, status="NEW", category=TASK_CATEGORY, priority="MEDIUM",
                assigned_to_user_id=None,
                description=("Thunder's own to-do: no location on the profile, and LinkedIn and the phone number did "
                             "not tell where they are. Thunder has asked the candidate for their city and country; "
                             "any time quoted to them (interview invite, reminder) waits until it is known, then goes "
                             "in their own time. Setting their location on the profile also completes this.")))
    db.add(CandidateHistory(candidateID=candidate.candidateID, event_type="Thunder",
                            note="Where they are based is not known: Thunder asked them for their city and country. "
                                 "Interview invites wait for it, so the time is sent in their own time zone.",
                            performed_by_name=THUNDER))
    db.commit()
    candidate_notices.safely("location question", candidate_notices.queue_notice, db, candidate,
                             candidate_notices.LOCATION_QUESTION, "location")
    logger.info(f"[CandidateLocation] {candidate.candidateID}: location unknown; Thunder asked the candidate")


def located(db: Session, candidate: Candidate) -> None:
    """The location is known: Thunder's to-do closes, and an invite sent while it was guessed goes again. Commits."""
    from app.models.candidate_history import CandidateHistory

    task = _open_task(db, candidate.candidateID)
    if task is None:
        return
    task.status, task.completed_at = "COMPLETED", datetime.utcnow()
    task.description = (f"Done: based in {candidate.candidateCurrentLocation or candidate.timezone} "
                        f"({candidate.timezone_source}).\n\n{task.description or ''}")[:8000]
    db.add(CandidateHistory(candidateID=candidate.candidateID, event_type="Thunder",
                            note=f"Location confirmed ({candidate.timezone_source}): times now go in {candidate.timezone}.",
                            performed_by_name=THUNDER))
    db.commit()
    _resend_guessed_invites(db, candidate)


def _resend_guessed_invites(db: Session, candidate: Candidate) -> None:
    """Upcoming interviews whose invite already went (in the guessed zone) are sent again in the known one."""
    from app.models.pipeline_email import PipelineEmail
    from app.models.user import Interview
    from app.services.interview_scheduling_service import invite_ref, resend_invite

    for interview in db.query(Interview).filter(Interview.candidate_id == candidate.candidateID,
                                                Interview.status == "Scheduled",
                                                Interview.start_time > datetime.utcnow()):
        sent = db.query(PipelineEmail.id).filter(PipelineEmail.candidate_id == candidate.candidateID,
                                                 PipelineEmail.kind == "INTERVIEW_INVITE",
                                                 PipelineEmail.ref == invite_ref(interview),
                                                 PipelineEmail.sent_at.isnot(None)).first()
        if sent:
            try:
                resend_invite(db, interview, THUNDER)
            except Exception as exc:
                db.rollback()
                logger.error(f"[CandidateLocation] interview {interview.id}: invite not sent again: {exc}",
                             exc_info=True)


def from_reply(db: Session, candidate: Candidate, words: str) -> Optional[str]:
    """Their reply names where they are: it becomes their location (source 'candidate'). Returns the zone or None."""
    from app.services import candidate_timezone as zones

    if zones.known(candidate) and candidate.timezone_source != zones.PHONE:
        return None
    zone, place = zones.zone_from_text(words)
    if not zone:
        return None
    candidate.timezone, candidate.timezone_source = zone, zones.CANDIDATE
    if not candidate.candidateCurrentLocation and place:
        candidate.candidateCurrentLocation = place.title()[:512]
    db.commit()
    located(db, candidate)
    logger.info(f"[CandidateLocation] {candidate.candidateID}: they wrote where they are ({place} -> {zone})")
    return zone


def ready_for_times(db: Session, candidate: Candidate) -> bool:
    """True when a time may be quoted to them; otherwise Thunder is working out where they are (locate)."""
    return locate(db, candidate) == "known"
