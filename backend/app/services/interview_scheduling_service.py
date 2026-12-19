"""The one way an interview round is set up: a panel, its interviewers, the interview itself.

The Interviews screens (POST /interviews/panels/create, /panel-members/assign, /create) and
Flash both call these functions, acting as the requesting user. Every gate runs at every step
(CEO 2026-10-10: the 5-year rule wherever it applies), so scheduling an interview re-checks
the experience floor, the round sequencing (L2 only after an L1 pass) and the rehire guard that
creating the panel already checked: facts can change between the two calls.

Nothing here commits; the caller commits, then calls the matching after_* function, which
queues the side effects (so a rolled-back interview never leaves a queued message behind).
Gate failures raise HTTPException, the repo convention the scope helpers already follow.

Times are stored as naive UTC. An aware datetime is converted; a naive one is taken as UTC
(every screen sends ISO 8601 with an offset).
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import and_
from sqlalchemy.orm import Session

from app.core.bu_scope import candidate_scope_filter, ensure_candidate_visible
from app.core.data_scope import job_filter, visible_job_or_404
from app.models.candidate import Candidate
from app.models.interview_rehire_review import InterviewRehireReview
from app.models.user import Interview, InterviewPanel, Jobs, PanelMember, Users

logger = logging.getLogger(__name__)

INTERVIEW_SCHEDULED_TASK = "interview_scheduled"
INVITE_KIND = "INTERVIEW_INVITE"
CLEARED_REHIRE_STATUSES = ("AI_CLEARED", "APPROVED")


@dataclass
class PanelCreated:
    panel: InterviewPanel
    job: Optional[Jobs]
    level: str
    verdict: str
    rehire_review_id: Optional[int] = None
    rehire_cleared_by: Optional[str] = None


# --------------------------------------------------------------------------- scope and time

def panel_scope(db: Session, user):
    """WHERE clause on InterviewPanel: its candidate and its job are in the caller's scope."""
    return and_(candidate_scope_filter(db, user, InterviewPanel.candidate_id),
                job_filter(db, user, InterviewPanel.job_id))


def interview_numbers(db: Session, candidate_id: str) -> dict:
    """#642: the candidate's interviews numbered 1, 2, 3 in the order they were booked (ids rise with booking),
    over every interview they have, so the number is the same whoever looks and stays put when one is cancelled."""
    from app.models.candidate_history import CandidateHistory

    ids = {i for (i,) in db.query(Interview.id).filter(Interview.candidate_id == candidate_id)}
    # an interview the old cancel deleted lives on only in the history: it keeps its place in the count
    ids |= {i for (i,) in db.query(CandidateHistory.interview_id).filter(
        CandidateHistory.candidateID == candidate_id, CandidateHistory.interview_id.isnot(None))}
    return {interview_id: n for n, interview_id in enumerate(sorted(ids), start=1)}


def visible_panel_or_404(db: Session, user, panel_id: int) -> InterviewPanel:
    panel = db.query(InterviewPanel).filter(InterviewPanel.id == panel_id, panel_scope(db, user)).first()
    if panel is None:
        raise HTTPException(status_code=404, detail=f"Interview panel with ID {panel_id} not found")
    return panel


def to_naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Storage convention for interview times: naive UTC."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def candidate_display_name(candidate: Optional[Candidate]) -> str:
    if candidate is None:
        return "N/A"
    parts = [candidate.candidateFirstName, candidate.candidateMiddleName, candidate.candidateLastName]
    return " ".join(p for p in parts if p).strip() or "N/A"


# --------------------------------------------------------------------------- gates

def is_employee(db: Session, candidate_id: str) -> bool:
    """The person is our employee (an Employee linked to the candidate record, not exited). CEO 2026-12-10 (#659):
    "auto scheduling is only with the employees for now, for external candidates it has to be co-ordinated"."""
    from app.models.employee import Employee

    return db.query(Employee.id).filter(Employee.candidate_id == candidate_id,
                                        Employee.status != "EXITED").first() is not None


def require_experience(candidate: Candidate, level: Optional[str] = None) -> None:
    """CEO rule: nobody under 5 years' experience (or unverified) is interviewed. A screening call (level SCREEN)
    is where the recruiter verifies experience (CEO 2026-11-27), so an unverified candidate may have one; a
    candidate whose verified experience is under 5 years may not."""
    from app.services.submission_service import ExperienceIneligible, assert_experience_eligible

    if level == "SCREEN" and candidate.total_experience_months is None:
        return
    try:
        assert_experience_eligible(candidate, "schedule an interview")
    except ExperienceIneligible as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def require_employment_type(candidate: Candidate) -> None:
    """Interview selection (CEO 2026-10-15): an explicit C2C/1099, or a type the candidate's
    country does not accept, is not interviewed; UNKNOWN may interview."""
    from app.services.employment_type_policy import EmploymentTypeNotAccepted, assert_may_interview

    try:
        assert_may_interview(candidate, "schedule an interview")
    except EmploymentTypeNotAccepted as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def require_ready(db: Session, candidate: Candidate, level: str, job_id: Optional[str],
                  panel: Optional[InterviewPanel] = None) -> None:
    """#709: the rest of the booking requirements (90-day rejection, archived, email, open job; for an L1 also the
    screening, the identity check and no second upcoming L1) -- l1_readiness."""
    from app.services import l1_readiness

    l1_readiness.require_ready(db, candidate, level, job_id, panel)


def _require_sequencing(db: Session, candidate_id: str, level: str, job_id: Optional[str],
                        panel: Optional[InterviewPanel] = None) -> None:
    from app.services.interview_sequencing_service import PriorRoundNotPassed, enforce_interview_sequencing_gate

    try:
        enforce_interview_sequencing_gate(db, candidate_id, level=level, job_id=job_id, before_panel=panel)
    except PriorRoundNotPassed as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _panel_level(db: Session, panel: InterviewPanel) -> str:
    from app.services.interview_verdict_service import ensure_verdict_row

    return ensure_verdict_row(db, panel).level


def _require_rehire_clearance(db: Session, panel: InterviewPanel) -> None:
    """A candidate with a no-hire on another round may only be interviewed on a panel the rehire
    guard cleared (AI-cleared justification or hiring-manager approval)."""
    from app.services.interview_rehire_guard_service import get_past_no_hire_panels

    if not [p for p in get_past_no_hire_panels(db, panel.candidate_id) if p.id != panel.id]:
        return
    cleared = db.query(InterviewRehireReview.id).filter(
        InterviewRehireReview.resulting_panel_id == panel.id,
        InterviewRehireReview.status.in_(CLEARED_REHIRE_STATUSES),
    ).first()
    if cleared is None:
        raise HTTPException(status_code=409, detail=(
            "This candidate has a past no-hire outcome and this round was not cleared by the rehire "
            "guard. Create the round with a written justification first."))


# --------------------------------------------------------------------------- panel

def create_panel(db: Session, user: Users, *, candidate_id: str, job_id: Optional[str], round_name: str,
                 level: Optional[str] = None, rehire_justification: Optional[str] = None) -> PanelCreated:
    """A new interview round for the candidate, with every gate. A rehire request that the AI
    does not clear is recorded (the request commits itself, for the hiring manager) and the
    panel is not created (409)."""
    from app.services.interview_rehire_guard_service import candidate_has_past_no_hire, submit_rehire_request
    from app.services.interview_verdict_service import LEVELS, ensure_verdict_row, infer_level

    candidate = ensure_candidate_visible(db, candidate_id, user)
    job = visible_job_or_404(db, user, job_id, f"Job with ID {job_id}") if job_id else None
    require_employment_type(candidate)

    level = (level or infer_level(round_name)).upper()
    require_experience(candidate, level)
    if level not in LEVELS:
        raise HTTPException(status_code=400, detail=f"level must be one of {', '.join(LEVELS)}")
    _require_sequencing(db, candidate_id, level, job_id)
    require_ready(db, candidate, level, job_id)  # #709: every other requirement, all reasons at once

    review = None
    if candidate_has_past_no_hire(db, candidate_id):
        if not rehire_justification or not rehire_justification.strip():
            raise HTTPException(status_code=400, detail=(
                "This candidate has a past no-hire outcome on record. A written "
                "justification is required to schedule a new interview round."))
        review = submit_rehire_request(db, candidate_id, candidate_display_name(candidate), round_name,
                                       job_id, user.UserID, rehire_justification)
        if review.status != "AI_CLEARED":
            raise HTTPException(status_code=409, detail={
                "error": "rehire_review_pending",
                "review_id": review.id,
                "msg": ("This candidate has a past no-hire outcome. The justification has been sent to "
                        "the hiring manager for approval before this round can be scheduled."),
                "ai_reasoning": review.ai_reasoning,
            })

    panel = InterviewPanel(candidate_id=candidate_id, round_name=round_name, job_id=job_id)
    db.add(panel)
    db.flush()
    verdict = ensure_verdict_row(db, panel, level)
    if review is not None:
        review.resulting_panel_id = panel.id  # the cleared round is this panel
    return PanelCreated(panel=panel, job=job, level=verdict.level, verdict=verdict.verdict,
                        rehire_review_id=review.id if review else None,
                        rehire_cleared_by="AI" if review else None)


def after_panel_created(panel: InterviewPanel, tenant_id: Optional[int] = None) -> None:
    """Call after commit. tenant_id is the candidate's: a panel has none of its own, and without it the queue can only
    guess (it refuses when there is more than one tenant)."""
    from app.services.hiring_pipeline_service import notify

    notify(panel.candidate_id, "panel_created", panel.id, tenant_id)


# --------------------------------------------------------------------------- interviewers

def panel_diversity_warning(db: Session, panel: InterviewPanel, interviewer_id: str) -> Optional[str]:
    """Advisory: the interviewer already sat a panel for this candidate on a DIFFERENT job
    (Avinash: a different job deserves a fresh perspective). Same job, other rounds is normal."""
    past = (db.query(InterviewPanel).join(PanelMember, PanelMember.panel_id == InterviewPanel.id)
            .filter(InterviewPanel.candidate_id == panel.candidate_id, InterviewPanel.id != panel.id,
                    PanelMember.interviewer_id == interviewer_id).all())
    if panel.job_id is not None:
        past = [p for p in past if p.job_id != panel.job_id]
    if not past:
        return None
    return (f"Interviewer {interviewer_id} already served on a panel for this candidate "
            f"on {len(past)} other job(s) -- consider a different interviewer for "
            f"a fresh perspective.")


def assign_member(db: Session, user: Users, *, panel_id: int, interviewer_id: str) -> Tuple[PanelMember, Optional[str]]:
    panel = visible_panel_or_404(db, user, panel_id)
    interviewer = db.query(Users).filter(Users.UserID == interviewer_id).first()
    if interviewer is None or interviewer.tenant_id != user.tenant_id:
        raise HTTPException(status_code=404, detail=f"Interviewer with ID {interviewer_id} not found")
    if db.query(PanelMember.id).filter(PanelMember.panel_id == panel_id,
                                       PanelMember.interviewer_id == interviewer_id).first():
        raise HTTPException(status_code=400,
                            detail=f"Interviewer {interviewer_id} is already assigned to panel {panel_id}")
    warning = panel_diversity_warning(db, panel, interviewer_id)
    member = PanelMember(panel_id=panel_id, interviewer_id=interviewer_id)
    db.add(member)
    db.flush()
    return member, warning


def after_member_assigned(db: Session, panel_id: int) -> None:
    """The new interviewer gets a feedback task on the round's scheduled interviews."""
    from app.services.interview_feedback_task_service import sync_pending_feedback_tasks_for_interview

    for interview in db.query(Interview).filter(Interview.panel_id == panel_id,
                                                Interview.status == "Scheduled").all():
        sync_pending_feedback_tasks_for_interview(db, interview)


# --------------------------------------------------------------------------- interview

def schedule_interview(db: Session, user: Users, *, panel_id: int, candidate_id: str, start: datetime,
                       end: datetime, meeting_link: Optional[str] = None, outlook_event_id: Optional[str] = None,
                       status: str = "Scheduled", mode: Optional[str] = "ONLINE") -> Interview:
    """mode ONLINE (default: a recorded Teams meeting is created after commit), IN_PERSON or PHONE."""
    from app.services.interview_meeting_service import normalize_mode

    try:
        mode = normalize_mode(mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    panel = visible_panel_or_404(db, user, panel_id)
    candidate = ensure_candidate_visible(db, candidate_id, user)
    if panel.candidate_id != candidate.candidateID:
        raise HTTPException(status_code=400, detail="The interview's candidate must be the panel's candidate")
    level = _panel_level(db, panel)
    require_experience(candidate, level)
    require_employment_type(candidate)
    _require_sequencing(db, candidate.candidateID, level, panel.job_id, panel)
    _require_rehire_clearance(db, panel)
    require_ready(db, candidate, level, panel.job_id, panel)

    start, end = to_naive_utc(start), to_naive_utc(end)
    if end <= start:
        raise HTTPException(status_code=400, detail="End time must be after start time")
    interview = Interview(panel_id=panel.id, candidate_id=candidate.candidateID, start_time=start, end_time=end,
                          meeting_link=meeting_link, outlook_event_id=outlook_event_id, status=status, mode=mode)
    db.add(interview)
    db.flush()
    return interview


def after_commit(db: Session, interview: Interview, panel: InterviewPanel) -> None:
    """Side effects of a committed new interview: Thunder's outreach pauses (interview_scheduled),
    the hiring pipeline re-evaluates, each interviewer gets a feedback task and the candidate
    gets an invitation (once per interview and time)."""
    from app.services.hiring_pipeline_service import notify
    from app.services.interview_feedback_task_service import sync_pending_feedback_tasks_for_interview
    from app.services.thunder_mail.cadence_service import enqueue_once

    candidate = db.query(Candidate).filter(Candidate.candidateID == interview.candidate_id).first()
    enqueue_once(INTERVIEW_SCHEDULED_TASK, f"interview-scheduled:{interview.id}", {
        "interview_id": interview.id, "candidate_id": interview.candidate_id, "panel_id": panel.id,
        "start_time": interview.start_time.isoformat(), "end_time": interview.end_time.isoformat(),
        "meeting_link": interview.meeting_link,
    }, candidate.tenant_id if candidate else None)
    notify(interview.candidate_id, "interview_scheduled", interview.id, candidate.tenant_id if candidate else None)
    sync_pending_feedback_tasks_for_interview(db, interview)
    from app.services.interview_meeting_service import queue_meeting

    queue_meeting(interview, candidate.tenant_id if candidate else None)  # before the invite: it waits for the link
    queue_invite(db, interview)
    from app.services.call_coordination import call_booked

    call_booked(db, interview.candidate_id, interview.start_time, "a booking")  # the call-time task closes (#733)


def after_move(db: Session, interview: Interview, previous_start: Optional[datetime], *, by_id: Optional[str],
               by_name: str, reason: Optional[str] = None, tenant_id: Optional[int] = None) -> None:
    """A committed interview moved to a new time: its Teams meeting moves (or a lost one is made again), the history
    says from and to which time in the candidate's own time, the candidate is invited again and the call-time task
    closes (#669, #733)."""
    from app.core.config import settings
    from app.models.candidate_history import CandidateHistory
    from app.services.call_coordination import call_booked
    from app.services.interview_feedback_task_service import retime_feedback_tasks
    from app.services.interview_meeting_service import queue_meeting, queue_meeting_change
    from app.services.interview_wording import local_time

    retime_feedback_tasks(db, interview)  # #811: the feedback tasks follow the new time
    candidate = db.query(Candidate).filter(Candidate.candidateID == interview.candidate_id).first()
    tenant_id = tenant_id if tenant_id is not None else (candidate.tenant_id if candidate else None)
    if not queue_meeting_change(interview, tenant_id, "move"):
        queue_meeting(interview, tenant_id)  # an interview whose Teams meeting was lost gets a new one
    was = f" (was {local_time(candidate, previous_start)})" if previous_start else ""
    invite_minutes = max(1, round(settings.INTERVIEW_INVITE_DELAY_SECONDS / 60))
    db.add(CandidateHistory(candidateID=interview.candidate_id, event_type="Interview Rescheduled",
                            note=f"Moved to {local_time(candidate, interview.start_time)}{was}. The candidate's "
                                 f"new invitation goes out within {invite_minutes} minutes."
                                 + (f" Reason: {reason.strip()}" if (reason or "").strip() else ""),
                            performed_by_id=by_id, performed_by_name=by_name, interview_id=interview.id))
    db.commit()
    queue_invite(db, interview)
    call_booked(db, interview.candidate_id, interview.start_time, by_name)


def invite_ref(interview: Interview) -> str:
    """One invitation per interview and start time: a rescheduled interview invites again."""
    return f"{interview.id}:{interview.start_time:%Y%m%dT%H%M}"


def invite_email_id(interview: Interview) -> str:
    from app.services.hiring_onboarding_service import pipeline_email_id

    return pipeline_email_id(INVITE_KIND, interview.candidate_id, invite_ref(interview))


def queue_invite(db: Session, interview: Interview) -> Optional[str]:
    """Queue the candidate's INTERVIEW_INVITE (built at send time from the interview row).
    Commits the pipeline_emails row before queueing it; returns the email id, None when the
    candidate may not be emailed or the invitation already exists."""
    from app.core.config import settings
    from app.services.candidate_contact_policy import can_receive_transactional
    from app.services.hiring_onboarding_service import PIPELINE_EMAIL_TASK, queue_candidate_email
    from app.services.thunder_mail.cadence_service import enqueue_once

    if interview.status != "Scheduled":
        return None
    candidate = db.query(Candidate).filter(Candidate.candidateID == interview.candidate_id).first()
    allowed, reason = can_receive_transactional(db, candidate)
    if not allowed:
        logger.info(f"[InterviewInvite] interview {interview.id}: no invitation ({reason})")
        return None
    email_id = queue_candidate_email(db, candidate, INVITE_KIND, invite_ref(interview))
    if email_id is None:
        return None
    db.commit()
    enqueue_once(PIPELINE_EMAIL_TASK, email_id, {"email_id": email_id, "candidate_id": candidate.candidateID},
                 candidate.tenant_id, delay_seconds=settings.INTERVIEW_INVITE_DELAY_SECONDS)
    return email_id


def resend_invite(db: Session, interview: Interview, by: str) -> dict:
    """Send the meeting details again (CEO 2026-12-09): a Teams meeting is made when the booking has none (a dead
    link left by the old reschedule is cleared first), and the candidate gets the invitation again. Commits."""
    from datetime import datetime

    from app.services.candidate_contact_policy import can_receive_transactional
    from app.services.hiring_onboarding_service import PIPELINE_EMAIL_TASK, queue_candidate_email
    from app.services.interview_meeting_service import needs_meeting, queue_meeting
    from app.services.thunder_mail.cadence_service import enqueue_once

    if interview.status != "Scheduled" or interview.start_time is None or interview.start_time <= datetime.utcnow():
        raise ValueError("Only an upcoming scheduled interview can be resent")
    candidate = db.query(Candidate).filter(Candidate.candidateID == interview.candidate_id).first()
    done = {"meeting": False, "invitation": False, "why_not": None}
    if interview.mode == "ONLINE" and not interview.outlook_event_id and interview.meeting_link:
        interview.meeting_link = None
    db.commit()
    if needs_meeting(interview):
        done["meeting"] = queue_meeting(interview, candidate.tenant_id if candidate else None)
    allowed, reason = can_receive_transactional(db, candidate) if candidate else (False, "no candidate")
    if allowed:
        email_id = queue_candidate_email(db, candidate, INVITE_KIND,
                                         f"{invite_ref(interview)}:resend-{datetime.utcnow():%Y%m%dT%H%M%S}")
        if email_id:
            db.commit()
            enqueue_once(PIPELINE_EMAIL_TASK, email_id, {"email_id": email_id, "candidate_id": candidate.candidateID},
                         candidate.tenant_id)
            done["invitation"] = True
    else:
        done["why_not"] = reason
    from app.models.candidate_history import CandidateHistory

    db.add(CandidateHistory(candidateID=interview.candidate_id, event_type="Interview Rescheduled",
                            performed_by_name=by, event_at=datetime.utcnow(),
                            note="Meeting details sent again"
                                 + (" with a new Teams meeting" if done["meeting"] else "")
                                 + ("" if done["invitation"] else f"; the candidate was not emailed ({reason})")))
    db.commit()
    return done


def mark_invite_sent(db: Session, interview: Interview) -> None:
    """An invitation sent from the screen (Teams invite) stands for the automatic one."""
    from app.models.pipeline_email import PipelineEmail

    candidate = db.query(Candidate).filter(Candidate.candidateID == interview.candidate_id).first()
    email_id = invite_email_id(interview)
    row = db.query(PipelineEmail).filter(PipelineEmail.id == email_id).first()
    if row is None:
        row = PipelineEmail(id=email_id, tenant_id=candidate.tenant_id if candidate else None,
                            candidate_id=interview.candidate_id, kind=INVITE_KIND, ref=invite_ref(interview))
        db.add(row)
    if row.sent_at is None:
        row.sent_at = datetime.utcnow()


def rename_round(db: Session, interview: Interview, name: str, by: str, level: str = "OTHER") -> str:
    """Rename the interview's round (CEO 2026-12-10, #659: a call Thunder booked as an introductory screening call for
    a candidate at offer is an "Onboarding touch base"). The round's level follows (OTHER: not a screening, so no
    "get to know you" wording); the candidate's history says so. Flushes; the caller commits and then updates the
    Teams event (interview_meeting_service.change_meeting "details"). Returns the old name."""
    from app.models.candidate_history import CandidateHistory
    from app.services.interview_verdict_service import ensure_verdict_row

    name = (name or "").strip()
    if not name:
        raise ValueError("A round needs a name")
    panel = db.query(InterviewPanel).filter(InterviewPanel.id == interview.panel_id).first()
    if panel is None:
        raise ValueError(f"Interview {interview.id} has no round")
    old = panel.round_name
    panel.round_name = name[:50]
    ensure_verdict_row(db, panel, level)
    db.add(CandidateHistory(candidateID=interview.candidate_id, event_type="Interview Updated", interview_id=interview.id,
                            performed_by_name=by, event_at=datetime.utcnow(),
                            note=f"Round renamed from {old or 'unnamed'} to {panel.round_name}."))
    db.flush()
    return old


# --------------------------------------------------------------------------- a meeting set up in Outlook

def record_outlook_meeting(db: Session, candidate: Candidate, organizer: Users, member_ids, *, start: datetime,
                           end: datetime, meeting_link: Optional[str], outlook_ref: str,
                           round_name: str = "Screening") -> Tuple[Interview, bool]:
    """A meeting one of our people already set up with the candidate in Outlook (CEO 2026-11-03: "a
    meeting was setup but the system didnt create a candidate"): recorded as the Scheduled interview it
    is, the organizer and our other attendees as its panel. The invitation went from Outlook already,
    so none is sent; Thunder, the pipeline and the feedback tasks follow as for any scheduled interview
    (after_commit_outlook_meeting). Like a logged interview it is recorded even when the 5+ years are
    not verified -- the meeting exists -- and the history says so; offers and submissions still check.
    Idempotent by outlook_ref. Returns (interview, created). Flushes; the caller commits."""
    existing = db.query(Interview).filter(Interview.outlook_event_id == outlook_ref).first()
    if existing is not None:
        return existing, False
    start, end = to_naive_utc(start), to_naive_utc(end)
    if end <= start:
        raise ValueError("The meeting ends before it starts")
    unverified = None
    try:
        require_experience(candidate)
    except HTTPException as exc:
        unverified = str(exc.detail)
    from app.services.interview_verdict_service import infer_level
    from app.services.l1_readiness import readiness_note

    note = readiness_note(db, candidate, infer_level(round_name), None)  # #709: recorded, what was unmet noted
    members = list(dict.fromkeys([organizer.UserID, *[m for m in member_ids if m]]))
    panel = InterviewPanel(candidate_id=candidate.candidateID, job_id=None, round_name=round_name[:50])
    db.add(panel)
    db.flush()
    db.add_all(PanelMember(panel_id=panel.id, interviewer_id=m) for m in members)
    interview = Interview(panel_id=panel.id, candidate_id=candidate.candidateID, start_time=start, end_time=end,
                          meeting_link=meeting_link, outlook_event_id=outlook_ref, status="Scheduled",
                          mode="ONLINE" if meeting_link else None)  # Outlook's own meeting: never a second one
    db.add(interview)
    db.flush()
    from app.models.candidate_history import CandidateHistory

    db.add(CandidateHistory(candidateID=candidate.candidateID, event_type="Interview Scheduled",
                            note=f"{round_name} meeting on {start:%d %b %Y %H:%M} UTC set up in Outlook by "
                                 f"{organizer.UserName or organizer.UserEmail}"
                                 + (f" ({unverified})" if unverified else "")
                                 + (f" ({note})" if note else "") + "."))
    return interview, True


def after_commit_outlook_meeting(db: Session, interview: Interview) -> None:
    """after_commit without the invitation (Outlook sent it)."""
    from app.services.hiring_pipeline_service import notify
    from app.services.interview_feedback_task_service import sync_pending_feedback_tasks_for_interview
    from app.services.thunder_mail.cadence_service import enqueue_once

    candidate = db.query(Candidate).filter(Candidate.candidateID == interview.candidate_id).first()
    enqueue_once(INTERVIEW_SCHEDULED_TASK, f"interview-scheduled:{interview.id}", {
        "interview_id": interview.id, "candidate_id": interview.candidate_id, "panel_id": interview.panel_id,
        "start_time": interview.start_time.isoformat(), "end_time": interview.end_time.isoformat(),
        "meeting_link": interview.meeting_link,
    }, candidate.tenant_id if candidate else None)
    notify(interview.candidate_id, "interview_scheduled", interview.id, candidate.tenant_id if candidate else None)
    sync_pending_feedback_tasks_for_interview(db, interview)
    from app.services.call_coordination import call_booked

    call_booked(db, interview.candidate_id, interview.start_time, "an Outlook meeting")  # #733
